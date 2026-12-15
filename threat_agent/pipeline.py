"""Crash-recoverable ingestion pipeline shared by Kafka and local debugging."""
from __future__ import annotations

import json
import re
import time
from threading import RLock

from .core import ValidationError
from .response_adapter import UnpublishableAssessment, build_threat_result
from .sandbox import FixtureRejected, normalize_fixture


class _NonFiniteJSON(ValueError):
    pass


def _reject_non_finite_json(value):
    raise _NonFiniteJSON(f'non-finite JSON constant: {value}')


class DurablePipeline:
    def __init__(self, store, service, result_topic='agent.test.threat-results.v1',
                 error_topic='agent.test.errors.v1', input_topics=None, fixtures_only=False,
                 publish_mode='shadow'):
        if publish_mode not in ('shadow', 'business'):
            raise ValueError('publish_mode must be shadow or business')
        self.store = store
        self.service = service
        self.result_topic = result_topic
        self.error_topic = error_topic
        self.input_topics = input_topics
        self.fixtures_only = fixtures_only
        self.publish_mode = publish_mode
        self._lock = RLock()

    @staticmethod
    def _output_id(item, suffix):
        return '{}:{}:{}:{}'.format(item['topic'], item['partition'], item['offset'], suffix)

    def _outbox(self, item, topic, key, document, suffix, *, include_message_id=True,
                headers=None):
        output_id = self._output_id(item, suffix)
        if include_message_id:
            document['message_id'] = output_id
        body = json.dumps(
            document, ensure_ascii=False, separators=(',', ':'), allow_nan=False,
        ).encode('utf-8')
        outbox_headers = [['agent-message-id', output_id]]
        outbox_headers.extend(headers or [])
        return {
            'output_id': output_id,
            'topic': topic,
            'key': key,
            'body': body,
            'headers': outbox_headers,
        }

    def _fail(self, item, code):
        document = {
            'schema_version': 'agent-error-v1',
            'error_code': code,
            'source': {
                'topic': item['topic'], 'partition': item['partition'],
                'offset': item['offset'], 'timestamp': item['event_ms'],
            },
        }
        outbox = self._outbox(
            item, self.error_topic,
            '{}:{}:{}'.format(item['topic'], item['partition'], item['offset']).encode('utf-8'),
            document, 'error',
        )
        self.store.finish_with_outbox(item['inbox_id'], 'FAILED', outbox, code)
        return {'state': 'FAILED', 'error_code': code}

    def _process_fusion(self, item, document):
        identity = 'kafka:{}:{}:{}'.format(
            item['topic'], item['partition'], item['offset']
        )
        result = self.service.assess(
            document, event_ms=item['event_ms'], identity=identity
        )
        if result.get('status') == 'INSUFFICIENT_DATA' and 'operation' in result.get('missing_fields', []):
            self.store.set_inbox_state(item['inbox_id'], 'WAITING_OPERATION')
            return {'state': 'WAITING_OPERATION'}
        if self.publish_mode == 'business':
            try:
                output = build_threat_result(
                    document, result, send_time_ms=int(time.time() * 1000),
                )
            except UnpublishableAssessment:
                code = result.get('error_code')
                if not isinstance(code, str) or not re.fullmatch(r'[A-Z][A-Z0-9_]{1,63}', code):
                    code = 'ASSESSMENT_NOT_PUBLISHABLE'
                return self._fail(item, code)
            status = result['status']
            headers = [
                ['agent-assessment-status', status],
                ['agent-review-required', 'true' if status == 'REQUIRES_REVIEW' else 'false'],
                ['source-topic', item['topic']],
                ['source-partition', str(item['partition'])],
                ['source-offset', str(item['offset'])],
            ]
            outbox = self._outbox(
                item, self.result_topic, document['target_id'].encode('utf-8'),
                output, 'result', include_message_id=False, headers=headers,
            )
            self.store.finish_with_outbox(item['inbox_id'], 'DONE', outbox,
                                          replace_result=True)
            return {'state': 'DONE', 'result': result}
        envelope = {
            'schema_version': 'agent-threat-v1',
            'agent': result,
            'compatibility': result.get('compatibility'),
            'source': {
                'topic': item['topic'], 'partition': item['partition'],
                'offset': item['offset'], 'timestamp': item['event_ms'],
            },
        }
        key = '{}:{}'.format(document['reportingStation'], document['target_id']).encode('utf-8')
        outbox = self._outbox(item, self.result_topic, key, envelope, 'result')
        self.store.finish_with_outbox(item['inbox_id'], 'DONE', outbox)
        return {'state': 'DONE', 'result': result}

    def _process(self, item):
        try:
            document = json.loads(
                item['body'].decode('utf-8'), parse_constant=_reject_non_finite_json,
            )
            if not isinstance(document, dict):
                raise ValidationError('message root must be an object')
            if item['kind'] == 'operation':
                source = {
                    'topic': item['topic'], 'partition': item['partition'],
                    'offset': item['offset'], 'timestamp': item['event_ms'],
                }
                self.service.accept_operation(document, item['event_ms'], source)
                self.store.finish_with_outbox(item['inbox_id'], 'DONE')
                self.recover_waiting()
                return {'state': 'DONE'}
            if item['kind'] == 'fusion':
                return self._process_fusion(item, document)
            raise ValidationError('unsupported message kind')
        except (UnicodeDecodeError, json.JSONDecodeError, _NonFiniteJSON):
            return self._fail(item, 'INVALID_JSON')
        except ValidationError:
            return self._fail(item, 'VALIDATION_ERROR')
        except Exception:
            return self._fail(item, 'PROCESSING_ERROR')

    def _check_input(self, kind, topic):
        if self.input_topics is not None and self.input_topics.get(kind) != topic:
            raise ValueError('input topic is outside the sandbox')

    def handle_json(self, kind, topic, partition, offset, event_ms, body, *,
                    record_fixture_rejection=False):
        self._check_input(kind, topic)
        rejected = False
        if self.fixtures_only:
            try:
                body = normalize_fixture(kind, body)
            except FixtureRejected:
                if not record_fixture_rejection:
                    raise
                # Only coordinates and a fixed error code may survive a rejection.
                body = b''
                rejected = True
        with self._lock:
            item, inserted = self.store.ingest(kind, topic, partition, offset, event_ms, body)
            if self.fixtures_only and (item['body'] != body or item['kind'] != kind):
                raise FixtureRejected('stored record does not match the sandbox fixture')
            if not inserted and item['state'] != 'RECEIVED':
                if kind == 'operation' and item['state'] == 'DONE':
                    self.recover_waiting()
                return {'state': item['state'], 'duplicate': True}
            if rejected:
                return self._fail(item, 'SANDBOX_FIXTURE_REJECTED')
            return self._process(item)

    def recover_waiting(self):
        """Idempotently close the crash window after an operation snapshot commits."""
        with self._lock:
            processed = 0
            for waiting in self.store.waiting_fusions():
                self._check_input(waiting['kind'], waiting['topic'])
                if self.fixtures_only and waiting['body'] != normalize_fixture(
                        waiting['kind'], waiting['body']):
                    raise FixtureRejected('stored record does not match the sandbox fixture')
                try:
                    outcome = self._process(waiting)
                    if outcome.get('state') != 'WAITING_OPERATION':
                        processed += 1
                except Exception:  # one corrupt stored record cannot stop recovery
                    self._fail(waiting, 'REPROCESSING_ERROR')
                    processed += 1
            return processed

    def purge_expired(self):
        with self._lock:
            return self.store.purge_expired()
