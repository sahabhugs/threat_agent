import json
import sys
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from threat_agent.core import AssessmentService, MemoryStore
from threat_agent.model import ModelError
from threat_agent.pipeline import DurablePipeline
from threat_agent.sandbox import fixture_document
from threat_agent.storage import SQLiteStore


class EmptyObservationsTest(unittest.TestCase):
    def test_empty_fixture_requires_review_even_when_model_is_unavailable(self):
        class UnavailableModel:
            def assess(self, evidence):
                raise ModelError('unavailable')

        store = MemoryStore()
        service = AssessmentService(store, UnavailableModel())
        service.accept_operation(fixture_document('operation'), 1)
        fusion = fixture_document('fusion')
        result = service.assess(fusion, event_ms=2)
        self.assertEqual(result['status'], 'REQUIRES_REVIEW')
        self.assertEqual(result['error_code'], 'NO_SENSOR_EVIDENCE')
        self.assertEqual(result['review_reasons'], ['NO_SENSOR_EVIDENCE'])
        self.assertTrue(result['human_review_required'])
        self.assertNotIn('risk_score', result)
        self.assertNotIn('level', result)
        self.assertNotIn('key_factors', result)
        self.assertEqual(store.latest_target_timestamp(fusion), 2)

    def test_business_pipeline_routes_empty_observations_to_error_topic(self):
        with closing(SQLiteStore(':memory:')) as store:
            service = AssessmentService(store, model=None)
            pipeline = DurablePipeline(store, service, result_topic='threatResult',
                                       error_topic='agent.threat.errors.v1', publish_mode='business')
            operation = json.dumps(fixture_document('operation')).encode()
            fusion = json.dumps(fixture_document('fusion')).encode()
            pipeline.handle_json('operation', 'OperationalElements', 0, 1, 1, operation)
            outcome = pipeline.handle_json('fusion', 'MultiSrcFusData', 0, 1, 2, fusion)
            outbox, = store.pending_outbox()

        self.assertEqual(outcome, {'state': 'FAILED', 'error_code': 'NO_SENSOR_EVIDENCE'})
        self.assertEqual(outbox['topic'], 'agent.threat.errors.v1')
        self.assertNotIn('threatAssessment', json.loads(outbox['body']))
