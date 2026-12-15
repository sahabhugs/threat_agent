import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from email.message import Message
from io import BytesIO, StringIO
from pathlib import Path
from types import ModuleType
from unittest.mock import patch
from urllib.response import addinfourl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from threat_agent.core import MemoryStore
from threat_agent.model import (
    LlamaCppModel, LocalModel, ModelError, OpenAICompatibleModel, create_model_from_env,
)
from threat_agent.storage import SQLiteStore
import local_model_smoke
from test_workflow import FixedModel


class TransportTest(unittest.TestCase):
    def test_model_prompt_uses_external_level_direction(self):
        captured = {}

        def receive(url, body, timeout):
            captured.update(body)
            return {'choices': [{'message': {'content': json.dumps({
                'level': 1, 'risk_score': 90, 'confidence': .8,
                'reasoning': 'x',
                'key_factors': [{'statement': 'x', 'refs': ['/fusion/speed'],
                                 'claim': {'kind': 'numeric_equals', 'value': 10}}],
                'uncertainties': []})}}]}

        LocalModel('http://127.0.0.1:8081/v1/chat/completions', 'fixture',
                   post=receive).assess({'fusion': {'speed': 10}})

        system_prompt = captured['messages'][0]['content']
        self.assertIn('数值越小，威胁等级越高', system_prompt)
        self.assertIn('1=超严重威胁', system_prompt)
        self.assertIn('5=正常', system_prompt)
        self.assertNotIn('数值越大等级越高', system_prompt)

    def test_sqlite_snapshot_survives_reopen(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'agent.db'
            first = SQLiteStore(path)
            first.add_operation({'plan_id': 'p1'}, 100)
            first.add_target({'target_id': 't', 'reportingStation': 's', 'timestamp': 101})
            first.close()
            second = SQLiteStore(path)
            self.assertEqual(second.operation_at(101)['plan_id'], 'p1')
            self.assertEqual(len(second.recent({'target_id': 't', 'reportingStation': 's', 'timestamp': 102})), 1)
            second.close()

    def test_local_model_parses_bounded_structured_response(self):
        calls = []
        def post(url, body, timeout):
            calls.append((url, body, timeout))
            return {'choices': [{'message': {'content': json.dumps({'level': 3, 'risk_score': 50, 'confidence': .6, 'reasoning': 'x', 'key_factors': [{'statement':'x','refs':['/fusion/speed']}], 'uncertainties': []})}}]}
        model = LocalModel('http://127.0.0.1:8081/v1/chat/completions', 'local', post=post)
        self.assertEqual(model.assess({'fusion': {'speed': 10}})['level'], 3)
        self.assertEqual(calls[0][1]['temperature'], 0)

    def test_model_connection_failure_is_explicit(self):
        def fail(url, body, timeout):
            raise OSError('offline')
        with self.assertRaises(ModelError):
            LocalModel('http://127.0.0.1:8081/v1/chat/completions', 'local', post=fail).assess({})

    def test_adapter_rejects_external_http_and_https_endpoints(self):
        with self.assertRaises(ValueError):
            OpenAICompatibleModel('http://models.example.test/v1/chat/completions', 'x',
                                  api_key='secret')
        with self.assertRaises(ValueError):
            OpenAICompatibleModel('https://models.example.test/v1/chat/completions', 'x',
                                  api_key='secret')

    def test_runtime_rejects_remote_model_even_with_credentials(self):
        with patch.dict('os.environ', {
            'AGENT_MODEL_BACKEND': 'openai_compatible',
            'AGENT_MODEL_URL': 'https://models.example.test/v1/chat/completions',
            'AGENT_MODEL_ID': 'example',
            'AGENT_MODEL_API_KEY': 'test-only',
        }, clear=True):
            with self.assertRaises(ValueError):
                create_model_from_env()

    def test_local_transport_ignores_environment_http_proxy(self):
        hosts = []

        def receive(handler, request):
            hosts.append(request.host)
            return http_reply(request, 200)

        with patch.dict('os.environ', {'http_proxy': 'http://proxy.example.test:8080'},
                        clear=True), patch('urllib.request._opener', None), patch(
            'urllib.request.HTTPHandler.http_open', new=receive
        ):
            model = LocalModel('http://127.0.0.1:8081/v1/chat/completions', 'example')
            self.assertEqual(model.assess({}), {})
        self.assertEqual(hosts, ['127.0.0.1:8081'])

    def test_local_transport_does_not_follow_redirects(self):
        hosts = []

        def receive(handler, request):
            hosts.append(request.host)
            if request.host == '127.0.0.1:8081':
                return http_reply(request, 302, location='http://models.example.test/redirect')
            return http_reply(request, 200)

        with patch.dict('os.environ', {}, clear=True), patch(
            'urllib.request._opener', None
        ), patch('urllib.request.HTTPHandler.http_open', new=receive):
            model = LocalModel('http://127.0.0.1:8081/v1/chat/completions', 'example')
            with self.assertRaises(ModelError):
                model.assess({})
        self.assertEqual(hosts, ['127.0.0.1:8081'])

    def test_embedded_llama_uses_same_structured_contract(self):
        class FakeLlama:
            def create_chat_completion(self, **kwargs):
                self.kwargs = kwargs
                return {'choices': [{'message': {'content': json.dumps({
                    'level': 2, 'risk_score': 75, 'confidence': .7, 'reasoning': 'x',
                    'key_factors': [{'statement': 'x', 'refs': ['/fusion/speed']}],
                    'uncertainties': []
                })}}]}
        backend = FakeLlama()
        model = LlamaCppModel('unused.gguf', llm=backend)
        self.assertEqual(model.assess({'fusion': {'speed': 10}})['level'], 2)
        self.assertEqual(backend.kwargs['temperature'], 0)

    def test_cli_smoke_only_uses_built_in_fixture_and_prints_status(self):
        model = FixedModel()
        output = StringIO()
        with patch.object(local_model_smoke, 'LlamaCppModel', return_value=model), patch.object(
            sys, 'argv', ['local_model_smoke', '--model', 'fake.gguf']
        ), redirect_stdout(output):
            local_model_smoke.main()
        self.assertEqual(model.evidence, {'observation_counts': [0, 0, 0, 0]})
        report = json.loads(output.getvalue())
        self.assertEqual(report['status'], 'REQUIRES_REVIEW')
        self.assertNotIn('target_id', report)
        self.assertNotIn('key_factors', report)

    def test_cli_smoke_reports_model_load_failure_without_local_details(self):
        output = StringIO()
        with patch.object(local_model_smoke, 'LlamaCppModel', side_effect=ModelError('private path')), patch.object(
            sys, 'argv', ['local_model_smoke', '--model', 'fake.gguf']
        ), redirect_stdout(output), self.assertRaises(SystemExit) as exc:
            local_model_smoke.main()
        self.assertEqual(exc.exception.code, 2)
        self.assertEqual(json.loads(output.getvalue()),
                         {'status': 'FAILED', 'error_code': 'MODEL_UNAVAILABLE'})

    @unittest.skipUnless(sys.platform == 'win32', 'Windows UNC path semantics')
    def test_embedded_backend_rejects_network_model_path_before_loading(self):
        module = ModuleType('llama_cpp')

        def forbid_load(**options):
            raise AssertionError('network model load attempted')

        module.Llama = forbid_load
        with patch.dict(sys.modules, {'llama_cpp': module}):
            with self.assertRaises(ModelError):
                LlamaCppModel(r'\\models.example.test\weights\demo.gguf')


def http_reply(request, code, location=None):
    headers = Message()
    if location:
        headers['Location'] = location
    response = addinfourl(BytesIO(b'{"choices":[{"message":{"content":"{}"}}]}'),
                          headers, request.full_url, code)
    response.msg = 'Test response'
    return response
