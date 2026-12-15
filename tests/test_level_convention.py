"""Public threat levels use the confirmed 1-critical, 5-normal encoding."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from threat_agent.core import AssessmentService, MemoryStore
from test_workflow import FUSION, OPERATION, FixedModel


class LevelConventionTest(unittest.TestCase):
    def assess(self, level, whitelisted=False):
        class CandidateModel(FixedModel):
            def assess(self, evidence):
                reply = super().assess(evidence)
                reply['level'] = level
                return reply

        model = CandidateModel()
        service = AssessmentService(MemoryStore(), model)
        service.accept_operation(OPERATION, FUSION['timestamp'] - 1000)
        result = service.assess(dict(FUSION, blacklisted=whitelisted))
        return result, model.evidence

    def test_level_five_is_normal_for_whitelist_consistency(self):
        result, _ = self.assess(5, whitelisted=True)
        self.assertEqual(result['status'], 'REQUIRES_REVIEW')
        self.assertIn('PROVISIONAL_SCORING', result['review_reasons'])
        self.assertNotIn('WHITELIST_CONFLICT', result['review_reasons'])

    def test_level_one_is_not_treated_as_normal(self):
        result, _ = self.assess(1, whitelisted=True)
        self.assertEqual(result.get('error_code'), 'WHITELIST_CONFLICT')
        self.assertIsNone(result['compatibility'])

    def test_model_context_and_result_identify_the_external_level_convention(self):
        result, evidence = self.assess(3)
        self.assertEqual(evidence['assessment_scope']['level_semantics'], {
            '1': '超严重威胁', '2': '严重威胁', '3': '中等威胁',
            '4': '轻微威胁', '5': '正常'})
        self.assertEqual(result.get('level_convention'), 'external-6.1.3-threat-level-v1')
        self.assertEqual(result['level'], 3)
        self.assertEqual(result['risk_score'], 52)
        self.assertEqual(result['conclusion_verification']['status'], 'UNVERIFIABLE')


if __name__ == '__main__':
    unittest.main()
