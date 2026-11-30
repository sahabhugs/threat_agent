"""Kafka shadow entry point backed by the durable inbox/outbox pipeline."""
import asyncio
import functools
import json
import os

from .runtime import build_runtime
from .sandbox import ERROR_TOPIC, GROUP_ID, INPUT_TOPICS, RESULT_TOPIC, kafka_bootstrap


async def publish_pending(store, producer):
    """Publish durable outputs; a crash after send may duplicate the stable message_id."""
    for _ in range(100):
        remaining = store.pending_outbox(limit=1)
        if not remaining:
            return
        item = remaining[0]
        kind = item['source_kind']
        allowed_destinations = (RESULT_TOPIC, ERROR_TOPIC) if kind == 'fusion' else (ERROR_TOPIC,)
        if (kind not in INPUT_TOPICS or INPUT_TOPICS[kind] != item['source_topic']
                or item['topic'] not in allowed_destinations):
            raise ValueError('outbox source or destination is outside the sandbox')
        envelope = json.loads(item['body'])
        if not isinstance(envelope, dict):
            raise ValueError('invalid sandbox outbox payload')
        if item['topic'] == RESULT_TOPIC:
            agent = envelope.get('agent')
            if not isinstance(agent, dict) or agent.get('human_review_required') is not True:
                raise ValueError('outbox result must require human review')
            envelope.pop('compatibility', None)
            agent.pop('compatibility', None)
            agent.pop('action_status_sha256', None)
        else:
            envelope = {key: envelope[key] for key in
                        ('schema_version', 'error_code', 'source', 'message_id') if key in envelope}
        body = json.dumps(envelope, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        store.mark_outbox_attempt(item['output_id'])
        headers = [
            (str(name), str(value).encode('utf-8')) for name, value in item['headers']
        ]
        await producer.send_and_wait(
            item['topic'], body, key=item['key'], headers=headers
        )
        store.mark_outbox_published(item['output_id'])


async def serve():
    broker = kafka_bootstrap()
    loop = asyncio.get_running_loop()
    connect = loop.create_connection
    allowed_port = int(broker.rsplit(':', 1)[1])

    async def connect_to_sandbox(protocol_factory, host=None, port=None, **kwargs):
        # Kafka resolves advertised nodes and coordinators through this same event loop.
        if host != '127.0.0.1' or port != allowed_port or kwargs.get('sock') is not None:
            raise ValueError('Kafka connection is outside the configured sandbox listener')
        return await connect(protocol_factory, host, port, **kwargs)

    loop.create_connection = connect_to_sandbox
    try:
        await _serve(broker, loop)
    finally:
        loop.create_connection = connect


async def _serve(broker, loop):
    from aiokafka import AIOKafkaConsumer, AIOKafkaProducer
    from aiokafka.structs import OffsetAndMetadata

    fusion_topic = INPUT_TOPICS['fusion']
    operation_topic = INPUT_TOPICS['operation']
    runtime = build_runtime()
    producer = AIOKafkaProducer(
        bootstrap_servers=broker,
        enable_idempotence=True,
        acks='all',
    )
    consumer = AIOKafkaConsumer(
        fusion_topic, operation_topic,
        bootstrap_servers=broker,
        group_id=GROUP_ID,
        enable_auto_commit=False,
        auto_offset_reset=os.environ.get('AGENT_OFFSET_RESET', 'earliest'),
        max_poll_interval_ms=int(os.environ.get('AGENT_MAX_POLL_INTERVAL_MS', '900000')),
        max_poll_records=1,
    )
    try:
        await producer.start()
        await consumer.start()
        runtime.pipeline.recover_waiting()
        await publish_pending(runtime.store, producer)
        while True:
            batches = await consumer.getmany(timeout_ms=1000, max_records=1)
            if not batches:
                await publish_pending(runtime.store, producer)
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
                    await publish_pending(runtime.store, producer)
    finally:
        try:
            await consumer.stop()
        finally:
            try:
                await producer.stop()
            finally:
                runtime.close()


if __name__ == '__main__':
    asyncio.run(serve())
