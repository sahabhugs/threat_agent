"""Pair previously recorded scores for offline review."""
from collections import Counter

from .score_level_policy import finite_number


_PREDICTION_FIELDS = {'sample_id', 'input_snapshot', 'agent_result'}
_SOURCE_STATES = ('ASSESSED', 'REQUIRES_REVIEW', 'FAILED', 'INSUFFICIENT_DATA')
_SCORELESS_CODES = ('NO_SENSOR_EVIDENCE', 'CONTEXT_LIMIT', 'AMBIGUOUS_OPERATION', 'MODEL_UNAVAILABLE')
_NATIVE_IDENTIFIERS = (('target_id', 'fusion', 'target_id'), ('fusion_id', 'fusion', 'fusionId'),
                       ('plan_id', 'operation', 'plan_id'))


def _sample_index(samples):
    snapshots = {}
    for row in samples:
        if not isinstance(row, dict):
            raise ValueError('each sample must be an object')
        identifier = row.get('sample_id')
        snapshot = row.get('input_snapshot')
        if not isinstance(identifier, str) or not identifier.strip() or not isinstance(snapshot, dict):
            raise ValueError('each sample requires a sample_id and input_snapshot object')
        if identifier in snapshots:
            raise ValueError(f'duplicate sample: {identifier}')
        snapshots[identifier] = snapshot
    if not snapshots:
        raise ValueError('score comparison requires at least one sample')
    return snapshots


def _score_value(result):
    state, score, status = 'INVALID_OUTPUT', None, None
    if isinstance(result, dict):
        supplied_status = result.get('status')
        if supplied_status in _SOURCE_STATES or 'status' not in result:
            status = supplied_status
            value = result.get('risk_score')
            if status in ('FAILED', 'INSUFFICIENT_DATA'):
                state = status
            elif result.get('error_code') != 'INVALID_MODEL_OUTPUT':
                if value is None:
                    state = 'NO_SCORE'
                elif (result.get('error_code') not in _SCORELESS_CODES
                      and finite_number(value) and 0 <= value <= 100):
                    state, score = 'RECORDED', value
    return {'state': state, 'risk_score': score, 'source_status': status}


def _verify_native_identity(result, snapshot, label):
    for result_key, section, snapshot_key in _NATIVE_IDENTIFIERS:
        if result_key in result:
            recorded = snapshot.get(section)
            if (not isinstance(recorded, dict) or recorded.get(snapshot_key) is None
                    or result[result_key] != recorded[snapshot_key]):
                raise ValueError(f'{label}: {result_key} differs from the input snapshot')


def _recorded_scores(rows, snapshots, side):
    indexed = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != _PREDICTION_FIELDS:
            raise ValueError(f'{side}: expected a benchmark prediction record')
        identifier = row['sample_id']
        if not isinstance(identifier, str) or identifier not in snapshots:
            raise ValueError(f'{side}: prediction references an unknown sample')
        if identifier in indexed:
            raise ValueError(f'{side}: duplicate prediction for sample {identifier}')
        snapshot = snapshots[identifier]
        if row['input_snapshot'] != snapshot:
            raise ValueError(f'{side}: prediction input snapshot mismatch: {identifier}')
        result = row['agent_result']
        score = _score_value(result)
        if score['state'] == 'RECORDED':
            _verify_native_identity(result, snapshot, f'{side} sample {identifier}')
        indexed[identifier] = score
    return indexed


def compare_recorded_scores(samples, predictions_a, predictions_b):
    snapshots = _sample_index(samples)
    scores_a = _recorded_scores(predictions_a, snapshots, 'A')
    scores_b = _recorded_scores(predictions_b, snapshots, 'B')
    missing = {'state': 'MISSING', 'risk_score': None, 'source_status': None}
    rows, differences = [], []
    for identifier in snapshots:
        a = scores_a.get(identifier, missing)
        b = scores_b.get(identifier, missing)
        difference = None
        if a['state'] == b['state'] == 'RECORDED':
            difference = b['risk_score'] - a['risk_score']
            differences.append(difference)
        rows.append({
            'sample_id': identifier,
            'a': dict(a), 'b': dict(b), 'difference_b_minus_a': difference,
        })
    paired = len(differences)
    return {
        'schema_version': 'agent-score-comparison-v1',
        'summary': {
            'sample_count': len(snapshots), 'paired_count': paired,
            'a_state_counts': dict(Counter(row['a']['state'] for row in rows)),
            'b_state_counts': dict(Counter(row['b']['state'] for row in rows)),
            'mean_absolute_difference': sum(map(abs, differences)) / paired if paired else None,
            'mean_difference_b_minus_a': sum(differences) / paired if paired else None,
        },
        'samples': rows,
    }
