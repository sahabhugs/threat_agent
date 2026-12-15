import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from benchmark_agent import main


def sample(identifier):
    snapshot = {'fixture': identifier}
    return {'sample_id': identifier, 'input_snapshot': snapshot}


def prediction(record, result):
    return {'sample_id': record['sample_id'], 'input_snapshot': record['input_snapshot'],
            'agent_result': result}


class ScoreComparisonTest(unittest.TestCase):
    def compare(self, samples, first, second):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            options = []
            for key, rows in [('samples', samples), ('predictions-a', first), ('predictions-b', second)]:
                source = folder / f'{key}.jsonl'
                source.write_text('\n'.join(map(json.dumps, rows)) + '\n', encoding='utf-8')
                options.extend(['--' + key, str(source)])
            output = folder / 'report.json'
            args = ['compare-scores', *options, '--output', str(output)]
            errors = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(errors):
                try:
                    status = main(args)
                except SystemExit as exc:
                    status = exc.code
            return status, errors.getvalue(), json.loads(output.read_text()) if output.exists() else None

    def test_compares_recorded_scores_by_sample_not_file_order(self):
        zero, second = sample('zero'), sample('second')
        code, errors, report = self.compare(
            [zero, second],
            [prediction(second, {'risk_score': 70}), prediction(zero, {'risk_score': 0})],
            [prediction(zero, {'risk_score': 2}),
             prediction(second, {'risk_score': 60, 'status': 'REQUIRES_REVIEW', 'level': 3})],
        )
        self.assertEqual(code, 0, errors)
        self.assertEqual(report['summary']['paired_count'], 2)
        self.assertEqual(report['summary']['mean_absolute_difference'], 6)
        self.assertEqual(report['summary']['mean_difference_b_minus_a'], -4)
        self.assertEqual(report['samples'][0]['a']['risk_score'], 0)
        self.assertEqual(report['samples'][0]['difference_b_minus_a'], 2)
        self.assertEqual(report['samples'][1]['b']['source_status'], 'REQUIRES_REVIEW')
        self.assertNotIn('level', report['samples'][1]['b'])

    def test_missing_failed_and_invalid_outputs_do_not_become_scores(self):
        absent, malformed, failed, text = map(sample, ('absent', 'malformed', 'failed', 'text'))
        code, errors, report = self.compare(
            [absent, malformed, failed, text],
            [prediction(malformed, {'risk_score': True}),
             prediction(failed, {'status': 'FAILED', 'risk_score': 0}),
             prediction(text, {'status': 'NO_REVIEW_ISSUES', 'summary': 'evidence review'})],
            [prediction(row, {'risk_score': 42}) for row in (absent, malformed, failed, text)],
        )
        self.assertEqual(code, 0, errors)
        self.assertEqual(report['summary']['paired_count'], 0)
        self.assertIsNone(report['summary']['mean_absolute_difference'])
        self.assertEqual(report['summary']['a_state_counts'],
                         {'MISSING': 1, 'INVALID_OUTPUT': 2, 'FAILED': 1})
        self.assertTrue(all(row['a']['risk_score'] is None for row in report['samples']))
        self.assertTrue(all(row['difference_b_minus_a'] is None for row in report['samples']))

    def test_rejects_predictions_from_a_different_input_snapshot(self):
        row = sample('sample')
        foreign = {**prediction(row, {'risk_score': 42}), 'input_snapshot': {'fixture': 'other'}}
        code, errors, report = self.compare([row], [], [foreign])
        self.assertEqual(code, 1, errors)
        self.assertIn('input snapshot mismatch', errors)
        self.assertIsNone(report)

    def test_rejects_duplicate_predictions(self):
        row = sample('sample')
        output = prediction(row, {'risk_score': 42})
        code, errors, report = self.compare([row], [output, output], [])
        self.assertEqual(code, 1, errors)
        self.assertIn('duplicate prediction', errors)
        self.assertIsNone(report)

    def test_rejects_a_sample_without_an_input_snapshot(self):
        row = sample('sample')
        del row['input_snapshot']
        code, errors, report = self.compare([row], [], [])
        self.assertEqual(code, 1, errors)
        self.assertIn('input_snapshot', errors)
        self.assertIsNone(report)

    def test_rejects_full_results_with_conflicting_native_identity(self):
        snapshot = {'fusion': {'target_id': 'fixture', 'fusionId': 'frame'},
                    'operation': {'plan_id': 'demo'}, 'history': []}
        row = {'sample_id': 'sample', 'input_snapshot': snapshot}
        coherent = {'risk_score': 42, 'status': 'ASSESSED', 'target_id': 'fixture',
                    'fusion_id': 'frame', 'plan_id': 'demo'}
        for field, value in [('target_id', 'other'), ('fusion_id', 'other'), ('plan_id', 'other')]:
            with self.subTest(field=field):
                wrong = prediction(row, {**coherent, field: value})
                code, errors, report = self.compare([row], [prediction(row, coherent)], [wrong])
                self.assertEqual(code, 1, errors)
                self.assertIn(field, errors)
                self.assertIsNone(report)

    def test_excludes_a_number_attached_to_a_scoreless_result(self):
        row = sample('scoreless')
        for error in ('NO_SENSOR_EVIDENCE', 'CONTEXT_LIMIT', 'AMBIGUOUS_OPERATION', 'MODEL_UNAVAILABLE'):
            with self.subTest(error=error):
                inconsistent = prediction(row, {'risk_score': 0, 'status': 'REQUIRES_REVIEW',
                                                'error_code': error})
                code, errors, report = self.compare([row], [inconsistent],
                                                    [prediction(row, {'risk_score': 10})])
                self.assertEqual(code, 0, errors)
                self.assertEqual(report['summary']['paired_count'], 0)
                self.assertEqual(report['samples'][0]['a']['state'], 'INVALID_OUTPUT')
