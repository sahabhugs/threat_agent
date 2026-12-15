"""Kafka shadow entry point backed by the durable inbox/outbox pipeline."""
import asyncio
import functools
import json
import logging
import os

from .runtime import build_runtime, configure_runtime_logging
from .response_adapter import UnpublishableAssessment, validate_threat_result
from .routing import KafkaRouting, broker_connection_allowed, kafka_routing_from_env
from .sandbox import ERROR_TOPIC, GROUP_ID, INPUT_TOPICS, RESULT_TOPIC

_LOG = logging.getLogger(__name__)


def _default_shadow_routing():
    return KafkaRouting(
        publish_mode='shadow', bootstrap_servers='', input_topics=dict(INPUT_TOPICS),
        result_topic=RESULT_TOPIC, error_topic=ERROR_TOPIC, group_id=GROUP_ID,
        allowed_hosts=frozenset({'127.0.0.1'}),
    )


def _validate_business_publication(item, envelope):
    try:
        validate_threat_result(envelope)
    except UnpublishableAssessment as exc:
        raise ValueError('invalid section 6.1.3 outbox payload') from exc
    if item['key'] != envelope['target_id'].encode('utf-8'):
        raise ValueError('business Kafka key must equal target_id')
    message_ids = [
        str(value) for name, value in item['headers'] if str(name) == 'agent-message-id'
    ]
    if message_ids != [item['output_id']]:
        raise ValueError('business result lacks its stable outbox message ID header')
    headers = {str(name): str(value) for name, value in item['headers']}
    status = headers.get('agent-assessment-status')
    review = headers.get('agent-review-required')
    if status not in ('ASSESSED', 'REQUIRES_REVIEW'):
        raise ValueError('business result lacks a valid assessment status header')
    if review != ('true' if status == 'REQUIRES_REVIEW' else 'false'):
        raise ValueError('business result review header contradicts status')
    expected_source = {
        'source-topic': item['source_topic'],
        'source-partition': str(item['source_partition']),
        'source-offset': str(item['source_offset']),
    }
    if any(headers.get(name) != value for name, value in expected_source.items()):
        raise ValueError('business result source headers do not match the inbox coordinate')


def _check_publication_route(item, routing):
    kind = item['source_kind']
    allowed_destinations = ((routing.result_topic, routing.error_topic)
                            if kind == 'fusion' else (routing.error_topic,))
    if (kind not in routing.input_topics or routing.input_topics[kind] != item['source_topic']
            or item['topic'] not in allowed_destinations):
        raise ValueError('outbox source or destination is outside the configured routing')


def _prepare_publication(item, routing):
    if not isinstance(item['key'], bytes) or not isinstance(item['body'], bytes):
        raise ValueError('invalid outbox key or body')
    if (not isinstance(item['headers'], list)
            or any(not isinstance(header, list) or len(header) != 2 for header in item['headers'])):
        raise ValueError('invalid outbox headers')
    try:
        envelope = json.loads(item['body'])
    except (ValueError, RecursionError) as exc:
        raise ValueError('invalid outbox JSON body') from exc
    if not isinstance(envelope, dict):
        raise ValueError('outbox body must be an object')
    if item['topic'] == routing.result_topic and routing.publish_mode == 'business':
        _validate_business_publication(item, envelope)
    elif item['topic'] == routing.result_topic:
        agent = envelope.get('agent')
        if not isinstance(agent, dict) or agent.get('human_review_required') is not True:
            raise ValueError('outbox result must require human review')
        envelope.pop('compatibility', None)
        agent.pop('compatibility', None)
    else:
        envelope = {key: envelope[key] for key in
                    ('schema_version', 'error_code', 'source', 'message_id') if key in envelope}
    try:
        body = json.dumps(envelope, ensure_ascii=False, separators=(',', ':'),
                          allow_nan=False).encode('utf-8')
        headers = [
            (str(name), str(value).encode('utf-8')) for name, value in item['headers']
        ]
    except (ValueError, RecursionError) as exc:
        raise ValueError('outbox data cannot be serialized') from exc
    return body, headers


async def publish_pending(store, producer, *, routing=None):
    """Publish durable outputs; a crash after send may duplicate the stable message_id."""
    routing = routing or _default_shadow_routing()
    for _ in range(100):
        remaining = store.pending_outbox(limit=1)
        if not remaining:
            return
        item = remaining[0]
        # A row can become eligible again after restoring its configured route.
        _check_publication_route(item, routing)
        try:
            body, headers = _prepare_publication(item, routing)
        except ValueError as exc:
            store.quarantine_outbox(item['output_id'], str(exc))
            _LOG.warning('outbox_quarantined id=%s reason=%s', item['output_id'], exc)
            continue
        store.mark_outbox_attempt(item['output_id'])
        await producer.send_and_wait(
            item['topic'], body, key=item['key'], headers=headers
        )
        store.mark_outbox_published(item['output_id'])


async def _flush_outbox(store, producer, routing, loop, kafka_error, retry_at, *, timeout_error):
    if loop.time() < retry_at:
        return retry_at
    try:
        await publish_pending(store, producer, routing=routing)
    except (OSError, asyncio.TimeoutError, kafka_error) as exc:
        if isinstance(exc, kafka_error) and not (exc.retriable or isinstance(exc, timeout_error)):
            raise
        _LOG.warning('outbox_transport_retry error=%s', type(exc).__name__)
        return loop.time() + 1.0
    return 0.0


async def serve():
    routing = kafka_routing_from_env()
    loop = asyncio.get_running_loop()
    connect = loop.create_connection
    async def connect_to_allowed_broker(protocol_factory, host=None, port=None, **kwargs):
        if not broker_connection_allowed(routing, host, port, sock=kwargs.get('sock')):
            raise ValueError('Kafka connection is outside the configured broker allowlist')
        return await connect(protocol_factory, host, port, **kwargs)

    loop.create_connection = connect_to_allowed_broker
    try:
        await _serve(routing, loop)
    finally:
        loop.create_connection = connect


async def _serve(routing, loop):
    from aiokafka import AIOKafkaConsumer, AIOKafkaProducer
    from aiokafka.errors import KafkaError, KafkaTimeoutError
    from aiokafka.structs import OffsetAndMetadata

    fusion_topic = routing.input_topics['fusion']
    operation_topic = routing.input_topics['operation']
    runtime = build_runtime(routing=routing)
    producer = AIOKafkaProducer(
        bootstrap_servers=routing.bootstrap_servers,
        enable_idempotence=True,
        acks='all',
    )
    consumer = AIOKafkaConsumer(
        fusion_topic, operation_topic,
        bootstrap_servers=routing.bootstrap_servers,
        group_id=routing.group_id,
        enable_auto_commit=False,
        auto_offset_reset=os.environ.get('AGENT_OFFSET_RESET', 'earliest'),
        max_poll_interval_ms=int(os.environ.get('AGENT_MAX_POLL_INTERVAL_MS', '900000')),
        max_poll_records=1,
    )
    try:
        await producer.start()
        await consumer.start()
        runtime.pipeline.recover_waiting()
        flush_outbox = functools.partial(
            _flush_outbox, runtime.store, producer, routing, loop, KafkaError, timeout_error=KafkaTimeoutError,
        )
        retry_at = await flush_outbox(0.0)
        while True:
            batches = await consumer.getmany(timeout_ms=1000, max_records=1)
            if not batches:
                retry_at = await flush_outbox(retry_at)
                continue
            for topic_partition, messages in batches.items():
                for message in messages:
                    kind = 'operation' if message.topic == operation_topic else 'fusion'
                    work = functools.partial(
                        runtime.pipeline.handle_json,
                        kind, message.topic, message.partition, message.offset,
                        message.timestamp, message.value,
                        record_fixture_rejection=True,
                    )
                    # llama.cpp and SQLite work must never block Kafka heartbeats.
                    await loop.run_in_executor(None, work)
                    # Inbox/outbox is durable before the exact consumed offset is committed.
                    await consumer.commit({
                        topic_partition: OffsetAndMetadata(message.offset + 1, '')
                    })
                    retry_at = await flush_outbox(retry_at)
    finally:
        try:
            await consumer.stop()
        finally:
            try:
                await producer.stop()
            finally:
                runtime.close()


if __name__ == '__main__':
    configure_runtime_logging()
    asyncio.run(serve())
