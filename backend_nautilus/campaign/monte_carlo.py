"""Deterministic, read-only Monte Carlo evaluation of sealed dual Replay outputs.

The caller must additionally establish that the Replay receipt belongs to the
candidate and is transition-backed (stage_runs.verified_dual_replay). No OOS or
Cribado evidence is an input to this module.
"""
import hashlib
import json
import math
from pathlib import Path

from backend_nautilus.analysis.stats.mc_engine import evaluate_policy, simulate
from backend_nautilus.backtest.metrics import BacktestMetrics
from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.optimization_policy import validate_monte_carlo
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
    maker, taker = execution.get('maker_fees_pct'), execution.get('fees_pct')
    if not all(_number(v) and v >= 0 for v in (maker, taker)) or maker == taker:
        return None, 'missing or ambiguous brief fee rates'
    if any(not _number(metrics.get(k)) or metrics[k] != execution.get(k) for k in ('maker_fees_pct', 'fees_pct')):
        return None, 'replay fee rates differ from brief'
    slip = metrics.get('slippage_pct')
    if not _number(slip) or slip < 0 or metrics.get('total_trades') != len(trades):
        return None, 'missing slippage or inconsistent trade count'
    if any(not isinstance(t, dict) for t in trades):
        return None, 'invalid trade'
    for t in trades:
        if any(not _number(t.get(k)) for k in ('pnl_net', 'position_size_usdt', 'entry_fee', 'exit_fee', 'entry_price', 'exit_price')) or any(t[k] <= 0 for k in ('position_size_usdt', 'entry_price', 'exit_price')):
            return None, 'missing or inconsistent trade fields'
    costs = BacktestMetrics.execution_haircut_per_trade(trades, slip)
    converted = []
    for trade, cost in zip(trades, costs):
        if cost['anomalous'] or cost['sided'] != 'roundtrip':
            return None, 'unverifiable trade legs'
        notional = trade['position_size_usdt']
        legs = []
        for role in ('entry', 'exit'):
            rate = trade[role + '_fee'] / notional
            matches = [name for name, value in (('maker', maker / 100), ('taker', taker / 100)) if math.isclose(rate, value, rel_tol=1e-6, abs_tol=1e-10)]
            if len(matches) != 1:
                return None, 'ambiguous liquidity side'
            legs.append({'role': role, 'liquidity': matches[0], 'notional': notional})
        converted.append({'pnl': trade['pnl_net'] - cost['cost_usdt'], 'legs': legs})
    return converted, None


def evaluate(models, declaration, brief):
    """Re-read and authenticate the pair before deriving either verdict."""
    try:
        config = validate_monte_carlo(declaration)
        verify_dual_pair('replay', models)
        entries = {}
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
            if not _number(capital) or capital <= 0:
                raise ValueError('invalid replay capital')
            adapted, reason = _adapt(trades, metrics, brief)
            label = 'not_applied (no verified exposure)'
            if adapted is None or 'funding' in config['cost_ranges']:
                stats = {'status': 'insufficient', 'reason': reason or 'verified funding exposure missing', 'trade_count': len(trades) if isinstance(trades, list) else 0}
            else:
                stats = simulate(adapted, capital=capital, seed=config['seed'], n_sims=config['n_sims'], method=config['method'], block_length=config['block_length'], dropout=config['dropout'], cost_ranges=config['cost_ranges'], source_sha256=item['companion_artifacts']['trades']['sha256'])
            entries[name] = {'verdict': evaluate_policy(stats, config['policy'], capital), 'stats': stats, 'funding_stress': label,
                             'input_hashes': {'metrics': item['artifact_sha256'], 'trades': item['companion_artifacts']['trades']['sha256']}}
        verdicts = [Verdict(entries[n]['verdict']) for n in ('native', 'legacy')]
        combined = Verdict.INCONCLUSIVE if Verdict.INCONCLUSIVE in verdicts else worst_verdict(verdicts)
        return {'rule': 'mc-v1', 'config': config, 'config_sha256': _hash(config), 'seed': config['seed'], 'models': entries, 'verdict': combined.value}
    except (ValueError, TypeError, KeyError, OSError, AttributeError, OverflowError) as exc:
        return {'rule': 'mc-v1', 'verdict': Verdict.ENGINE_ERROR.value, 'reason': str(exc)}


def verify(evidence, models, declaration, brief):
    """Re-run from authenticated source bytes; reject any mismatch."""
    derived = evaluate(models, declaration, brief)
    return derived.get('verdict') != Verdict.ENGINE_ERROR.value and derived == evidence
