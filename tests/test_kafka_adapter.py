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

from threat_agent.kafka_app import publish_pending, serve
from threat_agent.storage import SQLiteStore


class FakeProducer:
    def __init__(self):
        self.sent = []

    async def send_and_wait(self, topic, body, key=None, headers=None):
        self.sent.append((topic, body, key, headers))


class KafkaAdapterTest(unittest.TestCase):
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
                                   review_required=False)

    def test_waiting_for_first_send_does_not_publish_a_later_expired_item(self):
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
            self.assertEqual(len(producer.sent), 1)

    def assert_blocked_outbox(self, source, destination, **options):
        with tempfile.TemporaryDirectory() as folder:
            store = SQLiteStore(Path(folder) / 'agent.db')
            try:
                self.queue_result(store, source, destination, **options)
                producer = FakeProducer()
                with self.assertRaises(ValueError):
                    asyncio.run(publish_pending(store, producer))
                self.assertEqual(producer.sent, [])
                self.assertEqual(len(store.pending_outbox()), 1)
                self.assertEqual(store.pending_outbox()[0]['attempts'], 0)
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
        runtime = SimpleNamespace(close=lambda: None)
        async def run_discovery():
            loop = asyncio.get_running_loop()
            with patch.object(loop, 'create_connection', side_effect=self.forbid_startup):
                await serve()

        with patch.dict('os.environ', {'AGENT_KAFKA_BOOTSTRAP': '127.0.0.1:9092'},
                        clear=True), patch.dict(
            sys.modules, {'aiokafka': kafka, 'aiokafka.structs': structs},
        ), patch('threat_agent.kafka_app.build_runtime', return_value=runtime):
            with self.assertRaises(ValueError):
                asyncio.run(run_discovery())

    @staticmethod
    def forbid_startup(*args, **kwargs):
        raise AssertionError('invalid configuration was accepted before startup')


if __name__ == '__main__':
    unittest.main()
