import importlib.util
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from threat_agent.api import create_app, main
from threat_agent.core import AssessmentService
from threat_agent.pipeline import DurablePipeline
from threat_agent.storage import SQLiteStore
from threat_agent.runtime import build_runtime
from test_workflow import FUSION, OPERATION, FixedModel


@unittest.skipUnless(importlib.util.find_spec('fastapi'), 'FastAPI is an optional runtime dependency')
class ApiTest(unittest.TestCase):
    def test_ready_distinguishes_failed_checks_and_keeps_details_in_logs(self):
        from fastapi.testclient import TestClient
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as folder:
            store, debug_store, client = self.make_client(folder, True)
            try:
                for db, code in [(store, 'STORAGE_NOT_READY'), (debug_store, 'DEBUG_STORAGE_NOT_READY')]:
                    with self.subTest(code=code), patch.object(db, 'ping', return_value=False):
                        response = client.get('/health/ready')
                        self.assertEqual(response.status_code, 503)
                        self.assertEqual(response.json(), {'status': 'not_ready', 'reason': code})
                with self.subTest('sqlite'), patch.object(store, 'counts', side_effect=sqlite3.OperationalError('private.db')):
                    with self.assertLogs('threat_agent.api', level='ERROR') as logs:
                        response = client.get('/health/ready')
                    self.assertEqual(response.status_code, 503)
                    self.assertEqual(response.json()['reason'], 'STORAGE_NOT_READY')
                    self.assertNotIn('private.db', response.text)
                    self.assertIn('private.db', ''.join(logs.output))
                for model, code in [(None, 'MODEL_NOT_LOADED'), (SimpleNamespace(ready=lambda: False), 'MODEL_NOT_READY')]:
                    pipeline = SimpleNamespace(service=SimpleNamespace(model=model))
                    with self.subTest(code=code), TestClient(create_app(pipeline, store)) as probe:
                        response = probe.get('/health/ready')
                        self.assertEqual(response.status_code, 503)
                        self.assertEqual(response.json()['reason'], code)
            finally:
                client.close()
                store.close()
                debug_store.close()

    def make_client(self, folder, debug):
        from fastapi.testclient import TestClient
        store = SQLiteStore(Path(folder) / 'agent.db')
        pipeline = DurablePipeline(store, AssessmentService(store, FixedModel()))
        debug_store = SQLiteStore(Path(folder) / 'agent.debug.db') if debug else None
        debug_pipeline = (DurablePipeline(
            debug_store, AssessmentService(debug_store, FixedModel()),
            result_topic='agent.debug.results.v1', error_topic='agent.debug.errors.v1',
        ) if debug else None)
        app = create_app(
            pipeline, store, debug_enabled=debug,
            debug_pipeline=debug_pipeline, debug_store=debug_store,
        )
        return store, debug_store, TestClient(app)

    def test_health_and_debug_disabled_by_default(self):
        with tempfile.TemporaryDirectory() as folder:
            store, debug_store, client = self.make_client(folder, False)
            self.assertEqual(client.get('/health/live').status_code, 200)
            self.assertEqual(client.get('/health/ready').status_code, 200)
            self.assertEqual(client.post('/debug/v1/assess', json=FUSION).status_code, 404)
            client.close()
            store.close()

    def test_debug_uses_durable_validated_workflow(self):
        with tempfile.TemporaryDirectory() as folder:
            store, debug_store, client = self.make_client(folder, True)
            try:
                operation = client.post(
                    '/debug/v1/operations', params={'event_ms': FUSION['timestamp'] - 1000},
                    json=OPERATION,
                )
                self.assertEqual(operation.status_code, 200)
                result = client.post('/debug/v1/assess', json=FUSION)
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.json()['result']['status'], 'REQUIRES_REVIEW')
                self.assertIs(result.json()['result'].get('human_review_required'), True)
                self.assertEqual(len(debug_store.pending_outbox()), 1)
                envelope = json.loads(debug_store.pending_outbox()[0]['body'])
                self.assertIs(envelope['agent'].get('human_review_required'), True)
                self.assertIsNone(store.operation_at(FUSION['timestamp']))
            finally:
                client.close()
                debug_store.close()
                store.close()

    def test_same_database_cannot_be_used_through_two_connections(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'agent.db'
            primary = SQLiteStore(path)
            debug = SQLiteStore(path)
            try:
                with self.assertRaises(ValueError):
                    create_app(
                        DurablePipeline(primary, AssessmentService(primary, FixedModel())),
                        primary, debug_enabled=True,
                        debug_pipeline=DurablePipeline(debug, AssessmentService(debug, FixedModel())),
                        debug_store=debug,
                    )
            finally:
                debug.close()
                primary.close()

    def test_debug_database_cannot_be_opened_in_the_main_runtime(self):
        with tempfile.TemporaryDirectory() as folder:
            debug_path = Path(folder) / 'debug.db'
            env = {
                'AGENT_DB_PATH': str(Path(folder) / 'main.db'),
                'AGENT_DEBUG_DB_PATH': str(debug_path),
                'AGENT_DEBUG_ENABLED': 'true',
            }
            with patch.dict('os.environ', env, clear=True), patch(
                'threat_agent.runtime.create_model_from_env', return_value=FixedModel()
            ), patch('uvicorn.run'):
                main()
                with patch.dict('os.environ', {'AGENT_DB_PATH': str(debug_path)}):
                    with self.assertRaises(ValueError):
                        runtime = build_runtime()
                        runtime.close()

    def test_api_cannot_bind_off_loopback_with_debug_disabled(self):
        with patch.dict('os.environ', {
            'AGENT_HTTP_HOST': '0.0.0.0', 'AGENT_DEBUG_ENABLED': 'false',
        }, clear=True), patch(
            'threat_agent.runtime.build_runtime', side_effect=AssertionError('runtime opened')
        ), patch('uvicorn.run'):
            with self.assertRaises(ValueError):
                main()

    def test_debug_main_refuses_unknown_data_instead_of_storing_it(self):
        from fastapi.testclient import TestClient

        def exercise(app, **options):
            with TestClient(app) as client:
                result = client.post('/debug/v1/operations', params={'event_ms': 1000},
                                     json=OPERATION)
                self.assertEqual(result.status_code, 422)

        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', {
            'AGENT_DB_PATH': str(Path(folder) / 'shadow.db'),
            'AGENT_DEBUG_DB_PATH': str(Path(folder) / 'debug.db'),
            'AGENT_DEBUG_ENABLED': 'true',
        }, clear=True), patch(
            'threat_agent.runtime.create_model_from_env', return_value=FixedModel(),
        ), patch('uvicorn.run', side_effect=exercise):
            main()

    def test_debug_coordinates_do_not_collide_after_app_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            store, debug_store, first = self.make_client(folder, True)
            one = first.post('/debug/v1/operations', params={'event_ms': 1000}, json=OPERATION)
            self.assertNotIn('duplicate', one.json())
            # A new app instance starts its local counter at one again.
            second = first.__class__(create_app(
                DurablePipeline(store, AssessmentService(store, FixedModel())), store,
                debug_enabled=True,
                debug_pipeline=DurablePipeline(
                    debug_store, AssessmentService(debug_store, FixedModel()),
                    result_topic='agent.debug.results.v1', error_topic='agent.debug.errors.v1'),
                debug_store=debug_store,
            ))
            two = second.post('/debug/v1/operations', params={'event_ms': 2000}, json=OPERATION)
            self.assertNotIn('duplicate', two.json())
            first.close()
            second.close()
            debug_store.close()
            store.close()


if __name__ == '__main__':
    unittest.main()
