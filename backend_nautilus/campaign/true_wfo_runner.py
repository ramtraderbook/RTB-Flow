"""Injected, resumable execution of the opt-in true-WFO stage."""
import hashlib
import json

from backend_nautilus.campaign import true_wfo
from backend_nautilus.campaign.search_cost import dispatch_trial_identity


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


async def run_true_wfo(*, plan_points, declaration, is_window, bindings, spawn_cribado,
                       spawn_replay, record_dispatch, progress, budget_limit_s, read_bytes,
                       persist_progress=lambda: None) -> dict:
    """Run fold-local selection and dual validation, returning bound stage evidence.

    ``bindings`` contains the verifier bindings, shortlist policy/minimum and
    ``economics``. ``is_window`` is the inclusive [start, end] pair. Progress
    belongs to the caller, which must persist it after each mutation.
    """
    if not true_wfo.budget_admitted(len(plan_points), declaration['budget_margin'], budget_limit_s):
        return {'verdict': 'INCONCLUSIVE', 'reason': 'budget', 'dispatched': 0}

    def load(ref):
        data = read_bytes(ref['path'])
        if not isinstance(data, bytes) or hashlib.sha256(data).hexdigest() != ref['sha256']:
            raise ValueError('artifact hash mismatch')
        return data

    try:
        specs = true_wfo.folds(*is_window, purge_days=declaration['purge_days'],
                               embargo_days=declaration['embargo_days'])
        if len(specs) != 3:
            raise ValueError('three folds required')
        windows = [{'train_window': [s.is_from, s.is_to], 'forward_window': [s.oos_from, s.oos_to]} for s in specs]
        identity = _canonical({'points': plan_points, 'declaration': declaration, 'is_window': is_window,
                               'bindings': bindings})
        if progress and progress.get('identity') != identity:
            raise ValueError('progress identity mismatch')
        progress.setdefault('identity', identity)
        steps = progress.setdefault('steps', {})
        by_id = {p['point_id']: p for p in plan_points}
        if len(by_id) != len(plan_points):
            raise ValueError('duplicate points')

        selection_identities = []

        async def run(key, point, window, model=None):
            kind = 'cribado' if model is None else 'replay'
            trial_class = 'selection' if key.startswith(('cribado:', 'train:')) else 'validation'
            trial_identity = (true_wfo.selection_identity(point, window, bindings['economics'], kind)
                              if trial_class == 'selection' else
                              dispatch_trial_identity(point['yaml_sha256'], *window, {'execution': true_wfo.brief_trial_economics({'execution': bindings['economics']})}))
            if trial_class == 'selection':
                selection_identities.append(trial_identity)
            if key in steps:
                result = steps[key]
                load(result['metrics'])
                if kind == 'replay':
                    load(result['trades'])
                    if any(result.get(k) != v for k, v in {'strategy': point['yaml_sha256'],
                            'window': window, 'execution_mode': 'nautilus_trade_fill', 'exit_model': model}.items()):
                        raise ValueError('cached run binding mismatch')
                return result
            finish = record_dispatch(stage='true_wfo', dispatch_type=kind,
                                     trial_class=trial_class, identity_json=trial_identity, exit_model=model)
            try:
                raw = await (spawn_cribado(point, window) if model is None else spawn_replay(point, window, model))
                result = {'metrics': {'path': raw['metrics_path'], 'sha256': raw['metrics_sha256']}}
                dispatch_id = getattr(finish, 'dispatch_id', None)
                if dispatch_id is not None:
                    result['metrics']['dispatch_id'] = dispatch_id
                if kind == 'replay':
                    result.update(trades={'path': raw['trades_path'], 'sha256': raw['trades_sha256']},
                                  strategy=raw['strategy'], window=raw['window'],
                                  execution_mode=raw['execution_mode'], exit_model=raw['exit_model'])
                    if any(result[k] != v for k, v in {'strategy': point['yaml_sha256'], 'window': window,
                           'execution_mode': 'nautilus_trade_fill', 'exit_model': model}.items()):
                        raise ValueError('run binding mismatch')
                    load(result['trades'])
                metrics = json.loads(load(result['metrics']))
                if not isinstance(metrics, dict):
                    raise ValueError('invalid metrics')
                outcome = metrics.get('verdict', 'PASS')
                if outcome not in ('PASS', 'FAIL', 'INCONCLUSIVE'):
                    outcome = 'INCONCLUSIVE'
                seal_outputs = getattr(finish, 'seal_outputs', None)
                if seal_outputs is not None:
                    hashes = {'metrics': result['metrics']['sha256']}
                    if kind == 'replay':
                        hashes['trades'] = result['trades']['sha256']
                    seal_outputs(hashes)
            except Exception:
                finish('ENGINE_ERROR')
                raise
            finish(outcome)
            steps[key] = result
            persist_progress()
            return result

        collected = []
        keys = ('campaign_id', 'candidate_id', 'yaml_sha256', 'plan_sha256')
        expected = {**{k: bindings[k] for k in keys}, 'grid_points': plan_points, 'shortlist_k': 2,
                    'shortlist_policy': bindings['shortlist_policy'], 'min_trades': bindings['min_trades'],
                    'fold_windows': windows, 'engine_provenance': bindings['engine_provenance'],
                    'economics': bindings['economics'], 'base_yaml_sha256': bindings['base_yaml_sha256']}

        def partial(index, stage, reason, fold):
            refs = []
            for key, step in steps.items():
                parts = key.split(':')
                if len(parts) < 2 or parts[1] != str(index):
                    continue
                ref = step['metrics']
                hashes = {'metrics': ref['sha256']}
                if 'trades' in step:
                    hashes['trades'] = step['trades']['sha256']
                refs.append({'dispatch_id': ref.get('dispatch_id'), 'output_hashes': hashes})
            fold['started_dispatches'] = refs
            identities = [item for record in collected + [fold] for item in record['selection_identities']]
            returns = true_wfo.forward_returns([load(record['forward_native']['trades']) for record in collected
                                                if record['selection']['verdict'] == 'PASS'], bindings['initial_capital'])
            _, _, dsr = true_wfo.stage_dsr(returns, len(set(identities)))
            evidence = {**{k: bindings[k] for k in keys}, 'rule': 'true-wfo-v1',
                        'capital_sha256': hashlib.sha256(json.dumps(float(bindings['initial_capital'])).encode()).hexdigest(),
                        'folds': collected + [fold], 'aggregates': {'native': 'INCONCLUSIVE', 'legacy': 'INCONCLUSIVE'},
                        'dsr': dsr, 'verdict': 'INCONCLUSIVE', 'partial': True,
                        'stopped_at': {'fold': index, 'stage': stage}, 'reason': reason,
                        'replay_identity': bindings.get('replay_identity'), 'progress_identity': identity,
                        'engine_provenance': bindings['engine_provenance'], 'base_yaml_sha256': bindings['base_yaml_sha256']}
            ok, _, why = true_wfo.verify_stage_evidence(evidence, expected=expected, read_bytes=read_bytes,
                                                         initial_capital=bindings['initial_capital'])
            if not ok:
                raise ValueError(why)
            return evidence

        for index, window in enumerate(windows):
            selection_identities = []
            train_window, forward_window = window['train_window'], window['forward_window']
            cribado = {}
            for point in plan_points:
                result = await run(f'cribado:{index}:{point["point_id"]}', point, train_window)
                cribado[point['point_id']] = result['metrics']
            cribado_metrics = {p: json.loads(load(ref)) for p, ref in cribado.items()}
            if not all(true_wfo.complete_cribado_coverage(m, train_window) for m in cribado_metrics.values()):
                return partial(index, 'cribado', 'incomplete cribado coverage',
                    {**window, 'holding_bound_days': declaration['holding_bound_days'], 'points': [],
                     'cribado': cribado, 'train': {}, 'selection': None,
                     'selection_identities': selection_identities})
            ordered, shortlist_reason = true_wfo.train_shortlist(
                plan_points, cribado_metrics, policy=bindings['shortlist_policy'], min_trades=bindings['min_trades'])
            points = [by_id[p] for p in ordered]
            train = {}
            for point in points:
                train[point['point_id']] = await run(f'train:{index}:{point["point_id"]}', point, train_window, 'native_bracket')
            eligible = []
            for point in points:
                run_result = train[point['point_id']]
                integrity = true_wfo.forward_trade_integrity(load(run_result['metrics']), run_result['metrics']['sha256'],
                    load(run_result['trades']), run_result['trades']['sha256'], holding_bound_days=declaration['holding_bound_days'],
                    window=train_window)
                if integrity['ok']:
                    eligible.append(point)
                elif integrity['reason'] not in ('forward trade exceeds holding bound',
                        'open position at forward window end (entry time not exported)'):
                    raise ValueError(integrity['reason'])
            selection = true_wfo.select_train(eligible, {p['point_id']: {
                'metrics_bytes': load(train[p['point_id']]['metrics']),
                'metrics_sha256': train[p['point_id']]['metrics']['sha256']} for p in points},
                min_trades=bindings['min_trades'])
            fold = {**window, 'holding_bound_days': declaration['holding_bound_days'], 'points': points,
                    'cribado': cribado, 'train': train, 'selection': selection,
                    'selection_identities': selection_identities}
            if shortlist_reason is not None:
                fold['shortlist_reason'] = shortlist_reason
            if selection['verdict'] == 'INCONCLUSIVE':
                if eligible:
                    raise ValueError(selection['reason'])
                return partial(index, 'train', selection['reason'], fold)
            if selection['verdict'] == 'PASS':
                winner = selection['winner']
                native = await run(f'forward_native:{index}', winner, forward_window, 'native_bracket')
                legacy = await run(f'forward_legacy:{index}', winner, forward_window, 'bar_close_heuristic')
                legacy_train = await run(f'legacy_train:{index}', winner, train_window, 'bar_close_heuristic')
                integrity = true_wfo.forward_trade_integrity(load(legacy_train['metrics']), legacy_train['metrics']['sha256'],
                    load(legacy_train['trades']), legacy_train['trades']['sha256'], holding_bound_days=declaration['holding_bound_days'],
                    window=train_window)
                if not integrity['ok']:
                    if integrity['reason'] not in ('forward trade exceeds holding bound',
                            'open position at forward window end (entry time not exported)'):
                        raise ValueError(integrity['reason'])
                    fold['legacy_train'] = legacy_train
                    return partial(index, 'legacy_train', integrity['reason'], fold)
                for result, training in ((native, train[winner['point_id']]), (legacy, legacy_train)):
                    raw, trades = load(result['metrics']), load(result['trades'])
                    integrity = true_wfo.forward_trade_integrity(raw, result['metrics']['sha256'], trades,
                        result['trades']['sha256'], holding_bound_days=declaration['holding_bound_days'],
                        window=forward_window)
                    if not integrity['ok']:
                        raise ValueError(integrity['reason'])
                    metrics, train_metrics = json.loads(raw), json.loads(load(training['metrics']))
                    result['sample'] = {'trades': metrics['total_trades'], 'train_pct': train_metrics['total_pnl_pct_haircut'],
                                        'forward_pct': metrics['total_pnl_pct_haircut'], 'open_beyond_bound': False}
                fold.update(forward_native=native, forward_legacy=legacy, legacy_train=legacy_train)
            collected.append(fold)
        evidence = true_wfo.build_stage_evidence(**{k: bindings[k] for k in keys}, folds=collected,
                                                 initial_capital=bindings['initial_capital'], read_bytes=read_bytes)
        evidence['replay_identity'] = bindings.get('replay_identity')
        evidence['progress_identity'] = identity
        evidence['engine_provenance'] = bindings['engine_provenance']
        evidence['base_yaml_sha256'] = bindings['base_yaml_sha256']
        ok, _, reason = true_wfo.verify_stage_evidence(evidence, expected=expected, read_bytes=read_bytes,
                                                        initial_capital=bindings['initial_capital'])
        if not ok:
            raise ValueError(reason)
        return evidence
    except Exception as exc:
        return {'verdict': 'ENGINE_ERROR', 'reason': str(exc), 'evidence': None}
