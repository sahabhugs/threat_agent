import asyncio
import json
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from threat_agent.kafka_app import _default_shadow_routing, _flush_outbox, publish_pending, serve
from threat_agent.routing import KafkaRouting
from threat_agent.storage import SQLiteStore


class FakeProducer:
    def __init__(self):
        self.sent = []

    async def send_and_wait(self, topic, body, key=None, headers=None):
        self.sent.append((topic, body, key, headers))


class KafkaAdapterTest(unittest.TestCase):
    def test_business_result_is_published_without_shadow_envelope(self):
        routing = KafkaRouting(
            publish_mode='business', bootstrap_servers='kafka01:9092',
            input_topics={'fusion': 'MultiSrcFusData', 'operation': 'OperationalElements'},
            result_topic='threatResult', error_topic='agent.threat.errors.v1',
            group_id='counteruav-agent-threat-v1', allowed_hosts=frozenset({'kafka01'}),
        )
        with closing(SQLiteStore(':memory:')) as store:
            item, _ = store.ingest('fusion', 'MultiSrcFusData', 2, 4, 1000, b'{}')
            body = json.dumps({
                'target_id': 'T-1', 'sendTime': 2000,
                'threatAssessment': [{
                    'level': '2', 'score': 75.25,
                    'assess_reasoning': '目标接近核心防护区',
                }],
            }).encode()
            headers = [
                ['agent-message-id', 'stable-id'],
                ['agent-assessment-status', 'REQUIRES_REVIEW'],
                ['agent-review-required', 'true'],
                ['source-topic', 'MultiSrcFusData'],
                ['source-partition', '2'], ['source-offset', '4'],
            ]
            store.finish_with_outbox(item['inbox_id'], 'DONE', {
                'output_id': 'stable-id', 'topic': 'threatResult',
                'key': b'T-1', 'body': body, 'headers': headers,
            })
            producer = FakeProducer()

            asyncio.run(publish_pending(store, producer, routing=routing))

        topic, published_body, key, published_headers = producer.sent[0]
        self.assertEqual(topic, 'threatResult')
        self.assertEqual(key, b'T-1')
        self.assertEqual(json.loads(published_body), json.loads(body))
        self.assertIn(('agent-review-required', b'true'), published_headers)

    def test_business_result_missing_review_header_is_blocked(self):
        routing = KafkaRouting(
            publish_mode='business', bootstrap_servers='kafka01:9092',
            input_topics={'fusion': 'MultiSrcFusData', 'operation': 'OperationalElements'},
            result_topic='threatResult', error_topic='agent.threat.errors.v1',
            group_id='counteruav-agent-threat-v1', allowed_hosts=frozenset({'kafka01'}),
        )
        with closing(SQLiteStore(':memory:')) as store:
            item, _ = store.ingest('fusion', 'MultiSrcFusData', 0, 1, 1000, b'{}')
            store.finish_with_outbox(item['inbox_id'], 'DONE', {
                'output_id': 'id', 'topic': 'threatResult', 'key': b'T-1',
                'body': json.dumps({
                    'target_id': 'T-1', 'sendTime': 2000,
                    'threatAssessment': [{'level': '2', 'score': 75,
                                          'assess_reasoning': '理由'}],
                }).encode(),
                'headers': [['agent-message-id', 'id']],
            })
            producer = FakeProducer()

            asyncio.run(publish_pending(store, producer, routing=routing))
            self.assertEqual(store.db.execute("SELECT state FROM outbox").fetchone()[0], 'QUARANTINED')

        self.assertEqual(producer.sent, [])

    def test_business_result_requires_matching_stable_id_header(self):
        routing = KafkaRouting(
            publish_mode='business', bootstrap_servers='kafka01:9092',
            input_topics={'fusion': 'MultiSrcFusData', 'operation': 'OperationalElements'},
            result_topic='threatResult', error_topic='agent.threat.errors.v1',
            group_id='counteruav-agent-threat-v1', allowed_hosts=frozenset({'kafka01'}),
        )
        with closing(SQLiteStore(':memory:')) as store:
            item, _ = store.ingest('fusion', 'MultiSrcFusData', 2, 4, 1000, b'{}')
            store.finish_with_outbox(item['inbox_id'], 'DONE', {
                'output_id': 'stable-id', 'topic': 'threatResult', 'key': b'T-1',
                'body': json.dumps({
                    'target_id': 'T-1', 'sendTime': 2000,
                    'threatAssessment': [{
                        'level': '2', 'score': 75,
                        'assess_reasoning': '理由',
                    }],
                }).encode(),
                'headers': [
                    ['agent-message-id', 'wrong-id'],
                    ['agent-assessment-status', 'ASSESSED'],
                    ['agent-review-required', 'false'],
                    ['source-topic', 'MultiSrcFusData'],
                    ['source-partition', '2'], ['source-offset', '4'],
                ],
            })
            producer = FakeProducer()

            asyncio.run(publish_pending(store, producer, routing=routing))
            self.assertEqual(store.db.execute("SELECT state FROM outbox").fetchone()[0], 'QUARANTINED')

        self.assertEqual(producer.sent, [])
    @staticmethod
    def queue_result(store, input_topic, output_topic, *, review_required=True, offset=1):
        item, _ = store.ingest('fusion', input_topic, 0, offset, 1, b'{}')
        compatibility = {'threatAssessment': []}
        body = json.dumps({
            'schema_version': 'agent-threat-v1',
            'agent': {'human_review_required': review_required, 'compatibility': compatibility},
            'compatibility': compatibility,
        }).encode()
        store.finish_with_outbox(item['inbox_id'], 'DONE', {
            'output_id': f'id-{offset}', 'topic': output_topic, 'key': b'k', 'body': body,
            'headers': [['agent-message-id', f'id-{offset}']],
        })

    def test_pending_outbox_is_marked_only_after_send(self):
        with tempfile.TemporaryDirectory() as folder, closing(
            SQLiteStore(Path(folder) / 'agent.db')
        ) as store:
            self.queue_result(store, 'agent.test.fusion.v1', 'agent.test.threat-results.v1')
            producer = FakeProducer()
            asyncio.run(publish_pending(store, producer))
            self.assertEqual([item[0] for item in producer.sent], ['agent.test.threat-results.v1'])
            published = json.loads(producer.sent[0][1])
            self.assertNotIn('compatibility', published)
            self.assertNotIn('compatibility', published['agent'])
            self.assertIs(published['agent']['human_review_required'], True)
            self.assertEqual(store.pending_outbox(), [])

    def test_legacy_outbox_cannot_send_to_unapproved_destination(self):
        self.assert_blocked_outbox('agent.test.fusion.v1', 'threatResult')

    def test_legacy_outbox_cannot_republish_input_from_outside_the_sandbox(self):
        self.assert_blocked_outbox('MultiSrcFusData', 'agent.test.threat-results.v1')

    def test_outbox_cannot_publish_a_result_marked_as_not_requiring_human_review(self):
        self.assert_blocked_outbox('agent.test.fusion.v1', 'agent.test.threat-results.v1',
                                   state='QUARANTINED', review_required=False)

    def test_pending_items_survive_retention_while_waiting_for_send(self):
        start = 1_000_000
        with closing(SQLiteStore(':memory:', retention_ms=24 * 3600 * 1000)) as store, patch(
            'threat_agent.storage.time.time', return_value=start,
        ) as clock:
            for offset in (1, 2):
                self.queue_result(store, 'agent.test.fusion.v1', 'agent.test.threat-results.v1',
                                  offset=offset)
            clock.return_value = start + 24 * 3600 - 1

            class SlowProducer(FakeProducer):
                async def send_and_wait(self, *args, **kwargs):
                    await super().send_and_wait(*args, **kwargs)
                    clock.return_value = start + 25 * 3600

            producer = SlowProducer()
            asyncio.run(publish_pending(store, producer))
            self.assertEqual(len(producer.sent), 2)

    def test_quarantines_bad_stored_headers_and_publishes_later_rows(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'agent.db'
            with closing(SQLiteStore(path)) as store:
                for offset in (1, 2):
                    self.queue_result(store, 'agent.test.fusion.v1', 'agent.test.threat-results.v1',
                                      offset=offset)
                with store.db:
                    store.db.execute("UPDATE outbox SET headers=? WHERE output_id=?", ('{', 'id-1'))
                producer = FakeProducer()
                asyncio.run(publish_pending(store, producer))
                self.assertEqual(len(producer.sent), 1)
                self.assertIn(('agent-message-id', b'id-2'), producer.sent[0][3])
            with closing(SQLiteStore(path)) as reopened:
                state = reopened.db.execute(
                    'SELECT state, quarantine_reason, attempts FROM outbox WHERE output_id=?',
                    ('id-1',),
                ).fetchone()
                self.assertEqual(tuple(state), ('QUARANTINED', 'invalid outbox headers', 0))
                self.assertEqual(reopened.pending_outbox(), [])

    def test_permanently_invalid_body_does_not_stop_publication(self):
        with closing(SQLiteStore(':memory:')) as store:
            for offset in (1, 2):
                self.queue_result(store, 'agent.test.fusion.v1', 'agent.test.threat-results.v1',
                                  offset=offset)
            with store.db:
                store.db.execute('UPDATE outbox SET body=? WHERE output_id=?', (b'{', 'id-1'))
            producer = FakeProducer()
            asyncio.run(publish_pending(store, producer))
            self.assertEqual(len(producer.sent), 1)
            self.assertIn(('agent-message-id', b'id-2'), producer.sent[0][3])
            self.assertEqual(store.db.execute(
                'SELECT quarantine_reason FROM outbox WHERE output_id=?', ('id-1',)
            ).fetchone()[0], 'invalid outbox JSON body')

    def test_transport_failure_keeps_message_pending_for_retry(self):
        class FakeKafkaError(Exception):
            retriable = False

        class FakeKafkaTimeout(FakeKafkaError):
            pass

        class UnavailableProducer(FakeProducer):
            async def send_and_wait(self, *args, **kwargs):
                raise FakeKafkaTimeout('temporary broker failure')

        with closing(SQLiteStore(':memory:')) as store:
            self.queue_result(store, 'agent.test.fusion.v1', 'agent.test.threat-results.v1')
            routing = _default_shadow_routing()
            producer = FakeProducer()
            async def exercise():
                now = 5.0
                clock = SimpleNamespace(time=lambda: now)
                retry = await _flush_outbox(store, UnavailableProducer(), routing, clock, FakeKafkaError,
                                            0, timeout_error=FakeKafkaTimeout)
                self.assertEqual(store.pending_outbox()[0]['attempts'], 1)
                self.assertEqual(retry, 6.0)
                now = 5.5
                self.assertEqual(await _flush_outbox(store, producer, routing, clock, FakeKafkaError,
                                                     retry, timeout_error=FakeKafkaTimeout), retry)
                self.assertEqual(producer.sent, [])
                now = 6.0
                self.assertEqual(await _flush_outbox(store, producer, routing, clock, FakeKafkaError,
                                                     retry, timeout_error=FakeKafkaTimeout), 0)

            asyncio.run(exercise())
            self.assertEqual(len(producer.sent), 1)
            self.assertEqual(store.pending_outbox(), [])

    def assert_blocked_outbox(self, source, destination, *, state='PENDING', **options):
        with tempfile.TemporaryDirectory() as folder:
            store = SQLiteStore(Path(folder) / 'agent.db')
            try:
                self.queue_result(store, source, destination, **options)
                producer = FakeProducer()
                if state == 'PENDING':
                    with self.assertRaises(ValueError):
                        asyncio.run(publish_pending(store, producer))
                else:
                    asyncio.run(publish_pending(store, producer))
                self.assertEqual(producer.sent, [])
                stored = store.db.execute('SELECT state, attempts FROM outbox').fetchone()
                self.assertEqual(tuple(stored), (state, 0))
            finally:
                store.close()

    def test_unsafe_configuration_is_rejected_before_opening_runtime(self):
        kafka = ModuleType('aiokafka')
        kafka.AIOKafkaConsumer = kafka.AIOKafkaProducer = self.forbid_startup
        structs = ModuleType('aiokafka.structs')
        structs.OffsetAndMetadata = object
        unsafe = (
            {'AGENT_RESULT_TOPIC': 'threatResult'},
            {'AGENT_ERROR_TOPIC': 'alerts'},
            {'AGENT_FUSION_TOPIC': 'MultiSrcFusData'},
            {'AGENT_OPERATION_TOPIC': 'OperationalElements'},
            {'AGENT_GROUP': 'business-consumer'},
            {'AGENT_GROUP': 'agent-threat-shadow-v1'},
            {'AGENT_KAFKA_BOOTSTRAP': 'broker.example.test:9092'},
        )
        for override in unsafe:
            with self.subTest(override=override), patch.dict(
                'os.environ', {'AGENT_KAFKA_BOOTSTRAP': '127.0.0.1:9092', **override},
                clear=True,
            ), patch.dict(
                sys.modules, {'aiokafka': kafka, 'aiokafka.structs': structs},
            ), patch('threat_agent.kafka_app.build_runtime', side_effect=self.forbid_startup):
                with self.assertRaises(ValueError):
                    asyncio.run(serve())

    def test_broker_discovery_cannot_dial_another_address(self):
        class DiscoveringProducer:
            def __init__(self, **options):
                pass

            async def start(self):
                loop = asyncio.get_running_loop()
                await loop.create_connection(asyncio.Protocol, 'broker.example.test', 9092)

            async def stop(self):
                pass

        kafka = ModuleType('aiokafka')
        kafka.AIOKafkaProducer = DiscoveringProducer
        kafka.AIOKafkaConsumer = lambda *args, **kwargs: DiscoveringProducer()
        structs = ModuleType('aiokafka.structs')
        structs.OffsetAndMetadata = object
        errors = ModuleType('aiokafka.errors')
        errors.KafkaError = type('KafkaError', (Exception,), {})
        errors.KafkaTimeoutError = type('KafkaTimeoutError', (errors.KafkaError,), {})
        runtime = SimpleNamespace(close=lambda: None)
        async def run_discovery():
            loop = asyncio.get_running_loop()
            with patch.object(loop, 'create_connection', side_effect=self.forbid_startup):
                await serve()

        with patch.dict('os.environ', {'AGENT_KAFKA_BOOTSTRAP': '127.0.0.1:9092'},
                        clear=True), patch.dict(
            sys.modules, {'aiokafka': kafka, 'aiokafka.structs': structs, 'aiokafka.errors': errors},
        ), patch('threat_agent.kafka_app.build_runtime', return_value=runtime):
            with self.assertRaises(ValueError):
                asyncio.run(run_discovery())

    @staticmethod
    def forbid_startup(*args, **kwargs):
        raise AssertionError('invalid configuration was accepted before startup')


if __name__ == '__main__':
    unittest.main()
