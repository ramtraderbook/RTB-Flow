"""Streaming synthetic-testable BTC four-signal combo study engine."""
from __future__ import annotations

from collections import deque
import csv
from dataclasses import asdict
from datetime import date, timedelta
import math
from pathlib import Path
from typing import Callable

import numpy as np

from backend_nautilus.analysis.compression_study.engine import _iter_tf_bars
from backend_nautilus.analysis.compression_study.source import (
    CompressionMarketSource,
)
from backend_nautilus.analysis.external_study.features import q1_d_value
from backend_nautilus.analysis.external_study.inputs import (
    CM_FILE, COINBASE_FILE, DVOL_FILE, QQQ_FILE, STABLE_FILE,
    HourlyCloseRows, load_cm_1h, load_coinbase_1h, load_dvol_1h,
    load_qqq_1d, load_stablecoin_1d,
)
from backend_nautilus.analysis.positioning_study.engine import (
    STATUS_ENTRY_UNAVAILABLE, STATUS_PATH_UNAVAILABLE, STATUS_SCORED,
    STATUS_SPLIT_CENSORED, _valid_bar_mask, admit_trades,
    bootstrap_month_blocks, funding_rate_sum, sample_null_offsets,
)
from backend_nautilus.analysis.positioning_study.inputs import (
    MINUTES, abs_minutes_to_ms, abs_to_iso, load_funding_rates,
    load_hourly, load_metrics, require_file, require_directory,
)
from backend_nautilus.analysis.positioning_study.engine import (
    threshold_from_history,
)

from .models import Config, StudyPaths, StudyResult
from .portfolio import (
    BOUNDARY_MINUTES, COMPONENT_IDS, COMPONENT_SPECS, ComponentSchedule,
    DAY_MINUTES, simulate_schedule, trade_entry_exit_abs,
)
from .reconcile import reconcile_trades
from .report import build_summary
from .signals import (
    C2_EXPECTED, C3_EXPECTED, C4_EXPECTED, SignalInputs, WINDOW_DAYS,
    evaluate_component_signal,
)
from .stats import (
    beta_alpha, evaluate_discard_gates, power_live_rule, quarter_removal,
    safe_correlation, sensitivity_stats, summarize_daily,
)

OLD_STAGE_BOUNDARY = date(2024, 1, 1)
OLD_IDEA_FOR_COMP = {'C2': 'P1', 'C3': 'P4', 'C4': 'Q1'}


def _read_old_trades(directory: Path, stage: str) -> list[dict]:
    path = Path(directory) / 'trades.csv'
    if not path.is_file():
        raise ValueError(
            f'reconcile directory has no trades.csv: {directory}')
    rows: list[dict] = []
    try:
        with path.open(encoding='utf-8', newline='') as handle:
            reader = csv.DictReader(handle)
            if reader.fieldnames is None:
                raise ValueError(f'{path}: missing CSV header')
            for row in reader:
                item = dict(row)
                if not item.get('stage'):
                    item['stage'] = stage
                rows.append(item)
    except OSError as exc:
        raise ValueError(f'failed to read old trades {path}: {exc}') from None
    return rows


def _aggregate_exposure_changes(active_trades_by_comp: dict[str, list[dict]],
                                cost_bps: float) -> list[dict]:
    events: dict[int, list[tuple[str, float]]] = {}
    for comp in COMPONENT_IDS:
        for trade in active_trades_by_comp.get(comp, []):
            side = float(int(trade['side']))
            weight = side / 4.0
            entry_abs = int(trade['entry_abs'])
            exit_abs = int(trade['exit_abs'])
            events.setdefault(entry_abs, []).append((comp, weight))
            events.setdefault(exit_abs, []).append((comp, -weight))
    rows: list[dict] = []
    exposure = 0.0
    for stamp in sorted(events):
        items = events[stamp]
        by_comp: dict[str, float] = {}
        for comp, value in items:
            by_comp[comp] = by_comp.get(comp, 0.0) + value
        delta = float(sum(by_comp.values()))
        raw_abs = float(sum(abs(value) for _, value in items))
        standalone_abs = float(sum(abs(value) for value in by_comp.values()))
        before = exposure
        after = exposure + delta
        cost = float(cost_bps * abs(delta))
        standalone_cost = float(cost_bps * standalone_abs)
        raw_cost = float(cost_bps * raw_abs)
        comp_text = ';'.join(
            f'{comp}:{value:+.2f}'
            for comp, value in sorted(items, key=lambda pair: pair[0]))
        day_ord = stamp // DAY_MINUTES
        rows.append({
            'time': abs_to_iso(stamp),
            'timestamp_abs': int(stamp),
            'day': date.fromordinal(day_ord).isoformat(),
            'delta': delta,
            'exposure_before': before,
            'exposure_after': after,
            'raw_abs_delta': raw_abs,
            'cost_bps': cost,
            'standalone_cost_bps': standalone_cost,
            'raw_cost_bps': raw_cost,
            'netting_saved_bps': float(standalone_cost - cost),
            'rollover_saved_bps': float(raw_cost - standalone_cost),
            'components': comp_text,
        })
        exposure = after
    return rows


def _per_year_rows(daily_rows: list[dict], first_day: date,
                   last_day: date) -> list[dict]:
    rows: list[dict] = []
    for year in range(first_day.year, last_day.year + 1):
        subset = [r for r in daily_rows if r['date'][:4] == str(year)]
        stats = summarize_daily(subset)
        rows.append({
            'year': int(year),
            'days': int(stats['days']),
            'gross_total_bps': stats['gross_total_bps'],
            'funding_total_bps': stats['funding_total_bps'],
            'cost_total_bps': stats['cost_total_bps'],
            'net_total_bps': stats['net_total_bps'],
            'net_mean_bps': stats['net_mean_bps'],
            'annualized_return_bps': stats['annualized_return_bps'],
            'volatility_bps': stats['volatility_bps'],
            'sharpe': stats['sharpe'],
            'max_drawdown_bps': stats['max_drawdown_bps'],
            'turnover': stats['turnover'],
            'turnover_per_year': stats['turnover_per_year'],
            'time_with_exposure': stats['time_with_exposure'],
            'average_abs_exposure': stats['average_abs_exposure'],
            'netting_saved_bps': stats['netting_saved_bps'],
            'rollover_saved_bps': float(sum(
                float(r.get('rollover_saved_bps') or 0.0) for r in subset)),
            'net_no_netting_bps': (float(sum(
                float(r.get('net_no_netting_bps') or 0.0) for r in subset))
                if subset else None),
            'net_5_5bps_total': (float(sum(float(r.get('net_5_5bps') or 0.0)
                                            for r in subset))
                                 if subset else None),
            'net_10bps_total': (float(sum(float(r.get('net_10bps') or 0.0)
                                           for r in subset))
                                if subset else None),
            'net_2bps_total': (float(sum(float(r.get('net_2bps') or 0.0)
                                          for r in subset))
                               if subset else None),
        })
    return rows


def run_study(paths: StudyPaths, config: Config, *,
              reconcile_positioning_dirs: tuple[Path, Path] | None = None,
              reconcile_external_dirs: tuple[Path, Path] | None = None,
              repo_root: Path | None = None,
              safety_check: Callable[[], None] = lambda: None) -> StudyResult:
    first = config.first_day
    last = config.last_day
    if not isinstance(first, date) or not isinstance(last, date):
        raise ValueError('window dates must be date objects')
    if first > last:
        raise ValueError('window first_day must be <= last_day')
    if config.bootstrap_draws < 1 or config.timing_null_draws < 1:
        raise ValueError('draws must be positive integers')
    if config.seed < 0:
        raise ValueError('seed must be >= 0')
    if not math.isfinite(config.cost_bps) or config.cost_bps < 0.0:
        raise ValueError('cost_bps must be finite and non-negative')
    n_days = (last - first).days + 1
    window_end_abs = (last.toordinal() + 1) * MINUTES
    cutoff_ms = abs_minutes_to_ms(window_end_abs)

    source = CompressionMarketSource(paths.data_dir, paths.extra_klines_dir)
    rates = load_funding_rates(paths.funding_file, cutoff_ms)
    metrics = load_metrics(paths.metrics_file, cutoff_ms)
    spot_series = load_hourly(paths.spot_1h_file, '--spot-1h-file', cutoff_ms)
    # Same input surface as external_study: validate premium too (unused).
    load_hourly(paths.premium_file, '--premium-file', cutoff_ms)
    spot_rows = {
        int(spot_series.open_time_ms[i]): (
            float(spot_series.close[i])
            if bool(spot_series.valid[i])
            and math.isfinite(float(spot_series.close[i]))
            and float(spot_series.close[i]) > 0.0 else None)
        for i in range(spot_series.open_time_ms.size)
    }
    spot_map = HourlyCloseRows(spot_rows)
    ext_dir = Path(paths.external_dir)
    coinbase_map = load_coinbase_1h(
        require_file(ext_dir / COINBASE_FILE,
                     '--external-dir/' + COINBASE_FILE), cutoff_ms)
    # Validate the rest of the external input surface even though Q1 uses only
    # Coinbase premium and spot.
    load_dvol_1h(require_file(ext_dir / DVOL_FILE,
                              '--external-dir/' + DVOL_FILE), cutoff_ms)
    load_cm_1h(require_file(ext_dir / CM_FILE,
                            '--external-dir/' + CM_FILE), cutoff_ms)
    load_stablecoin_1d(require_file(ext_dir / STABLE_FILE,
                                    '--external-dir/' + STABLE_FILE), cutoff_ms)
    load_qqq_1d(require_file(ext_dir / QQQ_FILE,
                             '--external-dir/' + QQQ_FILE), cutoff_ms)

    emit_start = first - timedelta(days=WINDOW_DAYS)
    stream_start = emit_start

    arrays: dict[str, dict[str, np.ndarray]] = {}
    slot_times: dict[str, np.ndarray] = {}
    for comp in COMPONENT_IDS:
        spec = COMPONENT_SPECS[comp]
        m = spec.slots_per_day
        arrays[comp] = {
            'sides': np.zeros((n_days, m), dtype=np.int8),
            'status': np.zeros((n_days, m), dtype=np.int8),
            'gross_long': np.full((n_days, m), np.nan, dtype=np.float64),
            'funding_known': np.zeros((n_days, m), dtype=bool),
            'funding_rate': np.full((n_days, m), np.nan, dtype=np.float64),
            'entry_price': np.full((n_days, m), np.nan, dtype=np.float64),
            'exit_price': np.full((n_days, m), np.nan, dtype=np.float64),
        }
        slots = np.empty(n_days * m, dtype=np.int64)
        idx = 0
        for d in range(n_days):
            day = first + timedelta(days=d)
            base = day.toordinal() * MINUTES
            for hour in spec.hours:
                slots[idx] = base + hour * 60
                idx += 1
        slot_times[comp] = slots

    boundary_prices = np.full((n_days, len(BOUNDARY_MINUTES)), np.nan,
                              dtype=np.float64)
    histories: dict[str, deque] = {
        'C2': deque(), 'C3': deque(), 'C4': deque(),
    }
    c1_prior: deque = deque(maxlen=20)
    pending: list[dict] = []

    day = stream_start
    while day <= last:
        safety_check()
        market = source.day(day)
        bars = market.bars
        day_ord = day.toordinal()
        day_start = day_ord * MINUTES
        day_end = day_start + MINUTES
        valid_mask = _valid_bar_mask(bars)
        is_stage = first <= day <= last
        day_idx = (day - first).days if is_stage else None

        if is_stage:
            for k, minute in enumerate(BOUNDARY_MINUTES[:7]):
                value = math.nan
                if bars.shape[0] > minute:
                    raw = float(bars[minute, 0])
                    if math.isfinite(raw) and raw > 0.0:
                        value = raw
                boundary_prices[day_idx, k] = value

        # 1) Resolve pending outcomes crossing from earlier days.
        if pending:
            remaining: list[dict] = []
            for ev in pending:
                comp = ev['component']
                arr = arrays[comp]
                slot = ev['slot']
                exit_abs = ev['exit_abs']
                end_abs = min(exit_abs, day_end - 1)
                rel_start = max(ev['entry_abs'], day_start) - day_start
                rel_end = end_abs - day_start
                if (rel_end < rel_start
                        or not bool(valid_mask[rel_start:rel_end + 1].all())):
                    arr['status'].reshape(-1)[slot] = STATUS_PATH_UNAVAILABLE
                    continue
                if exit_abs < day_end:
                    rel_exit = exit_abs - day_start
                    exit_price = float(bars[rel_exit, 0])
                    if not (math.isfinite(exit_price) and exit_price > 0.0):
                        arr['status'].reshape(-1)[slot] = (
                            STATUS_PATH_UNAVAILABLE)
                        continue
                    gross = (exit_price / ev['entry_price'] - 1.0) * 10_000.0
                    if not math.isfinite(gross):
                        arr['status'].reshape(-1)[slot] = (
                            STATUS_PATH_UNAVAILABLE)
                        continue
                    arr['status'].reshape(-1)[slot] = STATUS_SCORED
                    arr['gross_long'].reshape(-1)[slot] = gross
                    arr['entry_price'].reshape(-1)[slot] = ev['entry_price']
                    arr['exit_price'].reshape(-1)[slot] = exit_price
                    known, rate_sum = funding_rate_sum(
                        ev['entry_abs'], exit_abs, rates)
                    if known and rate_sum is not None:
                        arr['funding_known'].reshape(-1)[slot] = True
                        arr['funding_rate'].reshape(-1)[slot] = (
                            float(rate_sum) * 10_000.0)
                else:
                    remaining.append(ev)
            pending = remaining

        # 2) Create today's component outcome events.
        if is_stage:
            for comp in COMPONENT_IDS:
                spec = COMPONENT_SPECS[comp]
                arr = arrays[comp]
                flat_status = arr['status'].reshape(-1)
                flat_gross = arr['gross_long'].reshape(-1)
                flat_known = arr['funding_known'].reshape(-1)
                flat_frate = arr['funding_rate'].reshape(-1)
                flat_entryp = arr['entry_price'].reshape(-1)
                flat_exitp = arr['exit_price'].reshape(-1)
                m = spec.slots_per_day
                for j, hour in enumerate(spec.hours):
                    slot = day_idx * m + j
                    T_abs = day_start + hour * 60
                    entry_abs, exit_abs = trade_entry_exit_abs(comp, T_abs)
                    if (entry_abs >= window_end_abs
                            or exit_abs >= window_end_abs):
                        flat_status[slot] = STATUS_SPLIT_CENSORED
                        continue
                    rel_entry = entry_abs - day_start
                    if not (0 <= rel_entry < MINUTES
                            and bool(valid_mask[rel_entry])):
                        flat_status[slot] = STATUS_ENTRY_UNAVAILABLE
                        continue
                    entry_price = float(bars[rel_entry, 0])
                    if not (math.isfinite(entry_price) and entry_price > 0.0):
                        flat_status[slot] = STATUS_ENTRY_UNAVAILABLE
                        continue
                    if exit_abs < day_end:
                        rel_exit = exit_abs - day_start
                        if (rel_exit < rel_entry
                                or not bool(
                                    valid_mask[rel_entry:rel_exit + 1].all())):
                            flat_status[slot] = STATUS_PATH_UNAVAILABLE
                            continue
                        exit_price = float(bars[rel_exit, 0])
                        if not (math.isfinite(exit_price) and exit_price > 0.0):
                            flat_status[slot] = STATUS_PATH_UNAVAILABLE
                            continue
                        gross = (exit_price / entry_price - 1.0) * 10_000.0
                        if not math.isfinite(gross):
                            flat_status[slot] = STATUS_PATH_UNAVAILABLE
                            continue
                        flat_status[slot] = STATUS_SCORED
                        flat_gross[slot] = gross
                        flat_entryp[slot] = entry_price
                        flat_exitp[slot] = exit_price
                        known, rate_sum = funding_rate_sum(
                            entry_abs, exit_abs, rates)
                        if known and rate_sum is not None:
                            flat_known[slot] = True
                            flat_frate[slot] = float(rate_sum) * 10_000.0
                    else:
                        if not bool(valid_mask[rel_entry:].all()):
                            flat_status[slot] = STATUS_PATH_UNAVAILABLE
                            continue
                        pending.append({
                            'component': comp, 'slot': slot,
                            'entry_abs': entry_abs, 'exit_abs': exit_abs,
                            'entry_price': entry_price,
                        })

        # 3) C2-C4 pure signal decisions and causal feature histories.
        for comp in ('C2', 'C3', 'C4'):
            spec = COMPONENT_SPECS[comp]
            hist = histories[comp]
            m = spec.slots_per_day
            for j, hour in enumerate(spec.hours):
                T_abs = day_start + hour * 60
                while hist and hist[0][0] < T_abs - WINDOW_DAYS * MINUTES:
                    hist.popleft()
                if comp == 'C2':
                    inputs = SignalInputs(history=hist,
                                          funding_rates=rates)
                elif comp == 'C3':
                    inputs = SignalInputs(history=hist, metrics=metrics)
                else:
                    inputs = SignalInputs(history=hist,
                                          coinbase=coinbase_map, spot=spot_map)
                decision = evaluate_component_signal(comp, T_abs, inputs)
                if is_stage:
                    arrays[comp]['sides'].reshape(-1)[day_idx * m + j] = (
                        decision.side)
                if (decision.feature is not None
                        and math.isfinite(float(decision.feature))):
                    hist.append((int(T_abs), float(decision.feature)))

        # 4) C1 daily Donchian decision for next day's 00:00 UTC slot.
        for _s, complete, high, low, close, _v, _t in _iter_tf_bars(
                market, day_ord, 1440, with_flow=False):
            if not complete:
                c1_prior.clear()
                continue
            open_ = (float(bars[0, 0]) if bars.shape[0] > 0 else math.nan)
            bar = (open_, float(high), float(low), float(close))
            T_next = day_start + MINUTES
            next_day = day + timedelta(days=1)
            decision = evaluate_component_signal(
                'C1', T_next,
                SignalInputs(prior_daily_bars=tuple(c1_prior),
                             decision_daily_bar=bar))
            if first <= next_day <= last:
                next_idx = (next_day - first).days
                arrays['C1']['sides'].reshape(-1)[next_idx] = decision.side
            c1_prior.append(bar)

        day += timedelta(days=1)

    if pending:
        raise ValueError('unresolved outcome events at window end')

    # Fill day-end boundary marks from next day's 00:00 open.
    for d in range(n_days - 1):
        boundary_prices[d, 7] = boundary_prices[d + 1, 0]
    next_market = source.day(last + timedelta(days=1))
    if next_market.bars.shape[0] > 0:
        raw = float(next_market.bars[0, 0])
        if math.isfinite(raw) and raw > 0.0:
            boundary_prices[-1, 7] = raw

    settlement_rates = np.full((n_days, 3), np.nan, dtype=np.float64)
    for d in range(n_days):
        day_d = first + timedelta(days=d)
        base = day_d.toordinal() * MINUTES
        for k, hour in enumerate((0, 8, 16)):
            stamp = abs_minutes_to_ms(base + hour * 60)
            if stamp in rates:
                settlement_rates[d, k] = float(rates[stamp])

    schedules: dict[str, ComponentSchedule] = {}
    for comp in COMPONENT_IDS:
        arr = arrays[comp]
        schedules[comp] = ComponentSchedule(
            component=comp,
            sides=arr['sides'],
            status=arr['status'],
            funding_known=arr['funding_known'],
        )

    primary_sim = simulate_schedule(
        schedules, [0], first_day=first,
        boundary_prices=boundary_prices,
        settlement_rates=settlement_rates,
        cost_bps=config.cost_bps, return_daily=True)
    daily_rows = primary_sim['daily_rows']
    full_stats = summarize_daily(daily_rows)
    sub_rows = [r for r in daily_rows if r['date'] >= '2024-01-01']
    sub_stats = summarize_daily(sub_rows)
    quarter = quarter_removal(daily_rows)

    records = []
    for row in daily_rows:
        d = date.fromisoformat(row['date'])
        records.append(((d.year, d.month), float(row['net_bps'])))
    boot = bootstrap_month_blocks(records, draws=config.bootstrap_draws,
                                  seed=config.seed)

    # Component standalone (1/4 weight) and leave-one-out.
    component_standalone: dict[str, dict] = {}
    component_daily_net: dict[str, list[float]] = {}
    for comp in COMPONENT_IDS:
        one = simulate_schedule(
            schedules, [0], first_day=first,
            boundary_prices=boundary_prices,
            settlement_rates=settlement_rates,
            cost_bps=config.cost_bps, active_components=(comp,),
            return_daily=True)
        rows = one['daily_rows']
        st = summarize_daily(rows)
        component_daily_net[comp] = [float(r['net_bps']) for r in rows]
        component_standalone[comp] = {
            'net_total_bps': st['net_total_bps'],
            'annualized_return_bps': st['annualized_return_bps'],
            'sharpe': st['sharpe'],
            'gross_total_bps': st['gross_total_bps'],
            'funding_total_bps': st['funding_total_bps'],
            'cost_total_bps': st['cost_total_bps'],
            'max_drawdown_bps': st['max_drawdown_bps'],
            'trades': 0,
            'scored_trades': 0,
        }
    leave_one_out: dict[str, dict] = {}
    for omit in COMPONENT_IDS:
        active = tuple(c for c in COMPONENT_IDS if c != omit)
        one = simulate_schedule(
            schedules, [0], first_day=first,
            boundary_prices=boundary_prices,
            settlement_rates=settlement_rates,
            cost_bps=config.cost_bps, active_components=active,
            return_daily=True)
        st = summarize_daily(one['daily_rows'])
        leave_one_out[omit] = {
            'annualized_return_bps': st['annualized_return_bps'],
            'net_total_bps': st['net_total_bps'],
            'sharpe': st['sharpe'],
            'active_components': list(active),
        }

    correlation: dict[str, dict] = {}
    for a in COMPONENT_IDS:
        correlation[a] = {}
        for b in COMPONENT_IDS:
            correlation[a][b] = safe_correlation(
                component_daily_net[a], component_daily_net[b])

    btc_returns: list[float | None] = []
    for d in range(n_days):
        p0 = float(boundary_prices[d, 0])
        p1 = float(boundary_prices[d, 7])
        if (math.isfinite(p0) and math.isfinite(p1)
                and p0 > 0.0 and p1 > 0.0):
            btc_returns.append((p1 / p0 - 1.0) * 10_000.0)
        else:
            btc_returns.append(None)
    ba = beta_alpha([r['net_bps'] for r in daily_rows], btc_returns)

    # Joint timing null: common whole-day shift of all four signal arrays.
    draw_offsets = sample_null_offsets(
        n_days, 1, config.timing_null_draws, config.seed + 1, min_days=10)
    unique_offsets = np.unique(draw_offsets)
    null_sim = simulate_schedule(
        schedules, unique_offsets, first_day=first,
        boundary_prices=boundary_prices,
        settlement_rates=settlement_rates,
        cost_bps=config.cost_bps, return_daily=False)
    means_by_unique = null_sim['offset_means_bps']
    map_idx = np.searchsorted(unique_offsets, draw_offsets)
    null_means = means_by_unique[map_idx]
    finite_null = null_means[np.isfinite(null_means)]
    valid_draws = int(finite_null.size)
    observed_mean = full_stats['net_mean_bps']
    if valid_draws and observed_mean is not None and math.isfinite(observed_mean):
        exceed = int(np.sum(finite_null >= float(observed_mean)))
        null_p = float((1.0 + exceed) / (valid_draws + 1.0))
        null_mean = float(finite_null.mean())
        null_sd = (float(finite_null.std(ddof=1))
                   if valid_draws > 1 else None)
        null_p05 = float(np.percentile(finite_null, 5))
        null_p95 = float(np.percentile(finite_null, 95))
        null_max = float(finite_null.max())
    else:
        exceed = None
        null_p = null_mean = null_sd = null_p05 = null_p95 = null_max = None
    timing_null = {
        'statistic': 'mean_daily_net_bps',
        'observed_mean_bps': observed_mean,
        'null_mean_bps': null_mean,
        'null_std_bps': null_sd,
        'null_p05_bps': null_p05,
        'null_p95_bps': null_p95,
        'null_max_bps': null_max,
        'exceedances': exceed,
        'valid_draws': valid_draws,
        'draws': int(config.timing_null_draws),
        'seed': int(config.seed + 1),
        'min_days': 10,
        'p_value': null_p,
        'unique_offsets': int(unique_offsets.size),
    }

    # Continuous admitted trades (used for components.csv and reconciliation).
    continuous_trades: dict[str, list[dict]] = {}
    expected_by_stage: dict[str, dict[str, list[dict]]] = {}
    components_rows: list[dict] = []
    disc_days = max(0, min(n_days, (OLD_STAGE_BOUNDARY - first).days))
    boundary_abs = OLD_STAGE_BOUNDARY.toordinal() * MINUTES
    for comp in COMPONENT_IDS:
        spec = COMPONENT_SPECS[comp]
        arr = arrays[comp]
        m = spec.slots_per_day
        hold = spec.hold_minutes
        flat_sides = arr['sides'].reshape(-1)
        flat_status = arr['status'].reshape(-1)
        flat_gross = arr['gross_long'].reshape(-1)
        flat_known = arr['funding_known'].reshape(-1)
        flat_frate = arr['funding_rate'].reshape(-1)
        flat_entryp = arr['entry_price'].reshape(-1)
        flat_exitp = arr['exit_price'].reshape(-1)
        slots = slot_times[comp]
        trades = admit_trades(
            comp, flat_sides, slots, hold, flat_status, flat_gross,
            flat_known, flat_frate, cost_bps=13.0,
            entry_prices=flat_entryp, exit_prices=flat_exitp)
        continuous_trades[comp] = trades
        scored_known = 0
        for trade in trades:
            slot = int(trade['slot'])
            j = slot % m
            decision_abs = int(slots[slot])
            status = str(trade['status'])
            gross = trade.get('gross_bps')
            funding_known = bool(trade.get('funding_known'))
            funding = trade.get('funding_bps')
            if status == 'scored':
                component_standalone[comp]['scored_trades'] += 1
                if funding_known:
                    scored_known += 1
            standalone_net = None
            if (status == 'scored' and funding_known
                    and gross is not None and funding is not None):
                standalone_net = float(
                    float(gross) / 4.0 - float(funding) / 4.0 - 3.25)
            components_rows.append({
                'component': comp,
                'name': spec.name,
                'side': int(trade['side']),
                'status': status,
                'decision_time': abs_to_iso(decision_abs),
                'entry_time': abs_to_iso(int(trade['entry_abs'])),
                'exit_time': abs_to_iso(int(trade['exit_abs'])),
                'decision_abs': decision_abs,
                'entry_abs': int(trade['entry_abs']),
                'exit_abs': int(trade['exit_abs']),
                'entry_price': trade.get('entry_price'),
                'exit_price': trade.get('exit_price'),
                'gross_bps': gross,
                'funding_known': funding_known,
                'funding_bps': funding,
                'standalone_net_bps_quarter': standalone_net,
            })
        component_standalone[comp]['trades'] = scored_known

        # Rebuild the old stage-separated admission for reconciliation.
        disc_slots = disc_days * m
        expected_stages: dict[str, list[dict]] = {}
        if disc_slots > 0:
            disc_status = flat_status[:disc_slots].copy()
            disc_slot_times = slots[:disc_slots]
            entry_abs = disc_slot_times + 5
            exit_abs = entry_abs + hold
            cross = ((entry_abs >= boundary_abs)
                     | (exit_abs >= boundary_abs))
            disc_status[cross] = STATUS_SPLIT_CENSORED
            expected_stages['discovery'] = admit_trades(
                comp, flat_sides[:disc_slots], disc_slot_times, hold,
                disc_status, flat_gross[:disc_slots],
                flat_known[:disc_slots], flat_frate[:disc_slots],
                cost_bps=13.0,
                entry_prices=flat_entryp[:disc_slots],
                exit_prices=flat_exitp[:disc_slots])
        else:
            expected_stages['discovery'] = []
        if disc_slots < len(flat_sides):
            expected_stages['confirmation'] = admit_trades(
                comp, flat_sides[disc_slots:], slots[disc_slots:], hold,
                flat_status[disc_slots:], flat_gross[disc_slots:],
                flat_known[disc_slots:], flat_frate[disc_slots:],
                cost_bps=13.0, entry_prices=flat_entryp[disc_slots:],
                exit_prices=flat_exitp[disc_slots:])
        else:
            expected_stages['confirmation'] = []
        expected_by_stage[comp] = expected_stages

    active_trades_by_comp: dict[str, list[dict]] = {}
    for comp in COMPONENT_IDS:
        active_trades_by_comp[comp] = [
            t for t in continuous_trades[comp]
            if t['status'] == 'scored' and t['funding_known']]
    exposure_changes_rows = _aggregate_exposure_changes(
        active_trades_by_comp, config.cost_bps)
    per_year_rows = _per_year_rows(daily_rows, first, last)

    # Reconciliation flags.
    reconciliation = None
    reconciliation_diffs_total = 0
    if reconcile_positioning_dirs or reconcile_external_dirs:
        reconciliation = {'components': {}}
        try:
            if reconcile_positioning_dirs:
                disc_dir, conf_dir = reconcile_positioning_dirs
                old_pos = (
                    _read_old_trades(disc_dir, 'discovery')
                    + _read_old_trades(conf_dir, 'confirmation'))
                for comp, old_idea in (('C2', 'P1'), ('C3', 'P4')):
                    old_rows = [
                        row for row in old_pos
                        if str(row.get('idea')) == old_idea
                        and (row.get('row_kind') in (None, '', 'trade'))]
                    out = reconcile_trades(
                        comp, old_rows, expected_by_stage[comp],
                        continuous_trades[comp])
                    reconciliation['components'][comp] = out
                    reconciliation_diffs_total += len(out['diffs'])
            if reconcile_external_dirs:
                disc_dir, conf_dir = reconcile_external_dirs
                old_ext = (
                    _read_old_trades(disc_dir, 'discovery')
                    + _read_old_trades(conf_dir, 'confirmation'))
                old_rows = [
                    row for row in old_ext
                    if str(row.get('idea')) == 'Q1'
                    and (row.get('row_kind') in (None, '', 'trade'))]
                out = reconcile_trades(
                    'C4', old_rows, expected_by_stage['C4'],
                    continuous_trades['C4'])
                reconciliation['components']['C4'] = out
                reconciliation_diffs_total += len(out['diffs'])
        except ValueError as exc:
            raise ValueError(f'reconciliation refused: {exc}') from None
        reconciliation['tolerated_difference_count'] = int(
            reconciliation_diffs_total)

    # Cost sensitivity + bootstrap p per cost level.
    sensitivity = sensitivity_stats(daily_rows)
    for key, fee in (('6.5', 6.5), ('5.5', 5.5), ('10', 10.0), ('2', 2.0)):
        derived_records = []
        for row in daily_rows:
            d = date.fromisoformat(row['date'])
            net = (float(row['gross_bps']) - float(row['funding_bps'])
                   - fee * float(row['turnover']))
            derived_records.append(((d.year, d.month), net))
        sboot = bootstrap_month_blocks(
            derived_records, draws=config.bootstrap_draws, seed=config.seed)
        sensitivity[key]['bootstrap_p'] = sboot['p_share_le_zero']
    no_net_rows = []
    for row in daily_rows:
        item = dict(row)
        item['cost_bps'] = float(row.get('raw_cost_bps') or 0.0)
        item['net_bps'] = float(row.get('net_no_netting_bps') or 0.0)
        no_net_rows.append(item)
    no_net_stats = summarize_daily(no_net_rows)
    per_year_no_net: dict[str, float | None] = {}
    for year in range(first.year, last.year + 1):
        vals = [float(r.get('net_no_netting_bps') or 0.0)
                for r in daily_rows
                if str(r.get('date', '')).startswith(str(year))]
        per_year_no_net[str(year)] = float(sum(vals)) if vals else None
    sensitivity['no_free_rollover'] = {
        'cost_bps_per_trade_round_trip': float(2.0 * config.cost_bps),
        'label': '13 bps on every component trade (no free rollover)',
        'annualized_return_bps': no_net_stats['annualized_return_bps'],
        'net_total_bps': no_net_stats['net_total_bps'],
        'net_mean_bps': no_net_stats['net_mean_bps'],
        'sharpe': no_net_stats['sharpe'],
        'cost_total_bps': no_net_stats['cost_total_bps'],
        'per_year_net_bps': per_year_no_net,
        'used_by_gates': False,
        'gate_note': 'sensitivity only; not used by any S6 gate',
    }

    gates_eval = evaluate_discard_gates(
        full_annualized_bps=full_stats['annualized_return_bps'],
        subperiod_annualized_bps=sub_stats['annualized_return_bps'],
        quarter_removal=quarter,
        bootstrap_p=boot['p_share_le_zero'],
        loo_annualized_bps={
            c: leave_one_out[c]['annualized_return_bps']
            for c in COMPONENT_IDS},
        portfolio_sharpe=full_stats['sharpe'],
        component_sharpes={
            c: component_standalone[c]['sharpe'] for c in COMPONENT_IDS},
    )
    standalone_sum = float(sum(
        component_standalone[c]['net_total_bps'] for c in COMPONENT_IDS))
    standalone_cost_sum = float(sum(
        float(component_standalone[c]['cost_total_bps'])
        for c in COMPONENT_IDS))
    portfolio_cost = float(full_stats['cost_total_bps'])
    savings = float(primary_sim['netting_savings_bps'][0])
    rollover_savings = float(primary_sim['rollover_savings_bps'][0])
    nominal_cost = float(sum(
        float(row.get('raw_cost_bps') or 0.0) for row in daily_rows))
    active_trades = int(sum(
        int(component_standalone[c]['trades']) for c in COMPONENT_IDS))
    expected_savings = standalone_cost_sum - portfolio_cost
    if not math.isclose(savings, expected_savings,
                        rel_tol=1e-9, abs_tol=1e-6):
        raise ValueError(
            f'netting savings != standalone costs - portfolio cost: '
            f'{savings} != {expected_savings}')
    expected_nominal = float(
        2.0 * config.cost_bps * active_trades / 4.0)
    if not math.isclose(nominal_cost, expected_nominal,
                        rel_tol=1e-9, abs_tol=1e-6):
        raise ValueError(
            f'nominal round-trip cost != 13 bps x trades / 4: '
            f'{nominal_cost} != {expected_nominal}')
    if not math.isclose(rollover_savings, nominal_cost - standalone_cost_sum,
                        rel_tol=1e-9, abs_tol=1e-6):
        raise ValueError(
            f'rollover savings != nominal costs - standalone costs: '
            f'{rollover_savings} != {nominal_cost - standalone_cost_sum}')
    portfolio_net = full_stats['net_total_bps']
    identity_diff = float(standalone_sum + savings - portfolio_net)
    if not math.isclose(identity_diff, 0.0, rel_tol=0.0, abs_tol=1e-6):
        raise ValueError(
            f'decomposition identity failed: sum standalone net + netting '
            f'savings - portfolio net = {identity_diff}')
    decomposition = {
        'standalone_net_sum_bps': standalone_sum,
        'standalone_cost_total_bps': standalone_cost_sum,
        'portfolio_cost_total_bps': portfolio_cost,
        'nominal_roundtrip_cost_bps': nominal_cost,
        'active_trades': active_trades,
        'netting_savings_bps': savings,
        'rollover_savings_bps': rollover_savings,
        'portfolio_net_bps': portfolio_net,
        'identity': 'sum standalone net + netting savings = portfolio net',
        'identity_diff_bps': identity_diff,
    }
    power = power_live_rule(full_stats['sharpe'])
    live_rule = {
        'min_calendar_days': 180,
        'min_component_trades': 120,
        'p_max': 0.10,
        'block_days': 7,
        'success_rule': 'net annualized return > 0 and one-sided 7-day '
                        'block bootstrap p <= 0.10',
        'intermediate_looks': 'descriptive only; never stop or change',
    }

    gates_payload = {
        'schema_version': 1,
        'study': 'btc-combo',
        'label': gates_eval['label'],
        'discarded': bool(gates_eval['discarded']),
        'gates': gates_eval['gates'],
        'disclosure': (
            'NOTHING here is out of sample: every component was examined '
            'before on this window, and all four components were kept '
            'because they looked positive on this window: C1 was picked '
            'from 162 rule rows, and C2, C3 and C4 each failed their own '
            'confirmation. The bootstrap and timing-null p-values do not '
            'account for selection. This study can only discard the '
            'combination, never confirm it.'),
        'selection_disclosure': {
            'all_four_kept_positive_window': True,
            'c1_picked_from_rule_rows': 162,
            'failed_own_confirmation': ['C2', 'C3', 'C4'],
            'p_values_account_for_selection': False,
        },
        'window': {
            'first': first.isoformat(), 'last': last.isoformat(),
            'days': int(n_days),
        },
        'config': {
            'first_day': first.isoformat(), 'last_day': last.isoformat(),
            'bootstrap_draws': int(config.bootstrap_draws),
            'timing_null_draws': int(config.timing_null_draws),
            'seed': int(config.seed),
            'cost_bps_per_unit': float(config.cost_bps),
            'weight_denominator': 4,
            'components': {
                c: {
                    'name': COMPONENT_SPECS[c].name,
                    'hours_utc': list(COMPONENT_SPECS[c].hours),
                    'hold_minutes': COMPONENT_SPECS[c].hold_minutes,
                    'entry_offset_minutes': 5,
                } for c in COMPONENT_IDS},
        },
        'stats': full_stats,
        'subperiod_stats': sub_stats,
        'quarter_removal': quarter,
        'bootstrap': boot,
        'timing_null': timing_null,
        'component_standalone': component_standalone,
        'leave_one_out': leave_one_out,
        'component_correlation': correlation,
        'decomposition': decomposition,
        'netting_savings_bps': savings,
        'rollover_savings_bps': rollover_savings,
        'beta': ba['beta'],
        'alpha_daily_bps': ba['alpha_daily_bps'],
        'alpha_annualized_bps': ba['alpha_annualized_bps'],
        'beta_alpha_paired_days': ba['paired_days'],
        'cost_sensitivity': sensitivity,
        'power_estimate': power,
        'live_evidence_rule': live_rule,
        'reconciliation': reconciliation,
    }

    def _p_csv(value, draws):
        if value is None or isinstance(value, bool):
            return value
        try:
            number = float(value)
        except (TypeError, ValueError):
            return value
        if not math.isfinite(number):
            return value
        try:
            denominator = int(draws) if draws is not None else 0
        except (TypeError, ValueError):
            denominator = 0
        if denominator > 0 and (number <= 0.0
                                or number < 1.0 / float(denominator)):
            return f'< 1/{denominator}'
        return number

    null_rows = [
        {
            'method': 'month_block_bootstrap',
            'statistic': 'mean_daily_net_bps',
            'observed': observed_mean,
            'observed_unit': 'bps',
            'ci_low': boot['ci_low'],
            'ci_high': boot['ci_high'],
            'p_value': _p_csv(boot['p_share_le_zero'], boot['draws']),
            'draw_mean': boot['draw_mean'],
            'draw_sd': boot['draw_std'],
            'null_mean': None,
            'null_sd': None,
            'null_p05': None, 'null_p95': None, 'null_max': None,
            'exceedances': None,
            'valid_draws': boot['draws'],
            'draws': boot['draws'],
            'seed': boot['seed'],
        },
        {
            'method': 'joint_timing_null_common_day_shift',
            'statistic': 'mean_daily_net_bps',
            'observed': observed_mean,
            'observed_unit': 'bps',
            'ci_low': None, 'ci_high': None,
            'p_value': _p_csv(null_p, config.timing_null_draws),
            'draw_mean': None,
            'draw_sd': None,
            'null_mean': null_mean,
            'null_sd': null_sd,
            'null_p05': null_p05,
            'null_p95': null_p95,
            'null_max': null_max,
            'exceedances': exceed,
            'valid_draws': valid_draws,
            'draws': int(config.timing_null_draws),
            'seed': int(config.seed + 1),
        },
    ]

    result = StudyResult(
        config=config,
        gates_payload=gates_payload,
        summary='',
        daily_rows=daily_rows,
        exposure_changes_rows=exposure_changes_rows,
        components_rows=components_rows,
        per_year_rows=per_year_rows,
        null_rows=null_rows,
    )
    result.summary = build_summary(result)
    return result


__all__ = ['run_study']
