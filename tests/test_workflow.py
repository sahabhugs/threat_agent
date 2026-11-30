import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from threat_agent.core import AssessmentService, MemoryStore, ValidationError
from threat_agent.model import ModelError


ROOT = Path(__file__).resolve().parents[2]
FUSION = json.loads((ROOT / 'docs/接口示例/多源数据融合威胁评估请求示例.json').read_text(encoding='utf-8'))
OPERATION = json.loads((ROOT / 'docs/接口示例/作战要素请求示例.json').read_text(encoding='utf-8'))


class FixedModel:
    def assess(self, evidence):
        self.evidence = evidence
        if 'observation_counts' in evidence:
            return {'observation_count': sum(evidence['observation_counts'])}
        return {'level': 3, 'risk_score': 52, 'confidence': .6,
                'reasoning': '目标接近防护区', 'key_factors': [
                    {'statement': '融合速度已记录', 'refs': ['/fusion/speed'],
                     'claim': {'kind': 'numeric_equals', 'value': evidence['fusion']['speed']}}],
                'uncertainties': []}


class WorkflowTest(unittest.TestCase):
    def test_complete_input_and_evidence(self):
        model = FixedModel()
        service = AssessmentService(MemoryStore(), model)
        service.accept_operation(OPERATION, 1_791_943_199_000)
        result = service.assess(FUSION)
        self.assertEqual(result['status'], 'ASSESSED')
        self.assertIs(result.get('human_review_required'), True)
        self.assertEqual(result['level'], 3)
        self.assertEqual(result['compatibility']['threatAssessment'][0]['score'], 52)
        self.assertTrue(model.evidence['fusion']['sourceOpticTargets'][0]['thumbnail_jpeg']['sha256'])
        self.assertNotIn(FUSION['sourceOpticTargets'][0]['thumbnail_jpeg'], json.dumps(model.evidence))

    def test_model_cannot_invent_evidence(self):
        class BadModel(FixedModel):
            def assess(self, evidence):
                answer = super().assess(evidence)
                answer['key_factors'][0]['refs'] = ['/fusion/nonexistent']
                return answer
        service = AssessmentService(MemoryStore(), BadModel())
        service.accept_operation(OPERATION, 1_791_943_199_000)
        self.assertEqual(service.assess(FUSION)['status'], 'REQUIRES_REVIEW')

    def test_missing_operation_is_insufficient(self):
        self.assertEqual(AssessmentService(MemoryStore(), FixedModel()).assess(FUSION)['status'], 'INSUFFICIENT_DATA')

    def test_whitelist_is_evidence_not_override(self):
        service = AssessmentService(MemoryStore(), FixedModel())
        service.accept_operation(OPERATION, 1_791_943_199_000)
        fusion = dict(FUSION, blacklisted=True)
        result = service.assess(fusion)
        self.assertEqual(result['level'], 3)
        self.assertEqual(result['error_code'], 'WHITELIST_CONFLICT')

    def test_whitelist_conflict_requires_review(self):
        service = AssessmentService(MemoryStore(), FixedModel())
        service.accept_operation(OPERATION, 1_791_943_199_000)
        result = service.assess(dict(FUSION, blacklisted=True))
        self.assertEqual(result['status'], 'REQUIRES_REVIEW')
        self.assertIsNone(result['compatibility'])

    def test_unknown_field_rejected(self):
        service = AssessmentService(MemoryStore(), FixedModel())
        with self.assertRaises(ValidationError):
            service.assess(dict(FUSION, surprise='x'))

    def test_aircraft_type_accepts_text_null_and_omission(self):
        cases = (dict(FUSION, aircraft_type='multirotor'),
                 dict(FUSION, aircraft_type=None),
                 {key: value for key, value in FUSION.items()
                  if key != 'aircraft_type'})
        for fusion in cases:
            model = FixedModel()
            service = AssessmentService(MemoryStore(), model)
            service.accept_operation(OPERATION, 1_791_943_199_000)
            self.assertIn(service.assess(fusion)['status'],
                          ('ASSESSED', 'REQUIRES_REVIEW'))
            self.assertEqual(model.evidence['fusion'].get('aircraft_type'),
                             fusion.get('aircraft_type'))

    def test_aircraft_type_rejects_non_text_value(self):
        service = AssessmentService(MemoryStore(), FixedModel())
        with self.assertRaisesRegex(ValidationError, 'aircraft_type'):
            service.assess(dict(FUSION, aircraft_type=17))

    def test_model_failure_has_explicit_status(self):
        class BrokenModel:
            def assess(self, evidence):
                raise ModelError('unavailable')
        service = AssessmentService(MemoryStore(), BrokenModel())
        service.accept_operation(OPERATION, 1_791_943_199_000)
        self.assertEqual(service.assess(FUSION)['status'], 'FAILED')

    def test_missing_required_radar_field_rejected(self):
        fusion = json.loads(json.dumps(FUSION))
        del fusion['sourceRadarTargets'][0]['radial_speed_m_s']
        with self.assertRaises(ValidationError):
            AssessmentService(MemoryStore(), FixedModel()).assess(fusion)

    def test_action_status_is_retained_locally_without_exposing_a_digest(self):
        model = FixedModel()
        store = MemoryStore()
        service = AssessmentService(store, model)
        service.accept_operation(OPERATION, 1_791_943_199_000)
        result = service.assess(FUSION)
        self.assertNotIn('action_status', model.evidence['operation'])
        self.assertEqual(store.operation_at(FUSION['timestamp'])['action_status'],
                         OPERATION['action_status'])
        self.assertNotIn('action_status_sha256', result)
        self.assertEqual(model.evidence['assessment_scope']['excluded_fields'],
                         ['/operation/action_status'])

    def test_public_snapshot_digest_is_independent_of_action_status(self):
        changed = json.loads(json.dumps(OPERATION))
        changed['action_status'][0]['Status_1'] ^= 1
        outputs = []
        for operation in (OPERATION, changed):
            service = AssessmentService(MemoryStore(), FixedModel())
            service.accept_operation(operation, 1_791_943_199_000)
            outputs.append(service.assess(FUSION)['snapshot_sha256'])
        self.assertEqual(outputs[0], outputs[1])

    def test_invalid_blob_is_rejected_before_history_write(self):
        store = MemoryStore()
        service = AssessmentService(store, FixedModel())
        service.accept_operation(OPERATION, 1_791_943_199_000)
        fusion = json.loads(json.dumps(FUSION))
        fusion['sourceRadarTargets'][0]['raw_payload'] = 'not-base64!'
        with self.assertRaises(ValidationError):
            service.assess(fusion)
        self.assertEqual(store.history, {})

    def test_same_time_different_plans_require_review(self):
        store = MemoryStore()
        service = AssessmentService(store, FixedModel())
        effective = FUSION['timestamp'] - 1000
        service.accept_operation(OPERATION, effective)
        other = json.loads(json.dumps(OPERATION))
        other['plan_id'] = 'other-plan'
        service.accept_operation(other, effective)
        result = service.assess(FUSION)
        self.assertEqual(result['status'], 'REQUIRES_REVIEW')
        self.assertEqual(result['error_code'], 'AMBIGUOUS_OPERATION')

    def test_quality_enum_must_be_integer(self):
        fusion = json.loads(json.dumps(FUSION))
        fusion['sourceRadarTargets'][0]['quality_meta']['trust_level'] = '2'
        with self.assertRaises(ValidationError):
            AssessmentService(MemoryStore(), FixedModel()).assess(fusion)

    def test_optional_kinematics_can_be_missing_but_requires_review(self):
        class SparseModel:
            def assess(self, evidence):
                self.evidence = evidence
                return {'level': 4, 'risk_score': 20, 'confidence': .5,
                        'reasoning': 'evidence is sparse', 'key_factors': [
                            {'statement': 'target is identified', 'refs': ['/fusion/target_id']}],
                        'uncertainties': ['kinematics missing']}
        optional = ('sendTime', 'speed', 'heading', 'altitudeM', 'latitude', 'longitude',
                    'horizontalRangeM', 'distanceToDeviceM', 'confidence', 'target_type')
        fusion = {key: value for key, value in FUSION.items() if key not in optional}
        model = SparseModel()
        service = AssessmentService(MemoryStore(), model)
        service.accept_operation(OPERATION, 1_791_943_199_000)
        result = service.assess(fusion)
        self.assertEqual(result['status'], 'REQUIRES_REVIEW')
        self.assertEqual(result['error_code'], 'MISSING_KINEMATICS')
        self.assertFalse(model.evidence['derived_features']['geometry_available'])

    def test_null_optional_kinematics_also_degrades_without_processing_error(self):
        class SparseModel:
            def assess(self, evidence):
                return {'level': 4, 'risk_score': 20, 'confidence': .5,
                        'reasoning': 'evidence is sparse', 'key_factors': [
                            {'statement': 'target is identified', 'refs': ['/fusion/target_id']}],
                        'uncertainties': ['kinematics null']}
        fusion = json.loads(json.dumps(FUSION))
        for field in ('speed', 'heading', 'altitudeM', 'latitude', 'longitude',
                      'horizontalRangeM', 'distanceToDeviceM', 'confidence'):
            fusion[field] = None
        service = AssessmentService(MemoryStore(), SparseModel())
        service.accept_operation(OPERATION, 1_791_943_199_000)
        result = service.assess(fusion)
        self.assertEqual(result['status'], 'REQUIRES_REVIEW')
        self.assertEqual(result['error_code'], 'MISSING_KINEMATICS')

    def test_model_text_fields_have_type_and_size_limits(self):
        class BadTextModel(FixedModel):
            def assess(self, evidence):
                answer = super().assess(evidence)
                answer['uncertainties'] = 'not-an-array'
                return answer
        service = AssessmentService(MemoryStore(), BadTextModel())
        service.accept_operation(OPERATION, 1_791_943_199_000)
        self.assertEqual(service.assess(FUSION)['error_code'], 'INVALID_MODEL_OUTPUT')

    def test_legacy_array_factor_is_normalized_but_not_semantically_verified(self):
        class ArrayFactorModel(FixedModel):
            def assess(self, evidence):
                answer = super().assess(evidence)
                answer['key_factors'] = [['speed observed', '/fusion/speed']]
                return answer
        service = AssessmentService(MemoryStore(), ArrayFactorModel())
        service.accept_operation(OPERATION, 1_791_943_199_000)
        result = service.assess(FUSION)
        self.assertEqual(result['status'], 'REQUIRES_REVIEW')
        self.assertEqual(result['error_code'], 'EXPLANATION_NOT_VERIFIED')
        self.assertEqual(result['key_factors'], [])
        self.assertEqual(result['explanation_verification']['checks'][0]['reason_code'],
                         'UNSUPPORTED_CLAIM')

    def test_percent_confidence_from_small_model_is_audited_and_normalized(self):
        class PercentModel(FixedModel):
            def assess(self, evidence):
                answer = super().assess(evidence)
                answer['confidence'] = 85
                return answer
        service = AssessmentService(MemoryStore(), PercentModel())
        service.accept_operation(OPERATION, 1_791_943_199_000)
        result = service.assess(FUSION)
        self.assertEqual(result['confidence'], .85)
        self.assertEqual(result['model_output_normalizations'],
                         ['confidence_percent_to_fraction'])


if __name__ == '__main__':
    unittest.main()
