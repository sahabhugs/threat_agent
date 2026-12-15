"""Offline monotone confidence calibration with explicit held-out provenance."""
from bisect import bisect_right
from collections import Counter
import copy
from .annotation.validator import validate_partitions, _object, _text
from .evaluation import evaluate_benchmark, _confidence_metrics
from .score_level_policy import finite_number


def calibration_identity(run):
    fields = ('model_id', 'scoring_standard', 'confidence_event')
    if any(field not in run for field in fields):
        raise ValueError('calibration requires a model and standard identity')
    if run['confidence_event'] != 'level_exact_match':
        raise ValueError('calibration requires the explicit level_exact_match event')
    return {**{field: copy.deepcopy(run[field]) for field in fields},
            'assessment_standard_mode': run.get('assessment_standard_mode', 'APPLIED'),
            'assessment_history_mode': run.get('assessment_history_mode', 'SNAPSHOT_HISTORY')}


def fit_calibration(samples, predictions, manifest, run, standard, *, allow_simulation=False):
    identity = calibration_identity(run)
    diagnostics = evaluate_benchmark(samples, predictions, manifest, run, standard,
                                     allow_simulation=allow_simulation, partition='calibration')
    rows = [row for row in diagnostics['error_analysis']['samples']
            if row['valid_candidate'] and row['gold_label_status'] == 'LABELED']
    if not rows:
        raise ValueError('no valid labeled calibration candidates; no calibrator can be fitted')
    grouped = {}
    for row in rows:
        count, correct = grouped.get(row['raw_confidence'], (0, 0))
        grouped[row['raw_confidence']] = count + 1, correct + int(row['level_correct'])
    blocks = []
    for confidence, (count, correct) in sorted(grouped.items()):
        blocks.append({'minimum': confidence, 'maximum': confidence,
                       'count': count, 'correct': correct, 'value': correct / count})
        while len(blocks) >= 2 and blocks[-2]['value'] > blocks[-1]['value']:
            right, left = blocks.pop(), blocks.pop()
            count, correct = left['count'] + right['count'], left['correct'] + right['correct']
            blocks.append({'minimum': left['minimum'], 'maximum': right['maximum'],
                           'count': count, 'correct': correct, 'value': correct / count})
    calibration_samples = validate_partitions(samples)['calibration']
    artifact = {
        'schema_version': 'confidence-calibrator-v1', 'method': 'isotonic-pava-step-v1',
        'scope': 'EXPERIMENTAL_OFFLINE_ONLY', 'event': 'level_exact_match', 'identity': identity,
        'fit_run_id': run['run_id'],
        'fit_samples': sorted(calibration_samples, key=lambda row: row['sample_id']),
        'fit_partition': copy.deepcopy(manifest['partitions']['calibration']),
        'fit_source_kinds': sorted({row['source_kind'] for row in calibration_samples}),
        'blocks': blocks,
        'statistics': {'eligible_samples': len(rows), 'distinct_confidence_values': len(grouped),
                       'correctness_class_counts': dict(Counter(str(int(row['level_correct'])) for row in rows))},
        'source_files': {},
    }
    validate_calibrator(artifact)
    return artifact


def validate_calibrator(artifact):
    _object(artifact, {'schema_version', 'method', 'scope', 'event', 'identity',
                       'fit_run_id', 'fit_samples', 'fit_partition', 'fit_source_kinds', 'blocks',
                       'statistics', 'source_files'}, 'calibrator')
    if (artifact['schema_version'] != 'confidence-calibrator-v1'
            or artifact['method'] != 'isotonic-pava-step-v1'
            or artifact['scope'] != 'EXPERIMENTAL_OFFLINE_ONLY' or artifact['event'] != 'level_exact_match'):
        raise ValueError('unsupported calibration artifact')
    identity = artifact['identity']
    if not isinstance(identity, dict):
        raise ValueError('calibration identity must be an object')
    fields = {'model_id', 'scoring_standard', 'confidence_event', 'assessment_standard_mode'}
    _object(identity, fields | ({'assessment_history_mode'} if 'assessment_history_mode' in identity else set()),
            'calibration identity')
    calibration_identity(identity)
    _text(identity['model_id'], 'model_id')
    _text(artifact['fit_run_id'], 'fit_run_id')
    if identity['assessment_standard_mode'] not in ('APPLIED', 'REFERENCE_ONLY'):
        raise ValueError('invalid calibration standard mode')
    if identity.get('assessment_history_mode', 'SNAPSHOT_HISTORY') not in ('SNAPSHOT_HISTORY', 'CURRENT_FRAME_ONLY'):
        raise ValueError('invalid calibration history mode')
    _object(identity['scoring_standard'], {'standard_id', 'version'}, 'standard reference')
    for key in ('standard_id', 'version'):
        _text(identity['scoring_standard'][key], key)
    partition = artifact['fit_partition']
    _object(partition, {'sample_count', 'sample_ids', 'trajectory_group_ids'}, 'fit partition')
    for key in ('sample_ids', 'trajectory_group_ids'):
        values = partition[key]
        if not isinstance(values, list) or not values or any(not isinstance(value, str) or not value.strip() for value in values):
            raise ValueError('fit partition provenance is incomplete')
        if len(set(values)) != len(values):
            raise ValueError('fit partition provenance contains duplicates')
    if (type(partition['sample_count']) is not int or partition['sample_count'] != len(partition['sample_ids'])):
        raise ValueError('fit partition count mismatch')
    if (not isinstance(artifact['fit_samples'], list)
            or [row['sample_id'] for row in artifact['fit_samples']] != partition['sample_ids']):
        raise ValueError('fit samples do not match the fit partition')
    if (not isinstance(artifact['fit_source_kinds'], list) or not artifact['fit_source_kinds']
            or any(kind not in ('REAL_OBSERVATION', 'CONTROLLED_SIMULATION') for kind in artifact['fit_source_kinds'])):
        raise ValueError('fit source kinds are invalid')
    blocks, count, correct = artifact['blocks'], 0, 0
    if not isinstance(blocks, list) or not blocks:
        raise ValueError('calibrator has no blocks')
    for index, block in enumerate(blocks):
        _object(block, {'minimum', 'maximum', 'count', 'correct', 'value'}, 'calibration block')
        if (any(not finite_number(block[key]) for key in ('minimum', 'maximum', 'value'))
                or not 0 <= block['minimum'] <= block['maximum'] <= 1
                or type(block['count']) is not int or block['count'] <= 0
                or type(block['correct']) is not int or not 0 <= block['correct'] <= block['count']
                or block['value'] != block['correct'] / block['count']):
            raise ValueError('calibration block is invalid')
        if index and (blocks[index - 1]['maximum'] >= block['minimum']
                      or blocks[index - 1]['value'] > block['value']):
            raise ValueError('calibration blocks must have ordered support and monotone values')
        count += block['count']
        correct += block['correct']
    stats = artifact['statistics']
    _object(stats, {'eligible_samples', 'distinct_confidence_values', 'correctness_class_counts'}, 'fit statistics')
    classes = stats['correctness_class_counts']
    if (not isinstance(classes, dict) or set(classes) - {'0', '1'}
            or any(type(value) is not int or value < 0 for value in classes.values())
            or classes.get('1', 0) != correct or sum(classes.values()) != count
            or type(stats['eligible_samples']) is not int or stats['eligible_samples'] != count
            or type(stats['distinct_confidence_values']) is not int
            or not len(blocks) <= stats['distinct_confidence_values'] <= count <= partition['sample_count']):
        raise ValueError('calibration fit statistics mismatch')
    if not isinstance(artifact['source_files'], dict):
        raise ValueError('source_files must be an object')
    for role, source in artifact['source_files'].items():
        _text(role, 'source role')
        _object(source, {'file_name'}, 'calibration source')
        _text(source['file_name'], 'source file_name')
    return copy.deepcopy(artifact)


def transform_confidence(artifact, confidence):
    calibrated = validate_calibrator(artifact)
    blocks = calibrated['blocks']
    boundaries = [(left['maximum'] + right['minimum']) / 2 for left, right in zip(blocks, blocks[1:])]
    return _transform(blocks, boundaries, confidence)


def _transform(blocks, boundaries, confidence):
    if not finite_number(confidence) or not 0 <= confidence <= 1:
        raise ValueError('raw confidence must be finite and in [0,1]')
    if confidence < blocks[0]['minimum'] or confidence > blocks[-1]['maximum']:
        return {'status': 'OUTSIDE_FIT_SUPPORT', 'raw_confidence': confidence, 'calibrated_confidence': None}
    index = bisect_right(boundaries, confidence)
    return {'status': 'APPLIED', 'raw_confidence': confidence, 'calibrated_confidence': blocks[index]['value']}


def evaluate_calibration(samples, predictions, manifest, run, standard, artifact,
                         *, allow_simulation=False, confidence_bins=10):
    artifact = validate_calibrator(artifact)
    if calibration_identity(run) != calibration_identity(artifact['identity']):
        raise ValueError('calibrator does not match this model/standard/event/history mode')
    if not allow_simulation and artifact['fit_source_kinds'] != ['REAL_OBSERVATION']:
        raise ValueError('simulated calibration fits require explicit allow_simulation')
    report = evaluate_benchmark(samples, predictions, manifest, run, standard,
                                allow_simulation=allow_simulation, confidence_bins=confidence_bins)
    for partition in ('train', 'benchmark'):
        current = manifest['partitions'][partition]
        for key in ('sample_ids', 'trajectory_group_ids'):
            if set(current[key]) & set(artifact['fit_partition'][key]):
                raise ValueError(f'historical calibration/{partition} leakage in {key}')
    current_fit = validate_partitions(samples)['calibration']
    if current_fit and sorted(current_fit, key=lambda row: row['sample_id']) != artifact['fit_samples']:
        raise ValueError('calibration records changed after fitting; refit explicitly')
    raw_pairs, calibrated_pairs, rows = [], [], []
    eligible = 0
    blocks = artifact['blocks']
    boundaries = [(left['maximum'] + right['minimum']) / 2 for left, right in zip(blocks, blocks[1:])]
    for row in report['error_analysis']['samples']:
        if not row['valid_candidate'] or row['gold_label_status'] != 'LABELED':
            continue
        eligible += 1
        transformed = _transform(blocks, boundaries, row['raw_confidence'])
        rows.append({'sample_id': row['sample_id'], **transformed})
        if transformed['status'] == 'APPLIED':
            raw_pairs.append((row['raw_confidence'], int(row['level_correct'])))
            calibrated_pairs.append((transformed['calibrated_confidence'], int(row['level_correct'])))
    raw_metrics = _confidence_metrics(raw_pairs, confidence_bins)
    calibrated_metrics = _confidence_metrics(calibrated_pairs, confidence_bins,
                                             source='ISOTONIC_PAVA_CALIBRATED_CONFIDENCE')
    return {
        'schema_version': 'held-out-calibration-report-v1',
        'scope': ('EXPERIMENTAL_OFFLINE_ONLY' if artifact['fit_source_kinds'] == ['REAL_OBSERVATION']
                  else 'SIMULATED_FIT_NOT_REAL_WORLD_CALIBRATION'),
        'fit_source_kinds': artifact['fit_source_kinds'],
        'benchmark': report,
        'valid_labeled_candidates': eligible, 'applied_count': len(raw_pairs),
        'application_coverage': len(raw_pairs) / eligible if eligible else None,
        'raw_on_applied': raw_metrics, 'calibrated_on_applied': calibrated_metrics,
        'brier_delta_on_same_samples': (calibrated_metrics['brier_score'] - raw_metrics['brier_score']) if raw_pairs else None,
        'ece_delta_on_same_samples': (calibrated_metrics['ece'] - raw_metrics['ece']) if raw_pairs else None,
        'samples': rows, 'online_output_changed': False,
        'limits': ['Fitted support is not extrapolated; unsupported values remain explicitly uncalibrated.',
                   'No deployment eligibility is inferred from sample size or fitted values.',
                   'Compared deltas use the same applied subset; read them with coverage and the full raw benchmark.',
                   'Model IDs and file names do not authenticate reviewers, model runs or artifact authors.'],
    }
