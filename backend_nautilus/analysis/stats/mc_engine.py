"""Conditional trade simulations; not evidence of edge or permission to trade.

Cost ranges are adverse incremental fractions of notional, not base fees. Funding
windows must be supplied by the caller from verified settlement exposures. The
caller is responsible for authenticating their provenance and completeness.
"""
import hashlib
import json
import math

import numpy as np


def resample(values, method, rng, *, block_length=5, dropout=0.1):
    """Resample in input order; blocks wrap circularly at the sample boundary."""
    x = np.asarray(values)
    n = len(x)
    if not 0 <= dropout <= 1 or not isinstance(block_length, int) or block_length < 1:
        raise ValueError('invalid resampling parameters')
    if method == 'permutation':
        return rng.permutation(x)
    if method == 'dropout':
        return x[rng.random(n) >= dropout]
    if method not in ('iid', 'moving_block', 'stationary_block'):
        raise ValueError('unknown resampling method')
    if not n:
        return x.copy()
    if method == 'iid':
        return x[rng.integers(n, size=n)]
    indices = []
    while len(indices) < n:
        start = int(rng.integers(n))
        size = block_length if method == 'moving_block' else int(rng.geometric(1 / block_length))
        indices.extend((start + j) % n for j in range(min(size, n - len(indices))))
    return x[indices]


def _ranges(cost_ranges):
    if not isinstance(cost_ranges, dict) or not isinstance(cost_ranges.get('source'), str) or not cost_ranges['source'].strip():
        return False
    for key in ('maker_fee', 'taker_fee', 'slippage', 'funding'):
        pair = cost_ranges.get(key)
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            return False
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in pair):
            return False
        if not 0 <= pair[0] <= pair[1]:
            return False
    return True


def _exposure_ok(trade):
    if not isinstance(trade, dict) or not isinstance(trade.get('legs'), list) or len(trade['legs']) < 2 or not isinstance(trade.get('funding_windows'), list):
        return False
    def valid_notional(obj):
        v = obj.get('notional') if isinstance(obj, dict) else None
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0
    return all(valid_notional(leg) and leg.get('liquidity') in ('maker', 'taker') for leg in trade['legs']) and all(valid_notional(w) for w in trade['funding_windows'])


def simulate(trades, *, capital, seed, n_sims=1000, method='moving_block', block_length=5, dropout=0.1, cost_ranges=None):
    """Simulate cost, resampling and dropout; PnLs are already net of base costs.

    Block length defaults to five trades (declared heuristic, not calibration).
    IID is an explicitly labelled comparison. Block methods retain input order
    within blocks rather than permuting trades before block construction.
    """
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0 or not isinstance(n_sims, int) or isinstance(n_sims, bool) or not 1 <= n_sims <= 100000:
        raise ValueError('invalid seed or simulation count')
    if not isinstance(capital, (int, float)) or isinstance(capital, bool):
        raise ValueError('invalid capital')
    if not math.isfinite(capital) or capital <= 0:
        raise ValueError('invalid capital')
    if method not in ('permutation', 'iid', 'moving_block', 'stationary_block'):
        raise ValueError('unknown method')
    if not isinstance(block_length, int) or isinstance(block_length, bool) or block_length < 1 or not 0 <= dropout <= 1:
        raise ValueError('invalid resampling parameters')
    pnls = [t.get('pnl') if isinstance(t, dict) else t for t in trades]
    if not pnls or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in pnls):
        raise ValueError('invalid trade pnl')
    config = {'version': 'campaign-mc-v1', 'rng': 'PCG64', 'numpy_version': np.__version__, 'seed': seed, 'n_sims': n_sims, 'capital': capital, 'method': method, 'block_length': block_length, 'block_policy': 'fixed-trades', 'dropout': dropout, 'cost_ranges': cost_ranges, 'ruin_equity_fraction': 0.5, 'percentile_method': 'linear'}
    config_hash = hashlib.sha256(json.dumps(config, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()
    result = {'config': config, 'config_sha256': config_hash, 'trade_count': len(pnls)}
    if not _ranges(cost_ranges) or not all(_exposure_ok(t) for t in trades):
        return {**result, 'status': 'insufficient'}
    costs_rng, rng = [np.random.Generator(np.random.PCG64(s)) for s in np.random.SeedSequence(seed).spawn(2)]
    dds, profits, ruins, streaks, expectancies = [], [], [], [], []
    for _ in range(n_sims):
        adjusted = []
        for pnl, trade in zip(pnls, trades):
            cost = 0.0
            for leg in trade['legs']:
                cost += leg['notional'] * (costs_rng.uniform(*cost_ranges[leg['liquidity'] + '_fee']) + costs_rng.uniform(*cost_ranges['slippage']))
            for window in trade['funding_windows']:
                cost += window['notional'] * costs_rng.uniform(*cost_ranges['funding'])
            adjusted.append(pnl - cost)
        seq = resample(adjusted, method, rng, block_length=block_length, dropout=dropout)
        seq = resample(seq, 'dropout', rng, block_length=block_length, dropout=dropout)
        equity = np.concatenate(([capital], capital + np.cumsum(seq)))
        dds.append(float(np.max(np.maximum.accumulate(equity) - equity) / capital * 100))
        profits.append(float(equity[-1] - capital))
        ruins.append(bool(np.min(equity) <= capital * 0.5))
        streak = longest = 0
        for pnl in seq:
            streak = streak + 1 if pnl < 0 else 0
            longest = max(longest, streak)
        streaks.append(longest)
        expectancies.append(float(np.mean(seq)) if len(seq) else 0.0)
    def percentiles(values, qs):
        return {f'p{q:g}': float(np.percentile(values, q, method='linear')) for q in qs}
    return {**result, 'status': 'ok', 'drawdown_pct': percentiles(dds, (50, 80, 90, 95)), 'profit': percentiles(profits, (10, 50, 90)), 'ruin_probability': float(np.mean(ruins)), 'losing_streak': percentiles(streaks, (50, 90)), 'expectancy': percentiles(expectancies, (2.5, 50, 97.5))}


def evaluate_policy(result):
    """Apply pilot policy; missing or non-finite evidence is inconclusive."""
    try:
        dd, profit = result['drawdown_pct']['p90'], result['profit']['p10']
        count = result['trade_count']
        if result['status'] != 'ok' or isinstance(count, bool) or not isinstance(count, int) or count < 30 or not math.isfinite(dd) or not math.isfinite(profit) or dd < 0:
            return 'INCONCLUSIVE'
        return 'PASS' if dd <= 30 and profit >= 0 else 'FAIL'
    except (KeyError, TypeError, ValueError):
        return 'INCONCLUSIVE'
