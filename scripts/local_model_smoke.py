"""Check the local model connection with an inert, built-in fixture."""
import argparse
import json
import sys
from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVICE_ROOT))

from threat_agent.core import AssessmentService, MemoryStore
from threat_agent.model import LlamaCppModel
from threat_agent.sandbox import fixture_document


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--model', required=True)
    parser.add_argument('--threads', type=int, default=6)
    parser.add_argument('--context', type=int, default=3072)
    args = parser.parse_args()

    model = LlamaCppModel(
        args.model, n_ctx=args.context, n_threads=args.threads, n_gpu_layers=0
    )
    service = AssessmentService(MemoryStore(), model)
    service.accept_operation(fixture_document('operation'), 1000)
    result = service.assess(fixture_document('fusion'), event_ms=2000, identity='local-demo')
    code = result.get('error_code')
    print(json.dumps({'status': result['status'], 'error_code': code}))
    if code != 'NO_SENSOR_EVIDENCE':
        raise SystemExit(2)


if __name__ == '__main__':
    main()
