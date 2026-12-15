"""Evaluate or compare existing offline Agent records."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from threat_agent.evaluation import (
    parse_json, parse_jsonl, build_benchmark_manifest, evaluate_benchmark,
)
from threat_agent.scoring_standard_loader import ScoringStandardLoader
from threat_agent.artifact_io import ensure_distinct_output, write_json_artifact
from threat_agent.score_comparison import compare_recorded_scores


def main(argv=None):
    parser = argparse.ArgumentParser(description='Independent, offline Agent benchmark; no model calls or training')
    commands = parser.add_subparsers(dest='command', required=True)
    manifest_parser = commands.add_parser('manifest', help='validate adjudicated samples and train/benchmark isolation')
    manifest_parser.add_argument('--samples', required=True, type=Path)
    manifest_parser.add_argument('--output', required=True, type=Path)
    evaluation_parser = commands.add_parser('evaluate', help='score recorded predictions against independent human Gold')
    for flag in ('samples', 'predictions', 'manifest', 'run-manifest', 'standard', 'output'):
        evaluation_parser.add_argument('--' + flag, required=True, type=Path)
    evaluation_parser.add_argument('--allow-simulation', action='store_true',
                                   help='explicitly label simulated/mixed reports as non-real-world validation')
    evaluation_parser.add_argument('--confidence-bins', type=int, default=10)
    comparison_parser = commands.add_parser('compare-scores', help='compare previously recorded A/B scores')
    for flag in ('samples', 'predictions-a', 'predictions-b', 'output'):
        comparison_parser.add_argument('--' + flag, required=True, type=Path)
    args = parser.parse_args(argv)
    inputs = {name: value for name, value in vars(args).items() if isinstance(value, Path) and name != 'output'}
    try:
        ensure_distinct_output(args.output, inputs.values())
        snapshots = {role: path.read_bytes() for role, path in inputs.items()}
        texts = {role: content.decode('utf-8-sig') for role, content in snapshots.items()}
        samples = parse_jsonl(texts['samples'])
        if args.command == 'manifest':
            report = build_benchmark_manifest(samples)
        elif args.command == 'compare-scores':
            report = compare_recorded_scores(
                samples, parse_jsonl(texts['predictions_a']), parse_jsonl(texts['predictions_b']))
        else:
            report = evaluate_benchmark(
                samples, parse_jsonl(texts['predictions']), parse_json(texts['manifest']),
                parse_json(texts['run_manifest']), ScoringStandardLoader().loads(texts['standard']),
                allow_simulation=args.allow_simulation, confidence_bins=args.confidence_bins)
        if args.command in ('evaluate', 'compare-scores'):
            report['source_files'] = {
                role: {'file_name': inputs[role].name} for role in snapshots
            }
        write_json_artifact(args.output, report, inputs.values())
    except (OSError, ValueError, TypeError, KeyError, UnicodeError) as exc:
        print(f'benchmark failed: {exc}', file=sys.stderr)
        return 1
    print(f'{args.command} written to {args.output}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
