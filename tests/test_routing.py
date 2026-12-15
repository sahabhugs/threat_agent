import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from threat_agent.routing import broker_connection_allowed, kafka_routing_from_env


def kafka_routing_from_values_for_test(mode, bootstrap, hosts, fixtures_only):
    environment = {
        'AGENT_PUBLISH_MODE': mode,
        'AGENT_FIXTURES_ONLY': 'true' if fixtures_only else 'false',
        'AGENT_KAFKA_BOOTSTRAP': bootstrap,
        'AGENT_KAFKA_ALLOWED_HOSTS': ','.join(sorted(hosts)),
    }
    with patch.dict(os.environ, environment, clear=True):
        return kafka_routing_from_env()


class KafkaRoutingTest(unittest.TestCase):
    def test_broker_metadata_connection_must_stay_in_mode_boundary(self):
        business = kafka_routing_from_values_for_test(
            'business', 'kafka01:9092', {'kafka01'}, fixtures_only=False,
        )
        shadow = kafka_routing_from_values_for_test(
            'shadow', '127.0.0.1:19092', {'127.0.0.1'}, fixtures_only=True,
        )

        self.assertTrue(broker_connection_allowed(business, 'kafka01', 9093))
        self.assertFalse(broker_connection_allowed(business, 'kafka02', 9092))
        self.assertFalse(broker_connection_allowed(business, 'kafka01', 9092, sock=object()))
        self.assertTrue(broker_connection_allowed(shadow, '127.0.0.1', 19092))
        self.assertFalse(broker_connection_allowed(shadow, '127.0.0.1', 9092))

    def test_shadow_mode_keeps_fixed_sandbox_boundary(self):
        with patch.dict(os.environ, {
            'AGENT_KAFKA_BOOTSTRAP': '127.0.0.1:9092',
        }, clear=True):
            routing = kafka_routing_from_env()

        self.assertEqual(routing.publish_mode, 'shadow')
        self.assertEqual(routing.input_topics, {
            'fusion': 'agent.test.fusion.v1',
            'operation': 'agent.test.operations.v1',
        })
        self.assertEqual(routing.result_topic, 'agent.test.threat-results.v1')
        self.assertEqual(routing.allowed_hosts, frozenset({'127.0.0.1'}))

    def test_business_mode_uses_documented_topics_and_allowlisted_brokers(self):
        with patch.dict(os.environ, {
            'AGENT_PUBLISH_MODE': 'business',
            'AGENT_FIXTURES_ONLY': 'false',
            'AGENT_KAFKA_BOOTSTRAP': 'kafka01:9092,kafka02:9092',
            'AGENT_KAFKA_ALLOWED_HOSTS': 'kafka01,kafka02',
        }, clear=True):
            routing = kafka_routing_from_env()

        self.assertEqual(routing.publish_mode, 'business')
        self.assertEqual(routing.input_topics, {
            'fusion': 'MultiSrcFusData', 'operation': 'OperationalElements',
        })
        self.assertEqual(routing.result_topic, 'threatResult')
        self.assertEqual(routing.error_topic, 'agent.threat.errors.v1')
        self.assertEqual(routing.group_id, 'counteruav-agent-threat-v1')
        self.assertEqual(routing.allowed_hosts, frozenset({'kafka01', 'kafka02'}))

    def test_business_mode_rejects_fixture_boundary_or_unlisted_broker(self):
        cases = (
            {
                'AGENT_PUBLISH_MODE': 'business',
                'AGENT_FIXTURES_ONLY': 'true',
                'AGENT_KAFKA_BOOTSTRAP': 'kafka01:9092',
                'AGENT_KAFKA_ALLOWED_HOSTS': 'kafka01',
            },
            {
                'AGENT_PUBLISH_MODE': 'business',
                'AGENT_FIXTURES_ONLY': 'false',
                'AGENT_KAFKA_BOOTSTRAP': 'kafka02:9092',
                'AGENT_KAFKA_ALLOWED_HOSTS': 'kafka01',
            },
        )
        for environment in cases:
            with self.subTest(environment=environment), patch.dict(
                os.environ, environment, clear=True,
            ), self.assertRaises(ValueError):
                kafka_routing_from_env()


if __name__ == '__main__':
    unittest.main()
