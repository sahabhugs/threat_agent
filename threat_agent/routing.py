"""Validated Kafka routing for isolated shadow and explicit business modes."""
import os
import re
from dataclasses import dataclass

from .sandbox import ERROR_TOPIC, GROUP_ID, INPUT_TOPICS, RESULT_TOPIC, kafka_bootstrap


@dataclass(frozen=True)
class KafkaRouting:
    publish_mode: str
    bootstrap_servers: str
    input_topics: dict
    result_topic: str
    error_topic: str
    group_id: str
    allowed_hosts: frozenset


def _topic(name, default):
    value = os.environ.get(name, default).strip()
    if not value or len(value) > 249 or not re.fullmatch(r'[A-Za-z0-9._-]+', value):
        raise ValueError(f'{name} is not a valid Kafka topic or group name')
    return value


def _business_brokers():
    bootstrap = os.environ.get('AGENT_KAFKA_BOOTSTRAP', '').strip()
    allowed = frozenset(
        host.strip() for host in os.environ.get('AGENT_KAFKA_ALLOWED_HOSTS', '').split(',')
        if host.strip()
    )
    if not bootstrap or not allowed:
        raise ValueError('business Kafka requires bootstrap servers and an allowed-host list')
    broker_hosts = set()
    for broker in bootstrap.split(','):
        match = re.fullmatch(r'([A-Za-z0-9.-]+):([0-9]{1,5})', broker.strip())
        if not match or not 1 <= int(match[2]) <= 65535:
            raise ValueError('AGENT_KAFKA_BOOTSTRAP must contain host:port entries')
        broker_hosts.add(match[1])
    if not broker_hosts <= allowed:
        raise ValueError('Kafka bootstrap host is outside AGENT_KAFKA_ALLOWED_HOSTS')
    return bootstrap, allowed


def kafka_routing_from_env():
    mode = os.environ.get('AGENT_PUBLISH_MODE', 'shadow').strip().lower()
    if mode == 'shadow':
        return KafkaRouting(
            publish_mode='shadow', bootstrap_servers=kafka_bootstrap(),
            input_topics=dict(INPUT_TOPICS), result_topic=RESULT_TOPIC,
            error_topic=ERROR_TOPIC, group_id=GROUP_ID,
            allowed_hosts=frozenset({'127.0.0.1'}),
        )
    if mode != 'business':
        raise ValueError('AGENT_PUBLISH_MODE must be shadow or business')
    if os.environ.get('AGENT_FIXTURES_ONLY', 'true').strip().lower() not in ('0', 'false', 'no'):
        raise ValueError('business mode requires AGENT_FIXTURES_ONLY=false')
    bootstrap, allowed = _business_brokers()
    return KafkaRouting(
        publish_mode='business', bootstrap_servers=bootstrap,
        input_topics={
            'fusion': _topic('AGENT_FUSION_TOPIC', 'MultiSrcFusData'),
            'operation': _topic('AGENT_OPERATION_TOPIC', 'OperationalElements'),
        },
        result_topic=_topic('AGENT_RESULT_TOPIC', 'threatResult'),
        error_topic=_topic('AGENT_ERROR_TOPIC', 'agent.threat.errors.v1'),
        group_id=_topic('AGENT_GROUP', 'counteruav-agent-threat-v1'),
        allowed_hosts=allowed,
    )


def broker_connection_allowed(routing, host, port, *, sock=None):
    """Keep Kafka metadata-discovered brokers inside the selected mode boundary."""
    if sock is not None or str(host) not in routing.allowed_hosts:
        return False
    try:
        port = int(port)
    except (TypeError, ValueError):
        return False
    if not 1 <= port <= 65535:
        return False
    if routing.publish_mode != 'shadow':
        return True
    bootstrap_host, bootstrap_port = routing.bootstrap_servers.rsplit(':', 1)
    return str(host) == bootstrap_host and port == int(bootstrap_port)
