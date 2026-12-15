"""Fixed routing boundaries for the synthetic-data Kafka sandbox."""
import json
import os
import re


INPUT_TOPICS = {
    'fusion': 'agent.test.fusion.v1',
    'operation': 'agent.test.operations.v1',
}
RESULT_TOPIC = 'agent.test.threat-results.v1'
ERROR_TOPIC = 'agent.test.errors.v1'
GROUP_ID = 'agent.test.shadow.v1'

_FIXTURES = {
    'operation': {
        'plan_id': 'DEMO-PLAN', 'zone_id': 1, 'mode': 1, 'work_mode': 0,
        'defense_center': [{'lat': 0.0, 'lon': 0.0, 'hight': 0.0}],
        'protected_zone': [{'radius_Y': 3.0, 'radius_G': 2.0, 'radius_J': 1.0}],
        'action_status': [{f'Status_{i}': 0 for i in range(1, 9)}],
    },
    'fusion': {
        'target_id': 'DEMO-OBJECT', 'reportingStation': 'DEMO-STATION', 'blacklisted': False,
        'speed': 0.0,
        'sourceRadarTargets': [], 'sourceOpticTargets': [],
        'sourceRadioSignalEntitys': [], 'sourceRadioPhotoTargetEntitys': [],
    },
}


class FixtureRejected(ValueError):
    """An incoming value is outside the built-in sandbox fixtures."""


def _canonical_json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'),
                      allow_nan=False).encode('utf-8')


def fixture_document(kind):
    return json.loads(_canonical_json(_FIXTURES[kind]))


def normalize_fixture(kind, body):
    """Compare all data fields and only persist the built-in representation."""
    if kind not in _FIXTURES or not isinstance(body, bytes) or len(body) > 8192:
        raise FixtureRejected('only built-in sandbox fixtures are accepted')
    expected = _canonical_json(_FIXTURES[kind])
    try:
        actual = _canonical_json(json.loads(body))
    except (ValueError, RecursionError):
        raise FixtureRejected('only built-in sandbox fixtures are accepted') from None
    if actual != expected:
        raise FixtureRejected('only built-in sandbox fixtures are accepted')
    return expected


def kafka_bootstrap():
    for name, allowed in {
        'AGENT_FUSION_TOPIC': INPUT_TOPICS['fusion'],
        'AGENT_OPERATION_TOPIC': INPUT_TOPICS['operation'],
        'AGENT_RESULT_TOPIC': RESULT_TOPIC,
        'AGENT_ERROR_TOPIC': ERROR_TOPIC,
        'AGENT_GROUP': GROUP_ID,
    }.items():
        if os.environ.get(name, allowed) != allowed:
            raise ValueError(f'{name} is restricted to the sandbox configuration')

    broker = os.environ.get('AGENT_KAFKA_BOOTSTRAP', '')
    match = re.fullmatch(r'127\.0\.0\.1:([0-9]{1,5})', broker)
    if not match or not 1 <= int(match[1]) <= 65535:
        raise ValueError('AGENT_KAFKA_BOOTSTRAP requires a local sandbox at 127.0.0.1:<port>')
    return broker
