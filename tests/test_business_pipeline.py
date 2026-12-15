import json
import sys
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from threat_agent.pipeline import DurablePipeline
from threat_agent.storage import SQLiteStore


class FixedService:
    def __init__(self, result):
        self.result = result

    def assess(self, document, **kwargs):
        return dict(self.result)


class BusinessPipelineTest(unittest.TestCase):
    def fusion(self):
        return {
            'target_id': 'T-1', 'target_type': 2, 'blacklisted': False,
            'reportingStation': 'S-1', 'sourceRadarTargets': [],
            'sourceOpticTargets': [], 'sourceRadioSignalEntitys': [],
            'sourceRadioPhotoTargetEntitys': [], 'fusionId': 'F-1',
            'timestamp': 1000, 'sendTime': 1010, 'speed': 12.0,
            'heading': 90.0, 'altitudeM': 30.0, 'latitude': 30.1,
            'longitude': 114.1, 'horizontalRangeM': 400.0,
            'distanceToDeviceM': 401.0, 'confidence': .91,
        }

    def pipeline(self, store, result):
        return DurablePipeline(
            store, FixedService(result), result_topic='threatResult',
            error_topic='agent.threat.errors.v1',
            input_topics={'fusion': 'MultiSrcFusData', 'operation': 'OperationalElements'},
            fixtures_only=False, publish_mode='business',
        )

    def test_review_candidate_is_published_as_section_613_with_headers(self):
        result = {
            'status': 'REQUIRES_REVIEW', 'level': 2, 'risk_score': 75.25,
            'confidence': .82, 'reasoning': '目标接近核心防护区',
        }
        with closing(SQLiteStore(':memory:')) as store, patch(
            'threat_agent.pipeline.time.time', return_value=2.0,
        ):
            outcome = self.pipeline(store, result).handle_json(
                'fusion', 'MultiSrcFusData', 3, 7, 1000,
                json.dumps(self.fusion()).encode(),
            )
            outbox, = store.pending_outbox()

        body = json.loads(outbox['body'])
        headers = dict(outbox['headers'])
        self.assertEqual(outcome['state'], 'DONE')
        self.assertEqual(outbox['topic'], 'threatResult')
        self.assertEqual(outbox['key'], b'T-1')
        self.assertEqual(outbox['output_id'], 'MultiSrcFusData:3:7:result')
        self.assertEqual(body['sendTime'], 2000)
        self.assertEqual(body['threatAssessment'][0]['level'], '2')
        self.assertNotIn('message_id', body)
        self.assertEqual(headers['agent-assessment-status'], 'REQUIRES_REVIEW')
        self.assertEqual(headers['agent-review-required'], 'true')
        self.assertEqual(headers['source-topic'], 'MultiSrcFusData')
        self.assertEqual(headers['source-partition'], '3')
        self.assertEqual(headers['source-offset'], '7')

    def test_non_candidate_is_redacted_to_business_error_topic(self):
        result = {'status': 'FAILED', 'error_code': 'MODEL_UNAVAILABLE'}
        with closing(SQLiteStore(':memory:')) as store:
            outcome = self.pipeline(store, result).handle_json(
                'fusion', 'MultiSrcFusData', 0, 9, 1000,
                json.dumps({**self.fusion(), 'private-note': 'secret'}).encode(),
            )
            outbox, = store.pending_outbox()

        body = json.loads(outbox['body'])
        self.assertEqual(outcome, {'state': 'FAILED', 'error_code': 'MODEL_UNAVAILABLE'})
        self.assertEqual(outbox['topic'], 'agent.threat.errors.v1')
        self.assertEqual(body['error_code'], 'MODEL_UNAVAILABLE')
        self.assertNotIn('private-note', json.dumps(body))
        self.assertIn('message_id', body)

    def test_non_finite_input_is_rejected_as_invalid_json(self):
        result = {
            'status': 'ASSESSED', 'level': 3, 'risk_score': 51,
            'reasoning': '证据完整',
        }
        fusion = self.fusion()
        fusion['sourceRadarTargets'] = [{'distanceM': float('nan')}]
        with closing(SQLiteStore(':memory:')) as store:
            outcome = self.pipeline(store, result).handle_json(
                'fusion', 'MultiSrcFusData', 0, 10, 1000,
                json.dumps(fusion).encode(),
            )
            outbox, = store.pending_outbox()

        self.assertEqual(outcome, {'state': 'FAILED', 'error_code': 'INVALID_JSON'})
        self.assertEqual(json.loads(outbox['body'])['error_code'], 'INVALID_JSON')

    def test_malformed_candidate_uses_dedicated_error_code(self):
        result = {
            'status': 'ASSESSED', 'level': 3, 'risk_score': 51,
            'reasoning': '',
        }
        with closing(SQLiteStore(':memory:')) as store:
            outcome = self.pipeline(store, result).handle_json(
                'fusion', 'MultiSrcFusData', 0, 11, 1000,
                json.dumps(self.fusion()).encode(),
            )

        self.assertEqual(
            outcome, {'state': 'FAILED', 'error_code': 'ASSESSMENT_NOT_PUBLISHABLE'},
        )


if __name__ == '__main__':
    unittest.main()
