"""Offline civil observation replay; no model, decision, or production wiring."""

from collections import defaultdict

from threat_agent.core import SOURCES, ValidationError, validate_fusion
from threat_agent.evidence import _MOTION_FIELDS, EvidencePolicy, derive_temporal_evidence


SOURCE_KEYS = tuple(SOURCES)
DEFAULT_POLICY = EvidencePolicy()


def validate_observation(report):
    """Accept optional wire metadata without interpreting or mapping it."""
    if not isinstance(report, dict):
        return validate_fusion(report)
    text_present = 'aircraft_type' in report
    aircraft_type = report.get('aircraft_type')
    if text_present and aircraft_type is not None and not isinstance(aircraft_type, str):
        raise ValidationError('fusion.aircraft_type must be a string or null')
    clean = validate_fusion({key: value for key, value in report.items()
                             if key != 'aircraft_type'})
    if clean.get('timestamp') is None:
        raise ValidationError('offline fusion.timestamp is required')
    if text_present:
        clean['aircraft_type'] = aircraft_type
    return clean


def _duplicate_count(rows):
    signatures = {(row['timestamp'], *(row.get(field) for field in _MOTION_FIELDS))
                  for row in rows}
    return len(rows) - len(signatures)


def _source_mask(report):
    return ''.join('1' if report[source] else '0' for source in SOURCE_KEYS)


def _summarize_history(rows, conflicting_timestamps, max_gap_ms):
    by_time = {}
    for index, report in rows:
        timestamp = report['timestamp']
        group = by_time.setdefault(timestamp, {'refs': [], 'source_refs': {}})
        ref = f'/{index}'
        group['refs'].append(ref)
        group['source_refs'].setdefault(_source_mask(report), ref)

    times = sorted(by_time)
    keyframe_times = {times[0], times[-1]}
    gaps = []
    for start, end in zip(times, times[1:]):
        earlier, later = by_time[start], by_time[end]
        if earlier['source_refs'].keys() != later['source_refs'].keys():
            keyframe_times.add(end)
        if end - start > max_gap_ms:
            gaps.append({'start_ms': start, 'end_ms': end, 'duration_ms': end - start,
                         'refs': [earlier['refs'][0], later['refs'][0]]})

    return {
        'report_count': len(rows),
        'keyframes': [
            {'timestamp': timestamp, 'sources': [
                {'source_mask': mask, 'ref': ref}
                for mask, ref in sorted(by_time[timestamp]['source_refs'].items())
            ]}
            for timestamp in sorted(keyframe_times)
        ],
        'gaps': gaps,
        'conflicts': [{'timestamp': timestamp, 'refs': by_time[timestamp]['refs']}
                      for timestamp in conflicting_timestamps],
    }


def replay_observations(reports, policy=DEFAULT_POLICY):
    """Replay one event. Summary references index the original report sequence."""
    if policy.identity_scope != 'station_target':
        raise ValueError('civil replay requires a station and target identity')
    tracks = defaultdict(list)
    results = []
    for index, report in enumerate(reports):
        fusion = validate_observation(report)
        key = (fusion['reportingStation'], fusion['target_id'])
        track = tracks[key]
        timestamp = fusion['timestamp']
        latest = max((old['timestamp'] for _, old in track), default=None)
        eligible = [(old_index, old) for old_index, old in track
                    if timestamp - policy.history_window_ms <= old['timestamp'] <= timestamp]
        eligible.sort(key=lambda entry: entry[1]['timestamp'])
        indexed_history = eligible[-policy.history_limit:]
        history = [old for _, old in indexed_history]
        evidence = derive_temporal_evidence(fusion, history, latest, policy)
        current = (index, fusion)
        track.append(current)
        results.append({
            'station': key[0],
            'target_id': key[1],
            'timestamp': timestamp,
            'source_mask': _source_mask(fusion),
            'duplicate_event_count': _duplicate_count(history + [fusion]),
            'history_summary': _summarize_history(indexed_history + [current],
                                                   evidence['conflicting_timestamps'],
                                                   policy.max_gap_ms),
            **{field: evidence[field] for field in (
                'sampling_status', 'sample_count', 'arrival_status', 'late_by_ms',
                'conflicting_timestamps', 'max_observed_gap_ms',
            )},
        })
    return results
