"""JSON representation for independent Gold data."""


DECISION_FIELDS = frozenset({'label_status', 'level', 'risk_score', 'review_required',
                             'evidence_refs', 'uncertainties'})
SAMPLE_FIELDS = frozenset({
    'schema_version', 'sample_id', 'trajectory_group_id', 'split', 'source_kind',
    'input_snapshot', 'scoring_standard',
    'annotation_guideline_version', 'annotations', 'adjudication_status',
    'adjudication', 'gold',
})
DECISION_SCHEMA = {
    'type': 'object', 'additionalProperties': False,
    'required': sorted(DECISION_FIELDS),
    'properties': {
        'label_status': {'enum': ['LABELED', 'REQUIRES_REVIEW', 'SKIP_WHITELIST']},
        'level': {'type': ['integer', 'null'], 'minimum': 1, 'maximum': 5},
        'risk_score': {'type': ['number', 'null'], 'minimum': 0, 'maximum': 100},
        'review_required': {'type': 'boolean'},
        'evidence_refs': {'type': 'array', 'uniqueItems': True, 'items': {'type': 'string'}},
        'uncertainties': {'type': 'array', 'items': {'type': 'string'}},
    },
}
GOLD_SAMPLE_SCHEMA = {
    '$schema': 'https://json-schema.org/draft/2020-12/schema',
    'title': 'Independent human Gold sample v1',
    'type': 'object', 'additionalProperties': False, 'required': sorted(SAMPLE_FIELDS),
    'properties': {
        'schema_version': {'const': 'gold-sample-v1'},
        **{field: {'type': 'string', 'pattern': r'\S'} for field in (
            'sample_id', 'trajectory_group_id', 'annotation_guideline_version')},
        'split': {'enum': ['train', 'calibration', 'benchmark']},
        'source_kind': {'enum': ['REAL_OBSERVATION', 'CONTROLLED_SIMULATION']},
        'input_snapshot': {
            'type': 'object', 'additionalProperties': False,
            'required': ['fusion', 'operation', 'history'],
            'properties': {'fusion': {'type': 'object'}, 'operation': {'type': 'object'},
                           'history': {'type': 'array', 'items': {'type': 'object'}}},
        },
        'scoring_standard': {
            'type': 'object', 'additionalProperties': False,
            'required': ['standard_id', 'version'],
            'properties': {
                'standard_id': {'type': 'string', 'pattern': r'\S'},
                'version': {'type': 'string', 'pattern': r'\S'},
            },
        },
        'annotations': {
            'type': 'array', 'maxItems': 2,
            'items': {
                'type': 'object', 'additionalProperties': False,
                'required': ['annotator_id', 'contributor_type', 'annotated_at', 'decision'],
                'properties': {
                    'annotator_id': {'type': 'string', 'pattern': r'\S'},
                    'contributor_type': {'const': 'HUMAN'},
                    'annotated_at': {'type': 'string', 'format': 'date-time'},
                    'decision': DECISION_SCHEMA,
                },
            },
        },
        'adjudication_status': {'enum': ['PENDING', 'ADJUDICATED']},
        'adjudication': {
            'oneOf': [
                {'type': 'null'},
                {'type': 'object', 'additionalProperties': False,
                 'required': ['adjudicator_id', 'contributor_type', 'decided_at', 'reason'],
                 'properties': {
                     'adjudicator_id': {'type': 'string', 'pattern': r'\S'},
                     'contributor_type': {'const': 'HUMAN'},
                     'decided_at': {'type': 'string', 'format': 'date-time'},
                     'reason': {'type': 'string', 'pattern': r'\S'},
                 }},
            ],
        },
        'gold': {'oneOf': [{'type': 'null'}, DECISION_SCHEMA]},
    },
}
