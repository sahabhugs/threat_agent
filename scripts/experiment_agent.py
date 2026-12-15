"""Offline calibration and recorded-run ablation; no production Agent changes."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from threat_agent.ablation import compare_ablation
from threat_agent.calibration import fit_calibration, evaluate_calibration, validate_calibrator
from threat_agent.evaluation import parse_json, parse_jsonl
from threat_agent.scoring_standard_loader import ScoringStandardLoader
from threat_agent.artifact_io import ensure_distinct_output, write_json_artifact


def main(argv=None):
    parser = argparse.ArgumentParser(description='Offline confidence calibration and recorded ablation comparison')
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('fit-calibration', 'evaluate-calibration'):
        command = commands.add_parser(name)
        for flag in ('samples', 'predictions', 'manifest', 'run-manifest', 'standard', 'output'):
            command.add_argument('--' + flag, required=True, type=Path)
        command.add_argument('--allow-simulation', action='store_true')
        if name == 'evaluate-calibration':
            command.add_argument('--calibrator', required=True, type=Path)
            command.add_argument('--confidence-bins', type=int, default=10)
    compare = commands.add_parser('compare-ablation')
    compare.add_argument('--plan', required=True, type=Path)
    compare.add_argument('--output', required=True, type=Path)
    args = parser.parse_args(argv)
    inputs = {name: path for name, path in vars(args).items() if isinstance(path, Path) and name != 'output'}
    try:
        snapshots = {role: path.read_bytes() for role, path in inputs.items()}
        if args.command == 'compare-ablation':
            plan = parse_json(snapshots['plan'].decode('utf-8-sig'))
            if not isinstance(plan, dict) or not isinstance(plan.get('runs'), list):
                raise ValueError('ablation plan must contain recorded runs')
            reports = {}
            for row in plan['runs']:
                if (not isinstance(row, dict) or not isinstance(row.get('name'), str)
                        or not isinstance(row.get('report_file'), str) or row['name'] in reports):
                    raise ValueError('invalid ablation report entry')
                role = 'report:' + row['name']
                inputs[role] = (args.plan.parent / row['report_file']).resolve()
                snapshots[role] = inputs[role].read_bytes()
                reports[row['name']] = parse_json(snapshots[role].decode('utf-8-sig'))
            report = compare_ablation(plan, reports)
        else:
            texts = {role: content.decode('utf-8-sig') for role, content in snapshots.items()}
            common = (parse_jsonl(texts['samples']), parse_jsonl(texts['predictions']),
                      parse_json(texts['manifest']), parse_json(texts['run_manifest']),
                      ScoringStandardLoader().loads(texts['standard']))
            if args.command == 'fit-calibration':
                report = fit_calibration(*common, allow_simulation=args.allow_simulation)
            else:
                report = evaluate_calibration(*common, parse_json(texts['calibrator']),
                                               allow_simulation=args.allow_simulation,
                                               confidence_bins=args.confidence_bins)
        ensure_distinct_output(args.output, inputs.values())
        report['source_files'] = {
            role: {'file_name': inputs[role].name} for role in snapshots
        }
        if args.command == 'fit-calibration':
            validate_calibrator(report)
        write_json_artifact(args.output, report, inputs.values())
    except (OSError, ValueError, TypeError, KeyError, UnicodeError) as exc:
        print(f'experiment failed: {exc}', file=sys.stderr)
        return 1
    print(f'{args.command} written to {args.output}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
