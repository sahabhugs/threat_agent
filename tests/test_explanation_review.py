"""An auxiliary review may request review, never certify scores or override facts."""
import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from threat_agent.core import AssessmentService, MemoryStore
from test_workflow import FUSION, OPERATION, FixedModel


class ExplanationReviewIntegrationTest(unittest.TestCase):
    def service(self, **kwargs):
        service = AssessmentService(MemoryStore(), FixedModel(), **kwargs)
        service.accept_operation(OPERATION, FUSION['timestamp'] - 1000)
        return service

    def test_review_is_explicitly_disabled_by_default(self):
        result = self.service().assess(FUSION)
        self.assertEqual(result.get('auxiliary_review', {}).get('status'), 'DISABLED')
        self.assertEqual(result['status'], 'REQUIRES_REVIEW')
        self.assertIn('PROVISIONAL_SCORING', result['review_reasons'])
        self.assertEqual(result['conclusion_verification']['status'], 'UNVERIFIABLE')

    def reviewer(self, reply=None, failure=False):
        from threat_agent.explanation_review import LocalExplanationReviewer

        def post(url, body, timeout):
            if failure:
                raise OSError('unavailable')
            return {'choices': [{'message': {'content': json.dumps(reply)}}]}

        return LocalExplanationReviewer('http://127.0.0.1:8082/v1/chat/completions',
                                        'test-review-model', post=post)

    def negative_reply(self):
        return {'verdict': 'INSUFFICIENT_EVIDENCE', 'findings': [
            {'location': '/reasoning', 'category': 'UNSUPPORTED_INFERENCE',
             'evidence_refs': ['/fusion/speed']}]}

    def test_auxiliary_concern_requests_review_without_rewriting_facts_or_score(self):
        result = self.service(explanation_reviewer=self.reviewer(self.negative_reply())).assess(FUSION)
        self.assertEqual(result['status'], 'REQUIRES_REVIEW')
        self.assertEqual(result['error_code'], 'AUXILIARY_REVIEW_CONCERN')
        self.assertEqual(result['explanation_verification']['status'], 'SUPPORTED')
        self.assertEqual(result['risk_score'], 52)
        self.assertEqual(result['conclusion_verification']['status'], 'UNVERIFIABLE')
        self.assertIsNone(result['compatibility'])

    def test_auxiliary_support_is_not_a_certificate_for_the_conclusion(self):
        reviewer = self.reviewer({'verdict': 'SUPPORTED', 'findings': []})
        result = self.service(explanation_reviewer=reviewer).assess(FUSION)
        self.assertEqual(result['status'], 'REQUIRES_REVIEW')
        self.assertIn('PROVISIONAL_SCORING', result['review_reasons'])
        self.assertEqual(result['auxiliary_review']['status'], 'SUPPORTED')
        self.assertIs(result['auxiliary_review']['authoritative'], False)
        self.assertEqual(result['conclusion_verification']['status'], 'UNVERIFIABLE')

    def test_auxiliary_cannot_override_deterministic_conflict(self):
        service = self.service(explanation_reviewer=self.reviewer({'verdict': 'SUPPORTED', 'findings': []}))
        old = copy.deepcopy(FUSION)
        old['speed'] += 1
        service.store.add_target(old)
        result = service.assess(FUSION)
        self.assertEqual(result['error_code'], 'TEMPORAL_EVIDENCE_CONFLICT')
        self.assertEqual(result['auxiliary_review']['status'], 'SKIPPED')

    def test_enabled_but_unavailable_reviewer_does_not_silently_pass(self):
        result = self.service(explanation_reviewer=self.reviewer(failure=True)).assess(FUSION)
        self.assertEqual(result['error_code'], 'AUXILIARY_REVIEW_UNAVAILABLE')
        self.assertEqual(result['auxiliary_review']['status'], 'UNAVAILABLE')
        self.assertIn('AUXILIARY_REVIEW_UNAVAILABLE', result['uncertainties'])

    def test_prior_business_gate_does_not_invoke_auxiliary_review(self):
        fusion = dict(FUSION, blacklisted=True)
        result = self.service(explanation_reviewer=self.reviewer(failure=True)).assess(fusion)
        self.assertEqual(result['error_code'], 'WHITELIST_CONFLICT')
        self.assertEqual(result['auxiliary_review']['status'], 'SKIPPED')

    def test_invented_evidence_and_unknown_findings_are_rejected(self):
        bad = self.negative_reply()
        bad['findings'][0]['evidence_refs'] = ['/fusion/invented']
        for reply in (bad, {'verdict': 'SUPPORTED', 'findings': [], 'score': 1},
                      {'verdict': 'SUPPORTED', 'findings': self.negative_reply()['findings']}):
            result = self.service(explanation_reviewer=self.reviewer(reply)).assess(FUSION)
            self.assertEqual(result['auxiliary_review']['status'], 'INVALID_OUTPUT')
            self.assertEqual(result['status'], 'REQUIRES_REVIEW')

    def test_reviewer_transport_uses_an_evidence_review_prompt_without_scores(self):
        reviewer = self.reviewer({'verdict': 'SUPPORTED', 'findings': []})
        payloads = []

        def post(url, body, timeout):
            payloads.append(body)
            return {'choices': [{'message': {'content': '{"verdict":"SUPPORTED","findings":[]}'}}]}

        reviewer.post = post
        result = self.service(explanation_reviewer=reviewer).assess(FUSION)
        self.assertEqual(result['auxiliary_review']['status'], 'SUPPORTED')
        user_payload = json.loads(payloads[0]['messages'][1]['content'])
        self.assertNotIn('risk_score', user_payload['explanation'])
        self.assertNotIn('action_status', user_payload['evidence']['operation'])
        self.assertIn('verdict', payloads[0]['messages'][0]['content'])

    def test_reviewer_rejects_remote_endpoint(self):
        from threat_agent.explanation_review import LocalExplanationReviewer
        with self.assertRaises(ValueError):
            LocalExplanationReviewer('https://remote.example.test/v1/chat/completions', 'model')

    def test_reviewer_configuration_is_opt_in_and_rejects_invalid_endpoints_and_timeouts(self):
        from threat_agent.explanation_review import create_explanation_reviewer_from_env
        with patch.dict('os.environ', {}, clear=True):
            self.assertIsNone(create_explanation_reviewer_from_env())
        configured = {'AGENT_EXPLANATION_REVIEW_ENABLED': 'true',
                      'AGENT_EXPLANATION_REVIEW_MODEL_ID': 'review-model',
                      'AGENT_EXPLANATION_REVIEW_URL': 'http://127.0.0.1:8082/v1/chat/completions'}
        with patch.dict('os.environ', configured, clear=True):
            self.assertIsNotNone(create_explanation_reviewer_from_env())
        for override in [
            {'AGENT_EXPLANATION_REVIEW_ENABLED': 'maybe'},
            {'AGENT_EXPLANATION_REVIEW_URL': 'http://remote.example.test/v1/chat/completions'},
            {'AGENT_EXPLANATION_REVIEW_TIMEOUT': 'nan'},
            {'AGENT_EXPLANATION_REVIEW_TIMEOUT': '121'},
            {'AGENT_EXPLANATION_REVIEW_MODEL_ID': ''},
        ]:
            with patch.dict('os.environ', dict(configured, **override), clear=True):
                with self.assertRaises(ValueError):
                    create_explanation_reviewer_from_env()

    def test_review_cannot_invent_text_locations_or_smuggle_free_text(self):
        for location, category in [('/key_factors/99/statement', 'UNSUPPORTED_INFERENCE'),
                                    ('/reasoning', '任意未经核验文字')]:
            reply = {'verdict': 'UNVERIFIABLE', 'findings': [
                {'location': location, 'category': category, 'evidence_refs': []}]}
            result = self.service(explanation_reviewer=self.reviewer(reply)).assess(FUSION)
            self.assertEqual(result['auxiliary_review']['status'], 'INVALID_OUTPUT')
            self.assertNotIn('任意未经核验文字', str(result))


if __name__ == '__main__':
    unittest.main()
