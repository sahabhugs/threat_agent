"""Deterministic temporal and type evidence facts; never a threat score."""
from __future__ import annotations

from dataclasses import dataclass
import copy
import hashlib
import json
import math
import os


@dataclass(frozen=True)
class EvidencePolicy:
    history_window_ms: int = 10_000
    history_limit: int = 30
    max_gap_ms: int = 5_000
    allowed_lateness_ms: int = 2_000
    identity_scope: str = 'station_target'

    def __post_init__(self):
        if (type(self.history_window_ms) is not int or self.history_window_ms <= 0
                or type(self.history_limit) is not int or self.history_limit < 2
                or type(self.max_gap_ms) is not int or self.max_gap_ms <= 0
                or self.max_gap_ms > self.history_window_ms
                or type(self.allowed_lateness_ms) is not int
                or not 0 <= self.allowed_lateness_ms <= self.history_window_ms
                or self.identity_scope not in ('station_target', 'target_id')):
            raise ValueError('invalid evidence policy')


def evidence_policy_from_env(environ=None):
    values = os.environ if environ is None else environ

    def integer(name, default, low, high):
        raw = values.get(name, str(default))
        try:
            parsed = int(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(f'{name} must be an integer') from exc
        if not low <= parsed <= high:
            raise ValueError(f'{name} out of range')
        return parsed

    window_ms = integer('AGENT_HISTORY_WINDOW_MS', 10_000, 1_000, 86_400_000)
    history_limit = integer('AGENT_HISTORY_LIMIT', 30, 2, 1_000)
    max_gap_ms = integer(
        'AGENT_HISTORY_MAX_GAP_MS', min(5_000, window_ms), 1, window_ms)
    allowed_lateness_ms = integer(
        'AGENT_ALLOWED_LATENESS_MS', min(2_000, window_ms), 0, window_ms)
    identity_scope = values.get('AGENT_HISTORY_IDENTITY_SCOPE', 'station_target')
    return EvidencePolicy(
        history_window_ms=window_ms,
        history_limit=history_limit,
        max_gap_ms=max_gap_ms,
        allowed_lateness_ms=allowed_lateness_ms,
        identity_scope=identity_scope,
    )


_MOTION_FIELDS = (
    'speed', 'heading', 'altitudeM', 'latitude', 'longitude',
    'horizontalRangeM', 'distanceToDeviceM',
)


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def derive_temporal_evidence(fusion, history, latest_timestamp, policy):
    """Summarize event-time ordering and sampled motion without inferring intent."""
    rows = list(history) + [fusion]
    by_time = {}
    duplicate_count = 0
    conflicting_timestamps = set()
    for row in rows:
        timestamp = row.get('timestamp')
        if type(timestamp) is not int:
            continue
        signature = tuple(row.get(field) for field in _MOTION_FIELDS)
        if timestamp in by_time:
            if by_time[timestamp][0] == signature:
                duplicate_count += 1
            else:
                conflicting_timestamps.add(timestamp)
        else:
            by_time[timestamp] = (signature, row)

    ordered = [by_time[timestamp][1] for timestamp in sorted(by_time)]
    times = [row['timestamp'] for row in ordered]
    gaps = [later - earlier for earlier, later in zip(times, times[1:])]
    max_gap = max(gaps, default=None)
    if conflicting_timestamps:
        sampling_status = 'CONFLICTING_EVIDENCE'
    elif len(times) < 2:
        sampling_status = 'INSUFFICIENT_SAMPLES'
    elif max_gap is not None and max_gap > policy.max_gap_ms:
        sampling_status = 'GAPPED'
    else:
        sampling_status = 'COMPLETE'

    current_time = fusion.get('timestamp')
    late_by = (max(0, latest_timestamp - current_time)
               if type(latest_timestamp) is int and type(current_time) is int else 0)
    if late_by > policy.allowed_lateness_ms:
        arrival_status = 'LATE'
    elif late_by:
        arrival_status = 'OUT_OF_ORDER'
    else:
        arrival_status = 'ON_TIME'

    motion = None
    if sampling_status == 'COMPLETE':
        first, last = ordered[0], ordered[-1]
        delta_s = (last['timestamp'] - first['timestamp']) / 1000.0
        if delta_s > 0:
            motion = {}
            if _finite(first.get('altitudeM')) and _finite(last.get('altitudeM')):
                motion['altitude_change_m_s'] = round(
                    (last['altitudeM'] - first['altitudeM']) / delta_s, 3)
            if _finite(first.get('speed')) and _finite(last.get('speed')):
                motion['speed_change_m_s2'] = round(
                    (last['speed'] - first['speed']) / delta_s, 3)
            for field in ('horizontalRangeM', 'distanceToDeviceM'):
                values = [row.get(field) for row in ordered]
                if all(_finite(value) for value in values):
                    motion[f'{field}_change_m_s'] = round(
                        (values[-1] - values[0]) / delta_s, 3)
                    motion[f'{field}_monotonic_decrease'] = all(
                        later < earlier for earlier, later in zip(values, values[1:]))

    return {
        'policy': {
            'history_window_ms': policy.history_window_ms,
            'history_limit': policy.history_limit,
            'max_gap_ms': policy.max_gap_ms,
            'allowed_lateness_ms': policy.allowed_lateness_ms,
            'identity_scope': policy.identity_scope,
        },
        'identity_basis': ('reportingStation+target_id'
                           if policy.identity_scope == 'station_target'
                           else 'exact_target_id'),
        'stations': sorted({row.get('reportingStation') for row in rows
                            if isinstance(row.get('reportingStation'), str)}),
        'sample_count': len(times),
        'duplicate_event_count': duplicate_count,
        'conflicting_timestamps': sorted(conflicting_timestamps),
        'window_start_ms': times[0] if times else None,
        'window_end_ms': times[-1] if times else None,
        'max_observed_gap_ms': max_gap,
        'sampling_status': sampling_status,
        'arrival_status': arrival_status,
        'late_by_ms': late_by,
        'motion': motion,
        'source_independence': 'NOT_ESTABLISHED',
    }


def derive_type_evidence(fusion, taxonomy=None):
    """Expose type provenance separately from uncalibrated confidence values."""
    taxonomy = snapshot_type_taxonomy(taxonomy)
    observations = []

    def add(source_kind, source_id, raw_type, type_ref, confidence=None,
            confidence_ref=None):
        if type(raw_type) not in (int, str):
            return
        observation = {
            'source_kind': source_kind,
            'source_id': source_id,
            'raw_type': raw_type,
            'type_ref': type_ref,
            'normalized_type': None,
        }
        if _finite(confidence):
            observation['confidence'] = {
                'value': confidence,
                'ref': confidence_ref,
                'calibrated_probability': False,
            }
        observations.append(observation)

    add('fusion', fusion.get('reportingStation'), fusion.get('target_type'),
        '/fusion/target_type', fusion.get('confidence'), '/fusion/confidence')
    source_specs = (
        ('sourceRadarTargets', 'target_type', None),
        ('sourceOpticTargets', 'target_type', 'detect_confidence'),
        ('sourceRadioSignalEntitys', 'target_model', 'recog_confidence'),
        ('sourceRadioPhotoTargetEntitys', 'Type', None),
    )
    for source_kind, type_field, confidence_field in source_specs:
        for index, entry in enumerate(fusion.get(source_kind, [])):
            quality = entry.get('quality_meta', {})
            add(
                source_kind, quality.get('source_id'), entry.get(type_field),
                f'/fusion/{source_kind}/{index}/{type_field}',
                entry.get(confidence_field) if confidence_field else None,
                (f'/fusion/{source_kind}/{index}/{confidence_field}'
                 if confidence_field else None),
            )

    raw_types = {observation['raw_type'] for observation in observations}
    result = {
        'status': 'INSUFFICIENT_EVIDENCE' if not observations else 'UNVERIFIABLE',
        'reason_code': ('NO_TARGET_TYPE_EVIDENCE' if not observations
                        else 'TYPE_TAXONOMY_NOT_REGISTERED'),
        'observations': observations,
        'raw_code_disagreement': len(raw_types) > 1,
        'normalized_types': [],
        'distinct_source_count': len({
            (item['source_kind'], item['source_id']) for item in observations
        }),
        'source_independence': 'NOT_ESTABLISHED',
        'confidence_semantics': 'SOURCE_REPORTED_UNCALIBRATED',
        'taxonomy': (None if taxonomy is None else {
            'version': taxonomy['version'],
            'source': taxonomy['source'],
            'sha256': _type_taxonomy_sha256(taxonomy),
        }),
    }
    if taxonomy is None or not observations:
        return result
    mappings = taxonomy['mappings']
    normalized = []
    for observation in observations:
        mapping = mappings.get(observation['source_kind'])
        if not isinstance(mapping, dict) or observation['raw_type'] not in mapping:
            result['reason_code'] = 'TYPE_TAXONOMY_INCOMPLETE'
            return result
        label = mapping[observation['raw_type']]
        if not isinstance(label, str) or not label.strip():
            result['reason_code'] = 'TYPE_TAXONOMY_INCOMPLETE'
            return result
        observation['normalized_type'] = label
        normalized.append(label)
    result['normalized_types'] = sorted(set(normalized))
    if len(result['normalized_types']) == 1:
        result.update(status='CONSISTENT', reason_code='TARGET_TYPE_CONSISTENT')
    else:
        result.update(status='CONFLICTING_EVIDENCE', reason_code='TARGET_TYPE_CONFLICT')
    return result


def snapshot_type_taxonomy(taxonomy):
    if taxonomy is None:
        return None
    if not isinstance(taxonomy, dict) or set(taxonomy) != {'version', 'source', 'mappings'}:
        raise ValueError('type taxonomy requires version, source and mappings')
    if (not isinstance(taxonomy['version'], str) or not taxonomy['version'].strip()
            or len(taxonomy['version']) > 100
            or not isinstance(taxonomy['source'], str) or not taxonomy['source'].strip()
            or len(taxonomy['source']) > 500
            or not isinstance(taxonomy['mappings'], dict)
            or not taxonomy['mappings']):
        raise ValueError('invalid type taxonomy metadata')
    allowed = {
        'fusion', 'sourceRadarTargets', 'sourceOpticTargets',
        'sourceRadioSignalEntitys', 'sourceRadioPhotoTargetEntitys',
    }
    snapshot = copy.deepcopy(taxonomy)
    for source_kind, mapping in snapshot['mappings'].items():
        if source_kind not in allowed or not isinstance(mapping, dict) or not mapping:
            raise ValueError('invalid type taxonomy mapping')
        for raw_type, label in mapping.items():
            if (type(raw_type) not in (int, str) or not isinstance(label, str)
                    or not label.strip() or len(label) > 100):
                raise ValueError('invalid type taxonomy value')
    return snapshot


def _type_taxonomy_sha256(taxonomy):
    canonical_mappings = {}
    for source_kind, mapping in taxonomy['mappings'].items():
        canonical_mappings[source_kind] = sorted(({
            'raw_type': f'{type(raw_type).__name__}:{raw_type}', 'label': label,
        } for raw_type, label in mapping.items()), key=lambda item: item['raw_type'])
    canonical = {'version': taxonomy['version'], 'source': taxonomy['source'],
                 'mappings': canonical_mappings}
    return hashlib.sha256(json.dumps(
        canonical, sort_keys=True, ensure_ascii=False,
        separators=(',', ':')).encode('utf-8')).hexdigest()
