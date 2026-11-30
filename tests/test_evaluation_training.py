import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from threat_agent.evaluation_training import (
    GaussianThreatClassifier,
    extract_features,
    load_labeled_examples,
    stratified_split,
    train_and_write_artifacts,
)


def _message(index, target_type=1):
    return {
        'fusionId': f'fusion-{index}',
        'target_id': None if index == 2 else f'target-{index}',
        'target_type': target_type,
        'blacklisted': index % 2 == 0,
        'sourceRadarTargets': [{}] if index % 2 else [],
        'sourceOpticTargets': [],
        'sourceRadioSignalEntitys': [],
        'sourceRadioPhotoTargetEntitys': [],
        'speed': float(index),
        'altitudeM': 10.0,
        'horizontalRangeM': 100.0,
        'distanceToDeviceM': 200.0,
        'confidence': 0.5,
    }


def _response(index, level):
    return {
        'fusionId': f'fusion-{index}',
        'target_id': None if index == 2 else f'target-{index}',
        'threatAssessment': [{'level': level}],
    }


class EvaluationTrainingTest(unittest.TestCase):
    def test_loader_pairs_by_fusion_id_when_target_id_is_missing(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            messages = [_message(1), _message(2)]
            responses = [_response(2, 4), _response(1, 1)]
            input_path = root / 'messages.jsonl'
            response_path = root / 'responses.json'
            input_path.write_text('\n'.join(json.dumps(x) for x in messages), encoding='utf-8')
            response_path.write_text(json.dumps(responses), encoding='utf-8')

            examples = load_labeled_examples(input_path, response_path)

            self.assertEqual([x['fusion_id'] for x in examples], ['fusion-1', 'fusion-2'])
            self.assertEqual([x['label'] for x in examples], [1, 4])

    def test_loader_rejects_unmatched_responses(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            input_path = root / 'messages.jsonl'
            response_path = root / 'responses.json'
            input_path.write_text(json.dumps(_message(1)), encoding='utf-8')
            response_path.write_text(json.dumps([_response(2, 4)]), encoding='utf-8')

            with self.assertRaisesRegex(ValueError, 'fusionId'):
                load_labeled_examples(input_path, response_path)

    def test_loader_rejects_boolean_level_and_ambiguous_assessments(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            input_path = root / 'messages.jsonl'
            response_path = root / 'responses.json'
            input_path.write_text(json.dumps(_message(1)), encoding='utf-8')
            response = _response(1, True)
            response['threatAssessment'].append({'level': 2})
            response_path.write_text(json.dumps([response]), encoding='utf-8')

            with self.assertRaisesRegex(ValueError, 'exactly one'):
                load_labeled_examples(input_path, response_path)

    def test_feature_extraction_rejects_non_array_sensor_data(self):
        message = _message(1)
        message['sourceRadarTargets'] = {'unexpected': 'mapping'}

        with self.assertRaisesRegex(ValueError, 'sourceRadarTargets'):
            extract_features(message)

    def test_feature_extraction_rejects_truthy_non_boolean_blacklist(self):
        message = _message(1)
        message['blacklisted'] = 'false'

        with self.assertRaisesRegex(ValueError, 'blacklisted'):
            extract_features(message)

    def test_feature_extraction_rejects_missing_blacklist(self):
        message = _message(1)
        del message['blacklisted']

        with self.assertRaisesRegex(ValueError, 'blacklisted'):
            extract_features(message)

    def test_loader_rejects_non_string_fusion_id(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            message = _message(1)
            response = _response(1, 2)
            message['fusionId'] = 123
            response['fusionId'] = 123
            input_path = root / 'messages.jsonl'
            response_path = root / 'responses.json'
            input_path.write_text(json.dumps(message), encoding='utf-8')
            response_path.write_text(json.dumps([response]), encoding='utf-8')

            with self.assertRaisesRegex(ValueError, 'non-empty string'):
                load_labeled_examples(input_path, response_path)

    def test_stratified_split_is_reproducible_and_has_six_two_two_sizes(self):
        labels = [1] * 9 + [2] * 16 + [3] * 14 + [4] * 8 + [5] * 3
        examples = [
            {'fusion_id': f'f-{i}', 'label': label, 'message': _message(i, label)}
            for i, label in enumerate(labels)
        ]

        first = stratified_split(examples, seed=612)
        second = stratified_split(examples, seed=612)

        self.assertEqual({name: len(rows) for name, rows in first.items()}, {
            'train': 30, 'validation': 10, 'test': 10,
        })
        self.assertEqual(
            {name: [x['fusion_id'] for x in rows] for name, rows in first.items()},
            {name: [x['fusion_id'] for x in rows] for name, rows in second.items()},
        )
        ids = [{x['fusion_id'] for x in first[name]} for name in ('train', 'validation', 'test')]
        self.assertFalse(ids[0] & ids[1])
        self.assertFalse(ids[0] & ids[2])
        self.assertFalse(ids[1] & ids[2])
        for rows in first.values():
            self.assertEqual({x['label'] for x in rows}, {1, 2, 3, 4, 5})

    def test_trained_model_round_trips_and_predicts_separable_examples(self):
        examples = []
        for level in range(1, 6):
            for repeat in range(4):
                message = _message(level * 10 + repeat, target_type=level - 1)
                message['speed'] = level * 10 + repeat * 0.1
                examples.append({'fusion_id': message['fusionId'], 'label': level, 'message': message})

        model = GaussianThreatClassifier().fit(examples)
        encoded = json.loads(json.dumps(model.to_dict()))
        restored = GaussianThreatClassifier.from_dict(encoded)

        self.assertEqual([restored.predict(x['message']) for x in examples], [x['label'] for x in examples])

    def test_model_loader_rejects_truncated_or_non_finite_statistics(self):
        examples = [
            {'fusion_id': f'f-{i}', 'label': i % 5 + 1, 'message': _message(i, i % 5)}
            for i in range(20)
        ]
        document = GaussianThreatClassifier().fit(examples).to_dict()
        document['classes']['1']['mean'].pop()

        with self.assertRaisesRegex(ValueError, 'statistics'):
            GaussianThreatClassifier.from_dict(document)

    def test_training_writes_split_model_and_metrics_artifacts(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            messages = []
            responses = []
            for index in range(50):
                level = index % 5 + 1
                message = _message(index, target_type=level - 1)
                message['speed'] = level * 10 + index / 100
                messages.append(message)
                responses.append(_response(index, level))
            input_path = root / 'messages.jsonl'
            response_path = root / 'responses.json'
            output_dir = root / 'trained'
            input_path.write_text('\n'.join(json.dumps(x) for x in messages), encoding='utf-8')
            response_path.write_text(json.dumps(responses), encoding='utf-8')

            report = train_and_write_artifacts(input_path, response_path, output_dir, seed=612)

            self.assertEqual(report['split_sizes'], {'train': 30, 'validation': 10, 'test': 10})
            self.assertEqual(
                {path.name for path in output_dir.iterdir()},
                {'train.jsonl', 'validation.jsonl', 'test.jsonl', 'model.json', 'metrics.json'},
            )
            self.assertEqual(len((output_dir / 'train.jsonl').read_text(encoding='utf-8').splitlines()), 30)
            metrics = json.loads((output_dir / 'metrics.json').read_text(encoding='utf-8'))
            self.assertEqual(metrics['seed'], 612)
            self.assertEqual(metrics['test']['size'], 10)
            self.assertEqual(len(metrics['sources']['input_sha256']), 64)
            self.assertEqual(len(metrics['sources']['response_sha256']), 64)
            self.assertIn('eligible_for_deployment', metrics['model_acceptance'])
            self.assertIn('mean_absolute_error', metrics['test'])
            model_document = json.loads((output_dir / 'model.json').read_text(encoding='utf-8'))
            self.assertEqual(model_document['training']['model_acceptance'], metrics['model_acceptance'])
            self.assertFalse(any('test accuracy' in reason for reason in metrics['model_acceptance']['reasons']))

    def test_cli_returns_rejection_status_for_ineligible_model(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            labels = [1] * 9 + [2] * 16 + [3] * 14 + [4] * 8 + [5] * 3
            messages = [_message(index, target_type=index % 5) for index in range(50)]
            responses = [_response(index, labels[index]) for index in range(50)]
            input_path = root / 'messages.jsonl'
            response_path = root / 'responses.json'
            output_dir = root / 'trained'
            input_path.write_text('\n'.join(json.dumps(x) for x in messages), encoding='utf-8')
            response_path.write_text(json.dumps(responses), encoding='utf-8')

            completed = subprocess.run([
                sys.executable, 'scripts/train_evaluation_model.py',
                '--input', str(input_path), '--responses', str(response_path),
                '--output-dir', str(output_dir), '--seed', '612',
            ], cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, check=False)

            self.assertEqual(completed.returncode, 2)
            self.assertTrue((output_dir / 'model.json').exists())


if __name__ == '__main__':
    unittest.main()
