import copy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from threat_agent.evidence import (
    EvidencePolicy, derive_temporal_evidence, derive_type_evidence,
    evidence_policy_from_env,
)
from threat_agent.core import (
    AssessmentService, MemoryStore, ValidationError, validate_fusion,
)
from threat_agent.storage import SQLiteStore
from threat_agent.runtime import build_runtime
from test_workflow import FUSION, OPERATION, FixedModel


class EvidencePolicyTest(unittest.TestCase):
    def test_rejects_gap_larger_than_history_window(self):
        with self.assertRaises(ValueError):
            EvidencePolicy(history_window_ms=1_000, max_gap_ms=1_001)

    def test_environment_can_configure_a_longer_kafka_history_window(self):
        policy = evidence_policy_from_env({
            'AGENT_HISTORY_WINDOW_MS': '60000',
            'AGENT_HISTORY_LIMIT': '120',
            'AGENT_HISTORY_MAX_GAP_MS': '4000',
            'AGENT_ALLOWED_LATENESS_MS': '3000',
            'AGENT_HISTORY_IDENTITY_SCOPE': 'target_id',
        })

        self.assertEqual(policy, EvidencePolicy(
            history_window_ms=60_000, history_limit=120,
            max_gap_ms=4_000, allowed_lateness_ms=3_000,
            identity_scope='target_id'))

    def test_environment_rejects_unbounded_history_configuration(self):
        with self.assertRaises(ValueError):
            evidence_policy_from_env({'AGENT_HISTORY_LIMIT': '1001'})

    def test_runtime_applies_the_kafka_history_environment(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', {
            'AGENT_DB_PATH': str(Path(folder) / 'agent.db'),
            'AGENT_HISTORY_WINDOW_MS': '60000',
            'AGENT_HISTORY_LIMIT': '120',
            'AGENT_HISTORY_MAX_GAP_MS': '4000',
            'AGENT_ALLOWED_LATENESS_MS': '3000',
            'AGENT_HISTORY_IDENTITY_SCOPE': 'target_id',
        }, clear=True), patch(
            'threat_agent.runtime.create_model_from_env', return_value=FixedModel()
        ):
            runtime = build_runtime()
            try:
                self.assertEqual(runtime.service.evidence_policy.history_window_ms, 60_000)
                self.assertEqual(runtime.service.evidence_policy.history_limit, 120)
                self.assertEqual(runtime.service.evidence_policy.identity_scope, 'target_id')
            finally:
                runtime.close()


class HistorySelectionTest(unittest.TestCase):
    def test_target_scope_can_follow_exact_target_id_across_stations(self):
        store = MemoryStore()
        store.add_target({
            'reportingStation': 'station-a', 'target_id': 'target-1',
            'fusionId': 'f-1', 'timestamp': 1_000,
        })
        current = {
            'reportingStation': 'station-b', 'target_id': 'target-1',
            'fusionId': 'f-2', 'timestamp': 2_000,
        }

        station_history = store.recent(
            current, window_ms=5_000, limit=10, identity_scope='station_target')
        target_history = store.recent(
            current, window_ms=5_000, limit=10, identity_scope='target_id')

        self.assertEqual(station_history, [])
        self.assertEqual([row['fusionId'] for row in target_history], ['f-1'])
        self.assertEqual(store.latest_target_timestamp(current, 'target_id'), 1_000)

    def test_sqlite_store_uses_the_same_cross_station_scope(self):
        with tempfile.TemporaryDirectory() as folder:
            store = SQLiteStore(Path(folder) / 'history.db')
            try:
                store.add_target({
                    'reportingStation': 'station-a', 'target_id': 'target-1',
                    'fusionId': 'f-1', 'timestamp': 1_000,
                })
                current = {
                    'reportingStation': 'station-b', 'target_id': 'target-1',
                    'fusionId': 'f-2', 'timestamp': 2_000,
                }
                rows = store.recent(
                    current, window_ms=5_000, limit=10, identity_scope='target_id')
                self.assertEqual([row['fusionId'] for row in rows], ['f-1'])
                self.assertEqual(
                    store.latest_target_timestamp(current, 'target_id'), 1_000)
            finally:
                store.close()


class TemporalEvidenceTest(unittest.TestCase):
    @staticmethod
    def sample(timestamp, *, speed, altitude, station='station-a', fusion_id=None):
        return {
            'reportingStation': station, 'target_id': 'target-1',
            'fusionId': fusion_id or f'f-{timestamp}', 'timestamp': timestamp,
            'speed': speed, 'altitudeM': altitude,
        }

    def test_uses_the_whole_sample_window_for_motion_rates(self):
        history = [
            self.sample(1_000, speed=10, altitude=100),
            self.sample(2_000, speed=12, altitude=110),
        ]
        current = self.sample(3_000, speed=14, altitude=120)

        facts = derive_temporal_evidence(
            current, history, latest_timestamp=2_000,
            policy=EvidencePolicy(history_window_ms=10_000, max_gap_ms=2_000),
        )

        self.assertEqual(facts['sample_count'], 3)
        self.assertEqual(facts['sampling_status'], 'COMPLETE')
        self.assertEqual(facts['max_observed_gap_ms'], 1_000)
        self.assertEqual(facts['motion']['altitude_change_m_s'], 10.0)
        self.assertEqual(facts['motion']['speed_change_m_s2'], 2.0)

    def test_reports_out_of_order_late_and_gapped_events(self):
        history = [
            self.sample(1_000, speed=10, altitude=100),
            self.sample(7_000, speed=12, altitude=110),
        ]
        current = self.sample(8_000, speed=14, altitude=120)

        facts = derive_temporal_evidence(
            current, history, latest_timestamp=12_000,
            policy=EvidencePolicy(
                history_window_ms=20_000, max_gap_ms=5_000,
                allowed_lateness_ms=2_000),
        )

        self.assertEqual(facts['arrival_status'], 'LATE')
        self.assertEqual(facts['late_by_ms'], 4_000)
        self.assertEqual(facts['sampling_status'], 'GAPPED')
        self.assertEqual(facts['max_observed_gap_ms'], 6_000)

    def test_same_time_different_motion_values_are_conflicting(self):
        previous = self.sample(3_000, speed=10, altitude=100, fusion_id='old')
        current = self.sample(3_000, speed=11, altitude=100, fusion_id='new')

        facts = derive_temporal_evidence(
            current, [previous], latest_timestamp=3_000,
            policy=EvidencePolicy(),
        )

        self.assertEqual(facts['sampling_status'], 'CONFLICTING_EVIDENCE')
        self.assertEqual(facts['conflicting_timestamps'], [3_000])
        self.assertIsNone(facts['motion'])


class TypeEvidenceTest(unittest.TestCase):
    @staticmethod
    def fusion():
        quality = {
            'source_id': 'sensor', 'sensor_time_us': 1,
            'gateway_recv_time_us': 2, 'trust_level': 1, 'verify_status': 1,
        }
        return {
            'reportingStation': 'station-a', 'target_id': 'target-1',
            'target_type': 2, 'confidence': .9,
            'sourceRadarTargets': [{
                'target_type': 1, 'quality_meta': dict(quality, source_id='radar-1'),
            }],
            'sourceOpticTargets': [{
                'target_type': 1, 'detect_confidence': .8,
                'quality_meta': dict(quality, source_id='optic-1'),
            }],
            'sourceRadioSignalEntitys': [],
            'sourceRadioPhotoTargetEntitys': [],
        }

    def test_keeps_type_labels_separate_from_uncalibrated_confidence(self):
        facts = derive_type_evidence(self.fusion())

        self.assertEqual(facts['status'], 'UNVERIFIABLE')
        self.assertEqual(facts['reason_code'], 'TYPE_TAXONOMY_NOT_REGISTERED')
        self.assertTrue(facts['raw_code_disagreement'])
        self.assertEqual(facts['observations'][0]['raw_type'], 2)
        self.assertEqual(facts['observations'][0]['confidence']['value'], .9)
        self.assertFalse(
            facts['observations'][0]['confidence']['calibrated_probability'])
        self.assertEqual(facts['distinct_source_count'], 3)
        self.assertEqual(facts['source_independence'], 'NOT_ESTABLISHED')

    def test_registered_taxonomy_can_reconcile_different_raw_codes(self):
        taxonomy = {
            'version': 'test-v1', 'source': 'controlled unit test',
            'mappings': {
                'fusion': {2: 'uav'},
                'sourceRadarTargets': {1: 'uav'},
                'sourceOpticTargets': {1: 'uav'},
            },
        }

        facts = derive_type_evidence(self.fusion(), taxonomy)

        self.assertEqual(facts['status'], 'CONSISTENT')
        self.assertEqual(facts['normalized_types'], ['uav'])
        self.assertEqual(facts['taxonomy']['version'], 'test-v1')

    def test_registered_taxonomy_exposes_conflicting_type_labels(self):
        taxonomy = {
            'version': 'test-v1', 'source': 'controlled unit test',
            'mappings': {
                'fusion': {2: 'uav'},
                'sourceRadarTargets': {1: 'uav'},
                'sourceOpticTargets': {1: 'bird'},
                'sourceRadioPhotoTargetEntitys': {30: 'uav'},
            },
        }

        facts = derive_type_evidence(self.fusion(), taxonomy)

        self.assertEqual(facts['status'], 'CONFLICTING_EVIDENCE')
        self.assertEqual(facts['reason_code'], 'TARGET_TYPE_CONFLICT')
        self.assertEqual(facts['normalized_types'], ['bird', 'uav'])

    def test_registered_taxonomy_requires_version_and_source(self):
        with self.assertRaises(ValueError):
            derive_type_evidence(self.fusion(), {
                'mappings': {'fusion': {2: 'uav'}},
            })

    def test_source_target_type_uses_the_same_bounded_integer_contract(self):
        fusion = copy.deepcopy(FUSION)
        fusion['sourceRadarTargets'][0]['target_type'] = 9

        with self.assertRaises(ValidationError):
            validate_fusion(fusion)


class EvidenceServiceIntegrationTest(unittest.TestCase):
    def service(self, *, policy=None, taxonomy=None):
        model = FixedModel()
        service = AssessmentService(
            MemoryStore(), model, evidence_policy=policy,
            type_taxonomy=taxonomy,
        )
        service.accept_operation(OPERATION, FUSION['timestamp'] - 30_000)
        return service, model

    def test_invalid_type_taxonomy_fails_when_service_is_built(self):
        with self.assertRaises(ValueError):
            AssessmentService(
                MemoryStore(), FixedModel(),
                type_taxonomy={'mappings': {'fusion': {2: 'uav'}}},
            )

    def test_configured_window_supplies_multiframe_facts_to_model_and_result(self):
        service, model = self.service(policy=EvidencePolicy(
            history_window_ms=20_000, history_limit=50, max_gap_ms=15_000))
        previous = copy.deepcopy(FUSION)
        previous['timestamp'] -= 12_000
        previous['fusionId'] = 'previous-frame'
        previous['altitudeM'] -= 12
        service.assess(previous)

        result = service.assess(copy.deepcopy(FUSION))

        self.assertNotIn('history', model.evidence)
        self.assertEqual(model.evidence['trajectory_summary']['sample_count'], 2)
        self.assertEqual(model.evidence['temporal_evidence']['sample_count'], 2)
        self.assertEqual(model.evidence['temporal_evidence']['sampling_status'], 'COMPLETE')
        self.assertEqual(result['temporal_evidence'], model.evidence['temporal_evidence'])
        self.assertEqual(result['type_evidence']['observations'][0]['raw_type'], 2)
        self.assertEqual(
            result['type_evidence']['confidence_semantics'],
            'SOURCE_REPORTED_UNCALIBRATED')

    def test_registered_type_conflict_requires_review(self):
        taxonomy = {
            'version': 'test-v1', 'source': 'controlled integration test',
            'mappings': {
                'fusion': {2: 'uav'},
                'sourceRadarTargets': {1: 'uav'},
                'sourceOpticTargets': {1: 'bird'},
                'sourceRadioPhotoTargetEntitys': {30: 'uav'},
            },
        }
        service, _ = self.service(taxonomy=taxonomy)

        result = service.assess(copy.deepcopy(FUSION))

        self.assertEqual(result['status'], 'REQUIRES_REVIEW')
        self.assertEqual(result['error_code'], 'TARGET_TYPE_CONFLICT')
        self.assertIn('TARGET_TYPE_CONFLICT', result['uncertainties'])

    def test_event_beyond_allowed_lateness_requires_review(self):
        policy = EvidencePolicy(
            history_window_ms=20_000, max_gap_ms=5_000,
            allowed_lateness_ms=1_000)
        service, _ = self.service(policy=policy)
        future = copy.deepcopy(FUSION)
        future['timestamp'] += 5_000
        future['fusionId'] = 'future-frame'
        service.assess(future)

        current = copy.deepcopy(FUSION)
        current['fusionId'] = 'late-frame'
        result = service.assess(current)

        self.assertEqual(result['status'], 'REQUIRES_REVIEW')
        self.assertEqual(result['error_code'], 'LATE_EVENT')
        self.assertEqual(result['temporal_evidence']['late_by_ms'], 5_000)

    def test_conflicting_values_at_the_same_event_time_require_review(self):
        service, _ = self.service()
        previous = copy.deepcopy(FUSION)
        previous['fusionId'] = 'previous-copy'
        previous['speed'] = FUSION['speed'] + 1
        service.store.add_target(previous)

        result = service.assess(copy.deepcopy(FUSION))

        self.assertEqual(result['status'], 'REQUIRES_REVIEW')
        self.assertEqual(result['error_code'], 'TEMPORAL_EVIDENCE_CONFLICT')
        self.assertIn('TEMPORAL_VALUE_CONFLICT', result['uncertainties'])


if __name__ == '__main__':
    unittest.main()
