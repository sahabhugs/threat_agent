"""Compare recorded research variants without disabling production checks."""
from .annotation.validator import _object, _text
from .evaluation import _confidence_metrics, _weighted_kappa
from .levels import LEVEL_CONVENTION
from .score_level_policy import finite_number


FEATURES = frozenset({'history', 'rag', 'scoring_standard', 'verification'})


def _value(document, path):
    for key in path.split('.'):
        if not isinstance(document, dict) or key not in document:
            raise ValueError(f'ablation report is missing {path}')
        document = document[key]
    if document is not None and not finite_number(document):
        raise ValueError(f'ablation metric {path} is invalid')
    return document


def _paired_metrics(rows, identifiers, event):
    if not identifiers:
        return {'n': 0, 'risk_score_mae': None, 'weighted_kappa': None,
                'brier_score': None, 'ece': None}
    pairs = [(rows[key]['gold_level'], rows[key]['candidate_level']) for key in identifiers]
    score_errors = [abs(rows[key]['candidate_risk_score'] - rows[key]['gold_risk_score']) for key in identifiers]
    confidence = (_confidence_metrics([(rows[key]['raw_confidence'], int(a == p))
                                      for key, (a, p) in zip(identifiers, pairs)], 10)
                  if event == 'level_exact_match' else {})
    return {'n': len(identifiers), 'risk_score_mae': sum(score_errors) / len(identifiers),
            'weighted_kappa': _weighted_kappa(pairs),
            'brier_score': confidence.get('brier_score'), 'ece': confidence.get('ece')}


def compare_ablation(plan, reports):
    _object(plan, {'schema_version', 'reference_run', 'varying_features', 'runs'}, 'ablation plan')
    if plan['schema_version'] != 'ablation-plan-v1':
        raise ValueError('unsupported ablation plan')
    varying = plan['varying_features']
    if (not isinstance(varying, list) or not varying
            or any(not isinstance(value, str) or value not in FEATURES for value in varying)
            or len(set(varying)) != len(varying)):
        raise ValueError('varying_features must explicitly name distinct supported features')
    if not isinstance(plan['runs'], list) or len(plan['runs']) < 2:
        raise ValueError('ablation requires at least two recorded variants')
    configs = {}
    for run in plan['runs']:
        _object(run, {'name', 'report_file', 'features'}, 'ablation run')
        for key in ('name', 'report_file'):
            _text(run[key], key)
        _object(run['features'], FEATURES, 'declared features')
        if any(type(value) is not bool for value in run['features'].values()) or run['name'] in configs:
            raise ValueError('ablation features must be boolean and run names unique')
        configs[run['name']] = run
    if not isinstance(reports, dict) or set(reports) != set(configs) or plan['reference_run'] not in configs:
        raise ValueError('recorded reports and reference must match the plan')
    reference = reports[plan['reference_run']]
    if not isinstance(reference, dict):
        raise ValueError('reference report must be an object')
    reference_config = configs[plan['reference_run']]['features']
    rows_by_run, common = {}, None
    reference_samples, frozen_identity = None, None
    for name, report in reports.items():
        if (not isinstance(report, dict) or report.get('schema_version') != 'agent-benchmark-report-v2'
                or report.get('evaluation_partition') != 'benchmark'
                or report.get('level_convention') != LEVEL_CONVENTION):
            raise ValueError('ablation requires current reports from the benchmark partition')
        for key in ('scoring_standard', 'scope'):
            if report.get(key) != reference.get(key):
                raise ValueError('ablation reports must use the same Gold, standard and scope')
        identity = report.get('run')
        if not isinstance(identity, dict):
            raise ValueError('ablation run identity is missing')
        _text(identity.get('model_id'), 'model_id')
        frozen = {key: identity.get(key) for key in ('model_id', 'confidence_event')}
        if identity.get('confidence_event') not in (None, 'level_exact_match'):
            raise ValueError('ablation confidence event is invalid')
        if frozen_identity is None:
            frozen_identity = frozen
        if frozen != frozen_identity:
            raise ValueError('ablation must hold model, decoding configuration and confidence event constant')
        expected_mode = 'APPLIED' if configs[name]['features']['scoring_standard'] else 'REFERENCE_ONLY'
        if report.get('assessment_standard_mode') != expected_mode:
            raise ValueError('declared scoring_standard feature conflicts with recorded run mode')
        if (identity.get('assessment_standard_mode', 'APPLIED') != expected_mode
                or identity.get('scoring_standard') != report.get('scoring_standard')):
            raise ValueError('run identity conflicts with the recorded standard policy')
        expected_history = 'SNAPSHOT_HISTORY' if configs[name]['features']['history'] else 'CURRENT_FRAME_ONLY'
        if (identity.get('assessment_history_mode', 'SNAPSHOT_HISTORY') != expected_history
                or report.get('assessment_history_mode', 'SNAPSHOT_HISTORY') != expected_history):
            raise ValueError('declared history feature conflicts with the recorded input projection')
        for feature in FEATURES - set(varying):
            if configs[name]['features'][feature] != reference_config[feature]:
                raise ValueError('a feature outside varying_features was changed')
        analysis = report.get('error_analysis')
        analysis = analysis.get('samples') if isinstance(analysis, dict) else None
        if not isinstance(analysis, list) or not analysis:
            raise ValueError('ablation requires per-sample error analysis')
        rows = {}
        for row in analysis:
            if not isinstance(row, dict):
                raise ValueError('invalid ablation sample analysis')
            identifier = row.get('sample_id')
            _text(identifier, 'sample_id')
            if identifier in rows or type(row.get('valid_candidate')) is not bool:
                raise ValueError('duplicate or invalid ablation sample')
            if row['valid_candidate'] and row.get('gold_label_status') == 'LABELED':
                if (any(type(row.get(key)) is not int or row[key] not in range(1, 6)
                        for key in ('gold_level', 'candidate_level'))
                        or any(not finite_number(row.get(key)) or not 0 <= row[key] <= 100
                               for key in ('gold_risk_score', 'candidate_risk_score'))
                        or not finite_number(row.get('raw_confidence')) or not 0 <= row['raw_confidence'] <= 1):
                    raise ValueError('invalid paired ablation candidate')
            rows[identifier] = row
        sample_identity = {key: (row.get('gold_label_status'),
                                  row.get('gold_level'), row.get('gold_risk_score'), row.get('review_required'))
                           for key, row in rows.items()}
        if reference_samples is None:
            reference_samples = sample_identity
        if sample_identity != reference_samples:
            raise ValueError('ablation reports must cover identical sample identities and Gold decisions')
        if report.get('coverage', {}).get('partition_samples') != len(rows):
            raise ValueError('ablation report sample count is inconsistent')
        eligible = {key for key, row in rows.items()
                    if row['valid_candidate'] and row.get('gold_label_status') == 'LABELED'}
        common = eligible if common is None else common & eligible
        rows_by_run[name] = rows
    identifiers = sorted(common)
    paired = {name: _paired_metrics(rows, identifiers, frozen_identity['confidence_event'])
              for name, rows in rows_by_run.items()}
    metrics = {'accuracy_all_labeled': 'level.accuracy', 'candidate_coverage': 'coverage.candidate_coverage',
               'review_trigger_rate': 'verification.review_trigger_rate',
               'false_assessed_rate': 'verification.false_assessed_rate'}
    summaries = []
    for name, report in reports.items():
        overall = {key: _value(report, path) for key, path in metrics.items()}
        deltas = {key: (value - _value(reference, metrics[key]))
                  if value is not None and _value(reference, metrics[key]) is not None else None
                  for key, value in overall.items()}
        for key in ('risk_score_mae', 'weighted_kappa', 'brier_score', 'ece'):
            left, right = paired[name][key], paired[plan['reference_run']][key]
            deltas['paired_' + key] = left - right if left is not None and right is not None else None
        changed = sorted(key for key in FEATURES if configs[name]['features'][key] != reference_config[key])
        summaries.append({'name': name, 'features': configs[name]['features'],
                          'changed_features': changed,
                          'comparison_type': ('REFERENCE' if name == plan['reference_run'] else
                                              'SINGLE_DECLARED_FACTOR' if len(changed) == 1 else 'MULTI_FACTOR_OR_REPLICATION'),
                          'overall_metrics': overall, 'paired_metrics': paired[name],
                          'assessed_count': _value(report, 'verification.assessed_count'),
                          'delta_vs_reference': deltas})
    return {'schema_version': 'ablation-comparison-v1', 'reference_run': plan['reference_run'],
            'common_valid_labeled_sample_ids': identifiers, 'common_paired_n': len(identifiers),
            'runs': summaries, 'causal_attribution_verified': False,
            'limits': ['Features are declarations about recorded runs, not proof of the actual model projection.',
                       'No online verification or production gate was disabled by this comparison.',
                       'Conditional score/Kappa/confidence deltas use the same intersection of valid samples.',
                       'Full accuracy and coverage include all declared labeled samples; read them alongside paired metrics.',
                       'Multi-factor comparisons do not establish an individual module effect; no automatic winner is selected.']}
