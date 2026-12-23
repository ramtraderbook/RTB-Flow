"""Funding, virtual portfolio ledger, exposure/cost and S8 live evaluation."""
from __future__ import annotations

from datetime import date, timedelta
import math
from typing import Mapping, Sequence

import numpy as np

from .models import (
    COST_BPS, FUNDING_GRID_MS, MS_HOUR, S8_BLOCK_DAYS, S8_MAX_P,
    S8_MIN_DAYS, S8_MIN_TRADES, WEIGHT_DENOMINATOR,
)
from .timeutil import (
    MINUTES, MS_DAY, abs_minutes_to_ms, abs_to_iso, ms_to_abs_minutes,
)

SETTLEMENT_HOURS = (0, 8, 16)


def compute_funding_settlements(side: int, entry_abs: int, exit_abs: int,
                                rates: Mapping[int, float]) -> dict:
    """Settlements with entry < ts <= exit, long pays positive rates."""
    entry_ms = abs_minutes_to_ms(int(entry_abs))
    exit_ms = abs_minutes_to_ms(int(exit_abs))
    stamp = (entry_ms // FUNDING_GRID_MS + 1) * FUNDING_GRID_MS
    settlements: list[dict] = []
    missing: list[int] = []
    total = 0.0
    while stamp <= exit_ms:
        if stamp in rates:
            rate = float(rates[stamp])
            settlements.append({
                'ts_abs': int(ms_to_abs_minutes(stamp)),
                'ts_ms': int(stamp),
                'rate': rate,
            })
            total += rate
        else:
            missing.append(int(stamp))
        stamp += FUNDING_GRID_MS
    known = not missing
    rate_sum = float(total) if known else None
    funding_bps = (float(int(side)) * rate_sum * 10_000.0
                   if known and rate_sum is not None else None)
    funding_bps_quarter = (funding_bps / float(WEIGHT_DENOMINATOR)
                           if funding_bps is not None else None)
    return {
        'funding_known': bool(known),
        'funding_rate_sum': rate_sum,
        'funding_bps': funding_bps,
        'funding_bps_quarter': funding_bps_quarter,
        'funding_settlements': settlements,
        'missing_ts_ms': missing,
    }


def select_contributing_trades(records: Sequence[dict]) -> list[dict]:
    """Closed on-time admitted component trades with scored/known outcomes."""
    decisions: dict[tuple[str, int], dict] = {}
    entries: dict[tuple[str, int], dict] = {}
    exits: dict[tuple[str, int], dict] = {}
    for record in records:
        kind = record.get('record_type')
        comp = record.get('component')
        try:
            T_abs = int(record.get('T_abs'))
        except (TypeError, ValueError):
            continue
        key = (str(comp), T_abs)
        if kind == 'decision':
            decisions[key] = record
        elif kind == 'entry':
            entries[key] = record
        elif kind == 'exit':
            exits[key] = record
    trades: list[dict] = []
    for key, dec in decisions.items():
        if dec.get('late') is not False:
            continue
        if dec.get('admitted') is not True:
            continue
        side = int(dec.get('side') or 0)
        if side not in (-1, 1):
            continue
        entry = entries.get(key)
        exit_ = exits.get(key)
        if entry is None or exit_ is None:
            continue
        if exit_.get('status') != 'scored':
            continue
        if exit_.get('funding_known') is not True:
            continue
        try:
            entry_price = float(entry.get('entry_price'))
            exit_price = float(exit_.get('exit_price'))
            entry_abs = int(entry.get('entry_abs'))
            exit_abs = int(exit_.get('exit_abs'))
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(entry_price) and entry_price > 0.0
                and math.isfinite(exit_price) and exit_price > 0.0):
            continue
        if exit_abs <= entry_abs:
            continue
        settlements = []
        for item in exit_.get('funding_settlements') or []:
            try:
                ts_abs = int(item.get('ts_abs'))
                rate = float(item.get('rate'))
            except (TypeError, ValueError):
                continue
            if math.isfinite(rate):
                settlements.append({'ts_abs': ts_abs, 'rate': rate})
        try:
            gross_bps = float(exit_.get('gross_bps'))
        except (TypeError, ValueError):
            gross_bps = (float(side) * (exit_price / entry_price - 1.0)
                         * 10_000.0)
        try:
            funding_bps = float(exit_.get('funding_bps'))
        except (TypeError, ValueError):
            funding_bps = float(side) * sum(
                s['rate'] for s in settlements) * 10_000.0
        trades.append({
            'component': key[0],
            'T_abs': key[1],
            'side': side,
            'identity_side': side,
            'entry_abs': entry_abs,
            'exit_abs': exit_abs,
            'entry_price': entry_price,
            'exit_price': exit_price,
            'gross_bps': float(gross_bps),
            'funding_bps': float(funding_bps),
            'settlements': settlements,
        })
    trades.sort(key=lambda item: (item['entry_abs'], item['component'],
                                  item['T_abs']))
    return trades


def build_portfolio_ledger(records: Sequence[dict],
                           daily_marks: Mapping[int, float], *,
                           first_day: date | None = None,
                           last_day: date | None = None,
                           cost_bps: float = COST_BPS) -> dict:
    """Build netted exposure events, funding and daily net bps rows (S2/S3/S4)."""
    trades = select_contributing_trades(records)
    weight = 1.0 / float(WEIGHT_DENOMINATOR)
    grouped: dict[int, dict] = {}
    for trade in trades:
        for stamp, delta, price in (
                (trade['entry_abs'], trade['side'] * weight,
                 trade['entry_price']),
                (trade['exit_abs'], -trade['side'] * weight,
                 trade['exit_price'])):
            bucket = grouped.setdefault(stamp, {
                'deltas': [], 'prices': [], 'components': [],
            })
            bucket['deltas'].append((trade['component'], delta))
            bucket['prices'].append(price)
            bucket['components'].append(trade['component'])
    events: list[dict] = []
    exposure = 0.0
    for stamp in sorted(grouped):
        bucket = grouped[stamp]
        prices = bucket['prices']
        if any(abs(p - prices[0]) > 1e-9 for p in prices):
            raise ValueError(
                f'conflicting 1m prices at event {stamp}: {prices}')
        price = float(prices[0])
        delta = float(sum(value for _, value in bucket['deltas']))
        raw_abs = float(sum(abs(value) for _, value in bucket['deltas']))
        by_comp: dict[str, float] = {}
        for comp, value in bucket['deltas']:
            by_comp[comp] = by_comp.get(comp, 0.0) + value
        standalone_abs = float(sum(abs(value) for value in by_comp.values()))
        before = exposure
        after = exposure + delta
        cost = float(cost_bps) * abs(delta)
        standalone_cost = float(cost_bps) * standalone_abs
        raw_cost = float(cost_bps) * raw_abs
        day_ord = int(stamp) // MINUTES
        events.append({
            'timestamp_abs': int(stamp),
            'time': abs_to_iso(int(stamp)),
            'day': date.fromordinal(day_ord).isoformat(),
            'delta': delta,
            'exposure_before': before,
            'exposure_after': after,
            'raw_abs_delta': raw_abs,
            'cost_bps': cost,
            'standalone_cost_bps': standalone_cost,
            'raw_cost_bps': raw_cost,
            'cost_with_full_round_trips': raw_cost,
            'netting_saved_bps': standalone_cost - cost,
            'rollover_saved_bps': raw_cost - standalone_cost,
            'price': price,
            'components': ';'.join(
                f'{comp}:{value:+.2f}'
                for comp, value in sorted(bucket['deltas'])),
        })
        exposure = after
    rate_by_ts: dict[int, float] = {}
    for trade in trades:
        for settlement in trade['settlements']:
            ts_abs = int(settlement['ts_abs'])
            rate = float(settlement['rate'])
            if ts_abs in rate_by_ts and abs(rate_by_ts[ts_abs] - rate) > 1e-12:
                raise ValueError(f'conflicting funding rate at {ts_abs}')
            rate_by_ts[ts_abs] = rate
    if first_day is None or last_day is None:
        if events:
            first = date.fromordinal(min(int(e['timestamp_abs']) //
                                         MINUTES for e in events))
            last = date.fromordinal(max(int(e['timestamp_abs']) //
                                        MINUTES for e in events))
        else:
            first = last = None
        if first_day is None:
            first_day = first
        if last_day is None:
            last_day = last
    daily_rows: list[dict] = []
    if first_day is not None and last_day is not None:
        events_by_day: dict[int, list[dict]] = {}
        for event in events:
            events_by_day.setdefault(
                int(event['timestamp_abs']) // MINUTES, []).append(event)
        events_sorted = events
        day = first_day
        while day <= last_day:
            day_ord = day.toordinal()
            day_start = day_ord * MINUTES
            day_end = day_start + MINUTES
            day_events = events_by_day.get(day_ord, [])
            cost = float(sum(e['cost_bps'] for e in day_events))
            full_cost = float(sum(e['cost_with_full_round_trips']
                                  for e in day_events))
            standalone_cost = float(sum(e['standalone_cost_bps']
                                        for e in day_events))
            rollover_saved = full_cost - standalone_cost
            turnover = float(sum(abs(e['delta']) for e in day_events))
            saved = standalone_cost - cost
            funding = 0.0
            for hour in SETTLEMENT_HOURS:
                stamp = day_start + hour * 60
                active = 0.0
                for trade in trades:
                    if trade['entry_abs'] < stamp <= trade['exit_abs']:
                        active += trade['side'] * weight
                if active != 0.0:
                    if stamp not in rate_by_ts:
                        raise ValueError(
                            f'missing funding rate at {abs_to_iso(stamp)} '
                            'for exposed settlement')
                    funding += active * rate_by_ts[stamp] * 10_000.0
            # Gross piecewise return and time-weighted exposure on exact 1m
            # opens from 00:00 to 00:00 (split only where exposure changes).
            active = 0.0
            for trade in trades:
                if trade['entry_abs'] <= day_start < trade['exit_abs']:
                    active += trade['side'] * weight
            gross = 0.0
            cur_time = day_start
            cur_price = daily_marks.get(day_ord)
            cur_expo = active
            expo_sum = 0.0
            abs_sum = 0.0
            exposed_minutes = 0
            for event in day_events:
                stamp = int(event['timestamp_abs'])
                if stamp <= day_start:
                    continue
                length = stamp - cur_time
                expo_sum += cur_expo * length
                abs_sum += abs(cur_expo) * length
                if cur_expo != 0.0:
                    exposed_minutes += length
                next_price = float(event['price'])
                if cur_expo != 0.0:
                    if cur_price is None:
                        cur_price = daily_marks.get(day_ord)
                    if cur_price is None or not (math.isfinite(cur_price)
                                                 and cur_price > 0.0):
                        raise ValueError(
                            'unfillable missing 00:00 mark for day '
                            f'{day.isoformat()}')
                    if not (math.isfinite(next_price) and next_price > 0.0):
                        raise ValueError(
                            f'invalid event price at {event["time"]}')
                    gross += cur_expo * (next_price / cur_price - 1.0) \
                        * 10_000.0
                cur_time = stamp
                cur_price = next_price
                cur_expo = float(event['exposure_after'])
            length = day_end - cur_time
            expo_sum += cur_expo * length
            abs_sum += abs(cur_expo) * length
            if cur_expo != 0.0:
                exposed_minutes += length
            if cur_expo != 0.0:
                next_mark = daily_marks.get(day_ord + 1)
                if cur_price is None:
                    cur_price = daily_marks.get(day_ord)
                if cur_price is None or not (math.isfinite(cur_price)
                                             and cur_price > 0.0):
                    raise ValueError(
                        'unfillable missing 00:00 mark for day '
                        f'{day.isoformat()}')
                if next_mark is None or not (math.isfinite(float(next_mark))
                                             and float(next_mark) > 0.0):
                    raise ValueError(
                        'unfillable missing 00:00 mark for day '
                        f'{(day + timedelta(days=1)).isoformat()}')
                gross += cur_expo * (float(next_mark) / cur_price - 1.0) \
                    * 10_000.0
            net = gross - cost - funding
            daily_rows.append({
                'date': day.isoformat(),
                'gross_bps': float(gross),
                'funding_bps': float(funding),
                'cost_bps': cost,
                'standalone_cost_bps': standalone_cost,
                'raw_cost_bps': full_cost,
                'cost_with_full_round_trips': full_cost,
                'net_bps': float(net),
                'net_no_netting_bps': float(gross - full_cost - funding),
                'turnover': turnover,
                'netting_saved_bps': saved,
                'rollover_saved_bps': rollover_saved,
                'exposure': float(expo_sum / MINUTES),
                'abs_exposure': float(abs_sum / MINUTES),
                'minutes_exposed': int(exposed_minutes),
            })
            day += timedelta(days=1)
    return {
        'trades': trades,
        'events': events,
        'daily_rows': daily_rows,
        'cost_with_full_round_trips_bps': float(sum(
            e['cost_with_full_round_trips'] for e in events)),
        'netting_saved_bps': float(sum(e['netting_saved_bps']
                                       for e in events)),
        'rollover_saved_bps': float(sum(e['rollover_saved_bps']
                                        for e in events)),
    }


def block_bootstrap_p(daily_net_bps: Sequence[float], *,
                      block_days: int = S8_BLOCK_DAYS,
                      draws: int = 10_000, seed: int = 12_345
                      ) -> float | None:
    """Circular block bootstrap one-sided p for mean <= 0 (blocks of 7d)."""
    values = np.asarray([float(v) for v in daily_net_bps
                         if v is not None and math.isfinite(float(v))],
                        dtype=np.float64)
    n = int(values.size)
    if n == 0:
        return None
    if not isinstance(draws, int) or draws < 1:
        raise ValueError('draws must be a positive integer')
    block = max(1, int(block_days))
    if not isinstance(seed, int) or seed < 0:
        raise ValueError('seed must be a non-negative integer')
    n_blocks = int(math.ceil(n / float(block)))
    rng = np.random.default_rng(seed)
    means = np.empty(draws, dtype=np.float64)
    for index in range(draws):
        starts = rng.integers(0, n, size=n_blocks)
        indices = (starts[:, None] + np.arange(block)[None, :]) % n
        sample = values[indices.reshape(-1)[:n]]
        means[index] = float(sample.mean())
    exceed = int(np.sum(means <= 0.0))
    return float((1.0 + exceed) / (draws + 1.0))


def evaluate_s8(records: Sequence[dict], daily_marks: Mapping[int, float],
                now_ms: int, *, draws: int = 10_000, seed: int = 12_345,
                cost_bps: float = COST_BPS) -> dict:
    """Compute S8 eligibility and (descriptive or decision) live metrics."""
    on_time_decisions = [
        r for r in records
        if r.get('record_type') == 'decision' and r.get('late') is False
    ]
    start_date = None
    if on_time_decisions:
        first_T = min(int(r['T_abs']) for r in on_time_decisions)
        start_date = date.fromordinal(first_T // MINUTES)
    now_date = date.fromordinal(ms_to_abs_minutes(now_ms) // MINUTES)
    if start_date is None:
        elapsed_days = 0
    else:
        elapsed_days = max(0, (now_date - start_date).days)
    contributing = select_contributing_trades(records)
    trades_logged = len(contributing)
    days_left = max(0, S8_MIN_DAYS - elapsed_days)
    trades_left = max(0, S8_MIN_TRADES - trades_logged)
    eligible = elapsed_days >= S8_MIN_DAYS and trades_logged >= S8_MIN_TRADES
    daily_rows: list[dict] = []
    annualized = None
    p_value = None
    success = None
    total_cost = None
    total_full_cost = None
    if start_date is not None and now_date > start_date:
        last_day = now_date - timedelta(days=1)
        ledger = build_portfolio_ledger(
            records, daily_marks, first_day=start_date, last_day=last_day,
            cost_bps=cost_bps)
        daily_rows = ledger['daily_rows']
        if daily_rows:
            total_cost = float(sum(row['cost_bps'] for row in daily_rows))
            total_full_cost = float(sum(
                row['cost_with_full_round_trips'] for row in daily_rows))
            total = float(sum(row['net_bps'] for row in daily_rows))
            years = len(daily_rows) / 365.0
            annualized = float(total / years) if years > 0 else None
            p_value = block_bootstrap_p(
                [row['net_bps'] for row in daily_rows],
                block_days=S8_BLOCK_DAYS, draws=draws, seed=seed)
            if eligible:
                success = bool(annualized is not None and annualized > 0.0
                               and p_value is not None
                               and p_value <= S8_MAX_P)
    return {
        'start_date': start_date.isoformat() if start_date else None,
        'now_date': now_date.isoformat(),
        'calendar_days': int(elapsed_days),
        'days_left': int(days_left),
        'trades_logged': int(trades_logged),
        'trades_left': int(trades_left),
        'eligible': bool(eligible),
        'daily_rows': daily_rows,
        'annualized_return_bps': annualized,
        'bootstrap_p': p_value,
        'cost_bps': total_cost,
        'cost_with_full_round_trips': total_full_cost,
        'success': success,
        'draws': int(draws),
        'seed': int(seed),
        'block_days': int(S8_BLOCK_DAYS),
        'max_p': float(S8_MAX_P),
    }


__all__ = [
    'block_bootstrap_p', 'build_portfolio_ledger',
    'compute_funding_settlements', 'evaluate_s8',
    'select_contributing_trades',
]
