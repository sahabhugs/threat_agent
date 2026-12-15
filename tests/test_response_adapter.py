import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from threat_agent.response_adapter import (
    UnpublishableAssessment, build_threat_result, validate_threat_result,
)


class ThreatResultAdapterTest(unittest.TestCase):
    def setUp(self):
        self.fusion = {
            'target_id': 'T-1', 'target_type': 2, 'aircraft_type': 'M-1',
            'blacklisted': False, 'reportingStation': 'S-1',
            'sourceRadarTargets': [], 'sourceOpticTargets': [],
            'sourceRadioSignalEntitys': [], 'sourceRadioPhotoTargetEntitys': [],
            'fusionId': 'F-1', 'timestamp': 1000, 'sendTime': 1010,
            'speed': 12.0, 'heading': 90.0, 'altitudeM': 30.0,
            'latitude': 30.1, 'longitude': 114.1,
            'horizontalRangeM': 400.0, 'distanceToDeviceM': 401.0,
            'confidence': 0.91,
        }

    def test_review_candidate_becomes_exact_section_613_shape(self):
        result = {
            'status': 'REQUIRES_REVIEW', 'level': 2, 'risk_score': 75.25,
            'confidence': 0.82, 'reasoning': '目标接近核心防护区',
        }

        output = build_threat_result(self.fusion, result, send_time_ms=2000)

        expected_fusion = dict(self.fusion, sendTime=2000)
        self.assertEqual(
            {key: output[key] for key in expected_fusion}, expected_fusion,
        )
        self.assertEqual(output['threatAssessment'], [{
            'level': '2',
            'threat_type': '2',
            'score': 75.25,
            'assess_reasoning': '目标接近核心防护区',
            'AI_confidence': 82.0,
        }])
        self.assertNotIn('status', output)
        self.assertNotIn('message_id', output)
        self.assertNotIn('indicator_scores', output['threatAssessment'][0])
        self.assertNotIn('matched_rules', output['threatAssessment'][0])
        self.assertNotIn('rule_confidence', output['threatAssessment'][0])

    def test_non_candidate_status_cannot_fabricate_required_fields(self):
        for result in (
            {'status': 'FAILED', 'error_code': 'MODEL_UNAVAILABLE'},
            {'status': 'INSUFFICIENT_DATA', 'missing_fields': ['fusion.speed']},
            {'status': 'REQUIRES_REVIEW', 'level': 2, 'risk_score': 75.25,
             'confidence': 0.82, 'reasoning': ''},
        ):
            with self.subTest(result=result), self.assertRaises(UnpublishableAssessment):
                build_threat_result(self.fusion, result, send_time_ms=2000)

    def test_optional_confidence_may_be_omitted(self):
        output = build_threat_result(
            self.fusion,
            {
                'status': 'ASSESSED', 'level': 3, 'risk_score': 51,
                'reasoning': '必填字段完整',
            },
            send_time_ms=2000,
        )

        self.assertNotIn('AI_confidence', output['threatAssessment'][0])

    def test_adapter_does_not_mutate_consumed_fusion(self):
        before = dict(self.fusion)
        result = {
            'status': 'ASSESSED', 'level': 3, 'risk_score': 51,
            'confidence': .6, 'reasoning': '证据完整',
        }

        build_threat_result(self.fusion, result, send_time_ms=2000)

        self.assertEqual(self.fusion, before)

    def test_validator_rejects_private_agent_envelope_fields(self):
        document = build_threat_result(
            self.fusion,
            {
                'status': 'ASSESSED', 'level': 3, 'risk_score': 51,
                'confidence': .6, 'reasoning': '证据完整',
            },
            send_time_ms=2000,
        )

        for private_field in ('message_id', 'status', 'agent', 'audit'):
            with self.subTest(private_field=private_field):
                invalid = dict(document, **{private_field: 'private'})
                with self.assertRaises(UnpublishableAssessment):
                    validate_threat_result(invalid)

    def test_validator_rejects_unsupported_assessment_fields_and_bad_send_time(self):
        document = build_threat_result(
            self.fusion,
            {
                'status': 'ASSESSED', 'level': 3, 'risk_score': 51,
                'reasoning': '证据完整',
            },
            send_time_ms=2000,
        )
        for field in ('indicator_scores', 'rule_confidence', 'matched_rules', 'status'):
            with self.subTest(field=field):
                invalid = dict(document)
                invalid['threatAssessment'] = [dict(document['threatAssessment'][0],
                                                    **{field: []})]
                with self.assertRaises(UnpublishableAssessment):
                    validate_threat_result(invalid)
        with self.assertRaises(UnpublishableAssessment):
            validate_threat_result(dict(document, sendTime=-1))


if __name__ == '__main__':
    unittest.main()
