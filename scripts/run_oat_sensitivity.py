"""Plan and evaluate offline OAT sensitivity; never launches a replay."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend_nautilus.analysis.sensitivity_oat import OATError, build_oat_plan, evaluate_oat


def load_strategy(data):
    """Canonical view of the strategy exactly as the Nautilus Replay loads it."""
    from dataclasses import asdict
    from backend_nautilus.signals.strategy_loader import parse_strategy_dict
    return asdict(parse_strategy_dict(data))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    plan_cmd = sub.add_parser('plan', help='write neighbour YAML files and a plan')
    plan_cmd.add_argument('--yaml', required=True)
    plan_cmd.add_argument('--params', required=True, help='JSON mapping dotted YAML paths (e.g. required_conditions.0.value) to step, n_steps and optional min/max; integer fields require integer steps; out-of-bounds points are rejected')
    plan_cmd.add_argument('--out', required=True)
    evaluate_cmd = sub.add_parser('evaluate', help='evaluate fresh Replay results with matching dates, capital, leverage and costs using haircut-adjusted PnL; invalid neighbours count against robustness')
    evaluate_cmd.add_argument('--plan', required=True)
    evaluate_cmd.add_argument('--results', required=True, help='JSON file mapping point IDs to result directories')
    evaluate_cmd.add_argument('--out', required=True)
    args = parser.parse_args()
    try:
        if args.command == 'plan':
            plan, files = build_oat_plan(Path(args.yaml).read_bytes(), json.loads(Path(args.params).read_text(encoding='utf-8')),
                                         load_strategy=load_strategy)
            out = Path(args.out)
            out.mkdir(parents=True, exist_ok=True)
            for point in plan['points']:
                (out / (point['yaml_sha256'] + '.yaml')).write_bytes(files[point['point_id']])
            (out / 'plan.json').write_text(json.dumps(plan, sort_keys=True, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        else:
            plan = json.loads(Path(args.plan).read_text(encoding='utf-8'))
            results = json.loads(Path(args.results).read_text(encoding='utf-8'))
            report = evaluate_oat(plan, results)
            Path(args.out).write_text(json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    except (OATError, OSError, ValueError) as exc:
        parser.exit(2, f'error: {exc}\n')


if __name__ == '__main__':
    main()
