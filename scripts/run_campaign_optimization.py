"""Run an IS-only staged optimization in one bound child process group."""
import argparse
from datetime import date
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend_nautilus.analysis.optimization_grid import build_grid_plan
from backend_nautilus.campaign.maker_replay import (
    MAKER_SHORTLIST_REASON, is_maker_screening, maker_grid_shortlist, maker_metrics, maker_replay_argv,
)
from backend_nautilus.campaign.oat_policy import replay_identity
from backend_nautilus.campaign.optimization_policy import (
    SHORTLIST_POLICY, _number, _trades_pnl, complete_cribado, cribado_point_evidence, objective, select_winner, shortlist,
    validate_declaration, verdict,
)
from backend_nautilus.signals.strategy_loader import parse_strategy_dict
from scripts.run_campaign_sensitivity import ChildBinding, ISWindow


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def execute(args, runner=None):
    out = Path(args.out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    artifact_path = out / 'optimization.json'
    # Invalidate previous evidence without deleting files; interrupted work cannot
    # be mistaken for a completed run. A stale winner is invalidated as well.
    artifact_path.write_text('{"status":"running"}', encoding='utf-8')
    (out / 'winner.yaml').write_bytes(b'')
    try:
        context = [getattr(args, key, None) for key in ('db_path', 'campaign_id', 'candidate_id', 'timestamp')]
        if any(value is not None for value in context) and any(value is None for value in context):
            raise ValueError('incomplete campaign ledger context')
        brief = None
        if all(value is None for value in context):
            print('No campaign database context; dispatch ledger recording skipped.', file=sys.stderr)
        else:
            from backend_nautilus.campaign.store import CampaignStore
            with CampaignStore(context[0], read_only=True) as ledger:
                campaign = ledger.get_campaign_full(context[1])
                if campaign is None:
                    raise ValueError('campaign not found')
                brief = json.loads(campaign['brief_json'])
        name = Path(args.yaml).stem
        if not name.isascii() or not name.replace('_', '').isalnum():
            return 2
        start, end = date.fromisoformat(args.is_from), date.fromisoformat(args.is_to)
        if start.isoformat() != args.is_from or end.isoformat() != args.is_to or not ISWindow(args.is_from, args.is_to).contains(args.is_from, args.is_to):
            return 2
        source = Path(args.yaml).read_bytes()
        config = validate_declaration(json.loads(args.opt_json))
        plan, files = build_grid_plan(source, config['parameters'], config['max_points'], load_strategy=parse_strategy_dict)
        identity = replay_identity(args.is_from, args.is_to)
        binding = _digest(json.dumps([plan['plan_sha256'], args.is_from, args.is_to, args.capital, args.leverage, identity], separators=(',', ':'), allow_nan=False).encode())
        progress_path = out / 'progress.json'
        try:
            progress = json.loads(progress_path.read_bytes())
            if not isinstance(progress, dict) or progress.get('binding') != binding or not isinstance(progress.get('points'), dict):
                raise ValueError('binding mismatch')
        except (OSError, ValueError):
            progress = {'binding': binding, 'points': {}}
        if runner is None:
            runner = ChildBinding().run

        def run_point(point, stage):
            point_id = point['point_id']
            directory = out / stage / point_id
            metrics_path = directory / 'metrics.json'
            key = stage + '/' + point_id
            previous = progress['points'].get(key)
            mode = 'compat_fixed_slippage' if stage == 'cribado' else 'nautilus_trade_fill'
            maker_flags = maker_replay_argv(files[point_id])

            def read_valid():
                data = metrics_path.read_bytes()
                item = json.loads(data)
                if not isinstance(item, dict) or item.get('strategy_yaml_sha256') != point['yaml_sha256'] or (item.get('date_from'), item.get('date_to')) != (args.is_from, args.is_to) or item.get('execution_mode') != mode:
                    raise ValueError('metrics context mismatch')
                if stage == 'cribado' and is_maker_screening(item) != bool(maker_flags):
                    raise ValueError('Cribado execution labeling differs from the strategy')
                return data, item

            try:
                data, item = read_valid()
                if not isinstance(previous, dict) or previous.get('yaml_sha256') != point['yaml_sha256'] or previous.get('metrics_sha256') != _digest(data) or item.get('result_class') != ('SCREENING' if stage == 'cribado' else 'VALIDATED'):
                    raise ValueError('unverified progress')
            except (OSError, ValueError, TypeError):
                strategy_dir = out / 'strategies' / point_id
                strategy_dir.mkdir(parents=True, exist_ok=True)
                (strategy_dir / (name + '.yaml')).write_bytes(files[point_id])
                directory.mkdir(parents=True, exist_ok=True)
                # Invalidate an old metrics file before dispatch so a child that
                # exits successfully without writing cannot reuse stale evidence.
                metrics_path.write_bytes(b'{}')
                command = [sys.executable, str(ROOT / 'scripts/run_backtest_nautilus.py'), '--strategy', name, '--strategies-dir', str(strategy_dir), '--from', args.is_from, '--to', args.is_to]
                if brief is not None:
                    from backend_nautilus.campaign.driver import brief_execution_argv
                    command += brief_execution_argv(brief, stage=stage)
                else:
                    if args.capital is not None:
                        command += ['--capital', str(args.capital)]
                    if args.leverage is not None:
                        command += ['--leverage', str(args.leverage)]
                if stage == 'cribado':
                    command += ['--use-nautilus-cache', '--execution-mode', 'compat_fixed_slippage']
                else:
                    command += maker_flags
                command += ['--output', str(directory), '--yes']
                # JD-A-106: mark the dispatch BEFORE running so an interrupted point is
                # still counted as a DSR trial by the parent.
                dispatched = progress.setdefault('dispatched', {})
                previous_dispatch = dispatched.get(key)
                dispatched[key] = point['yaml_sha256']
                progress_path.write_text(json.dumps(progress, sort_keys=True), encoding='utf-8')
                dispatch_id = None
                if context[0] is not None:
                    from backend_nautilus.campaign.store import CampaignStore
                    from backend_nautilus.campaign.search_cost import dispatch_trial_identity
                    trial = dispatch_trial_identity(point['yaml_sha256'], args.is_from, args.is_to, brief)
                    plan_digest = getattr(args, 'plan_digest', None)
                    if plan_digest is not None:
                        if not isinstance(plan_digest, str) or not plan_digest:
                            raise ValueError('invalid plan digest')
                        trial = json.dumps({**json.loads(trial), 'plan_digest': plan_digest}, sort_keys=True, separators=(',', ':'))
                    with CampaignStore(context[0], create=False) as ledger:
                        dispatch_id = ledger.record_dispatch_started(context[1], context[2], 'optimization', stage,
                                                                     trial, 'selection', context[3])
                try:
                    child = runner(command)
                except OSError:
                    if dispatch_id is not None:
                        with CampaignStore(context[0], create=False) as ledger:
                            ledger.record_dispatch_outcome(dispatch_id, 'not_started', context[3])
                    if previous_dispatch is None:
                        dispatched.pop(key, None)
                    else:
                        dispatched[key] = previous_dispatch
                    progress_path.write_text(json.dumps(progress, sort_keys=True), encoding='utf-8')
                    raise
                if child.returncode != 0:
                    raise ValueError('child failed')
                data, item = read_valid()
                progress['points'][key] = {'yaml_sha256': point['yaml_sha256'], 'metrics_sha256': _digest(data)}
                progress_path.write_text(json.dumps(progress, sort_keys=True), encoding='utf-8')
            entry = {'result_dir': str(directory), 'metrics_sha256': _digest(data)}
            if stage == 'cribado':
                entry.update(cribado_point_evidence(item, config['min_trades']))
            else:
                values = _trades_pnl(item)
                entry.update(trades=values[0] if values else None, pnl=values[1] if values else None)
                entry.update(maker_metrics(item))
                dd = item.get('max_drawdown_abs')
                score = objective(item, config['min_trades'])
                entry.update(max_drawdown_abs=dd if _number(dd) else None, objective=score, selectable=score is not None)
            return entry, item

        points, kept, cribado_metrics = [], {}, {}
        for point in plan['points']:
            entry, metrics = run_point(point, 'cribado')
            if (is_maker_screening(metrics) or config.get('shortlist_policy') == 'cribado-plateau-v1') and not complete_cribado(metrics, args.is_from, args.is_to):
                raise ValueError('incomplete or invalid cribado coverage')
            cribado_metrics[point['point_id']] = metrics
            points.append({'point_id': point['point_id'], 'yaml_sha256': point['yaml_sha256'], 'cribado': entry})
            if entry['kept']:
                kept[point['point_id']] = entry['pnl']
        policy = config.get('shortlist_policy', SHORTLIST_POLICY)
        selection_diagnostics = None
        maker_chosen = maker_grid_shortlist(plan['points'], cribado_metrics, config['shortlist_k'])
        if maker_chosen is not None:
            chosen = maker_chosen
        elif policy == 'cribado-plateau-v1':
            from backend_nautilus.campaign.plateau import select_plateau
            selection_diagnostics = select_plateau(plan['points'], cribado_metrics, config['shortlist_k'], config['min_trades'])
            chosen = selection_diagnostics['shortlist']
        else:
            chosen = shortlist(plan['points'], kept, config['shortlist_k'])
        results = {}
        for point, row in zip(plan['points'], points):
            if point['point_id'] in chosen:
                row['replay'], results[point['point_id']] = run_point(point, 'replay')
        selected = [point for point in plan['points'] if point['point_id'] in chosen]
        winner = select_winner(selected, results, config['min_trades'])
        result = verdict(selected, results, config['min_trades'])
        if replay_identity(args.is_from, args.is_to) != identity:
            return 1
        if winner is not None:
            (out / 'winner.yaml').write_bytes(files[winner['point_id']])
        artifact = {'status': 'complete', 'plan_sha256': plan['plan_sha256'], 'base_yaml_sha256': _digest(source), 'replay_identity': identity, 'thresholds': config, 'points': points, 'shortlist': chosen, 'shortlist_policy': policy, 'winner': winner, 'verdict': result.value}
        if maker_chosen is not None:
            artifact['shortlist_reason'] = MAKER_SHORTLIST_REASON
        if selection_diagnostics is not None:
            artifact['selection_diagnostics'] = selection_diagnostics
        artifact_path.write_text(json.dumps(artifact, sort_keys=True, allow_nan=False), encoding='utf-8')
        return 0
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return 1


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--yaml', required=True)
    parser.add_argument('--opt-json', required=True)
    parser.add_argument('--is-from', required=True)
    parser.add_argument('--is-to', required=True)
    parser.add_argument('--out-dir', required=True)
    parser.add_argument('--capital', type=float, default=None)
    parser.add_argument('--leverage', type=int, default=None)
    parser.add_argument('--db-path', help='Campaign database for dispatch accounting')
    parser.add_argument('--campaign-id', help='Campaign owning the dispatches')
    parser.add_argument('--candidate-id', help='Candidate owning the dispatches')
    parser.add_argument('--timestamp', type=int, help='Caller-supplied dispatch timestamp in milliseconds')
    parser.add_argument('--plan-digest', help='Optimization plan identity for dispatch accounting')
    # JobManager appends these arguments to every spawned CLI. The evidence is
    # written under --out-dir; its generic output path is deliberately unused.
    parser.add_argument('--output', help=argparse.SUPPRESS)
    parser.add_argument('--yes', action='store_true', help=argparse.SUPPRESS)
    return execute(parser.parse_args())


if __name__ == '__main__':
    sys.exit(main())
