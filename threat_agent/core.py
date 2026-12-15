"""Validated snapshots and bounded model assessment. No action execution path exists here."""
from __future__ import annotations

import base64
import copy
import json
import logging
import math
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Optional, Set
from .model import LlamaCppModel, ModelError, OpenAICompatibleModel, prepare_messages
from .features import derive_features
from .claims import ClaimVerifier, NUMERIC_UNITS, VERSION as CLAIM_VERSION, resolve_evidence_ref
from .evidence import (
    EvidencePolicy, derive_temporal_evidence, derive_type_evidence,
    snapshot_type_taxonomy,
)
from .levels import LEVEL_CONVENTION, LEVEL_LABELS, NORMAL_LEVEL
from .scoring_standard import ScoringStandard, ScoringStandardError
from .scoring_standard_context import ScoringStandardContextBuilder
from .score_level_policy import ScoreLevelPolicy
from .score_validation import ScoreValidityVerifier
from .rag import (behavior_vector, compress_trajectory, cosine_similarity,
                  valid_embedding, validate_confirmed_case, validate_trajectory_summary,
                  case_standard_compatibility, INCLUDED_CASE_STATUSES,
                  case_retrieval_policy)

_LOG = logging.getLogger(__name__)
_MAX_CONTEXT_CHARS = 24_000


class ValidationError(ValueError):
    pass


FUSION_FIELDS = set('target_id target_type aircraft_type blacklisted reportingStation sourceRadarTargets sourceOpticTargets sourceRadioSignalEntitys sourceRadioPhotoTargetEntitys fusionId timestamp sendTime speed heading altitudeM latitude longitude horizontalRangeM distanceToDeviceM confidence'.split())
FUSION_REQUIRED = set('target_id blacklisted reportingStation sourceRadarTargets sourceOpticTargets sourceRadioSignalEntitys sourceRadioPhotoTargetEntitys'.split())
OPERATION_FIELDS = set(
    'plan_id defense_center zone_id action_status protected_zone mode work_mode'.split())
QUALITY = set('source_id sensor_time_us gateway_recv_time_us trust_level verify_status snr_db signal_power msg_version remark'.split())
SOURCES = {
    'sourceRadarTargets': set('target_id quality_meta lon lat alt_m radial_speed_m_s azimuth_deg elevation_deg slant_range_m vx_m_s vy_m_s vz_m_s rcs target_type raw_payload'.split()),
    'sourceOpticTargets': set('target_id quality_meta lon lat alt_m ptz_azimuth_deg ptz_elevation_deg img_x0 img_y0 img_x1 img_y1 detect_confidence target_type thumbnail_jpeg visibleImage infraredImage visibleWidth visibleHeight infraredWidth infraredHeight estimatedRange thermalSignature raw_payload'.split()),
    'sourceRadioSignalEntitys': set('signal_id quality_meta center_freq_hz bandwidth_hz power_dbm doa_azimuth_deg doa_elevation_deg lon lat alt_m modulation_type signal_label duration_ms Link_Type recog_confidence target_model remote_control video_transmission protocolType raw_payload'.split()),
    'sourceRadioPhotoTargetEntitys': set('target_id Sn Link_Type quality_meta lon lat Altitude Height Yaw VelNorth VelEast VelUp Factory Type center_freq_hz bandwidth_hz raw_payload'.split()),
}
SOURCE_REQUIRED = {
    'sourceRadarTargets': set('target_id quality_meta lon lat alt_m radial_speed_m_s'.split()),
    'sourceOpticTargets': set('target_id quality_meta lon lat alt_m ptz_azimuth_deg ptz_elevation_deg estimatedRange'.split()),
    'sourceRadioSignalEntitys': set('signal_id quality_meta center_freq_hz bandwidth_hz power_dbm Link_Type recog_confidence'.split()),
    'sourceRadioPhotoTargetEntitys': set('target_id Sn Link_Type quality_meta lon lat Altitude Height Yaw center_freq_hz bandwidth_hz'.split()),
}
BLOBS = {'raw_payload', 'thumbnail_jpeg', 'visibleImage', 'infraredImage'}


def _object(value: Any, allowed: Set[str], label: str) -> dict:
    if not isinstance(value, dict):
        raise ValidationError(f'{label} must be an object')
    unknown = set(value) - allowed
    if unknown:
        raise ValidationError(f'{label} unknown fields: {sorted(unknown)}')
    return value


def _number(value: Any, label: str, lower: Optional[float] = None,
            upper: Optional[float] = None) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValidationError(f'{label} must be a finite number')
    if lower is not None and value < lower or upper is not None and value > upper:
        raise ValidationError(f'{label} out of range')


def validate_fusion(fusion: dict) -> dict:
    _object(fusion, FUSION_FIELDS, 'fusion')
    missing = FUSION_REQUIRED - set(fusion)
    if missing:
        raise ValidationError(f'fusion missing: {sorted(missing)}')
    for field in ('target_id', 'reportingStation'):
        if not isinstance(fusion[field], str) or not fusion[field].strip():
            raise ValidationError(f'fusion.{field} must be nonempty string')
    if fusion.get('fusionId') is not None and (
            not isinstance(fusion['fusionId'], str) or not fusion['fusionId'].strip()):
        raise ValidationError('fusion.fusionId must be nonempty string when present')
    if not isinstance(fusion['blacklisted'], bool):
        raise ValidationError('fusion.blacklisted must be boolean')
    if fusion.get('target_type') is not None and (type(fusion['target_type']) is not int or fusion['target_type'] not in range(5)):
        raise ValidationError('fusion.target_type out of range')
    if ('aircraft_type' in fusion and fusion['aircraft_type'] is not None
            and not isinstance(fusion['aircraft_type'], str)):
        raise ValidationError('fusion.aircraft_type must be a string or null')
    for field in ('timestamp', 'sendTime'):
        if (field in fusion and fusion[field] is not None
                and (type(fusion[field]) is not int or fusion[field] < 0)):
            raise ValidationError(f'fusion.{field} must be epoch milliseconds')
    for field in ('speed', 'altitudeM', 'horizontalRangeM', 'distanceToDeviceM', 'confidence'):
        if field in fusion and fusion[field] is not None:
            _number(fusion[field], field, 0, 1 if field == 'confidence' else None)
    for field, low, high in [('heading', 0, 360), ('latitude', -90, 90), ('longitude', -180, 180)]:
        if field in fusion and fusion[field] is not None:
            _number(fusion[field], field, low, high)
    for field, allowed in SOURCES.items():
        entries = fusion[field]
        if not isinstance(entries, list):
            raise ValidationError(f'{field} must be array')
        for i, entry in enumerate(entries):
            _object(entry, allowed, f'{field}/{i}')
            if not SOURCE_REQUIRED[field] <= entry.keys():
                raise ValidationError(f'{field}/{i} missing required fields')
            if 'Link_Type' in entry and entry['Link_Type'] not in ('0', '1', '2', '3', '4', '5'):
                raise ValidationError(f'{field}/{i}/Link_Type must be a string code from 0 to 5')
            _object(entry['quality_meta'], QUALITY, f'{field}/{i}/quality_meta')
            quality = entry['quality_meta']
            if not {'source_id', 'sensor_time_us', 'gateway_recv_time_us', 'trust_level', 'verify_status'} <= quality.keys():
                raise ValidationError(f'{field}/{i} incomplete quality_meta')
            if not isinstance(quality['source_id'], str) or not quality['source_id'].strip():
                raise ValidationError(f'{field}/{i} invalid source_id')
            if (type(quality['sensor_time_us']) is not int or quality['sensor_time_us'] < 0
                    or type(quality['gateway_recv_time_us']) is not int
                    or quality['gateway_recv_time_us'] < 0):
                raise ValidationError(f'{field}/{i} invalid quality timestamp')
            if (type(quality['trust_level']) is not int or quality['trust_level'] not in range(4)
                    or type(quality['verify_status']) is not int
                    or quality['verify_status'] not in range(4)):
                raise ValidationError(f'{field}/{i} invalid quality_meta')
            for optional_number in ('snr_db', 'signal_power'):
                if optional_number in quality:
                    _number(quality[optional_number], f'{field}/{i}/{optional_number}')
            for coordinate, low, high in (('lat', -90, 90), ('lon', -180, 180)):
                if coordinate in entry:
                    _number(entry[coordinate], f'{field}/{i}/{coordinate}', low, high)
            if ('target_type' in entry and entry['target_type'] is not None
                    and (type(entry['target_type']) is not int
                         or entry['target_type'] not in range(5))):
                raise ValidationError(f'{field}/{i}/target_type out of range')
            for confidence_field in ('detect_confidence', 'recog_confidence'):
                if confidence_field in entry:
                    _number(entry[confidence_field], f'{field}/{i}/{confidence_field}', 0, 1)
    return copy.deepcopy(fusion)


def validate_operation(operation: dict) -> dict:
    _object(operation, OPERATION_FIELDS, 'operation')
    if set(operation) != OPERATION_FIELDS:
        raise ValidationError('operation missing fields')
    if not isinstance(operation['plan_id'], str) or not operation['plan_id'].strip():
        raise ValidationError('invalid plan_id')
    if type(operation['zone_id']) is not int or operation['zone_id'] not in range(1, 7):
        raise ValidationError('invalid zone_id')
    if type(operation['mode']) is not int or operation['mode'] not in (1, 2):
        raise ValidationError('invalid mode')
    # 6.2.2.1：0 手动，1 自动。与行车状态 mode 分开校验。
    if type(operation['work_mode']) is not int or operation['work_mode'] not in (0, 1):
        raise ValidationError('invalid work_mode')
    specs = [('defense_center', {'lat', 'lon', 'hight'}), ('protected_zone', {'radius_Y', 'radius_G', 'radius_J'}), ('action_status', {f'Status_{i}' for i in range(1, 9)})]
    for name, fields in specs:
        entries = operation[name]
        if not isinstance(entries, list) or len(entries) != 1:
            raise ValidationError(f'{name} must contain exactly one object')
        _object(entries[0], fields, name)
        if set(entries[0]) != fields:
            raise ValidationError(f'{name} missing fields')
    center = operation['defense_center'][0]
    for name, low, high in [('lat', -90, 90), ('lon', -180, 180), ('hight', None, None)]:
        _number(center[name], name, low, high)
    zone = operation['protected_zone'][0]
    for name in zone:
        _number(zone[name], name, 0)
    if not zone['radius_J'] <= zone['radius_G'] <= zone['radius_Y']:
        raise ValidationError('invalid protected_zone radii')
    for value in operation['action_status'][0].values():
        if type(value) is not int or value not in (0, 1):
            raise ValidationError('invalid action_status')
    return copy.deepcopy(operation)


def _contains_null(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, dict):
        return any(_contains_null(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_null(item) for item in value)
    return False


def merge_operation_update(current: Optional[dict], update: dict) -> dict:
    """Apply the repository Kafka guide's partial-update semantics in code only."""
    _object(update, OPERATION_FIELDS, 'operation update')
    if not update:
        raise ValidationError('operation update is empty')
    if _contains_null(update):
        raise ValidationError('operation update cannot contain null')
    if current is None or ('plan_id' in update and update['plan_id'] != current.get('plan_id')):
        return validate_operation(update)

    merged = copy.deepcopy(current)
    leaf_merge = {
        'defense_center': {'lat', 'lon', 'hight'},
        'protected_zone': {'radius_Y', 'radius_G', 'radius_J'},
    }
    for key, value in update.items():
        if key in leaf_merge:
            if not isinstance(value, list) or len(value) != 1:
                raise ValidationError(f'{key} update must contain exactly one object')
            _object(value[0], leaf_merge[key], f'{key} update')
            merged[key][0].update(copy.deepcopy(value[0]))
        else:
            # action_status is deliberately replaced as a whole; scalar fields replace directly.
            merged[key] = copy.deepcopy(value)
    # Snapshots saved before work_mode was introduced have no value to carry forward.
    merged.setdefault('work_mode', 0)
    return validate_operation(merged)


def _model_view(value: Any) -> Any:
    if isinstance(value, list):
        return [_model_view(item) for item in value]
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if key in BLOBS and item is not None:
                if not isinstance(item, str):
                    raise ValidationError(f'{key} must be base64 string')
                try:
                    raw = base64.b64decode(item, validate=True)
                except (ValueError, base64.binascii.Error) as exc:
                    raise ValidationError(f'{key} invalid base64') from exc
                result[key] = {'present': True, 'byte_length': len(raw)}
            else:
                result[key] = _model_view(item)
        return result
    return value


def _validated_candidate(candidate: Any, view: dict) -> dict:
    if not isinstance(candidate, dict):
        raise ValidationError('model output must be an object')
    allowed = {'level', 'risk_score', 'confidence', 'reasoning',
               'key_factors', 'uncertainties'}
    if set(candidate) - allowed:
        raise ValidationError('model output has unknown fields')
    if type(candidate.get('level')) is not int or candidate['level'] not in range(1, 6):
        raise ValidationError('invalid level')
    _number(candidate.get('risk_score'), 'risk_score', 0, 100)
    normalizations = []
    confidence = candidate.get('confidence')
    _number(confidence, 'confidence', 0, 100)
    if confidence > 1:
        candidate = copy.deepcopy(candidate)
        candidate['confidence'] = confidence / 100.0
        normalizations.append('confidence_percent_to_fraction')
    reasoning = candidate.get('reasoning')
    if not isinstance(reasoning, str) or len(reasoning) > 2000:
        raise ValidationError('invalid reasoning')
    uncertainties = candidate.get('uncertainties')
    if (not isinstance(uncertainties, list) or len(uncertainties) > 10
            or any(not isinstance(item, str) or len(item) > 500 for item in uncertainties)):
        raise ValidationError('invalid uncertainties')
    factors = candidate.get('key_factors')
    if not isinstance(factors, list) or not factors or len(factors) > 10:
        raise ValidationError('invalid factors')
    normalized_factors = []
    for factor in factors:
        # Small local models sometimes emit [statement, ref, ...]. Normalize only
        # this bounded shape; every reference still passes the same existence check.
        if (isinstance(factor, list) and 2 <= len(factor) <= 11
                and all(isinstance(item, str) for item in factor)):
            factor = {'statement': factor[0], 'refs': factor[1:]}
        if (not isinstance(factor, dict) or not {'statement', 'refs'} <= set(factor)
                or set(factor) - {'statement', 'refs', 'claim'}):
            raise ValidationError('invalid factor object')
        if (not isinstance(factor['statement'], str) or not factor['statement'].strip()
                or len(factor['statement']) > 500):
            raise ValidationError('invalid factor statement')
        refs = factor['refs']
        if (not isinstance(refs, list) or not refs or len(refs) > 10
                or any(not isinstance(ref, str) or len(ref) > 200
                       or not resolve_evidence_ref(view, ref)[0] for ref in refs)):
            raise ValidationError('invalid evidence pointer')
        normalized_factors.append(factor)
    candidate = copy.deepcopy(candidate)
    candidate['key_factors'] = normalized_factors
    if len(json.dumps(candidate, ensure_ascii=False)) > 16_384:
        raise ValidationError('model output too large')
    return candidate, normalizations


class MemoryStore:
    def __init__(self):
        self.operations = []
        self.history = {}
        self.confirmed_cases = {}

    def add_operation(self, operation, effective_ms, source_meta=None):
        self.operations.append((effective_ms, copy.deepcopy(operation), copy.deepcopy(source_meta or {})))

    def operation_at(self, timestamp):
        snapshot = self.operation_snapshot_at(timestamp)
        return snapshot['operation'] if snapshot else None

    def operation_snapshot_at(self, timestamp):
        candidates = [item for item in self.operations if item[0] <= timestamp]
        if not candidates:
            return None
        latest_ms = max(item[0] for item in candidates)
        latest = [item for item in candidates if item[0] == latest_ms]
        effective_ms, operation, source = latest[-1]
        return {'effective_ms': effective_ms, 'operation': copy.deepcopy(operation),
                'source': copy.deepcopy(source),
                'ambiguous': len({item[1].get('plan_id') for item in latest}) > 1}

    def add_target(self, fusion):
        key = (fusion['reportingStation'], fusion['target_id'])
        items = self.history.setdefault(key, [])
        if not any(item.get('fusionId') == fusion.get('fusionId')
                   and item.get('timestamp') == fusion.get('timestamp') for item in items):
            items.append(copy.deepcopy(fusion))

    def _target_rows(self, fusion, identity_scope):
        if identity_scope == 'station_target':
            return self.history.get((fusion['reportingStation'], fusion['target_id']), [])
        if identity_scope == 'target_id':
            return [row for (station, target), rows in self.history.items()
                    if target == fusion['target_id'] for row in rows]
        raise ValueError('invalid identity scope')

    def recent(self, fusion, window_ms=10_000, limit=30,
               identity_scope='station_target'):
        rows = self._target_rows(fusion, identity_scope)
        return sorted((x for x in rows
                       if fusion['timestamp'] - window_ms <= x['timestamp'] <= fusion['timestamp']),
                      key=lambda x: x['timestamp'])[-limit:]

    def context_for(self, fusion, window_ms=10_000, limit=30,
                    identity_scope='station_target', top_k=3, scoring_standard_context=None):
        history = self.recent(fusion, window_ms, limit, identity_scope)
        summary = compress_trajectory(history, fusion)
        try:
            cases = self.retrieve_similar_cases(summary, top_k, scoring_standard_context)
        except (OverflowError, TypeError, ValueError):
            cases = []
        return {'raw_history': history, 'trajectory_summary': summary,
                'retrieved_cases': cases}

    def add_confirmed_case(self, case):
        case = validate_confirmed_case(case)
        embedding = behavior_vector(case['behavior_summary'])
        if not valid_embedding(embedding):
            raise ValueError('generated case embedding is invalid')
        self.confirmed_cases[case['case_id']] = (case, embedding)

    def retrieve_similar_cases(self, trajectory_summary, limit=3, scoring_standard_context=None):
        if type(limit) is not int or not 0 <= limit <= 10:
            raise ValueError('case retrieval limit must be in [0,10]')
        query = behavior_vector(validate_trajectory_summary(trajectory_summary))
        matches = []
        for case, embedding in self.confirmed_cases.values():
            compatibility = case_standard_compatibility(case, scoring_standard_context)
            if compatibility not in INCLUDED_CASE_STATUSES:
                continue
            item = copy.deepcopy(case)
            item['standard_compatibility'] = compatibility
            item['similarity'] = cosine_similarity(query, embedding)
            matches.append(item)
        return sorted(matches, key=lambda item: (-item['similarity'], item['case_id']))[:limit]

    def latest_target_timestamp(self, fusion, identity_scope='station_target'):
        rows = self._target_rows(fusion, identity_scope)
        return max((row['timestamp'] for row in rows), default=None)


class AssessmentService:
    def __init__(self, store, model, claim_verifier=None, explanation_reviewer=None,
                 evidence_policy=None, type_taxonomy=None, scoring_standard=None,
                 score_validity_verifier=None):
        self.store, self.model = store, model
        self.claim_verifier = claim_verifier or ClaimVerifier()
        self.explanation_reviewer = explanation_reviewer
        self.evidence_policy = evidence_policy or EvidencePolicy()
        if not isinstance(self.evidence_policy, EvidencePolicy):
            raise ValueError('evidence_policy must be EvidencePolicy')
        self.type_taxonomy = snapshot_type_taxonomy(type_taxonomy)
        if scoring_standard is not None and not isinstance(scoring_standard, ScoringStandard):
            raise ScoringStandardError('scoring_standard must be ScoringStandard or None')
        self.scoring_standard = scoring_standard
        self.scoring_standard_context_builder = ScoringStandardContextBuilder()
        self.score_level_policy = ScoreLevelPolicy()
        self.score_validity_verifier = score_validity_verifier or ScoreValidityVerifier()
        if not isinstance(self.score_validity_verifier, ScoreValidityVerifier):
            raise ValueError('score_validity_verifier must be ScoreValidityVerifier')

    def accept_operation(self, operation, effective_ms, source_meta=None):
        current = self.store.operation_at(effective_ms)
        merged = merge_operation_update(current, operation)
        self.store.add_operation(merged, effective_ms, source_meta)

    def assess(self, fusion, event_ms=None, identity=None):
        result = self._assess(fusion, event_ms, identity)
        result.setdefault('review_reasons', [result['error_code']]
                          if result['status'] == 'REQUIRES_REVIEW' and 'error_code' in result else [])
        return {**result, 'human_review_required': True}

    def _assess(self, fusion, event_ms, identity):
        fusion = validate_fusion(fusion)
        defaults_applied = []
        if fusion.get('timestamp') is None:
            if event_ms is None:
                return {'status': 'INSUFFICIENT_DATA', 'missing_fields': ['timestamp'],
                        'target_id': fusion['target_id']}
            fusion['timestamp'] = event_ms
            defaults_applied.append('timestamp_from_record')
        if fusion.get('fusionId') is None:
            if identity is None:
                identity = uuid.uuid4().hex
            fusion['fusionId'] = identity
            defaults_applied.append('fusion_id_from_record')
        operation_snapshot = self.store.operation_snapshot_at(fusion['timestamp'])
        if operation_snapshot is None:
            return {'status': 'INSUFFICIENT_DATA', 'missing_fields': ['operation'], 'target_id': fusion['target_id']}
        if operation_snapshot.get('ambiguous'):
            return {'status': 'REQUIRES_REVIEW', 'error_code': 'AMBIGUOUS_OPERATION',
                    'target_id': fusion['target_id']}
        operation = operation_snapshot['operation']
        if not any(fusion[name] for name in SOURCES):
            self.store.add_target(fusion)
            return {'status': 'REQUIRES_REVIEW', 'error_code': 'NO_SENSOR_EVIDENCE',
                    'target_id': fusion['target_id'], 'fusion_id': fusion['fusionId'],
                    'plan_id': operation['plan_id']}
        latest_timestamp = self.store.latest_target_timestamp(
            fusion, self.evidence_policy.identity_scope)
        scoring_standard_context = self.scoring_standard_context_builder.build(self.scoring_standard)
        context = self.store.context_for(
            fusion, window_ms=self.evidence_policy.history_window_ms,
            limit=self.evidence_policy.history_limit,
            identity_scope=self.evidence_policy.identity_scope,
            scoring_standard_context=copy.deepcopy(scoring_standard_context),
        )
        history = context['raw_history']
        # Leave the original state in local storage and exclude it from all public digests.
        model_snapshot = {
            'fusion': fusion,
            'operation': {key: value for key, value in operation.items() if key != 'action_status'},
            'history': history,
        }
        model_input = {
            'fusion': fusion,
            'operation': model_snapshot['operation'],
            'trajectory_summary': context['trajectory_summary'],
        }
        view = _model_view(model_input)
        retrieval_policy = case_retrieval_policy(scoring_standard_context)
        view['rag_context'] = {
            'retrieved_cases': copy.deepcopy(context['retrieved_cases']),
            'retrieval_policy': retrieval_policy,
        }
        view['normalized'] = {'is_whitelisted': fusion['blacklisted']}
        view['derived_features'] = derive_features(fusion, operation, history)
        view['derived_features']['source_refs'] = [
            '/trajectory_summary' if ref == '/history' else ref
            for ref in view['derived_features'].get('source_refs', [])
        ]
        view['temporal_evidence'] = derive_temporal_evidence(
            fusion, history, latest_timestamp, self.evidence_policy)
        view['type_evidence'] = derive_type_evidence(fusion, self.type_taxonomy)
        view['verification_contract'] = {
            'version': CLAIM_VERSION, 'numeric_fields': dict(NUMERIC_UNITS),
            'profiles': self.claim_verifier.describe_profiles(),
        }
        provisional_mapping = (self.scoring_standard.to_dict()['score_definition'].get('level_mapping')
                               if self.scoring_standard is not None else None)
        view['assessment_scope'] = {
            'excluded_fields': ['/operation/action_status'],
            'action_status_received': 'action_status' in operation,
            'level_semantics': dict(LEVEL_LABELS),
            'level_convention': LEVEL_CONVENTION,
            'scoring_standard': copy.deepcopy(scoring_standard_context),
            'provisional_level_mapping': copy.deepcopy(provisional_mapping),
        }
        encoded = json.dumps(view, ensure_ascii=False, separators=(',', ':'))
        if len(encoded) > _MAX_CONTEXT_CHARS:
            _LOG.info('assessment_context_limit context_chars=%d limit_chars=%d',
                      len(encoded), _MAX_CONTEXT_CHARS)
            return {'status': 'REQUIRES_REVIEW', 'error_code': 'CONTEXT_LIMIT', 'target_id': fusion['target_id']}
        messages, projected_rag, used_cases = prepare_messages(view)
        rag_audit = {
            'policy': retrieval_policy, 'used_cases': used_cases,
        }
        try:
            started = time.perf_counter()
            try:
                assess_model = self.model.assess
                if getattr(assess_model, '__func__', None) in (LlamaCppModel.assess, OpenAICompatibleModel.assess):
                    response = self.model._assess_prepared(view, messages)
                else:
                    response = assess_model(view)
            finally:
                _LOG.info('assessment_model_call duration_ms=%.3f',
                          (time.perf_counter() - started) * 1000)
            candidate, model_normalizations = _validated_candidate(response, view)
            factors = candidate['key_factors']
            verification_view = {**view, 'history': _model_view(history)}
            verification = self.claim_verifier.verify(factors, verification_view)
        except ModelError:
            return {'status': 'FAILED', 'error_code': 'MODEL_UNAVAILABLE', 'target_id': fusion['target_id'],
                    'rag_audit': {**rag_audit, 'model_call_status': 'FAILED'}}
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            return {'status': 'REQUIRES_REVIEW', 'error_code': 'INVALID_MODEL_OUTPUT', 'detail': str(exc),
                    'target_id': fusion['target_id'],
                    'rag_audit': {**rag_audit, 'model_call_status': 'INVALID_OUTPUT'}}
        self.store.add_target(fusion)
        review_reasons = []
        if fusion['blacklisted'] and candidate['level'] != NORMAL_LEVEL:
            review_reasons.append('WHITELIST_CONFLICT')
        if view['temporal_evidence']['sampling_status'] == 'CONFLICTING_EVIDENCE':
            review_reasons.append('TEMPORAL_EVIDENCE_CONFLICT')
        if view['temporal_evidence']['arrival_status'] == 'LATE':
            review_reasons.append('LATE_EVENT')
        if view['type_evidence']['status'] == 'CONFLICTING_EVIDENCE':
            review_reasons.append('TARGET_TYPE_CONFLICT')
        if view['derived_features']['missing_fields']:
            review_reasons.append('MISSING_KINEMATICS')
        if candidate['confidence'] < 0.35:
            review_reasons.append('LOW_CONFIDENCE')
        if verification['status'] != 'SUPPORTED':
            review_reasons.append('EXPLANATION_NOT_VERIFIED')
        # Auxiliary review still evaluates explanations when prior fact checks pass.
        # Scoring checks below independently prevent it from certifying a score.
        fact_checks_passed = not review_reasons
        auxiliary = {'status': 'DISABLED', 'authoritative': False}
        if self.explanation_reviewer is not None:
            if fact_checks_passed:
                auxiliary = self.explanation_reviewer.review(view, candidate)
            else:
                auxiliary = {'status': 'SKIPPED', 'authoritative': False,
                             'reason_code': 'DETERMINISTIC_CHECK_FAILED'}
        auxiliary_warning = []
        if fact_checks_passed and auxiliary['status'] not in ('DISABLED', 'SUPPORTED'):
            error_code = ('AUXILIARY_REVIEW_UNAVAILABLE' if auxiliary['status'] == 'UNAVAILABLE'
                          else 'AUXILIARY_REVIEW_INVALID_OUTPUT' if auxiliary['status'] == 'INVALID_OUTPUT'
                          else 'AUXILIARY_REVIEW_CONCERN')
            auxiliary_warning = [error_code]
            review_reasons.append(error_code)
            verification['reasoning'] += '辅助审阅未通过或未完成，需要人工复核。'
        consistency = (self.score_level_policy.verify_mapping(candidate, provisional_mapping)
                       if provisional_mapping is not None else
                       self.score_level_policy._verify_with_context(candidate, scoring_standard_context))
        verify_score = self.score_validity_verifier.verify
        if getattr(verify_score, '__func__', None) is ScoreValidityVerifier.verify:
            score_validity = self.score_validity_verifier._verify_with_context(
                candidate, view, self.scoring_standard, scoring_standard_context,
            )
        else:
            score_validity = verify_score(candidate, view, self.scoring_standard)
        conclusion_verification = {
            'score_range': {'status': 'SUPPORTED', 'reason_code': 'CANDIDATE_SCHEMA_VALID'},
            'score_level_consistency': {
                **consistency,
                'policy_status': consistency['status'],
                'status': {'CONSISTENT': 'SUPPORTED', 'MISMATCH': 'CONTRADICTED',
                           'UNVERIFIABLE': 'UNVERIFIABLE'}[consistency['status']],
            },
            'score_standard_compliance': score_validity['standard_compliance'],
            'score_validity': {key: value for key, value in score_validity.items()
                               if key != 'standard_compliance'},
        }
        check_statuses = [entry['status'] for entry in conclusion_verification.values()]
        conclusion_verification['status'] = (
            'SUPPORTED' if all(value == 'SUPPORTED' for value in check_statuses)
            else 'UNVERIFIABLE' if 'UNVERIFIABLE' in check_statuses else 'PARTIAL')
        conclusion_verification['reason_code'] = (
            'ALL_CONCLUSION_CHECKS_SUPPORTED' if conclusion_verification['status'] == 'SUPPORTED'
            else 'CONCLUSION_NOT_FULLY_VERIFIED')
        standard_context = scoring_standard_context
        if consistency['status'] != 'CONSISTENT':
            review_reasons.append('SCORE_LEVEL_MISMATCH' if consistency['status'] == 'MISMATCH'
                                  else 'SCORE_LEVEL_UNVERIFIABLE')
        if candidate['uncertainties']:
            review_reasons.append('MODEL_REPORTED_UNCERTAINTY')
        review_reasons.append('PROVISIONAL_SCORING')
        review_reasons = list(dict.fromkeys(review_reasons))
        status = 'REQUIRES_REVIEW' if review_reasons else 'ASSESSED'
        error_code = review_reasons[0] if review_reasons else None
        assessment = {'level': str(candidate['level']), 'score': candidate['risk_score'], 'AI_confidence': candidate['confidence'] * 100, 'assess_reasoning': verification['reasoning']}
        evidence_uncertainties = []
        temporal_reasons = {
            'OUT_OF_ORDER': 'OUT_OF_ORDER_EVENT',
            'LATE': 'LATE_EVENT',
        }
        sampling_reasons = {
            'INSUFFICIENT_SAMPLES': 'INSUFFICIENT_TEMPORAL_SAMPLES',
            'GAPPED': 'TEMPORAL_GAP_EXCEEDS_POLICY',
            'CONFLICTING_EVIDENCE': 'TEMPORAL_VALUE_CONFLICT',
        }
        for reason in (
                temporal_reasons.get(view['temporal_evidence']['arrival_status']),
                sampling_reasons.get(view['temporal_evidence']['sampling_status']),
                (view['type_evidence']['reason_code']
                 if view['type_evidence']['status'] != 'CONSISTENT' else None)):
            if reason and reason not in evidence_uncertainties:
                evidence_uncertainties.append(reason)
        result = {'status': status, 'target_id': fusion['target_id'], 'fusion_id': fusion['fusionId'],
                'review_reasons': review_reasons,
                'rag_audit': {**rag_audit, 'model_call_status': 'RETURNED'},
                'plan_id': operation['plan_id'], 'level': candidate['level'], 'risk_score': candidate['risk_score'],
                'level_convention': LEVEL_CONVENTION,
                'confidence': candidate['confidence'],
                'temporal_evidence': view['temporal_evidence'],
                'type_evidence': view['type_evidence'],
                'key_factors': verification['verified_factors'],
                'reasoning': verification['reasoning'],
                'uncertainties': (['分数和等级尚未核验']
                                  if conclusion_verification['status'] != 'SUPPORTED' else []) + (
                    [standard_context['reason_code']]
                    if standard_context['status'] != 'AVAILABLE'
                    else []
                ) + evidence_uncertainties + [
                    check['reason_code'] for check in
                    verification['checks'] + verification['evidence_checks']
                    if check['status'] != 'SUPPORTED'] + auxiliary_warning + review_reasons,
                'explanation_verification': {key: value for key, value in verification.items()
                                             if key not in ('verified_factors', 'reasoning')},
                'conclusion_verification': conclusion_verification,
                'scoring_standard': {
                    key: value for key, value in standard_context.items()
                    if key in ('status', 'reason_code', 'as_of_date', 'standard_id', 'version',
                               'approval_status', 'effective_date', 'level_convention')
                },
                'auxiliary_review': auxiliary,
                'model_output_normalizations': model_normalizations,
                'ingestion_defaults': defaults_applied,
                'operation_snapshot': {'effective_ms': operation_snapshot['effective_ms'],
                                       'source': operation_snapshot['source']},
                'compatibility': {'threatAssessment': [assessment]} if status == 'ASSESSED' else None}
        if error_code:
            result['error_code'] = error_code
        result['uncertainties'] = list(dict.fromkeys(result['uncertainties']))
        return result
