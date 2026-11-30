"""Deterministic, dependency-free training for threat-level evaluation data."""
import json
import hashlib
import math
import os
import random
import shutil
import tempfile
import uuid
from collections import Counter, defaultdict
from pathlib import Path


FEATURE_NAMES = (
    'target_type_0', 'target_type_1', 'target_type_2', 'target_type_3', 'target_type_4',
    'target_type_unknown', 'blacklisted', 'radar_count', 'optic_count',
    'radio_signal_count', 'radio_photo_count', 'sensor_total', 'speed', 'speed_missing',
    'altitude_m', 'altitude_m_missing', 'horizontal_range_m',
    'horizontal_range_m_missing', 'distance_to_device_m', 'distance_to_device_m_missing',
    'confidence', 'confidence_missing', 'quality_count', 'mean_trust_level',
    'mean_verify_status', 'mean_snr_db', 'mean_signal_power',
)
_BINARY_FEATURE_COUNT = 7


def _as_float(value, name):
    if isinstance(value, bool):
        raise ValueError(f'{name} must be a finite number')
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f'{name} must be a finite number') from None
    if not math.isfinite(number):
        raise ValueError(f'{name} must be a finite number')
    return number


def _optional_number(document, name):
    value = document.get(name)
    return (0.0, 1.0) if value is None else (_as_float(value, name), 0.0)


def extract_features(message):
    if not isinstance(message, dict):
        raise ValueError('message must be an object')
    target_type = message.get('target_type')
    if target_type is not None and (isinstance(target_type, bool) or not isinstance(target_type, int)):
        raise ValueError('target_type must be an integer or null')
    if 'blacklisted' not in message:
        raise ValueError('blacklisted is required')
    blacklisted = message['blacklisted']
    if not isinstance(blacklisted, bool):
        raise ValueError('blacklisted must be a boolean')
    type_features = [1.0 if target_type == value else 0.0 for value in range(5)]
    type_features.append(1.0 if target_type not in range(5) else 0.0)
    sensor_keys = (
        'sourceRadarTargets', 'sourceOpticTargets',
        'sourceRadioSignalEntitys', 'sourceRadioPhotoTargetEntitys',
    )
    sensors = []
    quality = []
    for key in sensor_keys:
        group = message.get(key, [])
        if not isinstance(group, list):
            raise ValueError(f'{key} must be an array')
        for index, item in enumerate(group):
            if not isinstance(item, dict):
                raise ValueError(f'{key}[{index}] must be an object')
            metadata = item.get('quality_meta')
            if metadata is not None and not isinstance(metadata, dict):
                raise ValueError(f'{key}[{index}].quality_meta must be an object or null')
            if metadata:
                quality.append(metadata)
        sensors.append(group)

    def quality_mean(name):
        values = [_as_float(item[name], f'quality_meta.{name}') for item in quality if item.get(name) is not None]
        return sum(values) / len(values) if values else 0.0

    counts = [float(len(group)) for group in sensors]
    speed = _optional_number(message, 'speed')
    altitude = _optional_number(message, 'altitudeM')
    horizontal_range = _optional_number(message, 'horizontalRangeM')
    device_distance = _optional_number(message, 'distanceToDeviceM')
    confidence = _optional_number(message, 'confidence')
    return type_features + [
        1.0 if blacklisted else 0.0,
        *counts,
        sum(counts),
        *speed,
        *altitude,
        *horizontal_range,
        *device_distance,
        *confidence,
        float(len(quality)),
        quality_mean('trust_level'),
        quality_mean('verify_status'),
        quality_mean('snr_db'),
        quality_mean('signal_power'),
    ]


def _load_labeled_examples_snapshot(input_bytes, response_bytes):
    try:
        input_text = input_bytes.decode('utf-8')
        response_text = response_bytes.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise ValueError('training sources must be UTF-8') from exc
    messages = []
    for line_number, line in enumerate(input_text.splitlines(), 1):
        if line.strip():
            try:
                messages.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f'invalid input JSON at line {line_number}') from exc
    try:
        responses = json.loads(response_text)
    except json.JSONDecodeError as exc:
        raise ValueError('invalid response JSON') from exc
    if not isinstance(responses, list):
        raise ValueError('response file must contain a JSON array')

    by_fusion_id = {}
    for response in responses:
        if not isinstance(response, dict):
            raise ValueError('every response must be an object')
        fusion_id = response.get('fusionId')
        if not isinstance(fusion_id, str) or not fusion_id.strip():
            raise ValueError('every response fusionId must be a non-empty string')
        if fusion_id in by_fusion_id:
            raise ValueError('every response requires a unique fusionId')
        assessments = response.get('threatAssessment')
        if not isinstance(assessments, list) or len(assessments) != 1 or not isinstance(assessments[0], dict):
            raise ValueError(f'fusionId {fusion_id} requires exactly one threat assessment')
        level = assessments[0].get('level')
        if isinstance(level, bool) or not isinstance(level, int) or level not in (1, 2, 3, 4, 5):
            raise ValueError(f'invalid threat level for fusionId {fusion_id}')
        by_fusion_id[fusion_id] = (response, int(level))

    examples = []
    seen = set()
    for message in messages:
        if not isinstance(message, dict):
            raise ValueError('every input must be an object')
        fusion_id = message.get('fusionId')
        if not isinstance(fusion_id, str) or not fusion_id.strip():
            raise ValueError('every input fusionId must be a non-empty string')
        if fusion_id in seen:
            raise ValueError('every input requires a unique fusionId')
        seen.add(fusion_id)
        if fusion_id not in by_fusion_id:
            raise ValueError(f'no response found for fusionId {fusion_id}')
        response, label = by_fusion_id[fusion_id]
        examples.append({
            'fusion_id': fusion_id,
            'label': label,
            'message': message,
            'response': response,
        })
    unmatched = sorted(set(by_fusion_id) - seen)
    if unmatched:
        raise ValueError(f'no input found for fusionId {unmatched[0]}')
    return examples


def load_labeled_examples(input_path, response_path):
    return _load_labeled_examples_snapshot(
        Path(input_path).read_bytes(),
        Path(response_path).read_bytes(),
    )


def _split_sizes(total):
    train = int(total * 0.6)
    validation = int(total * 0.2)
    return {'train': train, 'validation': validation, 'test': total - train - validation}


def _class_allocations(class_counts, target_sizes):
    names = ('train', 'validation', 'test')
    ratios = {'train': 0.6, 'validation': 0.2, 'test': 0.2}
    allocations = {label: {name: 0 for name in names} for label in class_counts}
    class_remaining = dict(class_counts)
    split_remaining = dict(target_sizes)

    active_names = [name for name in names if target_sizes[name]]
    for label, count in sorted(class_counts.items()):
        if count >= len(active_names) and all(split_remaining[name] for name in active_names):
            for name in active_names:
                allocations[label][name] = 1
                class_remaining[label] -= 1
                split_remaining[name] -= 1

    while sum(class_remaining.values()):
        choices = [
            (
                class_counts[label] * ratios[name] - allocations[label][name],
                split_remaining[name],
                -names.index(name),
                label,
                name,
            )
            for label in sorted(class_counts) if class_remaining[label]
            for name in names if split_remaining[name]
        ]
        if not choices:
            raise ValueError('unable to allocate stratified split')
        _, _, _, label, name = max(choices)
        allocations[label][name] += 1
        class_remaining[label] -= 1
        split_remaining[name] -= 1
    return allocations


def stratified_split(examples, seed=612):
    target_sizes = _split_sizes(len(examples))
    buckets = defaultdict(list)
    for example in examples:
        buckets[int(example['label'])].append(example)
    allocations = _class_allocations({label: len(rows) for label, rows in buckets.items()}, target_sizes)
    result = {'train': [], 'validation': [], 'test': []}
    rng = random.Random(seed)
    for label in sorted(buckets):
        rows = list(buckets[label])
        rng.shuffle(rows)
        position = 0
        for name in ('train', 'validation', 'test'):
            count = allocations[label][name]
            result[name].extend(rows[position:position + count])
            position += count
    for name in result:
        rng.shuffle(result[name])
    return result


class GaussianThreatClassifier:
    """A compact Gaussian Naive Bayes classifier with a JSON model format."""

    def __init__(self, classes=None):
        self.classes = classes or {}

    def fit(self, examples):
        grouped = defaultdict(list)
        for example in examples:
            grouped[int(example['label'])].append(extract_features(example['message']))
        if not grouped:
            raise ValueError('training set must not be empty')
        if set(grouped) != set(range(1, 6)):
            raise ValueError('training set must contain threat levels 1 through 5')
        total = sum(len(rows) for rows in grouped.values())
        all_rows = [row for rows in grouped.values() for row in rows]
        global_means = [sum(column) / total for column in zip(*all_rows)]
        global_variances = [
            sum((row[index] - global_means[index]) ** 2 for row in all_rows) / total
            for index in range(len(FEATURE_NAMES))
        ]
        classes = {}
        for label, rows in sorted(grouped.items()):
            means = [sum(column) / len(rows) for column in zip(*rows)]
            variances = []
            for index, mean in enumerate(means):
                variance = sum((row[index] - mean) ** 2 for row in rows) / len(rows)
                scale_floor = max(global_variances[index] * 0.1, 1e-6)
                variances.append(max(variance, scale_floor))
            classes[str(label)] = {
                'prior': len(rows) / total,
                'count': len(rows),
                'mean': means,
                'variance': variances,
                'binary_probability': [
                    (sum(row[index] for row in rows) + 1.0) / (len(rows) + 2.0)
                    for index in range(_BINARY_FEATURE_COUNT)
                ],
            }
        self.classes = classes
        return self

    def predict(self, message):
        if not self.classes:
            raise ValueError('model has not been trained')
        features = extract_features(message)
        scores = {}
        for label, stats in self.classes.items():
            score = math.log(stats['prior'])
            for value, probability in zip(features[:_BINARY_FEATURE_COUNT], stats['binary_probability']):
                score += math.log(probability if value else 1.0 - probability)
            for value, mean, variance in zip(
                    features[_BINARY_FEATURE_COUNT:],
                    stats['mean'][_BINARY_FEATURE_COUNT:],
                    stats['variance'][_BINARY_FEATURE_COUNT:]):
                score -= 0.5 * (math.log(2.0 * math.pi * variance) + ((value - mean) ** 2 / variance))
            scores[int(label)] = score
        return max(scores, key=scores.get)

    def to_dict(self):
        if not self.classes:
            raise ValueError('model has not been trained')
        return {
            'model_type': 'hybrid_naive_bayes',
            'format_version': 1,
            'feature_names': list(FEATURE_NAMES),
            'classes': self.classes,
        }

    @classmethod
    def from_dict(cls, document):
        if not isinstance(document, dict) or document.get('model_type') != 'hybrid_naive_bayes':
            raise ValueError('unsupported model type')
        if document.get('format_version') != 1:
            raise ValueError('unsupported model format version')
        if document.get('feature_names') != list(FEATURE_NAMES):
            raise ValueError('model feature schema does not match runtime')
        classes = document.get('classes')
        if not isinstance(classes, dict) or set(classes) != {str(x) for x in range(1, 6)}:
            raise ValueError('model classes must contain levels 1 through 5')
        priors = []
        for label, stats in classes.items():
            if not isinstance(stats, dict):
                raise ValueError(f'invalid statistics for level {label}')
            prior = stats.get('prior')
            count = stats.get('count')
            mean = stats.get('mean')
            variance = stats.get('variance')
            binary = stats.get('binary_probability')
            if (isinstance(prior, bool) or not isinstance(prior, (int, float)) or
                    not math.isfinite(prior) or prior <= 0 or prior > 1 or
                    isinstance(count, bool) or not isinstance(count, int) or count <= 0 or
                    not isinstance(mean, list) or len(mean) != len(FEATURE_NAMES) or
                    not isinstance(variance, list) or len(variance) != len(FEATURE_NAMES) or
                    not isinstance(binary, list) or len(binary) != _BINARY_FEATURE_COUNT or
                    any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) for x in mean) or
                    any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or x <= 0 for x in variance) or
                    any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or x <= 0 or x >= 1 for x in binary)):
                raise ValueError(f'invalid statistics for level {label}')
            priors.append(float(prior))
        if not math.isclose(sum(priors), 1.0, rel_tol=1e-9, abs_tol=1e-9):
            raise ValueError('model class priors must sum to one')
        return cls(classes=classes)


def classification_metrics(model, examples):
    labels = sorted({int(example['label']) for example in examples} | set(range(1, 6)))
    confusion = {str(actual): {str(predicted): 0 for predicted in labels} for actual in labels}
    correct = 0
    absolute_error = 0
    for example in examples:
        actual = int(example['label'])
        predicted = model.predict(example['message'])
        confusion[str(actual)][str(predicted)] += 1
        correct += actual == predicted
        absolute_error += abs(actual - predicted)
    f1_values = []
    for label in labels:
        true_positive = confusion[str(label)][str(label)]
        false_positive = sum(confusion[str(actual)][str(label)] for actual in labels if actual != label)
        false_negative = sum(confusion[str(label)][str(predicted)] for predicted in labels if predicted != label)
        denominator = 2 * true_positive + false_positive + false_negative
        f1_values.append((2 * true_positive / denominator) if denominator else 0.0)
    return {
        'size': len(examples),
        'accuracy': correct / len(examples) if examples else 0.0,
        'macro_f1': sum(f1_values) / len(f1_values),
        'mean_absolute_error': absolute_error / len(examples) if examples else 0.0,
        'label_distribution': dict(sorted(Counter(int(x['label']) for x in examples).items())),
        'confusion_matrix': confusion,
    }


def _write_json(path, document):
    Path(path).write_text(
        json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + '\n',
        encoding='utf-8',
    )


def _write_partition(path, examples):
    with Path(path).open('w', encoding='utf-8', newline='\n') as handle:
        for example in examples:
            row = {
                'fusion_id': example['fusion_id'],
                'label': int(example['label']),
                'input': example['message'],
                'response': example.get('response'),
            }
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + '\n')


def _sha256_bytes(content):
    return hashlib.sha256(content).hexdigest()


def _publish_directory(staged, output_dir):
    output_dir = Path(output_dir)
    backup = output_dir.with_name(f'.{output_dir.name}.backup-{uuid.uuid4().hex}')
    had_output = output_dir.exists()
    if had_output:
        if not output_dir.is_dir():
            raise ValueError('output path exists and is not a directory')
        os.replace(output_dir, backup)
    try:
        os.replace(staged, output_dir)
    except Exception:
        if had_output and backup.exists():
            os.replace(backup, output_dir)
        raise
    if backup.exists():
        shutil.rmtree(backup)


def train_and_write_artifacts(input_path, response_path, output_dir, seed=612):
    input_bytes = Path(input_path).read_bytes()
    response_bytes = Path(response_path).read_bytes()
    examples = _load_labeled_examples_snapshot(input_bytes, response_bytes)
    partitions = stratified_split(examples, seed=seed)
    model = GaussianThreatClassifier().fit(partitions['train'])
    output_dir = Path(output_dir)
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    staged = Path(tempfile.mkdtemp(prefix=f'.{output_dir.name}.staged-', dir=output_dir.parent))
    split_sizes = {name: len(rows) for name, rows in partitions.items()}
    sources = {
        'input_file': Path(input_path).name,
        'input_sha256': _sha256_bytes(input_bytes),
        'response_file': Path(response_path).name,
        'response_sha256': _sha256_bytes(response_bytes),
    }
    model_document = model.to_dict()
    model_document['training'] = {
        'seed': int(seed),
        'split_ratio': [0.6, 0.2, 0.2],
        'split_sizes': split_sizes,
        'sources': sources,
        'split_fusion_ids': {
            name: [example['fusion_id'] for example in rows]
            for name, rows in partitions.items()
        },
    }
    train_majority = Counter(x['label'] for x in partitions['train']).most_common(1)[0][0]
    partition_metrics = {
        name: classification_metrics(model, rows) for name, rows in partitions.items()
    }
    baseline_accuracy = {
        name: sum(x['label'] == train_majority for x in rows) / len(rows)
        for name, rows in partitions.items()
    }
    minimum_train_class_count = min(Counter(x['label'] for x in partitions['train']).values())
    acceptance_reasons = []
    if minimum_train_class_count < 3:
        acceptance_reasons.append('at least one threat level has fewer than 3 training samples')
    if partition_metrics['validation']['accuracy'] <= baseline_accuracy['validation']:
        acceptance_reasons.append('validation accuracy does not beat the training-majority baseline')
    model_acceptance = {
        'eligible_for_deployment': not acceptance_reasons,
        'reasons': acceptance_reasons,
    }
    model_document['training']['model_acceptance'] = model_acceptance
    metrics = {
        'seed': int(seed),
        'split_ratio': [0.6, 0.2, 0.2],
        'split_sizes': split_sizes,
        'sources': sources,
        'majority_baseline': {'label': train_majority, 'accuracy': baseline_accuracy},
        'model_acceptance': model_acceptance,
        **partition_metrics,
    }
    try:
        for name, rows in partitions.items():
            _write_partition(staged / f'{name}.jsonl', rows)
        _write_json(staged / 'model.json', model_document)
        _write_json(staged / 'metrics.json', metrics)
        GaussianThreatClassifier.from_dict(json.loads((staged / 'model.json').read_text(encoding='utf-8')))
        saved_metrics = json.loads((staged / 'metrics.json').read_text(encoding='utf-8'))
        if saved_metrics.get('split_sizes') != split_sizes:
            raise ValueError('staged metrics failed validation')
        _publish_directory(staged, output_dir)
    finally:
        if staged.exists():
            shutil.rmtree(staged)
    return metrics
