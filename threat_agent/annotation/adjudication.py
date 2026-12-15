"""Record supplied human decisions; agreement never fabricates a third review."""
import copy

from .validator import validate_sample, validate_decision


def create_sample(*, sample_id, trajectory_group_id, split, source_kind,
                  input_snapshot, scoring_standard, annotation_guideline_version):
    sample = {
        'schema_version': 'gold-sample-v1', 'sample_id': sample_id,
        'trajectory_group_id': trajectory_group_id, 'split': split, 'source_kind': source_kind,
        'input_snapshot': copy.deepcopy(input_snapshot),
        'scoring_standard': copy.deepcopy(scoring_standard),
        'annotation_guideline_version': annotation_guideline_version,
        'annotations': [], 'adjudication_status': 'PENDING', 'adjudication': None, 'gold': None,
    }
    return validate_sample(sample)


def record_annotation(sample, annotation):
    result = validate_sample(sample)
    if result['adjudication_status'] != 'PENDING':
        raise ValueError('cannot change annotations on an adjudicated sample')
    result['annotations'].append(copy.deepcopy(annotation))
    return validate_sample(result)


def adjudicate(sample, *, decision, adjudicator_id, decided_at, reason):
    result = validate_sample(sample)
    if result['adjudication_status'] != 'PENDING':
        raise ValueError('sample is already adjudicated')
    result['gold'] = validate_decision(decision, result['input_snapshot'])
    result['adjudication_status'] = 'ADJUDICATED'
    result['adjudication'] = {
        'adjudicator_id': adjudicator_id, 'contributor_type': 'HUMAN',
        'decided_at': decided_at, 'reason': reason,
    }
    return validate_sample(result, require_adjudicated=True)
