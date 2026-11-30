"""Train the dependency-free threat evaluation classifier."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from threat_agent.evaluation_training import train_and_write_artifacts


def main():
    parser = argparse.ArgumentParser(description='Train a threat-level evaluation model')
    parser.add_argument('--input', required=True, type=Path, help='fusion messages JSONL')
    parser.add_argument('--responses', required=True, type=Path, help='labeled response JSON array')
    parser.add_argument('--output-dir', required=True, type=Path, help='artifact output directory')
    parser.add_argument('--seed', type=int, default=612)
    args = parser.parse_args()
    try:
        report = train_and_write_artifacts(args.input, args.responses, args.output_dir, seed=args.seed)
    except (OSError, ValueError) as exc:
        print(f'training failed: {exc}', file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0 if report['model_acceptance']['eligible_for_deployment'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
