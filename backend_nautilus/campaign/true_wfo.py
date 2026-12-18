"""Pure policies for opt-in campaign true walk-forward."""
import hashlib
import json
import math
import statistics

from backend_nautilus.analysis.wfo.purged_folds import generate_folds
from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.maker_replay import MAKER_SHORTLIST_REASON, maker_grid_shortlist
from backend_nautilus.campaign.optimization_policy import select_winner, shortlist, prefilter, _trades_pnl, verdict as optimization_verdict
from backend_nautilus.campaign.verdicts import worst_verdict


def folds(start, end, *, purge_days, embargo_days):
    return generate_folds(start, end, k_folds=3, is_days=10 + purge_days,
                          oos_days=5, purge_days=purge_days, embargo_days=embargo_days)


def estimate_budget(points, margin, *, replay_seconds_per_day=161, cribado_seconds_per_point=20, fixed_overhead_s=600):
    if type(points) is not int or not 1 <= points <= 50:
        raise ValueError('points must be between 1 and 50')
    if any(type(x) not in (int, float) or not math.isfinite(x) or x < 0 for x in (margin, replay_seconds_per_day, cribado_seconds_per_point, fixed_overhead_s)) or not replay_seconds_per_day or not cribado_seconds_per_point:
        raise ValueError('invalid budget inputs')
    # K=2 native train replays, one legacy train, and two forward replays.
    return round(3 * (points * cribado_seconds_per_point + 40 * replay_seconds_per_day + 5 * fixed_overhead_s) * (1 + margin), 9)


def budget_admitted(points, margin, limit, *, replay_seconds_per_day=161, cribado_seconds_per_point=20, fixed_overhead_s=600):
    if type(limit) not in (int, float) or not math.isfinite(limit) or limit <= 0:
        raise ValueError('invalid budget limit')
    return estimate_budget(points, margin, replay_seconds_per_day=replay_seconds_per_day,
                           cribado_seconds_per_point=cribado_seconds_per_point, fixed_overhead_s=fixed_overhead_s) <= limit


def complete_cribado_coverage(metrics, window):
    from backend_nautilus.campaign.gates.live_gates import _date_str_to_epoch_ms
    try:
        start, end = (_date_str_to_epoch_ms(day) for day in window)
        days = (end - start) // 86400000 + 1
        return (days > 0 and type(metrics.get('days_requested')) is int
                and type(metrics.get('days_covered')) is int
                and metrics['days_requested'] == metrics['days_covered'] == days
                and metrics.get('days_missing') == [])
    except (TypeError, ValueError, OverflowError):
        return False


def train_shortlist(points, cribado_metrics, *, policy='cribado-rank-v2', min_trades=10):
    if not 1 <= len(points) <= 50 or points[0].get('point_id') != 'p0000':
        raise ValueError('invalid grid')
    if policy not in ('cribado-rank-v2', 'cribado-plateau-v1'):
        raise ValueError('invalid shortlist policy')
    if (maker := maker_grid_shortlist(points, cribado_metrics, 2)) is not None:
        return maker, MAKER_SHORTLIST_REASON
    if any(_trades_pnl(cribado_metrics.get(p['point_id']), cribado=True) is None for p in points):
        raise ValueError('missing or invalid cribado metrics')
    if policy == 'cribado-plateau-v1':
        from backend_nautilus.campaign.plateau import select_plateau
        return select_plateau(points, cribado_metrics, 2, min_trades)['shortlist'], None
    kept = {p['point_id']: _trades_pnl(cribado_metrics[p['point_id']], cribado=True)[1]
            for p in points if prefilter(cribado_metrics[p['point_id']], min_trades)}
    return shortlist(points, kept, 2), None


def order_train(points, cribado_metrics, *, policy='cribado-rank-v2', min_trades=10):
    return train_shortlist(points, cribado_metrics, policy=policy, min_trades=min_trades)[0]


def select_train(points, replay_metrics, *, min_trades=10):
    """Select only after all shortlisted metrics bytes verify against their digest."""
    def incomplete():
        return {'verdict': 'INCONCLUSIVE', 'winner': None, 'reason': 'missing or invalid train Replay evidence'}
    if not isinstance(points, list) or not points or len(points) > 2 or not isinstance(replay_metrics, dict):
        return incomplete()
    verified = {}
    try:
        for point in points:
            entry = replay_metrics[point['point_id']]
            raw, digest = entry['metrics_bytes'], entry['metrics_sha256']
            if not isinstance(raw, bytes) or not isinstance(digest, str) or hashlib.sha256(raw).hexdigest() != digest:
                return incomplete()
            metrics = json.loads(raw)
            if not isinstance(metrics, dict) or metrics.get('result_class') != 'VALIDATED' or metrics.get('execution_mode') != 'nautilus_trade_fill':
                return incomplete()
            drawdown = metrics.get('max_drawdown_abs')
            if _trades_pnl(metrics) is None or type(drawdown) not in (int, float) or not math.isfinite(drawdown) or drawdown < 0:
                return incomplete()
            if point.get('yaml_sha256') is not None and metrics.get('strategy_yaml_sha256') != point['yaml_sha256']:
                return incomplete()
            verified[point['point_id']] = metrics
        winner = select_winner(points, verified, min_trades)
        if winner is None:
            if optimization_verdict(points, verified, min_trades) == Verdict.FAIL:
                return {'verdict': 'FAIL', 'winner': None, 'reason': 'no financially selectable train Replay'}
            return incomplete()
        return {'verdict': 'PASS', 'winner': winner, 'reason': None}
    except (KeyError, TypeError, ValueError, UnicodeDecodeError):
        return incomplete()


def forward_trade_integrity(metrics_bytes, metrics_sha256, trades_bytes, trades_sha256, *, holding_bound_days, window=None):
    """Verify forward evidence and conservatively reject open or overlong holds."""
    from backend_nautilus.campaign.gates.live_gates import _entry_time_to_epoch_ms, _date_str_to_epoch_ms

    def reject(reason):
        return {'ok': False, 'reason': reason}

    try:
        if (type(holding_bound_days) is not int or holding_bound_days < 1
                or not isinstance(metrics_bytes, bytes) or not isinstance(trades_bytes, bytes)
                or hashlib.sha256(metrics_bytes).hexdigest() != metrics_sha256
                or hashlib.sha256(trades_bytes).hexdigest() != trades_sha256):
            return reject('invalid forward evidence or hash')
        metrics, trades = json.loads(metrics_bytes), json.loads(trades_bytes)
        if not isinstance(metrics, dict) or not isinstance(trades, list):
            return reject('invalid forward evidence')
        if window is not None:
            if not isinstance(window, (list, tuple)) or len(window) != 2:
                return reject('invalid trade window')
            first, last = (_date_str_to_epoch_ms(day) for day in window)
            if first is None or last is None or first > last:
                return reject('invalid trade window')
            companion = metrics.get('companion_sha256')
            if (not isinstance(companion, dict) or companion.get('trades') != trades_sha256
                    or type(metrics.get('total_trades')) is not int
                    or metrics['total_trades'] != len(trades)):
                return reject('trade ledger mismatch')
        opened = metrics.get('native_open_trades')
        if type(opened) is not int or opened < 0:
            return reject('missing or invalid open position count')
        if opened:
            return reject('open position at forward window end (entry time not exported)')
        for trade in trades:
            if not isinstance(trade, dict):
                return reject('invalid forward trade')
            start = _entry_time_to_epoch_ms(trade.get('entry_time'))
            end = _entry_time_to_epoch_ms(trade.get('exit_time'))
            if start is None or end is None or start < 0 or end < start:
                return reject('invalid forward trade timestamps')
            if window is not None and not (first <= start <= end < last + 86400000):
                return reject('trade outside window')
            if end - start > holding_bound_days * 86400000:
                return reject('forward trade exceeds holding bound')
        return {'ok': True, 'reason': None}
    except (ValueError, TypeError, OverflowError):
        return reject('invalid forward evidence')


def forward_returns(trades_bytes_by_fold, initial_capital):
    """Return haircut-adjusted trade returns in fold and exit-time order."""
    from backend_nautilus.campaign.gates.live_gates import _entry_time_to_epoch_ms

    if type(initial_capital) not in (int, float) or not math.isfinite(initial_capital) or initial_capital <= 0:
        raise ValueError('invalid initial capital')
    returns = []
    for raw in trades_bytes_by_fold:
        trades = json.loads(raw)
        if not isinstance(trades, list):
            raise ValueError('invalid trades')
        def exit_time(trade):
            if not isinstance(trade, dict):
                raise ValueError('invalid trade')
            value = _entry_time_to_epoch_ms(trade.get('exit_time'))
            if value is None:
                raise ValueError('invalid exit time')
            return value
        for trade in sorted(trades, key=exit_time):
            pnl, haircut = trade.get('pnl_net'), trade.get('haircut_cost_usdt', 0.0)
            if any(type(x) not in (int, float) or not math.isfinite(x) for x in (pnl, haircut)):
                raise ValueError('invalid trade returns')
            value = (pnl - haircut) / initial_capital
            if not math.isfinite(value):
                raise ValueError('invalid trade returns')
            returns.append(value)
    return returns


def stage_dsr(returns, n_trials):
    """Compute DSR without substituting a fabricated trial count."""
    import numpy as np
    from backend_nautilus.analysis.stats.dsr import run_dsr

    if type(n_trials) is not int or n_trials < 0:
        raise ValueError('invalid trial count')
    values = np.asarray(returns, dtype=float)
    if values.ndim != 1 or not np.all(np.isfinite(values)):
        raise ValueError('invalid returns')
    value = run_dsr(values, n_trials).dsr
    return value, n_trials < 2 or value is None, {'n_trials': n_trials, 'n_returns': len(values), 'dsr': value}


def forward_verdict(samples, *, dsr=None, dsr_incomplete=False):
    if type(dsr_incomplete) is not bool or (dsr is not None and (type(dsr) not in (int, float) or not math.isfinite(dsr) or not 0 <= dsr <= 1)):
        return 'INCONCLUSIVE'
    if not isinstance(samples, (list, tuple)) or len(samples) != 3:
        return 'INCONCLUSIVE'
    decays, positive = [], 0
    for item in samples:
        if not isinstance(item, dict) or type(item.get('trades')) is not int or item['trades'] < 10 or item.get('open_beyond_bound') is not False:
            return 'INCONCLUSIVE'
        train, forward = item.get('train_pct'), item.get('forward_pct')
        if any(type(x) not in (int, float) or not math.isfinite(x) for x in (train, forward)) or train <= 0:
            return 'INCONCLUSIVE'
        decays.append((forward - train) / abs(train))
        positive += forward > 0
    median = statistics.median(decays)
    if dsr is not None and dsr <= 0.2:
        return 'FAIL'
    if positive >= 2 and median > -0.40:
        return 'INCONCLUSIVE' if dsr_incomplete or (dsr is not None and dsr <= 0.6) else 'PASS'
    if positive >= 1 and median > -0.60:
        return 'INCONCLUSIVE'
    return 'FAIL'


def combine_verdicts(native, legacy, *, integrity_ok):
    if integrity_ok is not True:
        return Verdict.ENGINE_ERROR
    if not isinstance(native, Verdict) or not isinstance(legacy, Verdict):
        raise ValueError('invalid verdict')
    return worst_verdict((native, legacy))


def runtime_engine_provenance():
    """Resolve the normalized engine and cache identity of the current runtime."""
    from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus
    from backend_nautilus.native.engine_provenance import engine_provenance
    import nautilus_trader
    return {'indicator_engine': engine_provenance(), 'nautilus_version': nautilus_trader.__version__,
            'cache_code_hash': _compute_hash_for_backend_nautilus()}


def pre_mint_base_yaml(store, campaign_id, candidate_id, minted_yaml, minted_sha256):
    """Resolve the last audited optimization's input, never its promoted output."""
    if not isinstance(minted_yaml, bytes) or hashlib.sha256(minted_yaml).hexdigest() != minted_sha256:
        raise ValueError('minted YAML mismatch')
    history = store._promotion_history(candidate_id)
    passes = [row for row in store.list_gate_results(candidate_id)
              if row['gate_id'] == 'optimization' and row['verdict'] == 'PASS']
    if not passes:
        if history:
            raise ValueError('optimization promotion without PASS')
        return minted_yaml
    details = json.loads(passes[-1]['details_json'])
    link = store._promotion_link(campaign_id, candidate_id)
    base_id, winner_id = details['base_config_id'], details['winner_config_id']
    if history:
        latest = history[-1]
        if (latest['campaign_id'] != campaign_id or latest['candidate_id'] != candidate_id
                or latest['config_id'] != winner_id or latest['previous_config_id'] != base_id):
            raise ValueError('optimization promotion history mismatch')
        base_id = latest['previous_config_id']
    if not link or link['config_id'] != winner_id:
        raise ValueError('optimization promotion link mismatch')
    if base_id != winner_id and not any(
            row['campaign_id'] == campaign_id and row['candidate_id'] == candidate_id
            and row['previous_config_id'] == base_id and row['config_id'] == winner_id
            for row in history):
        raise ValueError('optimization promotion missing')
    winner = store._get_strategy_config(winner_id)
    base = store._get_strategy_config(base_id)
    if not winner or winner['version_id'] != minted_sha256 or not base:
        raise ValueError('optimization base binding mismatch')
    version = store.get_strategy_version(base['version_id'])
    if not version or hashlib.sha256(version['yaml_bytes']).hexdigest() != base['version_id']:
        raise ValueError('optimization base YAML mismatch')
    return version['yaml_bytes']


def selection_identity(point, window, economics, dispatch_type):
    """Use the dispatch ledger's canonical identity for a selection trial."""
    from backend_nautilus.campaign.search_cost import dispatch_trial_identity
    identity = json.loads(dispatch_trial_identity(point['yaml_sha256'], *window,
                                                  {'execution': brief_trial_economics({'execution': economics}, stage=dispatch_type)}))
    identity['dispatch_type'] = dispatch_type
    return json.dumps(identity, sort_keys=True, separators=(',', ':'), allow_nan=False)


def brief_initial_capital(brief):
    """Resolve validated campaign capital exactly as the Replay launcher does."""
    from backend_nautilus.campaign.driver import brief_execution_argv
    argv = brief_execution_argv(brief, stage='replay')
    return float(argv[argv.index('--capital') + 1]) if '--capital' in argv else 500.0


def brief_trial_economics(brief, *, stage='replay'):
    """Resolve child economics from the validated CLI arguments and defaults."""
    from backend_nautilus.campaign.driver import brief_execution_argv
    argv = brief_execution_argv(brief, stage=stage)
    defaults = {'capital': 500.0, 'leverage': 5, 'fees_pct': 0.055,
                'maker_fees_pct': 0.02, 'slippage_pct': 0.01}
    for key, default in defaults.items():
        flag = '--' + key.replace('_', '-')
        if flag in argv:
            defaults[key] = type(default)(argv[argv.index(flag) + 1])
    return defaults


def build_stage_evidence(*, campaign_id, candidate_id, yaml_sha256, plan_sha256, folds,
                         initial_capital, read_bytes):
    """Bind already collected fold evidence and derive its verdicts."""
    identities = [identity for fold in folds for identity in fold['selection_identities']]
    returns = forward_returns([read_bytes(fold['forward_native']['trades']['path']) for fold in folds
                               if fold['selection']['verdict'] == 'PASS'], initial_capital)
    dsr, incomplete, inputs = stage_dsr(returns, len(set(identities)))
    aggregates = {}
    complete = isinstance(folds, list) and len(folds) == 3
    no_winner = False
    try:
        no_winner = any(fold['selection']['verdict'] == 'FAIL' for fold in folds)
    except (KeyError, TypeError):
        complete = False
    for model in ('native', 'legacy'):
        try:
            samples = [fold['forward_' + model]['sample'] for fold in folds
                       if fold['selection']['verdict'] == 'PASS']
            aggregates[model] = forward_verdict(samples, dsr=dsr, dsr_incomplete=incomplete)
            for fold in folds:
                selection = fold['selection']['verdict']
                complete = complete and selection in ('PASS', 'FAIL')
                complete = complete and all(key in fold for key in ('train_window', 'forward_window', 'points', 'cribado', 'train', 'holding_bound_days'))
                runs = list(fold['train'].values())
                if selection == 'PASS':
                    runs += [fold['legacy_train'], fold['forward_native'], fold['forward_legacy']]
                for run in runs:
                    complete = complete and all(key in run for key in ('strategy', 'window', 'execution_mode', 'exit_model'))
                    for kind in ('metrics', 'trades'):
                        complete = complete and all(key in run[kind] for key in ('path', 'sha256'))
        except (KeyError, TypeError):
            aggregates[model] = 'INCONCLUSIVE'
            complete = False
    combined = (Verdict.FAIL if complete and no_winner else
                combine_verdicts(Verdict(aggregates['native']), Verdict(aggregates['legacy']), integrity_ok=complete))
    return {'campaign_id': campaign_id, 'candidate_id': candidate_id, 'yaml_sha256': yaml_sha256,
            'plan_sha256': plan_sha256, 'capital_sha256': hashlib.sha256(json.dumps(float(initial_capital)).encode()).hexdigest(),
            'folds': folds, 'aggregates': aggregates, 'dsr': inputs,
            'verdict': combined.value, 'rule': 'true-wfo-v1'}


def verify_stage_evidence(evidence, *, expected, read_bytes, initial_capital):
    """Re-hash artefacts and rederive selection, samples and verdicts."""
    def reject(reason):
        return False, None, reason

    def same_json(left, right):
        return json.dumps(left, sort_keys=True, allow_nan=False) == json.dumps(right, sort_keys=True, allow_nan=False)

    try:
        if not isinstance(evidence, dict) or not isinstance(expected, dict) or evidence.get('rule') != 'true-wfo-v1':
            return reject('invalid evidence')
        bindings = ('campaign_id', 'candidate_id', 'yaml_sha256', 'plan_sha256')
        if (any(key not in expected or evidence.get(key) != expected[key] for key in bindings)
                or ('declaration_sha256' in expected
                    and evidence.get('declaration_sha256') != expected['declaration_sha256'])):
            return reject('binding mismatch')
        if evidence.get('capital_sha256') != hashlib.sha256(json.dumps(float(initial_capital)).encode()).hexdigest():
            return reject('capital binding mismatch')
        if evidence.get('base_yaml_sha256') != expected['base_yaml_sha256']:
            return reject('base YAML binding mismatch')
        provenance = evidence['engine_provenance']
        engine = provenance['indicator_engine']
        if (not isinstance(engine, dict) or not isinstance(engine.get('selection'), str)
                or not engine['selection'] or not isinstance(engine.get('artifact_sha256'), str)
                or not engine['artifact_sha256'] or not isinstance(provenance.get('cache_code_hash'), str)
                or not provenance['cache_code_hash'] or not isinstance(provenance.get('nautilus_version'), str)
                or not provenance['nautilus_version']):
            return reject('invalid engine provenance')
        if 'engine_provenance' in expected and expected['engine_provenance'] != provenance:
            return reject('engine provenance mismatch')
        grid = expected['grid_points']
        k = expected['shortlist_k']
        if (not isinstance(grid, list) or not grid or type(k) is not int or k != 2
                or len({p['point_id'] for p in grid}) != len(grid)):
            return reject('invalid approved grid')
        approved = {p['point_id']: p['yaml_sha256'] for p in grid}
        approved_points = {p['point_id']: p for p in grid}
        folds = evidence['folds']
        def valid_nested_booleans(value):
            if isinstance(value, dict):
                return all((key not in ('partial', 'open_beyond_bound') or type(item) is bool)
                           and valid_nested_booleans(item) for key, item in value.items())
            if isinstance(value, list):
                return all(valid_nested_booleans(item) for item in value)
            return True
        if not valid_nested_booleans(evidence):
            return reject('invalid partial flag')
        partial = evidence.get('partial') is True
        if (not isinstance(folds, list) or len(expected['fold_windows']) != 3
                or (not partial and len(folds) != 3) or (partial and not 1 <= len(folds) <= 3)):
            return reject('invalid folds')
        if partial and (evidence.get('verdict') != 'INCONCLUSIVE'
                or type(evidence.get('stopped_at', {}).get('fold')) is not int
                or evidence.get('stopped_at') != {'fold': len(folds) - 1, 'stage': evidence.get('stopped_at', {}).get('stage')}
                or evidence['stopped_at']['stage'] not in ('cribado', 'train', 'legacy_train')):
            return reject('invalid partial stop')

        verified_bytes = {}
        def load(ref):
            path = ref['path']
            if path not in verified_bytes:
                raw = read_bytes(path)
                if not isinstance(raw, bytes):
                    raise ValueError('invalid artifact')
                verified_bytes[path] = raw
            raw = verified_bytes[path]
            if hashlib.sha256(raw).hexdigest() != ref['sha256']:
                raise ValueError('artifact hash mismatch')
            return raw

        def verified_partial():
            if (not isinstance(evidence.get('dsr'), dict)
                    or any(type(evidence['dsr'].get(k)) is not int for k in ('n_trials', 'n_returns'))):
                return reject('invalid partial counts')
            identities = [item for record in folds for item in record['selection_identities']]
            returns = forward_returns([load(record['forward_native']['trades']) for record in folds[:-1]
                                       if record['selection']['verdict'] == 'PASS'], initial_capital)
            _, _, dsr = stage_dsr(returns, len(set(identities)))
            if (not same_json(evidence.get('dsr'), dsr)
                    or evidence.get('aggregates') != {'native': 'INCONCLUSIVE', 'legacy': 'INCONCLUSIVE'}):
                return reject('partial aggregate mismatch')
            return True, 'INCONCLUSIVE', ''

        reconstructed_folds = []
        economics = expected['economics']
        if not isinstance(economics, dict):
            return reject('invalid trusted economics')
        for index, (fold, windows) in enumerate(zip(folds, expected['fold_windows'])):
            if type(fold.get('holding_bound_days')) is not int or fold['holding_bound_days'] < 1:
                return reject('invalid holding bound')
            stopped = partial and index == len(folds) - 1
            stage = evidence['stopped_at']['stage'] if stopped else None
            if not stopped and 'started_dispatches' in fold:
                return reject('invalid partial dispatches')
            if stopped:
                refs = fold['started_dispatches']
                if (not isinstance(refs, list) or not refs
                        or any(not isinstance(ref, dict) or type(ref.get('dispatch_id')) is not int
                               or not isinstance(ref.get('output_hashes'), dict) for ref in refs)
                        or len({ref['dispatch_id'] for ref in refs}) != len(refs)
                        or 'forward_native' in fold or 'forward_legacy' in fold):
                    return reject('invalid partial dispatches')
            if any(fold.get(key) != windows[key] for key in ('train_window', 'forward_window')):
                return reject('window mismatch')
            points = fold['points']
            if (not isinstance(points, list) or len({p['point_id'] for p in points}) != len(points)
                    or any(approved.get(p['point_id']) != p['yaml_sha256'] for p in points)
                    or any('offsets' in approved_points[p['point_id']] and
                           (not isinstance(p.get('offsets'), list)
                            or any(type(offset) is not int for offset in p['offsets'])
                            or p['offsets'] != approved_points[p['point_id']]['offsets']) for p in points)
                    or set(fold['train']) != {p['point_id'] for p in points}
                    or set(fold['cribado']) != set(approved)):
                return reject('approved grid mismatch')
            def check_metrics(metrics, strategy, window, model):
                screening = model is None
                if (metrics.get('indicator_engine') != engine
                        or (screening and (not isinstance(metrics.get('cache_stats'), dict)
                                           or metrics['cache_stats'].get('code_hash') != provenance['cache_code_hash']))
                        or metrics.get('strategy_yaml_sha256') != strategy
                        or [metrics.get('date_from'), metrics.get('date_to')] != window
                        or metrics.get('result_class') != ('SCREENING' if screening else 'VALIDATED')
                        or metrics.get('execution_mode') != ('compat_fixed_slippage' if screening else 'nautilus_trade_fill')
                        or (not screening and metrics.get('exit_model') != model)):
                    raise ValueError('metrics context mismatch')

            cribado = {point_id: json.loads(load(ref)) for point_id, ref in fold['cribado'].items()}
            for point_id, metrics in cribado.items():
                check_metrics(metrics, approved[point_id], fold['train_window'], None)
            coverage_ok = all(complete_cribado_coverage(metrics, fold['train_window']) for metrics in cribado.values())
            if stage == 'cribado':
                identities = [selection_identity(p, fold['train_window'], economics, 'cribado') for p in grid]
                if (coverage_ok or points or fold['train'] or fold['selection'] is not None
                        or fold['selection_identities'] != identities or len(refs) != len(grid)
                        or evidence.get('reason') != 'incomplete cribado coverage'
                        or any({'dispatch_id': ref.get('dispatch_id'), 'output_hashes': {'metrics': ref['sha256']}} not in refs
                               for ref in fold['cribado'].values())):
                    return reject('invalid partial cribado')
                return verified_partial()
            if not coverage_ok:
                return reject('incomplete cribado coverage')
            chosen, shortlist_reason = train_shortlist(grid, cribado, policy=expected['shortlist_policy'],
                                                        min_trades=expected['min_trades'])
            if fold.get('shortlist_reason') != shortlist_reason or (shortlist_reason is None and 'shortlist_reason' in fold):
                return reject('shortlist reason mismatch')
            if [p['point_id'] for p in points] != chosen:
                return reject('shortlist mismatch')
            identities = ([selection_identity(p, fold['train_window'], economics, 'cribado') for p in grid]
                          + [selection_identity(p, fold['train_window'], economics, 'replay') for p in points])
            if fold['selection_identities'] != identities:
                return reject('selection identities mismatch')
            reconstructed_folds.append({**fold, 'selection_identities': identities})
            def check_run(run, strategy, window, model):
                if (run['strategy'] != strategy or run['window'] != window
                        or run['execution_mode'] != 'nautilus_trade_fill' or run['exit_model'] != model):
                    raise ValueError('run binding mismatch')

            train = {}
            eligible = []
            for point in points:
                run = fold['train'][point['point_id']]
                check_run(run, point['yaml_sha256'], fold['train_window'], 'native_bracket')
                raw = load(run['metrics'])
                check_metrics(json.loads(raw), point['yaml_sha256'], fold['train_window'], 'native_bracket')
                trade_bytes = load(run['trades'])
                integrity = forward_trade_integrity(raw, run['metrics']['sha256'], trade_bytes,
                                                    run['trades']['sha256'], holding_bound_days=fold['holding_bound_days'],
                                                    window=fold['train_window'])
                if integrity['ok']:
                    eligible.append(point)
                elif integrity['reason'] not in ('forward trade exceeds holding bound',
                        'open position at forward window end (entry time not exported)'):
                    return reject('train integrity failure')
                train[point['point_id']] = {'metrics_bytes': raw, 'metrics_sha256': run['metrics']['sha256']}
            selection = select_train(eligible, train, min_trades=expected['min_trades'])
            if stage == 'train':
                if (eligible or not same_json(selection, fold['selection']) or selection['verdict'] != 'INCONCLUSIVE'
                        or evidence.get('reason') != selection['reason'] or len(refs) != len(grid) + len(points)):
                    return reject('invalid partial selection')
                expected_refs = ([{'dispatch_id': ref.get('dispatch_id'), 'output_hashes': {'metrics': ref['sha256']}} for ref in fold['cribado'].values()]
                                 + [{'dispatch_id': run['metrics'].get('dispatch_id'), 'output_hashes': {'metrics': run['metrics']['sha256'], 'trades': run['trades']['sha256']}} for run in fold['train'].values()])
                if any(ref not in refs for ref in expected_refs):
                    return reject('partial selection dispatch mismatch')
                return verified_partial()
            if not same_json(selection, fold['selection']) or selection['verdict'] not in ('PASS', 'FAIL'):
                return reject('selection mismatch or incomplete')
            if selection['verdict'] == 'FAIL':
                continue
            winner = selection['winner']
            native_train = json.loads(train[winner['point_id']]['metrics_bytes'])
            legacy_run = fold['legacy_train']
            check_run(legacy_run, winner['yaml_sha256'], fold['train_window'], 'bar_close_heuristic')
            legacy_raw = load(legacy_run['metrics'])
            legacy_train = json.loads(legacy_raw)
            check_metrics(legacy_train, winner['yaml_sha256'], fold['train_window'], 'bar_close_heuristic')
            legacy_trades = load(legacy_run['trades'])
            legacy_integrity = forward_trade_integrity(legacy_raw, legacy_run['metrics']['sha256'], legacy_trades,
                                           legacy_run['trades']['sha256'], holding_bound_days=fold['holding_bound_days'],
                                           window=fold['train_window'])
            if stage == 'legacy_train':
                expected_refs = ([{'dispatch_id': ref.get('dispatch_id'), 'output_hashes': {'metrics': ref['sha256']}} for ref in fold['cribado'].values()]
                                 + [{'dispatch_id': run['metrics'].get('dispatch_id'), 'output_hashes': {'metrics': run['metrics']['sha256'], 'trades': run['trades']['sha256']}} for run in fold['train'].values()]
                                 + [{'dispatch_id': legacy_run['metrics'].get('dispatch_id'), 'output_hashes': {'metrics': legacy_run['metrics']['sha256'], 'trades': legacy_run['trades']['sha256']}}])
                if (legacy_integrity['ok'] or legacy_integrity['reason'] not in ('forward trade exceeds holding bound', 'open position at forward window end (entry time not exported)')
                        or evidence.get('reason') != legacy_integrity['reason'] or len(refs) != len(expected_refs) + 2
                        or any(ref not in refs for ref in expected_refs)):
                    return reject('invalid partial legacy train')
                return verified_partial()
            if not legacy_integrity['ok']:
                return reject('train integrity failure')
            for model, training, exit_model in (('native', native_train, 'native_bracket'),
                                                ('legacy', legacy_train, 'bar_close_heuristic')):
                run = fold['forward_' + model]
                check_run(run, winner['yaml_sha256'], fold['forward_window'], exit_model)
                raw = load(run['metrics'])
                trades = load(run['trades'])
                metrics = json.loads(raw)
                check_metrics(metrics, winner['yaml_sha256'], fold['forward_window'], exit_model)
                if (training.get('strategy_yaml_sha256') != winner['yaml_sha256']
                        or training.get('execution_mode') != 'nautilus_trade_fill'
                        or training.get('exit_model') != exit_model
                        or metrics.get('strategy_yaml_sha256') != winner['yaml_sha256']
                        or metrics.get('execution_mode') != 'nautilus_trade_fill'
                        or metrics.get('exit_model') != exit_model
                        or metrics.get('result_class') != 'VALIDATED'):
                    return reject('run binding mismatch')
                integrity = forward_trade_integrity(raw, run['metrics']['sha256'], trades,
                                                    run['trades']['sha256'], holding_bound_days=fold['holding_bound_days'],
                                                    window=fold['forward_window'])
                if not integrity['ok']:
                    return reject('forward integrity failure')
                sample = {'trades': metrics['total_trades'], 'train_pct': training['total_pnl_pct_haircut'],
                          'forward_pct': metrics['total_pnl_pct_haircut'], 'open_beyond_bound': False}
                if (not isinstance(run.get('sample'), dict)
                        or type(run['sample'].get('trades')) is not int or not same_json(sample, run['sample'])):
                    return reject('sample mismatch')
        if (not isinstance(evidence.get('dsr'), dict)
                or any(type(evidence['dsr'].get(k)) is not int for k in ('n_trials', 'n_returns'))):
            return reject('invalid counts')
        derived = build_stage_evidence(**{key: evidence[key] for key in bindings}, folds=reconstructed_folds,
                                       initial_capital=initial_capital, read_bytes=verified_bytes.__getitem__)
        if (not same_json(evidence.get('dsr'), derived['dsr']) or evidence.get('aggregates') != derived['aggregates']
                or evidence.get('verdict') != derived['verdict']):
            return reject('verdict mismatch')
        return True, derived['verdict'], ''
    except (KeyError, TypeError, ValueError, UnicodeDecodeError, OSError, OverflowError):
        return reject('invalid or missing evidence')


def stability(winners, bounds):
    if len(winners) != 3:
        raise ValueError('three winners required')
    distances = []
    for first, second in zip(winners, winners[1:]):
        values = []
        for name, (low, high) in bounds.items():
            a, b = first[name], second[name]
            if any(type(x) not in (int, float) or not math.isfinite(x) for x in (low, high, a, b)) or low > high or not low <= a <= high or not low <= b <= high:
                raise ValueError('invalid stability bounds or value')
            values.append(abs(a - b) / (high - low) if high != low else 0)
        distances.append(max(values, default=0))
    return {'maximum': max(distances), 'median': statistics.median(distances)}
