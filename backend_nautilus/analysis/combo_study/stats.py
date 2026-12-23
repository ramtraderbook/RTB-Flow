"""Statistics, discard gates and approximate power for the BTC combo study."""
from __future__ import annotations

from datetime import date
import math
from statistics import NormalDist
from typing import Sequence

import numpy as np

EXPECTED_COMPONENTS = ('C1', 'C2', 'C3', 'C4')
GATE_ALPHA = 0.05


def _finite_number(value) -> bool:
    if value is None or isinstance(value, bool):
        return False
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(number)


def _positive(value) -> bool:
    return _finite_number(value) and float(value) > 0.0


def summarize_daily(daily_rows: list[dict]) -> dict:
    n = len(daily_rows)
    if n == 0:
        return {
            'days': 0, 'years': 0.0, 'net_total_bps': None,
            'net_mean_bps': None, 'annualized_return_bps': None,
            'volatility_bps': None, 'volatility_annualized_bps': None,
            'sharpe': None, 'max_drawdown_bps': None,
            'time_with_exposure': None, 'average_abs_exposure': None,
            'average_exposure': None, 'turnover': None,
            'turnover_per_year': None, 'cost_total_bps': None,
            'funding_total_bps': None, 'gross_total_bps': None,
            'netting_saved_bps': None,
        }
    values = np.asarray([float(r['net_bps']) for r in daily_rows],
                        dtype=np.float64)
    years = float(n) / 365.0
    total = float(values.sum())
    mean = float(values.mean())
    std = float(values.std(ddof=1)) if n > 1 else None
    if std is not None and not math.isfinite(std):
        std = None
    sharpe = (float(mean / std * math.sqrt(365.0))
              if std is not None and std > 0.0 else None)
    cumulative = 0.0
    peak = 0.0
    max_dd = 0.0
    for value in values:
        cumulative += float(value)
        if cumulative > peak:
            peak = cumulative
        dd = peak - cumulative
        if dd > max_dd:
            max_dd = dd
    minutes_exposed = 0
    for row in daily_rows:
        if 'minutes_exposed' in row and row['minutes_exposed'] is not None:
            minutes_exposed += int(row['minutes_exposed'])
        elif float(row.get('abs_exposure') or 0.0) > 0.0:
            minutes_exposed += 1440
    abs_exp = [float(r.get('abs_exposure') or 0.0) for r in daily_rows]
    signed_exp = [float(r.get('exposure') or 0.0) for r in daily_rows]
    turnover = float(sum(float(r.get('turnover') or 0.0)
                         for r in daily_rows))
    cost = float(sum(float(r.get('cost_bps') or 0.0)
                     for r in daily_rows))
    funding = float(sum(float(r.get('funding_bps') or 0.0)
                        for r in daily_rows))
    gross = float(sum(float(r.get('gross_bps') or 0.0)
                      for r in daily_rows))
    saving = float(sum(float(r.get('netting_saved_bps') or 0.0)
                       for r in daily_rows))
    return {
        'days': n,
        'years': years,
        'net_total_bps': total,
        'net_mean_bps': mean,
        'annualized_return_bps': float(total / years),
        'volatility_bps': std,
        'volatility_annualized_bps': (float(std * math.sqrt(365.0))
                                      if std is not None else None),
        'sharpe': sharpe,
        'max_drawdown_bps': float(max_dd),
        'time_with_exposure': float(minutes_exposed / (n * 1440.0)),
        'average_abs_exposure': float(np.mean(abs_exp)) if abs_exp else None,
        'average_exposure': float(np.mean(signed_exp)) if signed_exp else None,
        'turnover': turnover,
        'turnover_per_year': float(turnover / years),
        'cost_total_bps': cost,
        'funding_total_bps': funding,
        'gross_total_bps': gross,
        'netting_saved_bps': saving,
    }


def quarter_removal(daily_rows: list[dict]) -> dict:
    """Least-favourable removal of any single calendar quarter."""
    grouped: dict[str, list[float]] = {}
    for row in daily_rows:
        d = row['date']
        if isinstance(d, str):
            d = date.fromisoformat(d)
        label = f'{d.year}Q{(d.month - 1) // 3 + 1}'
        grouped.setdefault(label, []).append(float(row['net_bps']))
    if not grouped:
        return {
            'annualized_bps': None, 'quarter': None, 'days': 0,
            'net_contribution_bps': None, 'net_share': None,
        }
    n = len(daily_rows)
    total = float(sum(v for vals in grouped.values() for v in vals))
    worst_label = None
    worst_ann: float | None = None
    worst_days = 0
    worst_sum = None
    for label in sorted(grouped):
        vals = grouped[label]
        q_sum = float(sum(vals))
        remaining_days = n - len(vals)
        if remaining_days <= 0:
            remaining_ann = None
        else:
            remaining_ann = float((total - q_sum) / (remaining_days / 365.0))
        if worst_label is None:
            worst_label = label
            worst_ann = remaining_ann
            worst_days = len(vals)
            worst_sum = q_sum
        elif remaining_ann is None:
            if worst_ann is not None:
                worst_label = label
                worst_ann = None
                worst_days = len(vals)
                worst_sum = q_sum
        elif worst_ann is not None and remaining_ann < worst_ann:
            worst_label = label
            worst_ann = remaining_ann
            worst_days = len(vals)
            worst_sum = q_sum
    share = None
    if worst_sum is not None and total != 0.0 and math.isfinite(total):
        share = float(worst_sum / total)
    return {
        'annualized_bps': worst_ann,
        'quarter': worst_label,
        'days': int(worst_days),
        'net_contribution_bps': worst_sum,
        'net_share': share,
    }


def _gate(ok: bool, requirement: str, observed) -> dict:
    return {
        'status': 'PASS' if bool(ok) else 'FAIL',
        'requirement': requirement,
        'observed': observed,
    }


def evaluate_discard_gates(*, full_annualized_bps,
                           subperiod_annualized_bps,
                           quarter_removal: dict,
                           bootstrap_p,
                           loo_annualized_bps: dict,
                           portfolio_sharpe,
                           component_sharpes: dict) -> dict:
    gate_a = _gate(
        _positive(full_annualized_bps),
        'annualized net return > 0 over full window',
        {'annualized_return_bps': full_annualized_bps})
    gate_b = _gate(
        _positive(subperiod_annualized_bps),
        'annualized net return > 0 over 2024-01-01..2026-12-20',
        {'annualized_return_bps': subperiod_annualized_bps})
    q_ann = quarter_removal.get('annualized_bps') if isinstance(
        quarter_removal, dict) else None
    gate_c = _gate(
        _positive(q_ann),
        'annualized net return > 0 after least-favourable removal of any '
        'single calendar quarter',
        dict(quarter_removal) if isinstance(quarter_removal, dict)
        else {'quarter_removal': quarter_removal})
    p_ok = (_finite_number(bootstrap_p)
            and float(bootstrap_p) <= GATE_ALPHA)
    gate_d = _gate(
        p_ok,
        'month-block bootstrap one-sided p <= 0.05 over full window',
        {'bootstrap_p': bootstrap_p})
    keys = sorted(EXPECTED_COMPONENTS)
    loo_vals = {key: (loo_annualized_bps or {}).get(key)
                for key in keys}
    loo_ok = all(_positive(loo_vals[key]) for key in keys)
    gate_e = _gate(
        bool(loo_ok),
        'every leave-one-component-out combination annualized net return > 0',
        {'annualized_return_bps': loo_vals})
    sharpes = [float(v) for v in (component_sharpes or {}).values()
               if _finite_number(v)]
    best_comp = max(sharpes) if sharpes else None
    sharpe_ok = (_finite_number(portfolio_sharpe)
                 and best_comp is not None
                 and float(portfolio_sharpe) > best_comp)
    gate_f = _gate(
        bool(sharpe_ok),
        'net Sharpe higher than the best single component Sharpe',
        {'portfolio_sharpe': portfolio_sharpe,
         'best_component_sharpe': best_comp})
    gates = {'a': gate_a, 'b': gate_b, 'c': gate_c, 'd': gate_d,
             'e': gate_e, 'f': gate_f}
    discarded = any(g['status'] != 'PASS' for g in gates.values())
    return {
        'gates': gates,
        'discarded': bool(discarded),
        'label': 'DISCARDED' if discarded else 'NOT DISCARDED',
    }


def power_live_rule(sharpe_annualized, *, days: int = 180,
                    alpha: float = 0.10) -> float | None:
    """Normal approximation for the S8 live rule using the study's Sharpe.

    Horizon T = days/365 years, expected t-stat mean = SR * sqrt(T); success
    requires one-sided bootstrap p <= alpha (t >= z_(1-alpha), which implies
    positive mean). Power = Phi(SR*sqrt(T) - z_(1-alpha)).
    """
    if not _finite_number(sharpe_annualized):
        return None
    if days <= 0:
        return None
    if not (0.0 < alpha < 1.0):
        raise ValueError('alpha must be in (0, 1)')
    horizon = float(days) / 365.0
    threshold = NormalDist().inv_cdf(1.0 - alpha)
    mu = float(sharpe_annualized) * math.sqrt(horizon)
    power = NormalDist().cdf(mu - threshold)
    return float(min(1.0, max(0.0, power)))


def beta_alpha(combo_net_bps, btc_return_bps) -> dict:
    x = []
    y = []
    for a, b in zip(combo_net_bps, btc_return_bps):
        if not (_finite_number(a) and _finite_number(b)):
            continue
        x.append(float(b))
        y.append(float(a))
    n = len(x)
    if n < 2:
        return {
            'beta': None, 'alpha_daily_bps': None,
            'alpha_annualized_bps': None, 'paired_days': n,
        }
    xa = np.asarray(x, dtype=np.float64)
    ya = np.asarray(y, dtype=np.float64)
    var_x = float(xa.var(ddof=1))
    if not (math.isfinite(var_x) and var_x > 0.0):
        return {
            'beta': None, 'alpha_daily_bps': None,
            'alpha_annualized_bps': None, 'paired_days': n,
        }
    cov = float(np.cov(xa, ya, ddof=1)[0, 1])
    beta = float(cov / var_x)
    mean_x = float(xa.mean())
    mean_y = float(ya.mean())
    alpha_daily = float(mean_y - beta * mean_x)
    return {
        'beta': beta,
        'alpha_daily_bps': alpha_daily,
        'alpha_annualized_bps': float(alpha_daily * 365.0),
        'paired_days': int(n),
    }


def sensitivity_stats(daily_rows: list[dict]) -> dict:
    results: dict[str, dict] = {}
    for fee in (6.5, 5.5, 10.0, 2.0):
        derived = []
        for row in daily_rows:
            gross = float(row.get('gross_bps') or 0.0)
            funding = float(row.get('funding_bps') or 0.0)
            turnover = float(row.get('turnover') or 0.0)
            cost = float(fee * turnover)
            item = dict(row)
            item['cost_bps'] = cost
            item['net_bps'] = float(gross - funding - cost)
            derived.append(item)
        stats = summarize_daily(derived)
        key = '6.5' if fee == 6.5 else (
            '5.5' if fee == 5.5 else ('10' if fee == 10.0 else '2'))
        payload = {
            'cost_bps_per_unit': float(fee),
            'annualized_return_bps': stats['annualized_return_bps'],
            'net_total_bps': stats['net_total_bps'],
            'net_mean_bps': stats['net_mean_bps'],
            'sharpe': stats['sharpe'],
            'volatility_bps': stats['volatility_bps'],
            'max_drawdown_bps': stats['max_drawdown_bps'],
            'cost_total_bps': stats['cost_total_bps'],
        }
        if fee == 2.0:
            payload['label'] = 'maker, optimistic: assumes every order fills'
        results[key] = payload
    return results


def safe_correlation(a: Sequence[float], b: Sequence[float]) -> float | None:
    xa = np.asarray(a, dtype=np.float64)
    xb = np.asarray(b, dtype=np.float64)
    if xa.size < 2 or xb.size < 2 or xa.size != xb.size:
        return None
    if not (np.isfinite(xa).all() and np.isfinite(xb).all()):
        return None
    if float(xa.std(ddof=0)) == 0.0 or float(xb.std(ddof=0)) == 0.0:
        return None
    value = float(np.corrcoef(xa, xb)[0, 1])
    return value if math.isfinite(value) else None
