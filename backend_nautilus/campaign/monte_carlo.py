"""Deterministic, read-only Monte Carlo evaluation of sealed dual Replay outputs.

The caller must additionally establish that the Replay receipt belongs to the
candidate and is transition-backed (stage_runs.verified_dual_replay). No OOS or
Cribado evidence is an input to this module.
"""
import hashlib
import json
import math
from pathlib import Path

from backend_nautilus.analysis.stats.mc_engine import _exposure_error, evaluate_policy, funding_cash_flow_total, simulate
from backend_nautilus.backtest import funding_rates
from backend_nautilus.backtest.metrics import BacktestMetrics
from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.optimization_policy import validate_monte_carlo
from backend_nautilus.campaign.performance import _epoch_ms
from backend_nautilus.campaign.stage_runs import verify_dual_pair
from backend_nautilus.campaign.verdicts import worst_verdict


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _adapt(trades, metrics, brief):
    """Use exported fees and notional; never manufacture funding exposure."""
    if not isinstance(trades, list) or not trades:
        return None, 'no replay trades'
    execution = brief.get('execution', {}) if isinstance(brief, dict) else {}
    maker, taker = (execution.get(k, metrics.get(k)) for k in ('maker_fees_pct', 'fees_pct'))
    if not all(_number(v) and v >= 0 for v in (maker, taker)) or maker == taker:
        return None, 'missing or ambiguous fee rates'
    if any(not _number(metrics.get(k)) or metrics[k] != rate for k, rate in (('maker_fees_pct', maker), ('fees_pct', taker))):
        return None, 'replay fee rates differ from brief'
    slip = metrics.get('slippage_pct')
    if not _number(slip) or slip < 0 or metrics.get('total_trades') != len(trades):
        return None, 'missing slippage or inconsistent trade count'
    if any(not isinstance(t, dict) for t in trades):
        return None, 'invalid trade'
    start = _epoch_ms(str(metrics.get('date_from')) + 'T00:00:00Z')
    last_ms = _epoch_ms(str(metrics.get('date_to')) + 'T23:59:59.999Z')
    if start is None or last_ms is None or start > last_ms:
        return None, 'invalid replay window'
    end = last_ms + 1  # --to is inclusive; closes can land at the next midnight
    ordered = []
    residuals = []
    for index, t in enumerate(trades):
        if any(not _number(t.get(k)) for k in ('pnl_net', 'pnl_gross', 'position_size_usdt', 'entry_fee', 'exit_fee', 'entry_price', 'exit_price')) or ('accrued_funding' in t and not _number(t['accrued_funding'])) or any(t[k] <= 0 for k in ('position_size_usdt', 'entry_price', 'exit_price')) or t['entry_fee'] < 0 or t['exit_fee'] < 0:
            return None, 'missing or inconsistent trade fields'
        if t.get('direction') not in ('LONG', 'SHORT'):
            return None, 'invalid trade direction'
        entry, exit_ = _epoch_ms(t.get('entry_time')), _epoch_ms(t.get('exit_time'))
        if entry is None or exit_ is None or not start <= entry < end or not entry < exit_ <= end:
            return None, 'invalid trade time or outside replay window'
        price_move = (t['exit_price'] - t['entry_price']) * (1 if t['direction'] == 'LONG' else -1)
        if price_move * t['pnl_gross'] < 0:
            return None, 'gross pnl inconsistent with direction and prices'
        expected = t['pnl_gross'] - t['entry_fee'] - t['exit_fee']
        residual = t['pnl_net'] - expected
        if 'accrued_funding' in t:
            if not math.isclose(residual, t['accrued_funding'], rel_tol=0, abs_tol=1e-6):
                return None, 'inconsistent trade pnl'
        else:
            if not math.isclose(residual, 0, rel_tol=0, abs_tol=1e-6):
                return None, 'unexplained trade pnl residual'
            residuals.append(residual)
        ordered.append((exit_, index, t))
    trades = [t for _, _, t in sorted(ordered, key=lambda row: (row[0], row[1]))]
    costs = BacktestMetrics.execution_haircut_per_trade(trades, slip)
    def identity(trade):
        return trade['entry_time'], trade['direction'], trade['entry_price']

    partial_keys = {identity(t) for t in trades if t.get('is_partial') is True}
    groups = []
    partial_groups = {}
    for trade, cost in zip(trades, costs):
        if cost['anomalous'] or cost['sided'] != 'roundtrip':
            return None, 'unverifiable trade legs'
        key = identity(trade)
        if key in partial_keys:
            partial_groups.setdefault(key, []).append((trade, cost))
        else:
            groups.append([(trade, cost)])
    groups.extend(partial_groups.values())
    groups.sort(key=lambda group: max(_epoch_ms(t['exit_time']) for t, _ in group))

    def side(fee, notional):
        rate = fee / notional
        matches = [name for name, value in (('maker', maker / 100), ('taker', taker / 100)) if math.isclose(rate, value, rel_tol=1e-6, abs_tol=1e-10)]
        return matches[0] if len(matches) == 1 else None

    ambiguous_records = sum(1 for trade in trades for window in (trade.get('funding_windows') if isinstance(trade.get('funding_windows'), list) else [])
                            if isinstance(window, dict) and window.get('exit_timing') == 'ambiguous_bracket')
    converted = []
    for group in groups:
        if len(group) > 1 and sum(t.get('is_partial') is not True for t, _ in group) != 1:
            return None, 'unverifiable partial position'
        if len(group) == 1 and group[0][0].get('is_partial') is True:
            return None, 'unverifiable partial position'
        notional = math.fsum(t['position_size_usdt'] for t, _ in group)
        entry_side = side(math.fsum(t['entry_fee'] for t, _ in group), notional)
        if entry_side is None:
            return None, 'ambiguous liquidity side'
        legs = [{'role': 'entry', 'liquidity': entry_side, 'notional': notional}]
        for trade, _ in group:
            exit_notional = trade['position_size_usdt'] * trade['exit_price'] / trade['entry_price']
            exit_side = side(trade['exit_fee'], exit_notional)
            if exit_side is None:
                return None, 'ambiguous liquidity side'
            legs.append({'role': 'exit', 'liquidity': exit_side, 'notional': exit_notional})
        item = {'pnl': math.fsum(t['pnl_net'] - cost['cost_usdt'] for t, cost in group), 'legs': legs}
        windows = []
        error = None
        for trade, _ in group:
            records = trade.get('funding_windows')
            if not isinstance(records, list) or not _number(trade.get('accrued_funding')):
                error = 'verified funding exposure missing'
                break
            try:
                if funding_rates.table_meta() is None:
                    error = 'funding rate table unavailable or invalid'
                    break
            except funding_rates.FundingTableError:
                error = 'funding rate table unavailable or invalid'
                break
            for record in records:
                if (not isinstance(record, dict)
                        or type(record.get('timestamp_ms')) is not int
                        or any(not _number(record.get(k)) for k in ('side', 'quantity', 'mark_price', 'notional', 'rate', 'cash_flow'))
                        or record['side'] != (1.0 if trade['direction'] == 'LONG' else -1.0)
                        or record['quantity'] <= 0 or record['mark_price'] <= 0
                        or record['notional'] != record['quantity'] * record['mark_price']
                        or record['cash_flow'] != -record['side'] * record['quantity'] * record['mark_price'] * record['rate']):
                    error = 'invalid funding settlement record'
                    break
                try:
                    reference_rate = funding_rates.get_rate(record['timestamp_ms'])
                except funding_rates.FundingTableError:
                    error = 'funding rate table unavailable or invalid'
                    break
                if reference_rate is None:
                    error = 'funding rate unavailable for settlement'
                    break
                if record['rate'] != reference_rate:
                    error = 'funding rate does not match reference table'
                    break
                if reference_rate == 0:
                    error = 'zero funding rate cannot verify mark proxy'
                    break
            if error:
                break
            if funding_cash_flow_total(records) != trade['accrued_funding']:
                error = 'funding cash flow does not match accrued funding'
                break
            windows.extend(records)
        if not error:
            terminal_trade = next(t for t, _ in group if t.get('is_partial') is not True)
            terminal = _epoch_ms(terminal_trade['exit_time'])
            fill = terminal_trade.get('exit_fill_time_ms')
            decision = terminal_trade.get('exit_decision_ms')
            condition_reasons = ('max_hold_time', 'exit_condition', 'context_invalidation', 'tape_exhaustion', 'end_of_data_force_close')
            bracket_reasons = ('stop_loss', 'take_profit_1', 'take_profit_2', 'trailing_stop')
            reason = terminal_trade.get('exit_reason')
            coverage_end = terminal
            replay_end = metrics.get('replay_end_decision_ms')
            if ((type(fill) is int and fill > end) or
                    (type(decision) is int and decision > end)):
                error = 'exit decision or fill outside replay window'
            if replay_end is not None and not error:
                if type(replay_end) is not int or not start < replay_end <= end or replay_end % 300_000:
                    error = 'invalid replay final bar'
                elif ((type(fill) is int and fill > replay_end) or
                      (type(decision) is int and decision > replay_end)):
                    error = 'exit decision or fill after replay final bar'
            if reason == 'end_of_data_force_close' and not error:
                if (type(replay_end) is not int or type(fill) is not int
                        or not start < replay_end <= end
                        or replay_end % 300_000 or decision != replay_end):
                    error = 'end-of-data decision does not match replay final bar'
                elif any(t is not terminal_trade and
                         (t.get('exit_fill_time_ms') if type(t.get('exit_fill_time_ms')) is int
                          else _epoch_ms(t['exit_time'])) >= fill for t in trades):
                    error = 'end-of-data close is not the final trade'
            if error:
                pass
            elif decision is not None:
                if (reason not in condition_reasons or type(decision) is not int or type(fill) is not int
                        or decision % 300_000 or not 0 <= decision - fill <= 300_000):
                    error = 'invalid exit decision or fill timing'
                else:
                    coverage_end = decision
            elif reason in condition_reasons:
                error = 'bar-close decision timing missing'
            elif reason in bracket_reasons:
                if type(fill) is not int:
                    error = 'verified bracket fill timing missing'
                else:
                    coverage_end = fill
            elif windows:
                error = 'unverifiable exit reason for funding exposure'
            partials = sorted((t for t, _ in group if t.get('is_partial') is True),
                              key=lambda t: _epoch_ms(t['exit_time']))
            initial_qty = (partials[0].get('opening_quantity') if partials
                           else terminal_trade.get('entry_quantity'))
            if not _number(initial_qty) or initial_qty <= 0:
                error = 'exact position quantity unavailable'
            if not error and partials:
                if any(t.get('opening_quantity') != initial_qty or t.get('entry_quantity') != initial_qty
                       for t, _ in group):
                    error = 'opening quantity mismatch across trade legs'
                else:
                    remaining = initial_qty
                    for partial in partials:
                        before = partial.get('funding_quantity_before_exit')
                        after = partial.get('funding_quantity_after_exit')
                        closed = partial.get('closed_quantity')
                        if (not all(_number(v) for v in (before, after, closed))
                                or before != remaining or closed <= 0 or after <= 0
                                or after != before - closed):
                            error = 'partial quantity chain mismatch'
                            break
                        remaining = after
            for record in windows:
                if error:
                    break
                ts = record['timestamp_ms']
                if record.get('exit_timing') == 'ambiguous_bracket':
                    count = metrics.get('funding_ambiguous_charged')
                    terminal_trade = next(t for t, _ in group if t.get('is_partial') is not True)
                    if (type(count) is not int or count < ambiguous_records
                            or terminal_trade.get('exit_reason') not in ('stop_loss', 'take_profit_1', 'take_profit_2', 'trailing_stop')):
                        error = 'ambiguous bracket marker inconsistent with replay evidence'
                        break
                if ts > end:
                    error = 'settlement outside replay window'
                    break
                if ts > coverage_end:
                    error = 'settlement after verified exit eligibility time'
                    break
                available = initial_qty
                for partial in partials:
                    before = partial.get('funding_quantity_before_exit')
                    after = partial.get('funding_quantity_after_exit')
                    if (not _number(before) or not _number(after) or before != available
                            or not 0 < after <= before):
                        error = 'exact partial position quantity unavailable'
                        break
                    if _epoch_ms(partial['exit_time']) >= ts:
                        break
                    available = after
                if not error and record['quantity'] != available:
                    error = 'funding quantity does not match open position'
                    break
        if not error:
            item.update(funding_windows=sorted(windows, key=lambda w: w.get('timestamp_ms', -1)),
                        entry_time_ms=min(_epoch_ms(t['entry_time']) for t, _ in group),
                        exit_time_ms=coverage_end)
            error = _exposure_error(item)
            if error:
                item.pop('funding_windows')
                item.pop('entry_time_ms')
                item.pop('exit_time_ms')
        if error:
            item['funding_exposure_error'] = error
        converted.append(item)
    return converted, math.fsum(residuals)


def evaluate(models, declaration, brief):
    """Re-read and authenticate the pair before deriving either verdict."""
    from backend_nautilus.campaign.maker_replay import maker_metrics

    try:
        config = validate_monte_carlo(declaration)
        verify_dual_pair('replay', models)
        entries = {}
        pair_capital = None
        for name in ('native', 'legacy'):
            item = models[name]
            if item.get('verdict') != 'PASS':
                raise ValueError('replay model not passed')
            raw_metrics = Path(item['artifact_path']).read_bytes()
            raw_trades = Path(item['companion_artifacts']['trades']['path']).read_bytes()
            if hashlib.sha256(raw_metrics).hexdigest() != item['artifact_sha256'] or hashlib.sha256(raw_trades).hexdigest() != item['companion_artifacts']['trades']['sha256']:
                raise ValueError('replay bytes changed')
            metrics, trades = json.loads(raw_metrics), json.loads(raw_trades)
            if (metrics.get('execution_mode') != 'nautilus_trade_fill'
                    or metrics.get('result_class') == 'SCREENING'
                    or metrics.get('cache_source') not in (None, 'none')):
                raise ValueError('not a fresh Replay')
            capital = metrics.get('initial_capital')
            if not _number(capital) or capital <= 0 or capital != metrics.get('capital'):
                raise ValueError('invalid or inconsistent replay capital')
            if pair_capital is not None and capital != pair_capital:
                raise ValueError('replay capital differs across models')
            pair_capital = capital
            adapted, detail = _adapt(trades, metrics, brief)
            label = 'not_applied (no verified exposure)'
            funding_error = next((t['funding_exposure_error'] for t in (adapted or []) if 'funding_exposure_error' in t), None)
            if adapted is None or ('funding' in config['cost_ranges'] and funding_error):
                stats = {'status': 'insufficient', 'reason': detail if adapted is None else funding_error, 'trade_count': len(trades) if isinstance(trades, list) else 0}
                iid = dict(stats)
            else:
                args = dict(capital=capital, seed=config['seed'], n_sims=config['n_sims'], block_length=config['block_length'], dropout=config['dropout'], cost_ranges=config['cost_ranges'], source_sha256=item['companion_artifacts']['trades']['sha256'])
                stats = simulate(adapted, method=config['method'], **args)
                iid = simulate(adapted, method='iid', **args)
                if 'funding' in config['cost_ranges'] and stats.get('status') == 'ok':
                    label = 'applied'
            entries[name] = {'verdict': evaluate_policy(stats, config['policy'], capital), 'stats': stats, 'iid_comparison': iid, 'funding_stress': label,
                             'unexplained_pnl_residual': detail if adapted is not None else None, 'pnl_tolerance_usdt': 1e-6,
                             'input_hashes': {'metrics': item['artifact_sha256'], 'trades': item['companion_artifacts']['trades']['sha256']},
                             **maker_metrics(metrics)}
        verdicts = [Verdict(entries[n]['verdict']) for n in ('native', 'legacy')]
        combined = Verdict.INCONCLUSIVE if Verdict.INCONCLUSIVE in verdicts else worst_verdict(verdicts)
        return {'rule': 'mc-v1', 'trade_order': 'exit_time', 'config': config, 'config_sha256': _hash(config), 'seed': config['seed'], 'models': entries, 'verdict': combined.value}
    except (ValueError, TypeError, KeyError, OSError, AttributeError, OverflowError) as exc:
        return {'rule': 'mc-v1', 'verdict': Verdict.ENGINE_ERROR.value, 'reason': str(exc)}


def approved_parameters(store, campaign_id, candidate_id):
    """Resolve only the parameters bound to the owner's approval."""
    from backend_nautilus.campaign.authoring import compute_params_sha256

    candidate = store.get_candidate_full(candidate_id)
    if (candidate is None or candidate['campaign_id'] != campaign_id
            or candidate['owner_approval_ts_ms'] is None
            or compute_params_sha256(candidate['params_json']) != candidate['approved_params_sha256']):
        raise ValueError('candidate approval or parameters mismatch')
    params = json.loads(candidate['params_json'])
    if not isinstance(params, dict):
        raise ValueError('invalid approved parameters')
    return params


def input_snapshot(store, campaign_id, candidate_id, evidence):
    """Hash bound inputs and evidence without running simulations."""
    params = approved_parameters(store, campaign_id, candidate_id)
    candidate = store.get_candidate_full(candidate_id)
    campaign = store.get_campaign_full(campaign_id)
    config = validate_monte_carlo(params['monte_carlo'])
    if evidence['config'] != config or evidence['config_sha256'] != _hash(config) or evidence['seed'] != config['seed']:
        raise ValueError('monte carlo config mismatch')
    row = store._conn.execute("""SELECT g.* FROM campaign_gate_results g
        JOIN campaign_transitions t ON t.gate_result_id=g.id
        AND t.campaign_id=g.campaign_id AND t.candidate_id=g.candidate_id
        WHERE g.campaign_id=? AND g.candidate_id=? AND g.gate_id='replay'
        AND g.verdict='PASS' AND t.to_state='REPLAY_PASSED'
        ORDER BY g.id DESC LIMIT 1""", (campaign_id, candidate_id)).fetchone()
    if row is None:
        raise ValueError('replay receipt missing')
    binding = {'campaign_id': campaign_id, 'candidate_id': candidate_id,
               'yaml_sha256': candidate['yaml_sha256'], 'replay_gate_result_id': row['id'],
               'is_window': [campaign['is_from'], campaign['is_to']]}
    if evidence['binding'] != binding:
        raise ValueError('monte carlo binding mismatch')
    models = json.loads(row['details_json'])['exit_models']
    hashes = {}
    for name in ('native', 'legacy'):
        model = models[name]
        refs = {'metrics': {'path': model['artifact_path'], 'sha256': model['artifact_sha256']},
                **model['companion_artifacts']}
        hashes[name] = {}
        for role, ref in refs.items():
            digest = hashlib.sha256(Path(ref['path']).read_bytes()).hexdigest()
            if digest != ref['sha256']:
                raise ValueError('replay artifact changed')
            hashes[name][role] = digest
        if evidence['models'][name]['input_hashes'] != {'metrics': hashes[name]['metrics'], 'trades': hashes[name]['trades']}:
            raise ValueError('monte carlo input hashes mismatch')
    return {'approved_params_sha256': candidate['approved_params_sha256'],
            'brief_sha256': _hash(json.loads(campaign['brief_json'])),
            'binding': binding, 'replay_receipt_sha256': _hash(dict(row)),
            'artifact_hashes': hashes, 'evidence_sha256': _hash(evidence)}


def verify_committed_pass(store, campaign_id, candidate_id):
    """Verify the transition-linked MC PASS and its authenticated input snapshot."""
    row = store._conn.execute("""SELECT g.* FROM campaign_gate_results g
        JOIN campaign_transitions t ON t.gate_result_id=g.id
        AND t.campaign_id=g.campaign_id AND t.candidate_id=g.candidate_id
        WHERE g.campaign_id=? AND g.candidate_id=? AND g.gate_id='monte_carlo'
        AND g.verdict='PASS' AND t.from_state='SENSITIVITY_PASSED'
        AND t.to_state='MONTE_CARLO_PASSED' ORDER BY t.id DESC LIMIT 1""",
        (campaign_id, candidate_id)).fetchone()
    if row is None:
        raise ValueError('linked monte carlo PASS missing')
    details = json.loads(row['details_json'])
    evidence, snapshot = details['monte_carlo_evidence'], details['monte_carlo_snapshot']
    if (evidence['verdict'] != 'PASS' or row['artifact_sha256'] != _hash({'evidence': evidence, 'snapshot': snapshot})
            or snapshot != input_snapshot(store, campaign_id, candidate_id, evidence)):
        raise ValueError('monte carlo receipt or inputs changed')


def evaluate_candidate(store, campaign_id, candidate_id):
    """Resolve the committed candidate-owned Replay receipt and its approved inputs."""
    from backend_nautilus.campaign.authoring import compute_params_sha256
    from backend_nautilus.campaign.stage_runs import verified_dual_replay

    if not verified_dual_replay(store, campaign_id, candidate_id):
        raise ValueError('verified dual replay required')
    candidate = store.get_candidate_full(candidate_id)
    campaign = store.get_campaign_full(campaign_id)
    if (candidate is None or campaign is None or candidate['campaign_id'] != campaign_id
            or candidate['owner_approval_ts_ms'] is None or not candidate['yaml_sha256']
            or compute_params_sha256(candidate['params_json']) != candidate['approved_params_sha256']):
        raise ValueError('candidate approval or identity mismatch')
    declaration = json.loads(candidate['params_json'])['monte_carlo']
    brief = json.loads(campaign['brief_json'])
    row = store._conn.execute("""SELECT g.* FROM campaign_gate_results g
        JOIN campaign_transitions t ON t.gate_result_id=g.id
        AND t.campaign_id=g.campaign_id AND t.candidate_id=g.candidate_id
        WHERE g.campaign_id=? AND g.candidate_id=? AND g.gate_id='replay'
        AND g.verdict='PASS' AND t.to_state='REPLAY_PASSED'
        ORDER BY g.id DESC LIMIT 1""", (campaign_id, candidate_id)).fetchone()
    if row is None:
        raise ValueError('replay receipt missing')
    models = json.loads(row['details_json'])['exit_models']
    for item in models.values():
        raw = Path(item['artifact_path']).read_bytes()
        if hashlib.sha256(raw).hexdigest() != item['artifact_sha256']:
            raise ValueError('replay metrics changed')
        metrics = json.loads(raw)
        if (metrics.get('strategy_yaml_sha256') != candidate['yaml_sha256']
                or (metrics.get('date_from'), metrics.get('date_to')) != (campaign['is_from'], campaign['is_to'])):
            raise ValueError('replay candidate or IS window mismatch')
    evidence = evaluate(models, declaration, brief)
    evidence['binding'] = {'campaign_id': campaign_id, 'candidate_id': candidate_id,
                           'yaml_sha256': candidate['yaml_sha256'], 'replay_gate_result_id': row['id'],
                           'is_window': [campaign['is_from'], campaign['is_to']]}
    return evidence


def verify(evidence, models, declaration, brief):
    """Re-run from authenticated source bytes; reject any mismatch."""
    derived = evaluate(models, declaration, brief)
    return derived.get('verdict') != Verdict.ENGINE_ERROR.value and derived == evidence
