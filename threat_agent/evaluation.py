"""Offline Agent benchmark against supplied, adjudicated human reference data.

This module never trains a model, calls an Agent, generates reference labels,
or treats the existing rule/agent pilot as real-world expert Gold.
"""
from collections import Counter
import copy
import json
import math
from pathlib import Path
import re

from .annotation.validator import validate_partitions, _object, _text
from .levels import LEVEL_CONVENTION
from .score_level_policy import finite_number
from .scoring_standard_context import ScoringStandardContextBuilder


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f'duplicate JSON key: {key}')
        value[key] = item
    return value


def _reject_constant(value):
    raise ValueError(f'non-finite JSON value: {value}')


def parse_json(text):
    return json.loads(text, object_pairs_hook=_unique_object, parse_constant=_reject_constant)


def parse_jsonl(text):
    rows = []
    for number, line in enumerate(text.splitlines(), 1):
        if line.strip():
            try:
                rows.append(json.loads(line, object_pairs_hook=_unique_object,
                                       parse_constant=_reject_constant))
            except ValueError as exc:
                raise ValueError(f'invalid JSONL record at line {number}') from exc
    return rows


def load_json(path):
    return parse_json(Path(path).read_text(encoding='utf-8-sig'))


def load_jsonl(path):
    return parse_jsonl(Path(path).read_text(encoding='utf-8-sig'))


def build_benchmark_manifest(samples):
    partitions = validate_partitions(samples)
    snapshots = [json.dumps(row['input_snapshot'], sort_keys=True, ensure_ascii=False)
                 for rows in partitions.values() for row in rows]
    if len(snapshots) != len(set(snapshots)):
        raise ValueError('duplicate input snapshots would overweight benchmark or training data')
    ordered = sorted([row for rows in partitions.values() for row in rows], key=lambda row: row['sample_id'])
    return {
        'schema_version': 'agent-benchmark-manifest-v2',
        'level_convention': LEVEL_CONVENTION,
        'annotation_guideline_versions': sorted({row['annotation_guideline_version'] for row in ordered}),
        'scoring_standard_references': [dict(zip(('standard_id', 'version'), reference))
                                        for reference in sorted({tuple(row['scoring_standard'][key]
                                                                        for key in ('standard_id', 'version'))
                                                                 for row in ordered})],
        'isolation_scope': 'DECLARED_SAMPLES_GROUPS_SNAPSHOTS_AND_OBSERVATIONS',
        'partitions': {
            name: {'sample_count': len(rows),
                   'sample_ids': sorted(row['sample_id'] for row in rows),
                   'trajectory_group_ids': sorted({row['trajectory_group_id'] for row in rows})}
            for name, rows in partitions.items()
        },
    }


def _ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def _weighted_kappa(pairs):
    if not pairs:
        return None
    actual, predicted = Counter(a for a, _ in pairs), Counter(p for _, p in pairs)
    n = len(pairs)
    observed = sum((a - p) ** 2 for a, p in pairs) / n
    expected = sum((a - p) ** 2 * ac * predicted[p]
                   for a, ac in actual.items() for p in predicted) / (n * n)
    return 1.0 - observed / expected if expected else None


def _confidence_metrics(pairs, bins, *, source='RAW_UNCALIBRATED_MODEL_CONFIDENCE'):
    if not pairs:
        return {'status': 'NOT_COMPUTABLE', 'reason_code': 'NO_VALID_LABELED_CANDIDATES',
                'n': 0, 'confidence_source': source}
    buckets = [[] for _ in range(bins)]
    for confidence, correct in pairs:
        buckets[min(int(confidence * bins), bins - 1)].append((confidence, correct))
    reliability, ece = [], 0.0
    for index, bucket in enumerate(buckets):
        mean_confidence = _ratio(sum(p for p, _ in bucket), len(bucket))
        accuracy = _ratio(sum(y for _, y in bucket), len(bucket))
        if bucket:
            ece += len(bucket) / len(pairs) * abs(mean_confidence - accuracy)
        reliability.append({'lower': index / bins, 'upper': (index + 1) / bins,
                            'upper_inclusive': index == bins - 1, 'count': len(bucket),
                            'mean_confidence': mean_confidence, 'accuracy': accuracy})
    return {'status': 'COMPUTED', 'event': 'candidate_level_matches_gold_level',
            'n': len(pairs), 'confidence_source': source,
            'brier_score': sum((p - y) ** 2 for p, y in pairs) / len(pairs),
            'ece': ece, 'reliability_bins': reliability}


def _candidate_shape(output):
    return (isinstance(output, dict) and output.get('status') in ('ASSESSED', 'REQUIRES_REVIEW')
            and type(output.get('level')) is int and output['level'] in range(1, 6)
            and finite_number(output.get('risk_score')) and 0 <= output['risk_score'] <= 100
            and finite_number(output.get('confidence')) and 0 <= output['confidence'] <= 1
            and output.get('level_convention') == LEVEL_CONVENTION)


def evaluate_benchmark(samples, predictions, manifest, run_manifest, scoring_standard,
                       *, allow_simulation=False, confidence_bins=10, partition='benchmark'):
    expected = build_benchmark_manifest(samples)
    if manifest != expected:
        raise ValueError('benchmark manifest does not match the validated dataset')
    if type(confidence_bins) is not int or not 1 <= confidence_bins <= 100:
        raise ValueError('confidence_bins must be an integer in [1,100]')
    context = ScoringStandardContextBuilder().build(scoring_standard)
    if context['status'] != 'AVAILABLE':
        raise ValueError('benchmark requires an approved, effective scoring standard')
    identity = {key: context[key] for key in ('standard_id', 'version')}
    required_run_fields = {'run_id', 'model_id', 'scoring_standard', 'confidence_event'}
    if (not isinstance(run_manifest, dict) or not required_run_fields <= set(run_manifest)
            or set(run_manifest) - required_run_fields - {'assessment_standard_mode',
                                                          'assessment_history_mode'}):
        raise ValueError('run manifest has invalid fields')
    for field in ('run_id', 'model_id'):
        _text(run_manifest[field], field)
    if run_manifest['scoring_standard'] != identity:
        raise ValueError('run scoring standard does not match the approved standard')
    if run_manifest['confidence_event'] not in (None, 'level_exact_match'):
        raise ValueError('unsupported confidence event')
    standard_mode = run_manifest.get('assessment_standard_mode', 'APPLIED')
    if standard_mode not in ('APPLIED', 'REFERENCE_ONLY'):
        raise ValueError('unknown assessment_standard_mode')
    history_mode = run_manifest.get('assessment_history_mode', 'SNAPSHOT_HISTORY')
    if history_mode not in ('SNAPSHOT_HISTORY', 'CURRENT_FRAME_ONLY'):
        raise ValueError('unknown assessment_history_mode')
    if partition not in ('benchmark', 'calibration'):
        raise ValueError('evaluation partition must be benchmark or calibration')
    benchmark = validate_partitions(samples)[partition]
    if not benchmark:
        raise ValueError('selected evaluation partition is empty')
    by_id = {row['sample_id']: row for row in benchmark}
    if any(row['scoring_standard'] != identity for row in benchmark):
        raise ValueError('benchmark Gold uses a different scoring-standard identity')
    if not allow_simulation and any(row['source_kind'] != 'REAL_OBSERVATION' for row in benchmark):
        raise ValueError('controlled simulations require explicit allow_simulation')
    if not isinstance(predictions, list):
        raise ValueError('predictions must be a list')
    matched = {}
    for row in predictions:
        _object(row, {'sample_id', 'input_snapshot', 'agent_result'}, 'prediction')
        _text(row['sample_id'], 'prediction sample_id')
        identifier = row['sample_id']
        if identifier not in by_id or identifier in matched:
            raise ValueError('prediction sample_id is outside the selected partition or duplicated')
        if row['input_snapshot'] != by_id[identifier]['input_snapshot']:
            raise ValueError('prediction input snapshot does not match Gold')
        output = row['agent_result']
        if isinstance(output, dict):
            reference = output.get('scoring_standard')
            audit = output.get('rag_audit')
            has_candidate = any(key in output for key in ('level', 'risk_score', 'confidence'))
            if _candidate_shape(output) and output.get('error_code') != 'INVALID_MODEL_OUTPUT':
                snapshot = by_id[identifier]['input_snapshot']
                fusion = snapshot['fusion']
                if fusion.get('timestamp') is None or fusion.get('fusionId') is None:
                    raise ValueError('scored Gold must retain the normalized timestamp and fusionId used by the Agent')
                if (output.get('target_id') != fusion['target_id']
                        or output.get('fusion_id') != fusion['fusionId']
                        or output.get('plan_id') != snapshot['operation']['plan_id']):
                    raise ValueError('candidate target/fusion/operation identity differs from Gold')
            if has_candidate:
                if standard_mode == 'APPLIED' and (
                        not isinstance(reference, dict) or reference.get('status') != 'AVAILABLE'
                        or any(reference.get(key) != value for key, value in identity.items())):
                    raise ValueError('candidate standard provenance is missing or differs from the benchmark run')
                if standard_mode == 'REFERENCE_ONLY' and (
                        not isinstance(reference, dict) or reference.get('status') != 'UNAVAILABLE'):
                    raise ValueError('reference-only runs must explicitly report unavailable online standard context')
        matched[identifier] = row['agent_result']

    totals = Counter()
    level_pairs, score_errors, confidence_pairs = [], [], []
    actual_levels, correct_levels = Counter(), Counter()
    missing_ids = []
    sample_analysis = []
    for identifier, sample in by_id.items():
        gold = sample['gold']
        analysis = {'sample_id': identifier,
                    'gold_label_status': gold['label_status'], 'gold_level': gold['level'],
                    'gold_risk_score': gold['risk_score'], 'review_required': gold['review_required'],
                    'valid_candidate': False, 'level_correct': None, 'tags': []}
        sample_analysis.append(analysis)
        if gold['label_status'] == 'LABELED':
            totals['labeled'] += 1
            actual_levels[gold['level']] += 1
        if gold['review_required']:
            totals['gold_requires_review'] += 1
        if identifier not in matched:
            missing_ids.append(identifier)
            analysis['tags'].append('MISSING_PREDICTION')
            continue
        raw = matched[identifier]
        output = raw if isinstance(raw, dict) else {}
        status = output.get('status')
        candidate = _candidate_shape(output)
        invalid = (not isinstance(raw, dict)
                   or status not in ('ASSESSED', 'REQUIRES_REVIEW', 'INSUFFICIENT_DATA', 'FAILED')
                   or output.get('error_code') == 'INVALID_MODEL_OUTPUT'
                   or (any(key in output for key in ('level', 'risk_score', 'confidence')) and not candidate)
                   or status == 'ASSESSED' and not candidate)
        candidate = candidate and not invalid
        analysis['valid_candidate'] = candidate
        analysis['output_status'] = status if status in ('ASSESSED', 'REQUIRES_REVIEW', 'FAILED', 'INSUFFICIENT_DATA') else 'INVALID_STATUS'
        if invalid:
            analysis['tags'].append('INVALID_MODEL_OUTPUT')
        elif not candidate:
            analysis['tags'].append('NO_CANDIDATE')
        if status == 'REQUIRES_REVIEW':
            analysis['tags'].append('REQUIRES_REVIEW')
        totals['invalid_model_output'] += int(invalid)
        totals['review_triggered'] += status == 'REQUIRES_REVIEW'
        totals['failed'] += status == 'FAILED'
        totals['candidate'] += candidate
        conclusion = output.get('conclusion_verification')
        conclusion = conclusion if isinstance(conclusion, dict) else {}
        supported = {}
        for field in ('score_range', 'score_level_consistency', 'score_standard_compliance', 'score_validity'):
            entry = conclusion.get(field)
            supported[field] = isinstance(entry, dict) and entry.get('status') == 'SUPPORTED'
            if candidate:
                totals[field + '_supported'] += supported[field]
        explanation = output.get('explanation_verification')
        explanation_ok = isinstance(explanation, dict) and explanation.get('status') == 'SUPPORTED'
        if candidate:
            totals['claim_supported'] += explanation_ok
        if candidate and gold['label_status'] == 'LABELED':
            correct = output['level'] == gold['level']
            level_pairs.append((gold['level'], output['level']))
            score_errors.append(output['risk_score'] - gold['risk_score'])
            confidence_pairs.append((output['confidence'], int(correct)))
            analysis.update({'candidate_level': output['level'], 'candidate_risk_score': output['risk_score'],
                             'raw_confidence': output['confidence'], 'level_correct': correct,
                             'score_error': output['risk_score'] - gold['risk_score']})
            if not correct:
                analysis['tags'].append('LEVEL_MISMATCH')
            if output['risk_score'] != gold['risk_score']:
                analysis['tags'].append('SCORE_DIFFERS_FROM_REFERENCE')
            totals['level_correct'] += correct
            correct_levels[gold['level']] += correct
        if status == 'ASSESSED':
            totals['assessed'] += 1
            wrong_level = (candidate and gold['label_status'] == 'LABELED'
                           and output['level'] != gold['level'])
            unsafe = (invalid or gold['review_required'] or gold['label_status'] != 'LABELED'
                      or wrong_level or not candidate or not explanation_ok
                      or not all(supported.values()) or bool(output.get('review_reasons')))
            totals['false_assessed'] += bool(unsafe)
            if unsafe:
                analysis['tags'].append('FALSE_ASSESSED')
            totals['missed_required_review'] += gold['review_required']

    n, valid_n = len(benchmark), len(level_pairs)
    confidence = (_confidence_metrics(confidence_pairs, confidence_bins)
                  if run_manifest['confidence_event'] == 'level_exact_match' else
                  {'status': 'NOT_COMPUTED', 'reason_code': 'CONFIDENCE_EVENT_NOT_DEFINED'})
    return {
        'schema_version': 'agent-benchmark-report-v2',
        'evaluation_partition': partition, 'assessment_standard_mode': standard_mode,
        'assessment_history_mode': history_mode,
        'scope': ('REAL_OBSERVATION_HUMAN_GOLD' if all(row['source_kind'] == 'REAL_OBSERVATION' for row in benchmark)
                  else 'SIMULATED_OR_MIXED_NOT_REAL_WORLD_VALIDATION'),
        'run': copy.deepcopy(run_manifest),
        'model_identity_status': 'MODEL_ID_RECORDED',
        'scoring_standard': identity, 'level_convention': LEVEL_CONVENTION,
        'coverage': {'benchmark_samples': n if partition == 'benchmark' else 0, 'labeled_samples': totals['labeled'],
                     'partition_samples': n,
                     'source_kind_counts': dict(Counter(row['source_kind'] for row in benchmark)),
                     'predictions_received': len(matched), 'missing_sample_ids': sorted(missing_ids),
                     'valid_candidates': totals['candidate'], 'valid_labeled_candidates': valid_n,
                     'candidate_coverage': _ratio(totals['candidate'], n)},
        'level': {'accuracy': _ratio(totals['level_correct'], totals['labeled']),
                  'accuracy_denominator': 'ALL_LABELED_GOLD_INCLUDING_MISSING_OR_INVALID_PREDICTIONS',
                  'ordinal_mae': _ratio(sum(abs(a - p) for a, p in level_pairs), valid_n),
                  'quadratic_weighted_kappa': _weighted_kappa(level_pairs),
                  'paired_n': valid_n,
                  'per_level_recall': {str(level): _ratio(correct_levels[level], actual_levels[level])
                                       for level in range(1, 6)}},
        'risk_score': {'mae': _ratio(sum(abs(error) for error in score_errors), valid_n),
                       'rmse': math.sqrt(sum(error ** 2 for error in score_errors) / valid_n) if valid_n else None,
                       'paired_n': valid_n},
        'confidence': confidence,
        'error_analysis': {'category_counts': dict(Counter(tag for row in sample_analysis for tag in row['tags'])),
                           'samples': sample_analysis},
        'verification': {
            'candidate_n': totals['candidate'],
            'claim_verification_pass_rate': _ratio(totals['claim_supported'], totals['candidate']),
            'score_level_consistency_rate': _ratio(totals['score_level_consistency_supported'], totals['candidate']),
            'scoring_standard_compliance_rate': _ratio(totals['score_standard_compliance_supported'], totals['candidate']),
            'score_validity_supported_rate': _ratio(totals['score_validity_supported'], totals['candidate']),
            'review_trigger_rate': _ratio(totals['review_triggered'], n),
            'failed_count': totals['failed'], 'invalid_model_output_count': totals['invalid_model_output'],
            'invalid_model_output_rate': _ratio(totals['invalid_model_output'], n),
            'assessed_count': totals['assessed'], 'false_assessed_count': totals['false_assessed'],
            'false_assessed_rate': _ratio(totals['false_assessed'], totals['assessed']),
            'false_assessed_denominator': 'ASSESSED_OUTPUTS',
            'missed_required_review_rate': _ratio(totals['missed_required_review'], totals['gold_requires_review']),
        },
        'limits': ['Identity fields do not authenticate human reviewers or the independence of their work.',
                   'Isolation covers registered samples/groups/snapshots/observations, not pretraining or undeclared RAG exposure.',
                   'Prediction metadata and supplied verification results are audited inputs, not independently rerun checks.',
                   'No score-error tolerance was invented; false-assessed checks use level errors and explicit review/verification flags.',
                   'Conditional MAE/Kappa/confidence metrics must be read with coverage and missing predictions.'],
    }
