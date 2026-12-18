"""Run the approved true-WFO grid in a bound child process group."""
import argparse
import asyncio
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend_nautilus.analysis.optimization_grid import build_grid_plan
from backend_nautilus.campaign.oat_policy import replay_identity
from backend_nautilus.campaign.optimization_policy import validate_declaration, validate_true_wfo
from backend_nautilus.campaign.true_wfo_runner import run_true_wfo
from backend_nautilus.signals.strategy_loader import parse_strategy_dict
from scripts.run_campaign_sensitivity import ChildBinding, ISWindow


def digest(data):
    return hashlib.sha256(data).hexdigest()


def atomic_json(path, value):
    payload = json.dumps(value, sort_keys=True, allow_nan=False).encode('utf-8')
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temporary = handle.name
            handle.write(payload)
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            os.unlink(temporary)


def engine_identity():
    from backend_nautilus.campaign.true_wfo import runtime_engine_provenance
    return runtime_engine_provenance()


def execute(args, runner=None):
    try:
        out = Path(args.out_dir).resolve()
        if out == (ROOT / 'data').resolve() or (ROOT / 'data').resolve() in out.parents:
            raise ValueError('output cannot be in production data')
        artifact = out / 'true_wfo.json'
        context = [getattr(args, key, None) for key in ('db_path', 'campaign_id', 'candidate_id', 'timestamp')]
        if any(x is None for x in context) and any(x is not None for x in context):
            raise ValueError('incomplete campaign ledger context')
        brief = None
        candidate = None
        if context[0] is not None:
            from backend_nautilus.campaign.store import CampaignStore
            with CampaignStore(context[0], read_only=True) as store:
                campaign = store.get_campaign_full(context[1])
                candidate = store.get_candidate_full(context[2])
                if campaign is None or candidate is None or candidate['campaign_id'] != context[1]:
                    raise ValueError('campaign or candidate not found')
                if [args.is_from, args.is_to] != [campaign['is_from'], campaign['is_to']]:
                    raise ValueError('campaign IS window mismatch')
                brief = json.loads(campaign['brief_json'])
        name = Path(args.yaml).stem
        if not name.isascii() or not name.replace('_', '').isalnum() or not ISWindow(args.is_from, args.is_to).contains(args.is_from, args.is_to):
            raise ValueError('invalid strategy or window')
        source = Path(args.yaml).read_bytes()
        optimization = validate_declaration(json.loads(args.opt_json))
        declaration = validate_true_wfo(json.loads(args.true_wfo_json), optimization)
        if candidate is not None:
            from backend_nautilus.approval.true_wfo_checkpoint import approved_declaration
            from backend_nautilus.campaign.authoring import compute_params_sha256
            approved = approved_declaration(candidate)
            if digest(source) != candidate['yaml_sha256'] or approved is None:
                raise ValueError('candidate YAML or approval mismatch')
            canonical = lambda obj: compute_params_sha256(json.dumps(obj))
            if any(canonical(actual) != canonical(expected) for actual, expected in
                   zip((optimization, declaration), approved)):
                raise ValueError('approved declaration mismatch')
        grid_source = source
        if candidate is not None:
            from backend_nautilus.campaign.true_wfo import pre_mint_base_yaml
            with CampaignStore(context[0], read_only=True) as store:
                grid_source = pre_mint_base_yaml(store, context[1], context[2], source, candidate['yaml_sha256'])
        plan, files = build_grid_plan(grid_source, optimization['parameters'], optimization['max_points'], load_strategy=parse_strategy_dict)
        from backend_nautilus.campaign.true_wfo import budget_admitted, estimate_budget
        if not budget_admitted(len(plan['points']), declaration['budget_margin'], args.run_timeout_s):
            raise ValueError(f"true WFO budget exceeded: projected {estimate_budget(len(plan['points']), declaration['budget_margin']):.1f}s exceeds --run-timeout-s {args.run_timeout_s}s")
        identity = replay_identity(args.is_from, args.is_to)
        selection_plan_digest = None
        if candidate is not None and getattr(args, 'plan_digest', None):
            from backend_nautilus.approval.optimization_checkpoint import plan_digest
            supplied = args.plan_digest
            window = (args.is_from, args.is_to)
            if supplied == plan_digest(plan['plan_sha256'], window, identity, candidate['approved_params_sha256']):
                normalized = json.loads(candidate['params_json'])
                normalized['true_wfo']['budget_margin'] = 0.0
                budget_free_approval = compute_params_sha256(json.dumps(normalized))
                selection_plan_digest = plan_digest(plan['plan_sha256'], window, identity, budget_free_approval)
        from backend_nautilus.campaign.true_wfo import brief_initial_capital, brief_trial_economics
        economics = brief_trial_economics(brief if brief is not None else {'execution': {
            k: v for k, v in {'capital': args.capital, 'leverage': args.leverage}.items() if v is not None}})
        initial_capital = brief_initial_capital(brief if brief is not None else {'execution': economics})
        bindings = {'initial_capital': initial_capital, 'campaign_id': context[1], 'candidate_id': context[2], 'yaml_sha256': digest(source),
                    'plan_sha256': plan['plan_sha256'], 'base_yaml_sha256': digest(grid_source), 'shortlist_policy': optimization.get('shortlist_policy', 'cribado-rank-v2'),
                    'min_trades': optimization['min_trades'], 'economics': economics, 'replay_identity': identity,
                    'engine_provenance': engine_identity()}
        if artifact.exists():
            previous = json.loads(artifact.read_bytes())
            if not isinstance(previous, dict):
                raise ValueError('invalid existing true WFO artifact')
            if previous.get('rule') == 'true-wfo-v1' and previous.get('verdict') in ('PASS', 'FAIL', 'INCONCLUSIVE'):
                raise ValueError('existing terminal true WFO evidence')
        out.mkdir(parents=True, exist_ok=True)
        progress_path = out / 'progress.json'
        try:
            progress = json.loads(progress_path.read_bytes())
            if not isinstance(progress, dict):
                raise ValueError('invalid progress')
        except FileNotFoundError:
            progress = {}
        def persist():
            atomic_json(progress_path, progress)
        if runner is None:
            runner = ChildBinding().run
        active = {}
        local_dispatch = [min([0] + [step.get('metrics', {}).get('dispatch_id', 0)
                                     for step in progress.get('steps', {}).values()
                                     if type(step.get('metrics', {}).get('dispatch_id', 0)) is int])]
        def record_dispatch(*, stage, dispatch_type, trial_class, identity_json, exit_model):
            local_dispatch[0] -= 1
            dispatch_id = local_dispatch[0] if context[0] is None else None
            if context[0] is not None:
                trial = json.loads(identity_json)
                trial['plan_digest'] = getattr(args, 'plan_digest', None) or plan['plan_sha256']
                if selection_plan_digest is not None:
                    trial['plan_bound'] = True
                    trial['grid_plan_sha256'] = plan['plan_sha256']
                    trial['selection_plan_digest'] = selection_plan_digest
                trial['replay_identity'] = identity
                trial['exit_model'] = {None: None, 'native_bracket': 'native',
                                       'bar_close_heuristic': 'legacy_bar_exits'}[exit_model]
                point = next(p for p in plan['points'] if p['yaml_sha256'] == trial['yaml_sha256'])
                trial['point_id'] = point['point_id']
                with CampaignStore(context[0], create=False) as store:
                    dispatch_id = store.record_dispatch_started(context[1], context[2], stage, dispatch_type,
                        json.dumps(trial, sort_keys=True, separators=(',', ':')), trial_class, context[3])
            active['id'] = dispatch_id
            active['not_started'] = False
            def finish(outcome):
                if context[0] is not None and dispatch_id is not None and active['not_started']:
                    with CampaignStore(context[0], create=False) as store:
                        store.record_dispatch_outcome(dispatch_id, 'not_started', context[3])
            def seal_outputs(hashes):
                if context[0] is not None and dispatch_id is not None:
                    with CampaignStore(context[0], create=False) as store:
                        store.record_dispatch_output_hashes(dispatch_id, hashes)
            finish.dispatch_id = dispatch_id
            finish.seal_outputs = seal_outputs
            return finish
        async def spawn(point, window, model):
            point_id = point['point_id']
            strategy_dir = out / 'strategies' / point_id
            strategy_dir.mkdir(parents=True, exist_ok=True)
            (strategy_dir / (name + '.yaml')).write_bytes(files[point_id])
            kind = 'cribado' if model is None else model
            directory = out / kind / (window[0] + '_' + window[1]) / point_id
            directory.mkdir(parents=True, exist_ok=True)
            metrics_path, trades_path = directory / 'metrics.json', directory / 'trades.json'
            metrics_path.write_bytes(b'{}')
            trades_path.write_bytes(b'')
            command = [getattr(args, 'python', None) or sys.executable, str(ROOT / 'scripts/run_backtest_nautilus.py'),
                       '--strategy', name, '--strategies-dir', str(strategy_dir), '--from', window[0], '--to', window[1]]
            if brief is not None:
                from backend_nautilus.campaign.driver import brief_execution_argv
                command += brief_execution_argv(brief, stage='cribado' if model is None else 'replay')
            else:
                for key in ('capital', 'leverage'):
                    value = getattr(args, key, None)
                    if value is not None:
                        command += ['--' + key, str(value)]
            from backend_nautilus.campaign.maker_replay import is_maker_screening, maker_replay_argv
            maker_flags = maker_replay_argv(files[point_id])
            if model is None:
                command += ['--use-nautilus-cache', '--execution-mode', 'compat_fixed_slippage']
            else:
                command += maker_flags
                if model == 'bar_close_heuristic':
                    command += ['--legacy-bar-exits']
            command += ['--output', str(directory), '--yes']
            try:
                child = runner(command)
            except OSError:
                active['not_started'] = True
                raise
            if child.returncode != 0:
                if context[0] is not None:
                    with CampaignStore(context[0], create=False) as store:
                        store.record_dispatch_outcome(active['id'], 'ENGINE_ERROR', context[3])
                raise ValueError('child failed')
            raw = metrics_path.read_bytes()
            metrics = json.loads(raw)
            mode = 'compat_fixed_slippage' if model is None else 'nautilus_trade_fill'
            if (metrics.get('strategy_yaml_sha256') != point['yaml_sha256'] or
                (metrics.get('date_from'), metrics.get('date_to')) != tuple(window) or
                metrics.get('execution_mode') != mode or
                metrics.get('result_class') != ('SCREENING' if model is None else 'VALIDATED') or
                (model is not None and metrics.get('exit_model') != model) or
                (model is None and is_maker_screening(metrics) != bool(maker_flags))):
                raise ValueError('metrics context mismatch')
            result = {'metrics_path': str(metrics_path), 'metrics_sha256': digest(raw)}
            if model is not None:
                trades = trades_path.read_bytes()
                json.loads(trades)
                result.update(trades_path=str(trades_path), trades_sha256=digest(trades), strategy=point['yaml_sha256'],
                              window=window, execution_mode=mode, exit_model=model)
            return result
        async def cribado(point, window):
            return await spawn(point, window, None)
        async def replay(point, window, model):
            return await spawn(point, window, model)
        result = asyncio.run(run_true_wfo(plan_points=plan['points'], declaration=declaration,
            is_window=[args.is_from, args.is_to], bindings=bindings, spawn_cribado=cribado, spawn_replay=replay,
            record_dispatch=record_dispatch, progress=progress, budget_limit_s=args.run_timeout_s,
            read_bytes=lambda path: Path(path).read_bytes(), persist_progress=persist))
        if result.get('verdict') == 'ENGINE_ERROR':
            raise ValueError(result.get('reason') or 'true WFO engine error')
        if result.get('rule') == 'true-wfo-v1':
            from backend_nautilus.campaign.authoring import compute_params_sha256
            result['declaration_sha256'] = compute_params_sha256(json.dumps(declaration))
        if replay_identity(args.is_from, args.is_to) != identity or engine_identity() != bindings['engine_provenance']:
            raise ValueError('replay or engine identity changed')
        atomic_json(artifact, result)
        return 0
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for flag in ('yaml', 'opt-json', 'true-wfo-json', 'is-from', 'is-to', 'out-dir'):
        parser.add_argument('--' + flag, required=True)
    parser.add_argument('--capital', type=float)
    parser.add_argument('--leverage', type=int)
    parser.add_argument('--db-path')
    parser.add_argument('--campaign-id')
    parser.add_argument('--candidate-id')
    parser.add_argument('--timestamp', type=int)
    parser.add_argument('--plan-digest')
    parser.add_argument('--python', default=sys.executable)
    parser.add_argument('--run-timeout-s', type=float, required=True)
    parser.add_argument('--output', help=argparse.SUPPRESS)
    parser.add_argument('--yes', action='store_true', help=argparse.SUPPRESS)
    return execute(parser.parse_args())


if __name__ == '__main__':
    sys.exit(main())
