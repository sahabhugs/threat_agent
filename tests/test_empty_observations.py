import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from threat_agent.core import AssessmentService, MemoryStore
from threat_agent.sandbox import fixture_document


class EmptyObservationsTest(unittest.TestCase):
    def assess(self, response):
        model = Mock()
        model.assess.return_value = response
        service = AssessmentService(MemoryStore(), model)
        service.accept_operation(fixture_document('operation'), 1)
        result = service.assess(fixture_document('fusion'), event_ms=2)
        model.assess.assert_called_once_with({'observation_counts': [0, 0, 0, 0]})
        self.assertTrue(result['human_review_required'])
        self.assertNotIn('risk_score', result)
        self.assertNotIn('level', result)
        return result

    def test_empty_fixture_uses_real_backend_for_a_count_only(self):
        self.assertEqual(self.assess({'observation_count': 0})['error_code'], 'NO_SENSOR_EVIDENCE')

    def test_wrong_count_or_unsolicited_claim_is_rejected(self):
        for value in ({'observation_count': 1}, {'observation_count': False},
                      {'observation_count': 0, 'refs': ['/made-up']}):
            with self.subTest(value=value):
                self.assertEqual(self.assess(value)['error_code'], 'INVALID_MODEL_OUTPUT')
