"""Strict annotation validation and explicit train/benchmark leakage checks."""
import copy
import json
from datetime import datetime
from itertools import combinations
import re

from .schema import DECISION_FIELDS, SAMPLE_FIELDS
from ..claims import resolve_evidence_ref
from ..core import validate_fusion, validate_operation
from ..score_level_policy import finite_number


def _object(value, fields, label):
    if not isinstance(value, dict) or set(value) != set(fields):
        raise ValueError(f'{label} has invalid fields')


def _text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{label} must be nonempty text')
    try:
        value.encode('utf-8')
    except UnicodeError as exc:
        raise ValueError(f'{label} must be valid UTF-8') from exc


def _timestamp(value, label):
    _text(value, label)
    try:
        parsed = datetime.fromisoformat(value[:-1] + '+00:00' if value.endswith('Z') else value)
    except ValueError as exc:
        raise ValueError(f'{label} must be an ISO timestamp') from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f'{label} must include a timezone')
    return parsed


def validate_decision(decision, snapshot):
    _object(decision, DECISION_FIELDS, 'annotation decision')
    status = decision['label_status']
    if status not in ('LABELED', 'REQUIRES_REVIEW', 'SKIP_WHITELIST'):
        raise ValueError('unknown annotation label_status')
    if type(decision['review_required']) is not bool:
        raise ValueError('review_required must be boolean')
    if status == 'LABELED':
        if (type(decision['level']) is not int or decision['level'] not in range(1, 6)
                or not finite_number(decision['risk_score']) or not 0 <= decision['risk_score'] <= 100):
            raise ValueError('LABELED requires a level and risk score in contract ranges')
    elif decision['level'] is not None or decision['risk_score'] is not None:
        raise ValueError('unscored decisions must not supply level or risk_score')
    if status == 'REQUIRES_REVIEW' and not decision['review_required']:
        raise ValueError('REQUIRES_REVIEW must set review_required')
    if not isinstance(decision['evidence_refs'], list):
        raise ValueError('evidence_refs must be an array')
    seen = set()
    for ref in decision['evidence_refs']:
        _text(ref, 'evidence ref')
        if (ref in seen or not (ref in ('/fusion', '/history')
                                or ref.startswith(('/fusion/', '/operation/', '/history/')))
                or ref == '/operation/action_status' or ref.startswith('/operation/action_status/')
                or re.search(r'~(?![01])', ref) or not resolve_evidence_ref(snapshot, ref)[0]):
            raise ValueError('evidence ref must be unique and resolve in the input snapshot')
        value = resolve_evidence_ref(snapshot, ref)[1]
        if status == 'LABELED' and (value is None or isinstance(value, str) and not value.strip()
                                   or isinstance(value, (list, dict)) and not value):
            raise ValueError('LABELED evidence refs cannot cite empty evidence')
        seen.add(ref)
    if status == 'LABELED' and not seen:
        raise ValueError('LABELED requires evidence refs')
    if not isinstance(decision['uncertainties'], list):
        raise ValueError('uncertainties must be an array')
    for text in decision['uncertainties']:
        _text(text, 'uncertainty')
    return copy.deepcopy(decision)


def validate_sample(sample, *, require_adjudicated=False):
    _object(sample, SAMPLE_FIELDS, 'gold sample')
    if sample['schema_version'] != 'gold-sample-v1':
        raise ValueError('unsupported Gold schema')
    for field in ('sample_id', 'trajectory_group_id', 'annotation_guideline_version'):
        _text(sample[field], field)
    if sample['split'] not in ('train', 'calibration', 'benchmark'):
        raise ValueError('sample split must be train, calibration or benchmark')
    if sample['source_kind'] not in ('REAL_OBSERVATION', 'CONTROLLED_SIMULATION'):
        raise ValueError('unknown source_kind; agent/rule pilots cannot be imported as human Gold')
    snapshot = sample['input_snapshot']
    _object(snapshot, {'fusion', 'operation', 'history'}, 'input_snapshot')
    validate_fusion(snapshot['fusion'])
    validate_operation(snapshot['operation'])
    if not isinstance(snapshot['history'], list):
        raise ValueError('input history must be an array')
    for frame in snapshot['history']:
        validate_fusion(frame)
    reference = sample['scoring_standard']
    _object(reference, {'standard_id', 'version'}, 'scoring_standard')
    for field in ('standard_id', 'version'):
        _text(reference[field], field)
    annotations = sample['annotations']
    if not isinstance(annotations, list) or len(annotations) > 2:
        raise ValueError('annotations must contain at most two independent human records')
    actors, times = set(), []
    for annotation in annotations:
        _object(annotation, {'annotator_id', 'contributor_type', 'annotated_at', 'decision'}, 'annotation')
        _text(annotation['annotator_id'], 'annotator_id')
        if annotation['contributor_type'] != 'HUMAN' or annotation['annotator_id'] in actors:
            raise ValueError('annotations require distinct human annotators')
        actors.add(annotation['annotator_id'])
        times.append(_timestamp(annotation['annotated_at'], 'annotated_at'))
        validate_decision(annotation['decision'], snapshot)
    if sample['adjudication_status'] == 'PENDING':
        if require_adjudicated or sample['gold'] is not None or sample['adjudication'] is not None:
            raise ValueError('pending samples cannot carry Gold or enter a benchmark')
    elif sample['adjudication_status'] == 'ADJUDICATED':
        if len(annotations) != 2:
            raise ValueError('adjudication requires two independent human annotations')
        review = sample['adjudication']
        _object(review, {'adjudicator_id', 'contributor_type', 'decided_at', 'reason'}, 'adjudication')
        _text(review['adjudicator_id'], 'adjudicator_id')
        _text(review['reason'], 'adjudication reason')
        if review['contributor_type'] != 'HUMAN' or review['adjudicator_id'] in actors:
            raise ValueError('adjudicator must be a third distinct human')
        if _timestamp(review['decided_at'], 'decided_at') < max(times):
            raise ValueError('adjudication cannot precede the independent annotations')
        validate_decision(sample['gold'], snapshot)
    else:
        raise ValueError('unknown adjudication_status')
    return copy.deepcopy(sample)


def validate_partitions(samples):
    if not isinstance(samples, list) or not samples:
        raise ValueError('dataset must be a nonempty list')
    clean = [validate_sample(sample, require_adjudicated=True) for sample in samples]
    identifiers = [sample['sample_id'] for sample in clean]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError('duplicate sample_id')
    partitions = {name: [sample for sample in clean if sample['split'] == name]
                  for name in ('train', 'calibration', 'benchmark')}
    if not partitions['benchmark']:
        raise ValueError('benchmark partition must not be empty')
    for left, right in combinations(partitions, 2):
        for field in ('trajectory_group_id',):
            overlap = ({sample[field] for sample in partitions[left]}
                       & {sample[field] for sample in partitions[right]})
            if overlap:
                raise ValueError(f'{left}/{right} leakage detected in {field}')
    snapshots = {name: {json.dumps(row['input_snapshot'], sort_keys=True, ensure_ascii=False)
                        for row in rows} for name, rows in partitions.items()}
    for left, right in combinations(partitions, 2):
        if snapshots[left] & snapshots[right]:
            raise ValueError(f'{left}/{right} duplicate input snapshots')
    observations = {name: set().union(*(observation_identities(row['input_snapshot']) for row in rows))
                    for name, rows in partitions.items()}
    for left, right in combinations(partitions, 2):
        if observations[left] & observations[right]:
            raise ValueError(f'{left}/{right} leakage detected in current or historical observations')
    return partitions


def observation_identities(snapshot):
    """Detect a reused station/target/event even inside another sample's history."""
    result = set()
    for frame in [snapshot['fusion']] + snapshot['history']:
        if type(frame.get('timestamp')) is int:
            identity = (frame['reportingStation'], frame['target_id'], frame['timestamp'])
        else:
            identity = ('frame', json.dumps(frame, sort_keys=True, ensure_ascii=False))
        result.add(identity)
    return result
