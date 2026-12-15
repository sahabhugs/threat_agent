import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from threat_agent.core import AssessmentService
from threat_agent.pipeline import DurablePipeline
from threat_agent.runtime import Runtime, build_runtime
from threat_agent.routing import KafkaRouting
from threat_agent.sandbox import fixture_document
from threat_agent.storage import SQLiteStore
from test_workflow import FUSION, OPERATION, FixedModel


class DurablePipelineTest(unittest.TestCase):
    def test_legacy_case_hash_column_is_removed_without_losing_records(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'agent.db'
            SQLiteStore(path).close()
            with closing(sqlite3.connect(path)) as db, db:
                db.execute('ALTER TABLE confirmed_cases ADD COLUMN scoring_standard_sha256 TEXT')
                db.execute(
                    'INSERT INTO confirmed_cases(case_id, body, embedding, stored_ms, '
                    'scoring_standard_sha256) VALUES (?, ?, ?, ?, ?)',
                    ('case-1', '{}', '[]', 1000, 'old-digest'),
                )
            store = SQLiteStore(path)
            try:
                columns = [row['name'] for row in store.db.execute('PRAGMA table_info(confirmed_cases)')]
                self.assertNotIn('scoring_standard_sha256', columns)
                self.assertEqual(store.db.execute('SELECT body FROM confirmed_cases WHERE case_id = ?',
                                                  ('case-1',)).fetchone()['body'], '{}')
            finally:
                store.close()

    def test_runtime_uses_explicit_business_routing(self):
        routing = KafkaRouting(
            publish_mode='business', bootstrap_servers='kafka01:9092',
            input_topics={'fusion': 'MultiSrcFusData', 'operation': 'OperationalElements'},
            result_topic='threatResult', error_topic='agent.threat.errors.v1',
            group_id='counteruav-agent-threat-v1', allowed_hosts=frozenset({'kafka01'}),
        )
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', {
            'AGENT_DB_PATH': str(Path(folder) / 'agent.db'),
            'AGENT_FIXTURES_ONLY': 'false',
        }, clear=True):
            runtime = build_runtime(model=FixedModel(), routing=routing)
            try:
                self.assertEqual(runtime.pipeline.publish_mode, 'business')
                self.assertEqual(runtime.pipeline.result_topic, 'threatResult')
                self.assertEqual(runtime.pipeline.error_topic, 'agent.threat.errors.v1')
                self.assertEqual(runtime.pipeline.input_topics, routing.input_topics)
            finally:
                runtime.close()

    def test_runtime_keeps_fixture_boundary_enabled_by_default(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', {
            'AGENT_DB_PATH': str(Path(folder) / 'agent.db'),
        }, clear=True):
            runtime = build_runtime(model=FixedModel())
            try:
                self.assertTrue(runtime.pipeline.fixtures_only)
            finally:
                runtime.close()

    def test_runtime_explicitly_enables_validated_business_kafka_input(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', {
            'AGENT_DB_PATH': str(Path(folder) / 'agent.db'),
            'AGENT_FIXTURES_ONLY': 'false',
        }, clear=True):
            runtime = build_runtime(model=FixedModel())
            try:
                self.assertFalse(runtime.pipeline.fixtures_only)
            finally:
                runtime.close()

    def test_runtime_rejects_ambiguous_fixture_mode(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', {
            'AGENT_DB_PATH': str(Path(folder) / 'agent.db'),
            'AGENT_FIXTURES_ONLY': 'maybe',
        }, clear=True):
            with self.assertRaises(ValueError):
                build_runtime(model=FixedModel())

    def test_kafka_fixture_rejection_is_redacted_and_replayable(self):
        topic = 'agent.test.fusion.v1'
        store = SQLiteStore(':memory:')
        self.addCleanup(store.close)
        pipeline = DurablePipeline(store, None, input_topics={'fusion': topic}, fixtures_only=True)
        for _ in range(2):
            pipeline.handle_json('fusion', topic, 0, 1, 1000, b'{"private":"value"}',
                                 record_fixture_rejection=True)
        self.assertEqual(store.inbox_state(topic, 0, 1), 'FAILED')
        self.assertEqual(store.db.execute('SELECT body FROM inbox').fetchone()[0], b'')
        error, = store.pending_outbox()
        envelope = json.loads(error['body'])
        self.assertEqual(envelope['error_code'], 'SANDBOX_FIXTURE_REJECTED')
        self.assertEqual(envelope['source']['offset'], 1)
        self.assertNotIn(b'private', error['body'])

    def make_pipeline(self, folder):
        store = SQLiteStore(Path(folder) / 'agent.db')
        service = AssessmentService(store, FixedModel())
        return store, DurablePipeline(store, service)

    def test_partial_operation_update_merges_leaf_fields(self):
        with tempfile.TemporaryDirectory() as folder:
            store, pipeline = self.make_pipeline(folder)
            pipeline.handle_json('operation', 'OperationalElements', 0, 1, 1000,
                                 json.dumps(OPERATION).encode())
            pipeline.handle_json('operation', 'OperationalElements', 0, 2, 1100,
                                 json.dumps({'protected_zone': [{'radius_J': 900.0}]}).encode())
            snapshot = store.operation_at(1200)
            self.assertEqual(snapshot['protected_zone'][0]['radius_J'], 900.0)
            self.assertEqual(snapshot['protected_zone'][0]['radius_G'], 2000.0)
            store.close()

    def test_legacy_operation_snapshot_accepts_partial_update(self):
        with tempfile.TemporaryDirectory() as folder:
            store, pipeline = self.make_pipeline(folder)
            try:
                legacy_operation = dict(OPERATION)
                legacy_operation.pop('work_mode')
                store.add_operation(legacy_operation, 1000)

                result = pipeline.handle_json(
                    'operation', 'OperationalElements', 0, 2, 1100,
                    json.dumps({'plan_id': OPERATION['plan_id'],
                                'protected_zone': [{'radius_J': 900.0}]}).encode(),
                )

                self.assertEqual(result['state'], 'DONE')
                snapshot = store.operation_at(1200)
                self.assertEqual(snapshot['work_mode'], 0)
                self.assertEqual(snapshot['protected_zone'][0]['radius_J'], 900.0)
            finally:
                store.close()

    def test_fusion_waits_then_reprocesses_when_operation_arrives(self):
        with tempfile.TemporaryDirectory() as folder:
            store, pipeline = self.make_pipeline(folder)
            pipeline.handle_json('fusion', 'MultiSrcFusData', 1, 9, FUSION['timestamp'],
                                 json.dumps(FUSION).encode())
            self.assertEqual(store.inbox_state('MultiSrcFusData', 1, 9), 'WAITING_OPERATION')
            self.assertEqual(store.pending_outbox(), [])
            pipeline.handle_json('operation', 'OperationalElements', 0, 1,
                                 FUSION['timestamp'] - 1000, json.dumps(OPERATION).encode())
            self.assertEqual(store.inbox_state('MultiSrcFusData', 1, 9), 'DONE')
            self.assertEqual(len(store.pending_outbox()), 1)
            store.close()

    def test_queue_metrics_report_wait_age_and_outbox_depth(self):
        store = SQLiteStore(':memory:')
        self.addCleanup(store.close)
        model = FixedModel()
        service = AssessmentService(store, model)
        pipeline = DurablePipeline(store, service)
        payload = json.dumps(FUSION).encode()
        with patch('threat_agent.storage.time.time', return_value=10):
            pipeline.handle_json('fusion', 'MultiSrcFusData', 1, 9, FUSION['timestamp'], payload)
        with patch('threat_agent.storage.time.time', return_value=12):
            pipeline.handle_json('fusion', 'MultiSrcFusData', 1, 10, FUSION['timestamp'], payload)
        with patch('threat_agent.storage.time.time', return_value=15):
            runtime = Runtime(store, model, service, pipeline)
            self.addCleanup(runtime.close)
            self.assertEqual(store.counts(), {
                'waiting_inbox': 2, 'oldest_waiting_inbox_age_ms': 5000,
                'pending_outbox': 0,
            })
            pipeline.handle_json('operation', 'OperationalElements', 0, 1,
                                 FUSION['timestamp'] - 1000, json.dumps(OPERATION).encode())
            self.assertEqual(store.counts(), {
                'waiting_inbox': 0, 'oldest_waiting_inbox_age_ms': 0, 'pending_outbox': 2,
            })
            for item in store.pending_outbox():
                store.mark_outbox_published(item['output_id'])
            self.assertEqual(store.counts()['pending_outbox'], 0)

    def test_duplicate_coordinate_has_one_outbox_result(self):
        with tempfile.TemporaryDirectory() as folder:
            store, pipeline = self.make_pipeline(folder)
            pipeline.handle_json('operation', 'OperationalElements', 0, 1,
                                 FUSION['timestamp'] - 1000, json.dumps(OPERATION).encode())
            payload = json.dumps(FUSION).encode()
            pipeline.handle_json('fusion', 'MultiSrcFusData', 1, 9, FUSION['timestamp'], payload)
            pipeline.handle_json('fusion', 'MultiSrcFusData', 1, 9, FUSION['timestamp'], payload)
            self.assertEqual(len(store.pending_outbox()), 1)
            store.close()

    def test_business_results_replace_previous_report_for_same_target(self):
        store = SQLiteStore(':memory:')
        self.addCleanup(store.close)
        service = SimpleNamespace(assess=lambda *args, **kwargs: {
            'status': 'ASSESSED', 'level': 3, 'risk_score': 52,
            'reasoning': '目标接近防护区',
        })
        pipeline = DurablePipeline(store, service, publish_mode='business')
        first = dict(FUSION, fusionId='first')
        second = dict(FUSION, fusionId='second')
        for offset, fusion in ((1, first), (2, second)):
            outcome = pipeline.handle_json('fusion', 'MultiSrcFusData', 0, offset,
                                           FUSION['timestamp'], json.dumps(fusion).encode())
            self.assertEqual(outcome['state'], 'DONE')
        rows = store.pending_outbox()
        self.assertEqual(len(rows), 1)
        self.assertEqual(json.loads(rows[0]['body'])['fusionId'], 'second')
        self.assertEqual(rows[0]['source_offset'], 2)
        store.mark_outbox_published(rows[0]['output_id'])
        third = dict(FUSION, fusionId='third')
        pipeline.handle_json('fusion', 'MultiSrcFusData', 0, 3,
                             FUSION['timestamp'], json.dumps(third).encode())
        self.assertEqual(store.db.execute('SELECT count(*) FROM outbox').fetchone()[0], 1)
        self.assertEqual(json.loads(store.pending_outbox()[0]['body'])['fusionId'], 'third')
        another = dict(FUSION, target_id='another-target', fusionId='other')
        pipeline.handle_json('fusion', 'MultiSrcFusData', 0, 4,
                             FUSION['timestamp'], json.dumps(another).encode())
        self.assertEqual(store.db.execute('SELECT count(*) FROM outbox').fetchone()[0], 2)

    def test_bad_message_isolated_and_error_published(self):
        with tempfile.TemporaryDirectory() as folder:
            store, pipeline = self.make_pipeline(folder)
            pipeline.handle_json('fusion', 'MultiSrcFusData', 1, 10, 1000, b'{bad')
            self.assertEqual(store.inbox_state('MultiSrcFusData', 1, 10), 'FAILED')
            outbox = store.pending_outbox()
            self.assertEqual(len(outbox), 1)
            self.assertEqual(outbox[0]['topic'], 'agent.test.errors.v1')
            store.close()

    def test_error_output_does_not_echo_untrusted_field_names(self):
        with tempfile.TemporaryDirectory() as folder:
            store, pipeline = self.make_pipeline(folder)
            try:
                outcome = pipeline.handle_json(
                    'fusion', 'test.input', 0, 1, 1, b'{"private-note": 1}'
                )
                self.assertEqual(outcome['error_code'], 'VALIDATION_ERROR')
                self.assertNotIn(b'private-note', store.pending_outbox()[0]['body'])
                self.assertNotIn('payload_sha256', json.loads(store.pending_outbox()[0]['body']))
            finally:
                store.close()

    def test_published_outbox_is_not_returned_after_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'agent.db'
            store, pipeline = self.make_pipeline(folder)
            pipeline.handle_json('fusion', 'MultiSrcFusData', 1, 10, 1000, b'{bad')
            item = store.pending_outbox()[0]
            store.mark_outbox_published(item['output_id'])
            store.close()
            reopened = SQLiteStore(path)
            self.assertEqual(reopened.pending_outbox(), [])
            reopened.close()

    def test_waiting_fusion_is_recovered_after_restart_window(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'agent.db'
            store, pipeline = self.make_pipeline(folder)
            pipeline.handle_json('fusion', 'MultiSrcFusData', 1, 9, FUSION['timestamp'],
                                 json.dumps(FUSION).encode())
            # Simulate a crash after the operation snapshot committed but before waiting replay.
            pipeline.service.accept_operation(
                OPERATION, FUSION['timestamp'] - 1000,
                {'topic': 'OperationalElements', 'partition': 0, 'offset': 1},
            )
            store.close()
            reopened = SQLiteStore(path)
            recovered = DurablePipeline(reopened, AssessmentService(reopened, FixedModel()))
            recovered.recover_waiting()
            self.assertEqual(reopened.inbox_state('MultiSrcFusData', 1, 9), 'DONE')
            self.assertEqual(len(reopened.pending_outbox()), 1)
            reopened.close()

    def test_record_metadata_supplies_optional_timestamp_and_fusion_id(self):
        with tempfile.TemporaryDirectory() as folder:
            store, pipeline = self.make_pipeline(folder)
            pipeline.handle_json('operation', 'OperationalElements', 0, 1,
                                 FUSION['timestamp'] - 1000, json.dumps(OPERATION).encode())
            fusion = dict(FUSION)
            del fusion['timestamp']
            del fusion['fusionId']
            outcome = pipeline.handle_json(
                'fusion', 'MultiSrcFusData', 2, 7, FUSION['timestamp'],
                json.dumps(fusion).encode(),
            )
            self.assertEqual(outcome['result']['status'], 'REQUIRES_REVIEW')
            self.assertEqual(outcome['result']['fusion_id'], 'kafka:MultiSrcFusData:2:7')
            self.assertEqual(outcome['result']['ingestion_defaults'],
                             ['timestamp_from_record', 'fusion_id_from_record'])
            store.close()

    def test_runtime_refuses_to_adopt_database_from_the_old_prototype(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'agent.db'
            legacy = SQLiteStore(path)
            legacy.ingest('fusion', 'old.input', 0, 1, 1000, b'{}')
            legacy.close()
            with patch.dict('os.environ', {'AGENT_DB_PATH': str(path)}, clear=True), patch(
                'threat_agent.runtime.create_model_from_env', return_value=FixedModel(),
            ):
                with self.assertRaises(ValueError):
                    runtime = build_runtime()
                    runtime.close()

    def test_runtime_refuses_database_marked_before_fixture_validation(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'agent.db'
            with sqlite3.connect(path) as connection:
                connection.execute('PRAGMA application_id=0x54413031')
            connection.close()
            with patch.dict('os.environ', {'AGENT_DB_PATH': str(path)}, clear=True), patch(
                'threat_agent.runtime.create_model_from_env', return_value=FixedModel(),
            ):
                with self.assertRaises(ValueError):
                    runtime = build_runtime()
                    runtime.close()

    def test_runtime_rejects_a_database_path_inside_the_checkout(self):
        path = Path(__file__).resolve().parent / 'should-not-open.db'
        with patch.dict('os.environ', {'AGENT_DB_PATH': str(path)}, clear=True), patch(
            'threat_agent.runtime.SQLiteStore', side_effect=AssertionError('database opened')
        ):
            with self.assertRaises(ValueError):
                build_runtime()

    def test_runtime_rejects_an_input_topic_outside_the_sandbox_before_storage(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(
            'os.environ', {'AGENT_DB_PATH': str(Path(folder) / 'agent.db')}, clear=True,
        ), patch('threat_agent.runtime.create_model_from_env', return_value=FixedModel()):
            runtime = build_runtime()
            try:
                with self.assertRaises(ValueError):
                    runtime.pipeline.handle_json('fusion', 'MultiSrcFusData', 0, 1, 1, b'{}')
                self.assertIsNone(runtime.store.inbox_state('MultiSrcFusData', 0, 1))
            finally:
                runtime.close()

    def test_a_business_shaped_report_on_a_test_topic_is_rejected_before_storage(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(
            'os.environ', {'AGENT_DB_PATH': str(Path(folder) / 'agent.db')}, clear=True,
        ), patch('threat_agent.runtime.create_model_from_env', return_value=FixedModel()):
            runtime = build_runtime()
            try:
                with self.assertRaises(ValueError):
                    runtime.pipeline.handle_json(
                        'operation', 'agent.test.operations.v1', 0, 1, 1000,
                        json.dumps(OPERATION).encode(),
                    )
                self.assertIsNone(runtime.store.inbox_state('agent.test.operations.v1', 0, 1))
            finally:
                runtime.close()

    def test_replay_cannot_replace_a_queued_body_with_an_authorized_fixture(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(
            'os.environ', {'AGENT_DB_PATH': str(Path(folder) / 'agent.db')}, clear=True,
        ), patch('threat_agent.runtime.create_model_from_env', return_value=FixedModel()):
            runtime = build_runtime()
            try:
                runtime.store.ingest(
                    'operation', 'agent.test.operations.v1', 0, 1, 1000, b'{}',
                )
                with self.assertRaises(ValueError):
                    runtime.pipeline.handle_json(
                        'operation', 'agent.test.operations.v1', 0, 1, 1000,
                        json.dumps(fixture_document('operation')).encode(),
                    )
                self.assertEqual(runtime.store.inbox_state('agent.test.operations.v1', 0, 1),
                                 'RECEIVED')
                self.assertIsNone(runtime.store.operation_at(1000))
            finally:
                runtime.close()

    @unittest.skipUnless(sys.platform == 'win32', 'Windows UNC path semantics')
    def test_network_share_path_is_rejected_before_filesystem_resolution(self):
        with patch.dict('os.environ', {
            'AGENT_DB_PATH': r'\\storage.example.test\synthetic\agent.db',
        }, clear=True), patch.object(
            Path, 'resolve', side_effect=AssertionError('network path was resolved'),
        ):
            with self.assertRaises(ValueError):
                build_runtime()

    @unittest.skipUnless(sys.platform == 'win32', 'Windows reparse-point attributes')
    def test_sqlite_wal_reparse_point_is_rejected_before_opening(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'agent.db'
            lstat = Path.lstat

            def filesystem_stat(entry):
                if entry.name == 'agent.db-wal':
                    return SimpleNamespace(st_file_attributes=0x400)
                return lstat(entry)

            with patch.dict('os.environ', {'AGENT_DB_PATH': str(path)}, clear=True), patch.object(
                Path, 'lstat', filesystem_stat
            ), patch('threat_agent.runtime.SQLiteStore', side_effect=AssertionError('database opened')):
                with self.assertRaises(ValueError):
                    build_runtime()

    def test_runtime_keeps_records_after_one_day_and_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'agent.db'
            start = 1_000_000
            timestamp = FUSION['timestamp']
            fusion = fixture_document('fusion')
            operation = fixture_document('operation')
            with patch.dict('os.environ', {'AGENT_DB_PATH': str(path)}, clear=True), patch(
                'threat_agent.runtime.create_model_from_env', return_value=FixedModel(),
            ), patch('threat_agent.storage.time.time', return_value=start) as clock:
                runtime = build_runtime()
                try:
                    runtime.pipeline.handle_json(
                        'operation', 'agent.test.operations.v1', 0, 1,
                        timestamp - 1000, json.dumps(operation).encode(),
                    )
                    runtime.pipeline.handle_json(
                        'fusion', 'agent.test.fusion.v1', 0, 1, timestamp,
                        json.dumps(fusion).encode(),
                    )
                    self.assertEqual(len(runtime.store.pending_outbox()), 1)
                    self.assertEqual(len(runtime.store.recent(dict(fusion, timestamp=timestamp))), 1)
                    clock.return_value = start + 23 * 3600
                    runtime.pipeline.handle_json(
                        'operation', 'agent.test.operations.v1', 0, 2,
                        timestamp + 1000, json.dumps(operation).encode(),
                    )
                    clock.return_value = start + 25 * 3600
                    # Records remain available after the former retention window.
                    self.assertEqual(len(runtime.store.pending_outbox()), 1)
                    self.assertEqual(len(runtime.store.recent(dict(fusion, timestamp=timestamp))), 1)
                    self.assertIsNotNone(runtime.store.operation_at(timestamp))
                finally:
                    runtime.close()
                reopened = build_runtime()
                try:
                    self.assertIsNotNone(reopened.store.operation_at(timestamp))
                    self.assertEqual(len(reopened.store.recent(dict(fusion, timestamp=timestamp))), 1)
                    self.assertEqual(reopened.store.inbox_state(
                        'agent.test.fusion.v1', 0, 1), 'DONE')
                    self.assertEqual(reopened.store.inbox_state('agent.test.operations.v1', 0, 2),
                                     'DONE')
                    self.assertEqual(len(reopened.store.pending_outbox()), 1)
                finally:
                    reopened.close()


if __name__ == '__main__':
    unittest.main()
