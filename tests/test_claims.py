"""Behavioral checks: a valid pointer must not make a false explanation pass."""
import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from threat_agent.core import AssessmentService, MemoryStore
from threat_agent.claims import ClaimVerifier
from test_workflow import FUSION, OPERATION


class ExplanationIntegrationTest(unittest.TestCase):
    def assess(self, claim=None, statement='不应直接展示的自由文本', reasoning='未经核验的整体结论',
               fusion=None, history=(), factors=None):
        factor = {'statement': statement, 'refs': ['/fusion/speed']}
        if claim is not None:
            factor['claim'] = claim

        class CandidateModel:
            def assess(self, evidence):
                return {'level': 3, 'risk_score': 52, 'confidence': .6,
                        'reasoning': reasoning,
                        'key_factors': [factor] if factors is None else factors,
                        'uncertainties': ['未经核验的补充判断']}

        fusion = copy.deepcopy(FUSION if fusion is None else fusion)
        store = MemoryStore()
        for row in history:
            store.add_target(row)
        service = AssessmentService(store, CandidateModel())
        service.accept_operation(OPERATION, FUSION['timestamp'] - 1000)
        return service.assess(fusion)

    def test_empty_references_are_skipped_while_other_factors_are_checked(self):
        fusion = dict(FUSION, confidence=None, aircraft_type=' ', sourceOpticTargets=[])
        empty_refs = ['/fusion/confidence', '/fusion/aircraft_type', '/fusion/sourceOpticTargets']
        factors = [
            {'statement': 'unused', 'refs': [ref],
             'claim': {'kind': 'numeric_equals', 'value': 0}}
            for ref in empty_refs
        ]
        factors.append({'statement': 'usable', 'refs': ['/fusion/speed'],
                        'claim': {'kind': 'numeric_equals', 'value': FUSION['speed']}})

        result = self.assess(fusion=fusion, factors=factors)

        self.assertEqual(result['status'], 'REQUIRES_REVIEW')
        self.assertIn('PROVISIONAL_SCORING', result['review_reasons'])
        self.assertIs(result['human_review_required'], True)
        self.assertEqual([f['refs'] for f in result['key_factors']], [['/fusion/speed']])
        checks = result['explanation_verification']['checks']
        self.assertEqual([c['status'] for c in checks], ['SKIPPED'] * 3 + ['SUPPORTED'])
        self.assertEqual([c['skipped_refs'] for c in checks[:3]], [[ref] for ref in empty_refs])

    def test_empty_reference_does_not_hide_a_contradiction_on_remaining_field(self):
        for reported, expected in ((0, 'SUPPORTED'), (10, 'CONTRADICTED')):
            with self.subTest(reported=reported):
                fusion = dict(FUSION, altitudeM=None, confidence=0)
                factors = [{'statement': 'mixed', 'refs': ['/fusion/altitudeM', '/fusion/confidence'],
                            'claim': {'kind': 'numeric_equals', 'value': reported}}]

                result = self.assess(fusion=fusion, factors=factors)

                check = result['explanation_verification']['checks'][0]
                self.assertEqual(check['status'], expected)
                self.assertEqual(check['refs'], ['/fusion/confidence'])
                self.assertEqual(check['skipped_refs'], ['/fusion/altitudeM'])

    def test_all_empty_references_return_candidate_without_verifying_it(self):
        fusion = dict(FUSION, confidence=None)
        factors = [{'statement': 'empty', 'refs': ['/fusion/confidence'],
                    'claim': {'kind': 'numeric_equals', 'value': 0}}]
        result = self.assess(fusion=fusion, factors=factors)

        self.assertEqual(result['status'], 'REQUIRES_REVIEW')
        self.assertEqual(result['level'], 3)
        self.assertIsNone(result['compatibility'])
        self.assertEqual(result['key_factors'], [])
        self.assertEqual(result['explanation_verification']['checks'][0]['status'], 'SKIPPED')

    def test_missing_pointer_is_invalid_even_with_an_empty_reference(self):
        fusion = dict(FUSION, confidence=None)
        factors = [{'statement': 'invalid', 'refs': ['/fusion/confidence', '/fusion/nonexistent'],
                    'claim': {'kind': 'numeric_equals', 'value': 0}}]
        result = self.assess(fusion=fusion, factors=factors)
        self.assertEqual(result['error_code'], 'INVALID_MODEL_OUTPUT')

    def test_existing_pointer_without_controlled_claim_requires_review(self):
        result = self.assess()
        self.assertEqual(result.get('error_code'), 'EXPLANATION_NOT_VERIFIED')
        self.assertIsNone(result['compatibility'])

    def test_false_numeric_claim_is_contradicted(self):
        result = self.assess({'kind': 'numeric_equals', 'value': -123})
        self.assertEqual(result.get('error_code'), 'EXPLANATION_NOT_VERIFIED')
        self.assertEqual(result['explanation_verification']['checks'][0]['status'],
                         'CONTRADICTED')
        self.assertEqual(result['key_factors'], [])

    def test_supported_numeric_claim_does_not_publish_free_text(self):
        result = self.assess({'kind': 'numeric_equals', 'value': FUSION['speed']})
        self.assertEqual(result['status'], 'REQUIRES_REVIEW')
        self.assertIn('PROVISIONAL_SCORING', result['review_reasons'])
        self.assertEqual(result['explanation_verification']['status'], 'SUPPORTED')
        self.assertEqual(result['conclusion_verification']['status'], 'UNVERIFIABLE')
        self.assertNotIn('未经核验的整体结论', str(result))
        self.assertNotIn('不应直接展示的自由文本', str(result))
        self.assertNotIn('未经核验的补充判断', str(result))
        self.assertIsNone(result['compatibility'])
        text = result['reasoning']
        self.assertIn(str(FUSION['speed']), text)

    def test_model_cannot_supply_its_own_high_threshold(self):
        result = self.assess({'kind': 'above_upper_fence', 'profile_id': 'invented',
                              'threshold': 0})
        self.assertEqual(result.get('error_code'), 'EXPLANATION_NOT_VERIFIED')

    def test_omitted_same_time_conflict_blocks_an_otherwise_correct_numeric_claim(self):
        old = copy.deepcopy(FUSION)
        old['speed'] += 1
        result = self.assess({'kind': 'numeric_equals', 'value': FUSION['speed']}, history=[old])
        self.assertEqual(result.get('error_code'), 'TEMPORAL_EVIDENCE_CONFLICT')
        self.assertEqual(result['explanation_verification']['evidence_checks'][0]['status'],
                         'CONFLICTING_EVIDENCE')
        self.assertIn('INPUT_DUPLICATE_VALUE_CONFLICT', result['uncertainties'])
        self.assertIn('冲突', result['reasoning'])

    def test_omitted_duplicate_sensor_observation_conflict_is_reported(self):
        fusion = copy.deepcopy(FUSION)
        duplicate = copy.deepcopy(fusion['sourceRadarTargets'][0])
        duplicate['radial_speed_m_s'] += 1
        fusion['sourceRadarTargets'].append(duplicate)
        result = self.assess({'kind': 'numeric_equals', 'value': FUSION['speed']}, fusion=fusion)
        self.assertEqual(result.get('error_code'), 'EXPLANATION_NOT_VERIFIED')
        report = result['explanation_verification']['evidence_checks']
        self.assertTrue(any(check['reason_code'] == 'SOURCE_DUPLICATE_VALUE_CONFLICT'
                            for check in report))

    def test_numeric_sensor_object_id_cannot_hide_duplicate_conflict(self):
        fusion = copy.deepcopy(FUSION)
        fusion['sourceRadarTargets'][0]['target_id'] = 123
        duplicate = copy.deepcopy(fusion['sourceRadarTargets'][0])
        duplicate['radial_speed_m_s'] += 1
        fusion['sourceRadarTargets'].append(duplicate)
        result = self.assess({'kind': 'numeric_equals', 'value': FUSION['speed']}, fusion=fusion)
        self.assertEqual(result.get('error_code'), 'EXPLANATION_NOT_VERIFIED')

    def test_unusable_sensor_identity_is_disclosed_instead_of_skipping_audit(self):
        fusion = copy.deepcopy(FUSION)
        fusion['sourceRadarTargets'][0]['target_id'] = {'unknown': 'identity'}
        result = self.assess({'kind': 'numeric_equals', 'value': FUSION['speed']}, fusion=fusion)
        self.assertEqual(result.get('error_code'), 'EXPLANATION_NOT_VERIFIED')

    def test_unit_in_free_text_cannot_override_the_verified_unit(self):
        result = self.assess({'kind': 'numeric_equals', 'value': FUSION['speed']},
                             statement='速度为999 km/h', reasoning='单位为km/h')
        self.assertEqual(result['status'], 'REQUIRES_REVIEW')
        self.assertIn('PROVISIONAL_SCORING', result['review_reasons'])
        self.assertNotIn('km/h', result['reasoning'])
        self.assertIn('m/s', result['reasoning'])

    def test_claim_cannot_override_the_contract_unit(self):
        result = self.assess({'kind': 'numeric_equals', 'value': FUSION['speed'], 'unit': 'km/h'})
        self.assertEqual(result.get('error_code'), 'EXPLANATION_NOT_VERIFIED')

    def test_normal_change_between_distinct_timestamps_is_not_a_conflict(self):
        old = copy.deepcopy(FUSION)
        old['timestamp'] -= 1000
        old['speed'] += 1
        result = self.assess({'kind': 'numeric_equals', 'value': FUSION['speed']}, history=[old])
        self.assertEqual(result['status'], 'REQUIRES_REVIEW')
        self.assertIn('PROVISIONAL_SCORING', result['review_reasons'])

    def test_missing_kinematics_is_disclosed_in_the_official_explanation(self):
        fusion = copy.deepcopy(FUSION)
        del fusion['heading']
        result = self.assess({'kind': 'numeric_equals', 'value': FUSION['speed']}, fusion=fusion)
        self.assertEqual(result['error_code'], 'MISSING_KINEMATICS')
        self.assertIn('缺少', result['reasoning'])
        self.assertIn('/fusion/heading', result['reasoning'])


class ControlledTermsTest(unittest.TestCase):
    def profile(self, kind, **values):
        return dict(kind=kind, field_ref='/fusion/speed', unit='m/s',
                    source='synthetic numerical test, not operational data',
                    version='test-v1', **values)

    def check(self, kind, value, profile=None, history=None,
              temporal_evidence=None, **fusion):
        profiles = {'test': profile} if profile else {}
        verifier = ClaimVerifier(profiles)
        factor = {'statement': 'arbitrary prose must not be trusted',
                  'refs': ['/fusion/speed'],
                  'claim': {'kind': kind, 'profile_id': 'test'}}
        view = {'fusion': dict(speed=value, timestamp=2000, target_id='t',
                               reportingStation='s', **fusion),
                'history': history or []}
        if temporal_evidence is not None:
            view['temporal_evidence'] = temporal_evidence
        return verifier.verify([factor], view)['checks'][0]

    def history(self, values):
        return [dict(timestamp=t, speed=v, target_id='t', reportingStation='s')
                for t, v in values]

    def test_upper_fence_is_recomputed_from_registered_baseline(self):
        # Linear quartiles of [0, 1, 2, 3]: Q1=.75, Q3=2.25, fence=4.5.
        profile = self.profile('above_upper_fence', reference_values=[0, 1, 2, 3])
        check = self.check('above_upper_fence', 5, profile)
        self.assertEqual(check['status'], 'SUPPORTED')
        self.assertEqual(check['upper_fence'], 4.5)
        self.assertEqual(self.check('above_upper_fence', 4.5, profile)['status'],
                         'CONTRADICTED')

    def test_unknown_profile_is_not_replaced_with_a_default(self):
        self.assertEqual(self.check('above_upper_fence', 50)['status'], 'UNVERIFIABLE')

    def test_degenerate_baseline_cannot_define_high(self):
        profile = self.profile('above_upper_fence', reference_values=[1, 1, 1, 1])
        self.assertEqual(self.check('above_upper_fence', 50, profile)['status'],
                         'INSUFFICIENT_EVIDENCE')

    def test_persistence_requires_the_whole_registered_window(self):
        profile = self.profile('persistent_above', threshold=1,
                               duration_ms=2000, max_gap_ms=1000)
        check = self.check('persistent_above', 2, profile,
                           self.history([(0, 2), (1000, 2)]))
        self.assertEqual(check['status'], 'SUPPORTED')
        self.assertEqual(check['sample_count'], 3)
        self.assertIn('采样', check['statement'])
        self.assertEqual(self.check('persistent_above', 2, profile)['status'],
                         'INSUFFICIENT_EVIDENCE')

    def test_persistence_does_not_hide_a_counterexample_or_gap(self):
        profile = self.profile('persistent_above', threshold=1,
                               duration_ms=2000, max_gap_ms=1000)
        for history, expected in [
            ([(0, 2), (1000, 0)], 'CONTRADICTED'),
            ([(0, 2)], 'INSUFFICIENT_EVIDENCE'),
        ]:
            self.assertEqual(self.check('persistent_above', 2, profile,
                                       self.history(history))['status'], expected)

    def test_history_from_another_target_cannot_support_persistence(self):
        profile = self.profile('persistent_above', threshold=1,
                               duration_ms=2000, max_gap_ms=1000)
        history = self.history([(0, 2), (1000, 2)])
        history[0]['target_id'] = 'other'
        self.assertEqual(self.check('persistent_above', 2, profile, history)['status'],
                         'INSUFFICIENT_EVIDENCE')

    def test_registered_target_scope_can_use_exact_target_id_across_stations(self):
        profile = self.profile('persistent_above', threshold=1,
                               duration_ms=2000, max_gap_ms=1000)
        history = self.history([(0, 2), (1000, 2)])
        history[0]['reportingStation'] = 'station-a'
        history[1]['reportingStation'] = 'station-b'
        temporal = {'policy': {'identity_scope': 'target_id'}}

        check = self.check('persistent_above', 2, profile, history,
                           temporal_evidence=temporal)

        self.assertEqual(check['status'], 'SUPPORTED')

    def test_contradictory_duplicate_samples_are_reported_as_conflict(self):
        profile = self.profile('persistent_above', threshold=1,
                               duration_ms=2000, max_gap_ms=1000)
        self.assertEqual(self.check('persistent_above', 2, profile,
                         self.history([(0, 2), (1000, 2), (1000, 0)]))['status'],
                         'CONFLICTING_EVIDENCE')

    def test_difference_uses_registered_uncertainty_and_correlation(self):
        # u_delta = sqrt(3^2 + 4^2) = 5; k=2 => U_delta=10.
        profile = self.profile('difference_exceeds_uncertainty', reference_value=0,
                               u_observed=3, u_reference=4, correlation=0,
                               coverage_factor=2)
        check = self.check('difference_exceeds_uncertainty', 11, profile)
        self.assertEqual(check['status'], 'SUPPORTED')
        self.assertEqual(check['expanded_uncertainty'], 10)
        self.assertEqual(self.check('difference_exceeds_uncertainty', 10, profile)['status'],
                         'CONTRADICTED')
        # Perfect positive correlation: u_delta=|3-4|=1, U_delta=2.
        profile['correlation'] = 1
        self.assertEqual(self.check('difference_exceeds_uncertainty', 3, profile)['status'],
                         'SUPPORTED')

    def test_missing_uncertainty_does_not_become_a_significant_difference(self):
        profile = self.profile('difference_exceeds_uncertainty', reference_value=0)
        self.assertEqual(self.check('difference_exceeds_uncertainty', 11, profile)['status'],
                         'INSUFFICIENT_EVIDENCE')

    def test_numeric_claim_rejects_boolean_and_metadata_as_measurement(self):
        for ref, value, expected in [
                ('/fusion/speed', True, 'INSUFFICIENT_EVIDENCE'),
                ('/fusion/speed', False, 'INSUFFICIENT_EVIDENCE'),
                ('/fusion/target_id', 123, 'UNVERIFIABLE')]:
            factor = {'refs': [ref], 'claim': {'kind': 'numeric_equals', 'value': 123}}
            result = ClaimVerifier().verify([factor], {'fusion': {'speed': value,
                                                    'target_id': value}})
            self.assertEqual(result['checks'][0]['status'], expected)

    def test_empty_object_reference_is_recorded_as_skipped(self):
        factor = {'refs': ['/metadata'], 'claim': {'kind': 'numeric_equals', 'value': 0}}
        result = ClaimVerifier().verify([factor], {'metadata': {}})
        self.assertEqual(result['checks'][0]['status'], 'SKIPPED')
        self.assertEqual(result['checks'][0]['skipped_refs'], ['/metadata'])

    def test_profile_unit_must_match_contract(self):
        profile = self.profile('above_upper_fence', reference_values=[0, 1, 2, 3])
        profile['unit'] = 'km/h'
        with self.assertRaises(ValueError):
            ClaimVerifier({'test': profile})

    def test_rejected_comparison_does_not_emit_an_affirmative_statement(self):
        profile = self.profile('above_upper_fence', reference_values=[0, 1, 2, 3])
        self.assertNotIn('statement', self.check('above_upper_fence', 0, profile))
        profile = self.profile('difference_exceeds_uncertainty', reference_value=0,
                               u_observed=3, u_reference=4, correlation=0, coverage_factor=2)
        self.assertNotIn('statement', self.check('difference_exceeds_uncertainty', 0, profile))

    def test_indeterminate_uncertainty_arithmetic_cannot_verify_difference(self):
        profile = self.profile('difference_exceeds_uncertainty', reference_value=0,
                               u_observed=1e154, u_reference=1e154, correlation=1,
                               coverage_factor=2)
        self.assertNotEqual(self.check('difference_exceeds_uncertainty', 1, profile)['status'],
                            'SUPPORTED')

    def test_malformed_claim_kind_cannot_crash_verifier(self):
        result = ClaimVerifier().verify([{'refs': ['/fusion/speed'],
                                         'claim': {'kind': [], 'value': 0}}],
                                        {'fusion': {'speed': 0}})
        self.assertEqual(result['checks'][0]['status'], 'UNVERIFIABLE')

    def test_registered_profile_is_an_immutable_snapshot_of_callers_data(self):
        profile = self.profile('above_upper_fence', reference_values=[0, 1, 2, 3])
        verifier = ClaimVerifier({'test': profile})
        profile['reference_values'][:] = [100, 101, 102, 103]
        result = verifier.verify([{'refs': ['/fusion/speed'],
                                  'claim': {'kind': 'above_upper_fence', 'profile_id': 'test'}}],
                                 {'fusion': {'speed': 5}})
        self.assertEqual(result['status'], 'SUPPORTED')
        self.assertEqual(result['checks'][0]['upper_fence'], 4.5)

    def test_empty_non_mapping_profile_configuration_is_rejected(self):
        with self.assertRaises(ValueError):
            ClaimVerifier([])


if __name__ == '__main__':
    unittest.main()
