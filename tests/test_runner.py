import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from threat_agent.runner import ShadowRunner
from test_workflow import FUSION, OPERATION, FixedModel
from threat_agent.core import AssessmentService, MemoryStore


class RunnerTest(unittest.TestCase):
    def test_runner_rejects_non_sandbox_result_topic(self):
        service = AssessmentService(MemoryStore(), FixedModel())
        with self.assertRaises(ValueError):
            ShadowRunner(service, lambda *args: None, result_topic='threatResult')

    def test_shadow_result_contains_native_and_compatibility(self):
        sent = []
        service = AssessmentService(MemoryStore(), FixedModel())
        runner = ShadowRunner(service, lambda topic, key, body: sent.append((topic, key, body)))
        runner.operation(OPERATION, 1_791_943_199_000)
        runner.fusion(FUSION)
        self.assertEqual(sent[0][0], 'agent.test.threat-results.v1')
        self.assertEqual(sent[0][1], b'STATION-01:T-20261014-001')
        self.assertEqual(json.loads(sent[0][2])['agent']['level'], 3)

    def test_duplicate_fusion_does_not_publish_twice(self):
        sent = []
        runner = ShadowRunner(AssessmentService(MemoryStore(), FixedModel()), lambda *args: sent.append(args))
        runner.operation(OPERATION, 1_791_943_199_000)
        runner.fusion(FUSION)
        runner.fusion(FUSION)
        self.assertEqual(len(sent), 1)
