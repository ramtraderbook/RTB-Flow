"""Conditional trade simulations; not evidence of edge or permission to trade.

Cost ranges are adverse incremental fractions of notional, not base fees. Funding
windows must be supplied by the caller from verified settlement exposures. UTC
integer millisecond timestamps use (entry, exit] for settlement inclusion.
The caller must authenticate source bytes, times, legs and settlement notionals;
this module checks structure and grid coverage, not provenance or economics.
"""
import hashlib
import json
import math

import numpy as np


def funding_cash_flow_total(windows):
    """Use the ledger's left-to-right float additions, not Python's sum()."""
    total = 0.0
    for window in windows:
        total += window['cash_flow']
    return total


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
    keys = ('maker_fee', 'taker_fee', 'slippage') + (('funding',) if 'funding' in cost_ranges else ())
    for key in keys:
        pair = cost_ranges.get(key)
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            return False
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in pair):
            return False
        if not 0 <= pair[0] <= pair[1]:
            return False
    return True


def _exposure_error(trade, *, funding_required=True):
    if not isinstance(trade, dict):
        return 'trade exposure missing'
    legs = trade.get('legs')
    if not isinstance(legs, list) or len(legs) < 2:
        return 'entry and exit legs required'

    def valid_notional(obj):
        v = obj.get('notional') if isinstance(obj, dict) else None
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0

    if not all(valid_notional(leg) and leg.get('role') in ('entry', 'exit') and leg.get('liquidity') in ('maker', 'taker') for leg in legs):
        return 'invalid leg role, liquidity or notional'
    if {leg['role'] for leg in legs} != {'entry', 'exit'}:
        return 'entry and exit legs required'
    if not funding_required:
        return None
    if not isinstance(trade.get('funding_windows'), list):
        return 'verified funding exposure missing'
    start, end = trade.get('entry_time_ms'), trade.get('exit_time_ms')
    if any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in (start, end)) or end < start:
        return 'invalid entry or exit UTC milliseconds'
    windows = trade.get('funding_windows')
    if not isinstance(windows, list):
        return 'funding windows missing'
    grid = 8 * 60 * 60 * 1000
    first = (start // grid + 1) * grid
    count = max(0, (end - first) // grid + 1)
    if len(windows) != count:
        return 'funding window coverage mismatch'
    for i, window in enumerate(windows):
        timestamp = window.get('timestamp_ms') if isinstance(window, dict) else None
        if isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp != first + i * grid or not valid_notional(window):
            return 'invalid funding window timestamp or notional'
    return None


def simulate(trades, *, capital, seed, n_sims=1000, method='moving_block', block_length=5, dropout=0.1, cost_ranges=None, source_sha256=None):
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
    if not isinstance(block_length, int) or isinstance(block_length, bool) or block_length < 1 or isinstance(dropout, bool) or not isinstance(dropout, (int, float)) or not 0 <= dropout <= 0.5:
        raise ValueError('invalid resampling parameters')
    pnls = [t.get('pnl') if isinstance(t, dict) else t for t in trades]
    if not pnls or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in pnls):
        raise ValueError('invalid trade pnl')
    config = {'version': 'campaign-mc-v1', 'rng': 'PCG64', 'numpy_version': np.__version__, 'seed': seed, 'n_sims': n_sims, 'capital': capital, 'method': method, 'block_length': block_length, 'block_policy': 'fixed-trades-uncalibrated-heuristic', 'dropout': dropout, 'cost_ranges': cost_ranges, 'ruin_equity_fraction': 0.5, 'percentile_method': 'linear'}
    config_hash = hashlib.sha256(json.dumps(config, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()
    result = {'config': config, 'config_sha256': config_hash, 'trade_count': len(pnls), 'source_sha256': source_sha256}
    if not isinstance(source_sha256, str) or len(source_sha256) != 64 or any(c not in '0123456789abcdef' for c in source_sha256):
        return {**result, 'status': 'insufficient', 'reason': 'invalid source artefact sha256'}
    if not _ranges(cost_ranges):
        return {**result, 'status': 'insufficient', 'reason': 'invalid or missing sourced cost ranges'}
    funding_required = 'funding' in cost_ranges
    result['funding_stress'] = 'applied' if funding_required else 'not_applied (no verified exposure)'
    for i, trade in enumerate(trades):
        error = _exposure_error(trade, funding_required=funding_required)
        if error:
            return {**result, 'status': 'insufficient', 'reason': f'trade {i}: {error}'}
    costs_rng, rng = [np.random.Generator(np.random.PCG64(s)) for s in np.random.SeedSequence(seed).spawn(2)]
    dds, profits, ruins, streaks, expectancies = [], [], [], [], []
    for _ in range(n_sims):
        adjusted = []
        for pnl, trade in zip(pnls, trades):
            cost = 0.0
            for leg in trade['legs']:
                cost += leg['notional'] * (costs_rng.uniform(*cost_ranges[leg['liquidity'] + '_fee']) + costs_rng.uniform(*cost_ranges['slippage']))
            if funding_required:
                for window in trade['funding_windows']:
                    cost += window['notional'] * costs_rng.uniform(*cost_ranges['funding'])
            adjusted.append(pnl - cost)
        seq = resample(adjusted, method, rng, block_length=block_length, dropout=dropout)
        seq = resample(seq, 'dropout', rng, block_length=block_length, dropout=dropout)
        if not len(seq):
            return {**result, 'status': 'insufficient', 'reason': 'empty simulated sample'}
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


def evaluate_policy(result, policy=None, capital=None):
    """Apply the declared policy; defaults preserve the original pilot."""
    try:
        policy = policy or {'min_trades': 30, 'drawdown_percentile': 90, 'max_drawdown_pct': 30, 'min_profit_p10_pct': 0}
        dd = result['drawdown_pct'][f"p{policy['drawdown_percentile']}"]
        profit = result['profit']['p10']
        count = result['trade_count']
        if result['status'] != 'ok' or isinstance(count, bool) or not isinstance(count, int) or count < policy['min_trades'] or not math.isfinite(dd) or not math.isfinite(profit) or dd < 0:
            return 'INCONCLUSIVE'
        threshold = policy['min_profit_p10_pct']
        if threshold != 0:
            if capital is None or not math.isfinite(capital) or capital <= 0:
                return 'INCONCLUSIVE'
            threshold = capital * threshold / 100
        return 'PASS' if dd <= policy['max_drawdown_pct'] and profit >= threshold else 'FAIL'
    except (KeyError, TypeError, ValueError):
        return 'INCONCLUSIVE'
