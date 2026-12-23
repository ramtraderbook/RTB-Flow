"""Research-only robustness engine for daily Donchian LONG swing trades."""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path
from typing import Callable

import numpy as np

from backend_nautilus.analysis.compression_study.engine import (
    admit_event, resolve_outcome,
)
from backend_nautilus.analysis.compression_study.source import (
    CompressionMarketSource, _read_price_rows,
)
from backend_nautilus.analysis.setup_lab.source import MINUTES, MarketDay
from backend_nautilus.analysis.swing_horizon.plateau import (
    PLATEAU_HOLDS, PLATEAU_LOOKBACKS, PLATEAU_WARMUP_DAYS, PLATEAU_WINDOWS,
)
from backend_nautilus.analysis.trend_pullback.engine import Window

LOOKBACKS = tuple(PLATEAU_LOOKBACKS)
HOLDS = tuple(PLATEAU_HOLDS)
SIDES = (1,)
PRIMARY_N = 20
PRIMARY_H = 720
STOP_KS = (1.0, 1.5, 2.0, 3.0)
PRIMARY_K = 2.0
STOP_SLIPPAGE_BPS = 5.0
COST_BPS = 13.0
REPORT_COSTS = (11.0, 13.0, 20.0)
DATA_START = date(2020, 1, 1)
SEEN_WINDOWS = tuple(
    Window(name, first, last) for name, first, last in PLATEAU_WINDOWS)
SEEN_YEAR_LABELS = tuple(window.name for window in SEEN_WINDOWS)
SPOT_WINDOW = Window(
    'spot_2017_2019', date(2017, 8, 17), date(2019, 12, 31))
SPOT_MIN_SLOTS = 800
SPOT_LAST_SLOT = 1439
SPOT_STRICT_SLOTS = 1440
FUNDING_GRID_MS = 28_800_000
FUNDING_OFFSET_TOL_MS = 60_000
FUNDING_RATE_CAP = 0.0075
BOOTSTRAP_DRAWS = 10_000
TIMING_NULL_DRAWS = 10_000
DEFAULT_SEED = 12345
TIMING_SEED_OFFSET = 1
EPOCH_ORDINAL = date(1970, 1, 1).toordinal()


@dataclass(frozen=True, slots=True)
class Config:
    bootstrap_draws: int = BOOTSTRAP_DRAWS
    timing_null_draws: int = TIMING_NULL_DRAWS
    seed: int = DEFAULT_SEED
    cost_bps: float = COST_BPS
    min_free_ram_gb: float = 0.5
    max_rss_gb: float = 2.5
    low_priority: bool = False


@dataclass(slots=True)
class YearNullData:
    name: str
    day_ords: tuple[int, ...]
    signals: dict[int, np.ndarray]
    outcomes: dict[int, list[tuple[bool, float | None]]]


@dataclass(slots=True)
class WindowEvaluation:
    window: Window
    dataset: str
    trades_by_cell: dict[tuple[int, int], list[dict]]
    status_counts: Counter
    null_data: YearNullData | None
    eligible_slots: int


@dataclass(slots=True)
class StudyResult:
    config: Config
    gates: dict
    timing: dict
    reconciliation: dict | None
    seen_primary: dict
    spot_primary: dict
    spot_secondary: dict
    per_year_rows: list[dict]
    grid_rows: list[dict]
    stops_rows: list[dict]
    trades_rows: list[dict]
    null_rows: list[dict]


# ------------------------------------------------------------------ helpers


def abs_minutes_to_ms(abs_minutes: int) -> int:
    return (abs_minutes - EPOCH_ORDINAL * MINUTES) * 60_000


def abs_to_iso(abs_minutes: int) -> str:
    seconds = (abs_minutes - EPOCH_ORDINAL * MINUTES) * 60
    return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime(
        '%Y-%m-%dT%H:%M:%SZ')


def _abs_day(abs_minutes: int) -> date:
    return date.fromordinal(abs_minutes // MINUTES)


def _month_key(entry_abs: int) -> tuple[int, int]:
    day = _abs_day(entry_abs)
    return (day.year, day.month)


def _year_label(dataset: str, window: Window, entry_abs: int) -> str:
    if dataset == 'seen':
        return window.name
    return f'y{_abs_day(entry_abs).year}'


def _fmt_stop(k: float) -> str:
    return '0' if k == 0 else format(float(k), '.1f')


def _safe_float(value) -> float | None:
    if value is None or value == '':
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


# ------------------------------------------------------------------ funding


def load_funding_rates(path: Path) -> dict[int, float]:
    """Strictly load 8h funding rows, tolerating small timestamp offsets."""
    resolved = Path(path)
    if not resolved.is_file():
        raise ValueError(f'--funding-file must be an existing file: {resolved}')
    try:
        payload = json.loads(resolved.read_bytes().decode('utf-8'))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f'failed to read funding table {resolved}: {exc}') from None
    if isinstance(payload, dict):
        rows = payload.get('rows')
        if not isinstance(rows, list) or not rows:
            raise ValueError(
                f'funding table {resolved}: expected a non-empty rows array')
    elif isinstance(payload, list):
        rows = payload
        if not rows:
            raise ValueError(f'funding table {resolved}: empty rows list')
    else:
        raise ValueError(f'funding table {resolved}: expected a JSON object or list')
    rates: dict[int, float] = {}
    for index, row in enumerate(rows):
        if not isinstance(row, list) or len(row) != 2:
            raise ValueError(
                f'funding table {resolved} row {index}: expected [timestamp_ms, rate]')
        stamp, rate = row
        if type(stamp) is not int:
            raise ValueError(
                f'funding table {resolved} row {index}: timestamp_ms must be an integer')
        if stamp < 0:
            raise ValueError(
                f'funding table {resolved} row {index}: timestamp_ms must be non-negative')
        if type(rate) not in (int, float):
            raise ValueError(f'funding table {resolved} row {index}: rate must be numeric')
        value = float(rate)
        if not math.isfinite(value):
            raise ValueError(f'funding table {resolved} row {index}: rate must be finite')
        if abs(value) > FUNDING_RATE_CAP:
            raise ValueError(
                f'funding table {resolved} row {index}: rate exceeds sanity cap')
        grid = int(round(stamp / FUNDING_GRID_MS)) * FUNDING_GRID_MS
        if abs(stamp - grid) > FUNDING_OFFSET_TOL_MS:
            raise ValueError(
                f'funding table {resolved} row {index}: timestamp_ms is off the '
                '00/08/16 UTC grid beyond tolerance')
        if grid in rates:
            raise ValueError(
                f'funding table {resolved} row {index}: duplicate settlement '
                f'on 8h grid at {grid}')
        rates[grid] = value
    return {stamp: rates[stamp] for stamp in sorted(rates)}


def funding_for_trade(entry_abs: int, exit_abs: int, rates: dict[int, float] | None,
                      side: int = 1) -> tuple[bool, float | None]:
    """Signed funding cost over settlements entry < ts <= exit; unknown on gaps."""
    if rates is None:
        return True, 0.0
    entry_ms = abs_minutes_to_ms(entry_abs)
    exit_ms = abs_minutes_to_ms(exit_abs)
    stamp = (entry_ms // FUNDING_GRID_MS + 1) * FUNDING_GRID_MS
    total = 0.0
    while stamp <= exit_ms:
        if stamp not in rates:
            return False, None
        total += float(rates[stamp])
        stamp += FUNDING_GRID_MS
    return True, float(side) * total * 10_000.0


# ------------------------------------------------------------------ stops


def simulate_stop_variants(entry_abs: int, entry_price: float, exit_abs: int,
                           exit_price: float, path_bars, atr14: float | None,
                           stop_ks=STOP_KS
                           ) -> dict[float, dict]:
    """Evaluate exact 1m path stop variants for a long trade."""
    path = np.asarray(path_bars, dtype=float)
    horizon = int(exit_abs - entry_abs)
    if horizon <= 0 or path.ndim != 2 or path.shape[0] < horizon or path.shape[1] < 5:
        raise ValueError('invalid stop path shape')
    lows = path[:horizon, 2]
    opens = path[:horizon, 0]
    normal_gross = (float(exit_price) / float(entry_price) - 1.0) * 10_000.0
    valid_atr = (atr14 is not None and math.isfinite(float(atr14))
                 and float(atr14) > 0.0)
    results: dict[float, dict] = {}
    for raw_k in stop_ks:
        k = float(raw_k)
        if not valid_atr:
            results[k] = {
                'hit': False, 'exit_abs': int(exit_abs),
                'exit_price': float(exit_price), 'gross_bps': float(normal_gross),
                'stop_price': None,
            }
            continue
        stop_price = float(entry_price) - k * float(atr14)
        hits = np.flatnonzero(lows <= stop_price)
        if hits.size:
            index = int(hits[0])
            base = min(stop_price, float(opens[index]))
            fill = base * (1.0 - STOP_SLIPPAGE_BPS / 10_000.0)
            gross = (fill / float(entry_price) - 1.0) * 10_000.0
            results[k] = {
                'hit': True, 'exit_abs': int(entry_abs) + index,
                'exit_price': float(fill), 'gross_bps': float(gross),
                'stop_price': float(stop_price),
            }
        else:
            results[k] = {
                'hit': False, 'exit_abs': int(exit_abs),
                'exit_price': float(exit_price), 'gross_bps': float(normal_gross),
                'stop_price': float(stop_price),
            }
    return results


# ------------------------------------------------------------------ concentration


def monthly_block_bootstrap_ci(trades: list[dict], *, draws: int = BOOTSTRAP_DRAWS,
                               seed: int = DEFAULT_SEED, value_key: str = 'net_bps'
                               ) -> tuple[float | None, float | None]:
    """Deterministic bootstrap of the mean over UTC calendar-month blocks."""
    if not isinstance(draws, int) or draws < 1:
        raise ValueError('draws must be a positive integer')
    groups: dict[tuple[int, int], list[float]] = defaultdict(list)
    for trade in trades:
        value = trade.get(value_key)
        if value is None:
            continue
        value = float(value)
        if not math.isfinite(value):
            continue
        groups[_month_key(int(trade['entry_abs']))].append(value)
    if not groups:
        return None, None
    months = sorted(groups)
    sums = np.array([math.fsum(sorted(groups[key])) for key in months],
                    dtype=np.float64)
    counts = np.array([len(groups[key]) for key in months], dtype=np.int64)
    n_months = len(months)
    rng = np.random.default_rng(seed)
    draw_means = np.empty(draws, dtype=np.float64)
    offset = 0
    while offset < draws:
        size = min(256, draws - offset)
        indices = rng.integers(0, n_months, size=(size, n_months))
        draw_means[offset:offset + size] = (
            sums[indices].sum(axis=1) / counts[indices].sum(axis=1))
        offset += size
    low, high = np.percentile(draw_means, [2.5, 97.5])
    return float(low), float(high)


def compute_concentration(trades: list[dict], *, years=None,
                          draws: int = BOOTSTRAP_DRAWS,
                          seed: int = DEFAULT_SEED) -> dict:
    """Concentration headline statistics over trades with finite net_bps."""
    usable = [
        trade for trade in trades
        if trade.get('net_bps') is not None
        and math.isfinite(float(trade['net_bps']))
    ]
    if not usable:
        return {
            'trades': 0,
            'mean_bps': None,
            'median_bps': None,
            'win_rate': None,
            'profit_factor': None,
            'worst_bps': None,
            'max_drawdown_bps': None,
            'top_1pct_net_share': None,
            'top_2pct_net_share': None,
            'top_5pct_net_share': None,
            'top_10pct_net_share': None,
            'top_remove_pct': 5,
            'remove_top5_mean_bps': None,
            'remove_top_bottom5_mean_bps': None,
            'loyo_mean_bps': {
                str(year): None for year in (years or [])
            },
            'ci_low_bps': None,
            'ci_high_bps': None,
        }
    values = np.array([float(t['net_bps']) for t in usable], dtype=np.float64)
    n = int(values.size)
    sorted_asc = np.sort(values)
    total = float(sorted_asc.sum())
    positive = float(sorted_asc[sorted_asc > 0].sum())
    negative = float(sorted_asc[sorted_asc < 0].sum())
    profit_factor = (positive / abs(negative)
                     if negative < 0.0 and positive > 0.0 else None)
    ordered = sorted(usable, key=lambda t: (int(t['entry_abs']),
                                            str(t.get('window', ''))))
    cumulative = 0.0
    peak = 0.0
    max_drawdown = 0.0
    for trade in ordered:
        cumulative += float(trade['net_bps'])
        if cumulative > peak:
            peak = cumulative
        drawdown = peak - cumulative
        if drawdown > max_drawdown:
            max_drawdown = drawdown

    top_shares: dict[int, float | None] = {}
    for pct in (1, 2, 5, 10):
        count = min(n, max(1, math.ceil(pct * n / 100.0)))
        top_sum = float(sorted_asc[-count:].sum())
        top_shares[pct] = float(top_sum / total) if total != 0.0 else None
    remove_k = min(n, max(1, math.ceil(0.05 * n)))
    remaining_top = sorted_asc[:n - remove_k]
    remove_top_mean = (float(remaining_top.mean())
                       if remaining_top.size else None)
    remaining_sym = sorted_asc[remove_k:n - remove_k]
    remove_sym_mean = (float(remaining_sym.mean())
                       if remaining_sym.size else None)
    year_keys = (list(years) if years is not None
                 else sorted({str(t.get('window')) for t in usable}))
    loyo: dict[str, float | None] = {}
    for year in year_keys:
        subset = [float(t['net_bps']) for t in usable
                  if str(t.get('window')) != str(year)]
        loyo[str(year)] = float(np.mean(subset)) if subset else None
    ci_low, ci_high = monthly_block_bootstrap_ci(
        usable, draws=draws, seed=seed)
    return {
        'trades': n,
        'mean_bps': float(values.mean()),
        'median_bps': float(np.median(values)),
        'win_rate': float(np.mean(values > 0)),
        'profit_factor': profit_factor,
        'worst_bps': float(values.min()),
        'max_drawdown_bps': float(max_drawdown),
        'top_1pct_net_share': top_shares[1],
        'top_2pct_net_share': top_shares[2],
        'top_5pct_net_share': top_shares[5],
        'top_10pct_net_share': top_shares[10],
        'top_remove_pct': 5,
        'remove_top5_mean_bps': remove_top_mean,
        'remove_top_bottom5_mean_bps': remove_sym_mean,
        'loyo_mean_bps': loyo,
        'ci_low_bps': ci_low,
        'ci_high_bps': ci_high,
    }


# ------------------------------------------------------------------ timing null


def _null_shift_stats(year: YearNullData, n: int, h: int, shift: int,
                      cost_bps: float,
                      true_positions: list[int] | None = None) -> tuple[float, int]:
    signals = np.asarray(year.signals[n], dtype=bool)
    length = signals.size
    if length == 0:
        return 0.0, 0
    if true_positions is None:
        true_positions = [int(index) for index in np.flatnonzero(signals)]
    positions = sorted((index + shift) % length for index in true_positions)
    next_allowed: int | None = None
    total = 0.0
    count = 0
    outcomes = year.outcomes[h]
    for pos in positions:
        entry_abs = (int(year.day_ords[pos]) + 1) * MINUTES
        if next_allowed is not None and entry_abs < next_allowed:
            continue
        next_allowed = entry_abs + int(h)
        scored, gross = outcomes[pos]
        if scored:
            total += float(gross) - cost_bps
            count += 1
    return total, count


def _null_cell_keys(years: list[YearNullData]) -> tuple[list[int], list[int]]:
    if not years:
        return [], []
    ns = sorted(set().union(*(set(year.signals) for year in years)))
    hs = sorted(set().union(*(set(year.outcomes) for year in years)))
    return ns, hs


def evaluate_null_shifts(years: list[YearNullData], shifts: list[int], *,
                         cost_bps: float = COST_BPS) -> dict:
    """Directly evaluate specified circular shifts (identity 0 = observed)."""
    if len(years) != len(shifts):
        raise ValueError('shifts must match years')
    ns, hs = _null_cell_keys(years)
    cell_means: dict[tuple[int, int], float | None] = {}
    for n in ns:
        for h in hs:
            total_sum = 0.0
            total_count = 0
            for year, shift in zip(years, shifts):
                length = len(year.day_ords)
                if length == 0:
                    continue
                s = int(shift) % length
                part_sum, part_count = _null_shift_stats(
                    year, n, h, s, cost_bps)
                total_sum += part_sum
                total_count += part_count
            cell_means[(n, h)] = (
                total_sum / total_count if total_count > 0 else None)
    primary = cell_means.get((PRIMARY_N, PRIMARY_H))
    available = [value for value in cell_means.values() if value is not None]
    maximum = max(available) if available else None
    return {
        'primary_mean_bps': primary,
        'max_cell_mean_bps': maximum,
        'cell_means': cell_means,
    }


def _precompute_shift_tables(years: list[YearNullData], cost_bps: float):
    ns, hs = _null_cell_keys(years)
    tables: dict[tuple[int, int, int], tuple[np.ndarray, np.ndarray]] = {}
    for yi, year in enumerate(years):
        length = len(year.day_ords)
        positions_cache = {
            n: [int(index) for index in np.flatnonzero(year.signals[n])]
            for n in ns
        }
        for n in ns:
            for h in hs:
                sums = np.zeros(length, dtype=np.float64)
                counts = np.zeros(length, dtype=np.int64)
                if length:
                    for shift in range(length):
                        part_sum, part_count = _null_shift_stats(
                            year, n, h, shift, cost_bps,
                            positions_cache[n])
                        sums[shift] = part_sum
                        counts[shift] = part_count
                tables[(yi, n, h)] = (sums, counts)
    return ns, hs, tables


def timing_null(years: list[YearNullData], *, draws: int = TIMING_NULL_DRAWS,
                seed: int = DEFAULT_SEED + TIMING_SEED_OFFSET,
                cost_bps: float = COST_BPS) -> dict:
    """Circular-shift null over years; one offset per year shared by cells."""
    if not isinstance(draws, int) or draws < 1:
        raise ValueError('draws must be a positive integer')
    ns, hs, tables = _precompute_shift_tables(years, cost_bps)
    # Observed values are identity shifts.
    observed_cells: dict[tuple[int, int], float | None] = {}
    for n in ns:
        for h in hs:
            total_sum = 0.0
            total_count = 0
            for yi, year in enumerate(years):
                if len(year.day_ords) == 0:
                    continue
                sums, counts = tables[(yi, n, h)]
                total_sum += float(sums[0])
                total_count += int(counts[0])
            observed_cells[(n, h)] = (
                total_sum / total_count if total_count > 0 else None)
    observed_a = observed_cells.get((PRIMARY_N, PRIMARY_H))
    observed_values = [v for v in observed_cells.values() if v is not None]
    observed_b = max(observed_values) if observed_values else None

    rng = np.random.default_rng(seed)
    shifts = np.zeros((draws, len(years)), dtype=np.int64)
    for yi, year in enumerate(years):
        length = len(year.day_ords)
        if length:
            shifts[:, yi] = rng.integers(0, length, size=draws)
    null_a = np.full(draws, np.nan, dtype=np.float64)
    max_b = np.full(draws, -np.inf, dtype=np.float64)
    for n in ns:
        for h in hs:
            total_sum = np.zeros(draws, dtype=np.float64)
            total_count = np.zeros(draws, dtype=np.int64)
            for yi, year in enumerate(years):
                if len(year.day_ords) == 0:
                    continue
                sums, counts = tables[(yi, n, h)]
                index = shifts[:, yi]
                total_sum += sums[index]
                total_count += counts[index]
            valid = total_count > 0
            if not np.any(valid):
                continue
            means = np.full(draws, -np.inf, dtype=np.float64)
            means[valid] = total_sum[valid] / total_count[valid]
            np.maximum(max_b, means, out=max_b)
            if n == PRIMARY_N and h == PRIMARY_H:
                null_a = np.where(valid, means, np.nan)
    null_b = np.where(np.isfinite(max_b), max_b, np.nan)

    def _p(null_values: np.ndarray, observed: float | None) -> float | None:
        if observed is None or not math.isfinite(observed):
            return None
        finite = np.isfinite(null_values)
        exceed = int(np.sum(finite & (null_values >= observed)))
        return (1.0 + exceed) / (draws + 1.0)

    finite_a = null_a[np.isfinite(null_a)]
    finite_b = null_b[np.isfinite(null_b)]
    return {
        'draws': draws,
        'seed': seed,
        'observed_primary_bps': observed_a,
        'observed_max_bps': observed_b,
        'p_a': _p(null_a, observed_a),
        'p_b': _p(null_b, observed_b),
        'exceed_a': (int(np.sum(finite_a >= observed_a))
                     if observed_a is not None else None),
        'exceed_b': (int(np.sum(finite_b >= observed_b))
                     if observed_b is not None else None),
        'null_primary_mean_bps': (float(finite_a.mean())
                                  if finite_a.size else None),
        'null_primary_p05_bps': (float(np.percentile(finite_a, 5))
                                 if finite_a.size else None),
        'null_primary_p95_bps': (float(np.percentile(finite_a, 95))
                                 if finite_a.size else None),
        'null_primary_max_bps': (float(finite_a.max())
                                 if finite_a.size else None),
        'null_max_mean_bps': float(finite_b.mean()) if finite_b.size else None,
        'null_max_p95_bps': (float(np.percentile(finite_b, 95))
                             if finite_b.size else None),
        'null_max_max_bps': float(finite_b.max()) if finite_b.size else None,
    }


# ------------------------------------------------------------------ gates


def evaluate_gates(metrics: dict) -> dict:
    """Compute G1..G6 and the preregistered verdict."""
    def number(key):
        value = metrics.get(key)
        if value is None:
            return None
        value = float(value)
        return value if math.isfinite(value) else None

    seen_mean = number('seen_net_mean')
    seen_ci_low = number('seen_net_ci_low')
    g1 = (seen_mean is not None and seen_mean > 0.0
          and seen_ci_low is not None and seen_ci_low > 0.0)

    remove_top5 = number('seen_remove_top5_mean')
    g2 = remove_top5 is not None and remove_top5 > 0.0

    loyo_raw = metrics.get('seen_loyo_means') or {}
    loyo_values = []
    for value in loyo_raw.values():
        if value is None:
            loyo_values.append(None)
            continue
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            loyo_values.append(None)
            continue
        loyo_values.append(parsed if math.isfinite(parsed) else None)
    g3 = bool(loyo_values) and all(
        value is not None and math.isfinite(value) and value > 0.0
        for value in loyo_values)

    p_b = number('timing_null_p_b')
    g4 = p_b is not None and p_b <= 0.05

    no_stop = number('stop_no_net_mean')
    primary_stop = number('stop_primary_net_mean')
    stop_means = metrics.get('stop_net_means') or {}
    positive_stops = sum(
        1 for value in stop_means.values()
        if value is not None and math.isfinite(float(value)) and float(value) > 0.0)
    g5 = (primary_stop is not None and primary_stop > 0.0
          and no_stop is not None and no_stop > 0.0
          and primary_stop >= 0.7 * no_stop
          and positive_stops >= 3)

    spot_scored_raw = metrics.get('spot_scored')
    spot_scored = int(spot_scored_raw) if spot_scored_raw is not None else 0
    spot_net = number('spot_net_mean')
    if spot_scored < 30:
        g6_status = 'INCONCLUSIVE'
    elif spot_net is not None and spot_net > 0.0:
        g6_status = 'PASS'
    else:
        g6_status = 'FAIL'

    statuses = {
        'G1': 'PASS' if g1 else 'FAIL',
        'G2': 'PASS' if g2 else 'FAIL',
        'G3': 'PASS' if g3 else 'FAIL',
        'G4': 'PASS' if g4 else 'FAIL',
        'G5': 'PASS' if g5 else 'FAIL',
        'G6': g6_status,
    }
    fail_count = sum(1 for status in statuses.values() if status == 'FAIL')
    if all(status == 'PASS' for status in statuses.values()):
        verdict = 'PASS'
    elif (statuses['G6'] == 'FAIL'
          or seen_mean is None or seen_mean <= 0.0
          or fail_count >= 2):
        verdict = 'FAIL'
    else:
        verdict = 'INCONCLUSIVE'

    requirements = {
        'G1': 'seen primary net-of-funding mean > 0 and monthly CI low > 0',
        'G2': 'seen net mean after removing top 5% (ceil) > 0',
        'G3': 'every seen leave-one-year-out net mean > 0',
        'G4': 'seen timing null (b) p <= 0.05',
        'G5': 'seen stop k=2.0 net mean > 0 and >= 70% of no-stop, '
              'and >= 3 of 4 k net means > 0',
        'G6': 'spot primary net mean > 0 with >= 30 scored trades '
              '(fewer = INCONCLUSIVE gate)',
    }
    observed = {
        'G1': {'net_mean_bps': seen_mean, 'ci_low_bps': seen_ci_low},
        'G2': {'remove_top5_mean_bps': remove_top5},
        'G3': {'loyo_means_bps': loyo_raw},
        'G4': {'p_b': p_b},
        'G5': {'primary_stop_net_mean_bps': primary_stop,
               'no_stop_net_mean_bps': no_stop,
               'positive_stop_k_count': positive_stops,
               'stop_net_means_bps': stop_means},
        'G6': {'spot_net_mean_bps': spot_net, 'spot_scored': spot_scored},
    }
    gates = {
        key: {
            'status': statuses[key],
            'requirement': requirements[key],
            'observed': observed[key],
        }
        for key in ('G1', 'G2', 'G3', 'G4', 'G5', 'G6')
    }
    return {'gates': gates, 'verdict': verdict}


# ------------------------------------------------------------------ evaluation


class DailyState:
    """Completed 1D causal history, prior-N breakout signals and ATR14."""

    __slots__ = ('bars', 'trs', 'prev_close', 'last_start')

    def __init__(self):
        self.bars: deque[tuple[float, float, float, float]] = deque(
            maxlen=LOOKBACKS[-1])
        self.trs: deque[float] = deque(maxlen=14)
        self.prev_close: float | None = None
        self.last_start: int | None = None

    def reset(self) -> None:
        self.bars.clear()
        self.trs.clear()
        self.prev_close = None
        self.last_start = None

    def feed(self, abs_start: int, complete: bool, open_: float, high: float,
             low: float, close: float):
        values = (open_, high, low, close)
        if not complete or not all(
                isinstance(value, (int, float)) and math.isfinite(float(value))
                for value in values):
            self.reset()
            return {}, False, None
        if self.last_start is not None and abs_start != self.last_start + 1440:
            self.reset()
        prior = list(self.bars)
        eligible = len(prior) >= LOOKBACKS[-1]
        open_, high, low, close = (float(value) for value in values)
        signals: dict[int, int] = {}
        for n in LOOKBACKS:
            if len(prior) < n:
                continue
            window = prior[-n:]
            high_max = max(bar[1] for bar in window)
            low_min = min(bar[2] for bar in window)
            if close > high_max:
                signals[n] = 1
            elif close < low_min:
                signals[n] = -1
        if self.prev_close is None:
            true_range = high - low
        else:
            true_range = max(high - low, abs(high - self.prev_close),
                             abs(low - self.prev_close))
        self.trs.append(float(true_range))
        self.bars.append((open_, high, low, close))
        self.prev_close = close
        self.last_start = abs_start
        atr14 = (sum(self.trs) / 14.0 if len(self.trs) == 14 else None)
        return signals, eligible, atr14


def daily_bar(market: MarketDay, day_ord: int, accept_rule: str):
    """Build one UTC 1D OHLC bar under strict or spot-primary completeness."""
    rows = market.bars
    valid = (np.isfinite(rows[:, :5]).all(axis=1) & (rows[:, 2] > 0.0))
    count = int(valid.sum())
    if accept_rule == 'strict':
        accepted = count == SPOT_STRICT_SLOTS
    elif accept_rule == 'spot_primary':
        accepted = (count >= SPOT_MIN_SLOTS
                    and bool(valid[SPOT_LAST_SLOT]))
    else:
        raise ValueError(f'unknown daily acceptance rule: {accept_rule!r}')
    if not accepted:
        return False, math.nan, math.nan, math.nan, math.nan
    indices = np.flatnonzero(valid)
    open_ = float(rows[indices[0], 0])
    high = float(rows[indices, 1].max())
    low = float(rows[indices, 2].min())
    close = float(rows[indices[-1], 3])
    return True, open_, high, low, close


class SpotKlineSource:
    """Read-only spot daily parquet source with the extra-klines schema."""

    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self._cache: dict[date, MarketDay] = {}

    def day(self, day: date) -> MarketDay:
        cached = self._cache.get(day)
        if cached is not None:
            return cached
        path = self.directory / f'{day}.parquet'
        rows = _read_price_rows(path, day)
        bars = rows[:, :5].copy()
        quote = rows[:, 5].copy()
        taker = rows[:, 6].copy()
        unknown_five = np.full(MINUTES // 5, np.nan)
        market = MarketDay(bars, quote, unknown_five, unknown_five, 0, taker)
        if len(self._cache) >= 4:
            self._cache.clear()
        self._cache[day] = market
        return market


@dataclass(slots=True)
class _Event:
    n: int
    h: int
    day_ord: int
    entry_abs: int
    atr14: float | None


@dataclass(slots=True)
class _Hypo:
    slot: int
    h: int
    entry_abs: int


def _row_at(abs_idx: int, prev_bars: np.ndarray | None, prev_day_ord: int,
            next_bars: np.ndarray | None):
    next_start = (prev_day_ord + 1) * MINUTES
    prev_start = prev_day_ord * MINUTES
    if abs_idx < next_start:
        rel = abs_idx - prev_start
        if prev_bars is None or rel < 0 or rel >= len(prev_bars):
            return None
        return prev_bars[rel]
    rel = abs_idx - next_start
    if next_bars is None or rel < 0 or rel >= len(next_bars):
        return None
    return next_bars[rel]


def _extract_path(entry_abs: int, horizon: int, prev_bars, prev_day_ord: int,
                  next_bars) -> np.ndarray:
    path = np.empty((horizon, 5), dtype=np.float64)
    for offset in range(horizon):
        row = _row_at(entry_abs + offset, prev_bars, prev_day_ord, next_bars)
        if row is None:
            raise ValueError('missing path row for scored trade')
        path[offset] = np.asarray(row[:5], dtype=np.float64)
    return path


def evaluate_window(load_day: Callable[[date], MarketDay], window: Window, *,
                    dataset: str, funding_rates: dict[int, float] | None,
                    accept_rule: str = 'strict',
                    warmup_start: date | None = None,
                    collect_null: bool = False,
                    safety_check: Callable[[], None] = lambda: None
                    ) -> WindowEvaluation:
    """Stream one labelled UTC window and return per-cell scored trades."""
    daily_state = DailyState()
    if warmup_start is not None:
        day = warmup_start
        warm_index = 0
        while day < window.first:
            if warm_index % 64 == 0:
                safety_check()
            market = load_day(day)
            complete, open_, high, low, close = daily_bar(
                market, day.toordinal(), accept_rule)
            daily_state.feed(day.toordinal() * MINUTES, complete,
                             open_, high, low, close)
            day += timedelta(days=1)
            warm_index += 1

    admission: dict[tuple[int, int], int] = {}
    trades_by_cell: dict[tuple[int, int], list[dict]] = defaultdict(list)
    status_counts: Counter = Counter()
    pending: list[_Event] = []
    pending_hypo: list[_Hypo] = []
    null_day_ords: list[int] = []
    null_signals: dict[int, list[bool]] = {n: [] for n in LOOKBACKS}
    null_outcomes: dict[int, list] = {h: [] for h in HOLDS}
    coverage_days = Counter()
    window_end_abs = (window.last.toordinal() + 1) * MINUTES
    prev_market: MarketDay | None = None

    def record_actual(event: _Event, status: str, gross: float | None,
                      prev_market_obj: MarketDay, prev_day_ord: int,
                      next_market_obj: MarketDay | None) -> None:
        status_counts[status] += 1
        if status != 'scored':
            return
        assert gross is not None and prev_market_obj is not None
        entry_bar = _row_at(event.entry_abs, prev_market_obj.bars,
                            prev_day_ord,
                            next_market_obj.bars if next_market_obj else None)
        exit_idx = event.entry_abs + event.h
        exit_bar = _row_at(exit_idx, prev_market_obj.bars, prev_day_ord,
                           next_market_obj.bars if next_market_obj else None)
        assert entry_bar is not None and exit_bar is not None
        entry_price = float(entry_bar[0])
        exit_price = float(exit_bar[0])
        stops = None
        mae_bps = None
        if event.n == PRIMARY_N and event.h == PRIMARY_H:
            path = _extract_path(
                event.entry_abs, event.h, prev_market_obj.bars, prev_day_ord,
                next_market_obj.bars if next_market_obj else None)
            stops = simulate_stop_variants(
                event.entry_abs, entry_price, exit_idx, exit_price,
                path, event.atr14, STOP_KS)
            min_low = float(path[:, 2].min())
            mae_bps = max(0.0, (entry_price - min_low) / entry_price * 10_000.0)
            for variant in stops.values():
                if funding_rates is None:
                    known, cost = True, 0.0
                else:
                    known, cost = funding_for_trade(
                        event.entry_abs, variant['exit_abs'], funding_rates, 1)
                variant['funding_known'] = known
                variant['funding_bps'] = cost
        if funding_rates is None:
            known, cost = True, 0.0
        else:
            known, cost = funding_for_trade(
                event.entry_abs, exit_idx, funding_rates, 1)
        trades_by_cell[(event.n, event.h)].append({
            'dataset': dataset,
            'window': window.name,
            'year': _year_label(dataset, window, event.entry_abs),
            'rule': f'donchian_1d_lb{event.n}',
            'n': event.n,
            'horizon': event.h,
            'side': 'LONG',
            'decision_day': date.fromordinal(event.day_ord),
            'entry_abs': event.entry_abs,
            'exit_abs': exit_idx,
            'entry_price': entry_price,
            'exit_price': exit_price,
            'gross_bps': float(gross),
            'funding_known': known,
            'funding_bps': cost,
            'atr14': event.atr14,
            'mae_bps': mae_bps,
            'stops': stops,
        })

    day = window.first
    day_index = 0
    while day <= window.last:
        if day_index % 64 == 0:
            safety_check()
        day_index += 1
        market = load_day(day)
        day_ord = day.toordinal()
        coverage_days['days_total'] += 1
        if np.isfinite(market.bars[:, 0]).any():
            coverage_days['days_with_data'] += 1
        else:
            coverage_days['days_missing'] += 1
        if prev_market is not None:
            cover_limit = (day_ord + 1) * MINUTES
            prev_start = (day_ord - 1) * MINUTES
            remaining: list[_Event] = []
            for event in pending:
                exit_abs = event.entry_abs + event.h
                if (event.entry_abs >= window_end_abs
                        or exit_abs >= window_end_abs):
                    record_actual(event, 'split_censored', None,
                                  prev_market, day_ord - 1, market)
                elif event.entry_abs >= prev_start and exit_abs < cover_limit:
                    status, gross = resolve_outcome(
                        1, event.entry_abs, event.h, prev_market.bars,
                        market.bars, day_ord - 1, window_end_abs)
                    record_actual(event, status, gross, prev_market,
                                  day_ord - 1, market)
                else:
                    remaining.append(event)
            pending = remaining
            if collect_null:
                remaining_hypo: list[_Hypo] = []
                for hypo in pending_hypo:
                    exit_abs = hypo.entry_abs + hypo.h
                    if (hypo.entry_abs >= window_end_abs
                            or exit_abs >= window_end_abs):
                        null_outcomes[hypo.h][hypo.slot] = (False, None)
                    elif (hypo.entry_abs >= prev_start
                          and exit_abs < cover_limit):
                        status, gross = resolve_outcome(
                            1, hypo.entry_abs, hypo.h, prev_market.bars,
                            market.bars, day_ord - 1, window_end_abs)
                        null_outcomes[hypo.h][hypo.slot] = (
                            status == 'scored',
                            float(gross) if status == 'scored' else None)
                    else:
                        remaining_hypo.append(hypo)
                pending_hypo = remaining_hypo

        complete, open_, high, low, close = daily_bar(
            market, day_ord, accept_rule)
        signals, eligible, atr14 = daily_state.feed(
            day_ord * MINUTES, complete, open_, high, low, close)
        if eligible:
            slot = len(null_day_ords)
            if collect_null:
                null_day_ords.append(day_ord)
                for n in LOOKBACKS:
                    null_signals[n].append(signals.get(n) == 1)
                for h in HOLDS:
                    null_outcomes[h].append(None)
            entry_abs = (day_ord + 1) * MINUTES
            for n in LOOKBACKS:
                if signals.get(n) != 1:
                    continue
                for h in HOLDS:
                    if not admit_event(admission, (n, h), entry_abs, h):
                        continue
                    event = _Event(n, h, day_ord, entry_abs, atr14)
                    if (entry_abs >= window_end_abs
                            or entry_abs + h >= window_end_abs):
                        record_actual(event, 'split_censored', None,
                                      prev_market, day_ord - 1, market) if \
                            prev_market is not None else status_counts.update(
                                ['split_censored'])
                    else:
                        pending.append(event)
            if collect_null:
                for h in HOLDS:
                    hypo = _Hypo(slot, h, entry_abs)
                    if (entry_abs >= window_end_abs
                            or entry_abs + h >= window_end_abs):
                        null_outcomes[h][slot] = (False, None)
                    else:
                        pending_hypo.append(hypo)
        prev_market = market
        day += timedelta(days=1)

    last_day_ord = window.last.toordinal()
    if pending:
        assert prev_market is not None
        for event in pending:
            exit_abs = event.entry_abs + event.h
            if (event.entry_abs >= window_end_abs
                    or exit_abs >= window_end_abs):
                status_counts['split_censored'] += 1
            else:
                status, gross = resolve_outcome(
                    1, event.entry_abs, event.h, prev_market.bars, None,
                    last_day_ord, window_end_abs)
                record_actual(event, status, gross, prev_market,
                              last_day_ord, None)
    if collect_null and pending_hypo:
        assert prev_market is not None
        for hypo in pending_hypo:
            exit_abs = hypo.entry_abs + hypo.h
            if (hypo.entry_abs >= window_end_abs
                    or exit_abs >= window_end_abs):
                null_outcomes[hypo.h][hypo.slot] = (False, None)
            else:
                status, gross = resolve_outcome(
                    1, hypo.entry_abs, hypo.h, prev_market.bars, None,
                    last_day_ord, window_end_abs)
                null_outcomes[hypo.h][hypo.slot] = (
                    status == 'scored',
                    float(gross) if status == 'scored' else None)

    null_data = None
    if collect_null:
        for h in HOLDS:
            null_outcomes[h] = [item if item is not None else (False, None)
                                for item in null_outcomes[h]]
        null_data = YearNullData(
            window.name,
            tuple(null_day_ords),
            {n: np.asarray(null_signals[n], dtype=bool) for n in LOOKBACKS},
            {h: list(null_outcomes[h]) for h in HOLDS},
        )
    return WindowEvaluation(
        window, dataset, dict(trades_by_cell), status_counts, null_data,
        len(null_day_ords))


# ------------------------------------------------------------------ reporting metrics


def _net_values(trades: list[dict], *, apply_funding: bool, cost_bps: float):
    rows = []
    known = 0
    unknown = 0
    for trade in trades:
        if apply_funding:
            if not trade['funding_known']:
                unknown += 1
                continue
            known += 1
            net = (float(trade['gross_bps']) - cost_bps
                   - float(trade['funding_bps']))
        else:
            net = float(trade['gross_bps']) - cost_bps
        rows.append({
            'window': trade['year'],
            'entry_abs': trade['entry_abs'],
            'net_bps': net,
        })
    return rows, known, unknown


def _mean(values: list[float]) -> float | None:
    return float(sum(values) / len(values)) if values else None


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    return float(np.percentile(np.asarray(values, dtype=np.float64), pct))


def _trade_stats(trades: list[dict], *, apply_funding: bool,
                 years: list[str], cost_bps: float,
                 draws: int, seed: int) -> dict:
    gross = [float(t['gross_bps']) for t in trades]
    net_rows, known, unknown = _net_values(
        trades, apply_funding=apply_funding, cost_bps=cost_bps)
    concentration = compute_concentration(
        net_rows, years=years, draws=draws, seed=seed)
    return {
        'scored': len(trades),
        'funding_known': known if apply_funding else None,
        'funding_unknown': unknown if apply_funding else None,
        'gross_mean_bps': _mean(gross),
        'net_mean_bps': concentration['mean_bps'],
        'net_median_bps': concentration['median_bps'],
        'win_rate': concentration['win_rate'],
        'profit_factor': concentration['profit_factor'],
        'worst_bps': concentration['worst_bps'],
        'max_drawdown_bps': concentration['max_drawdown_bps'],
        'top_1pct_net_share': concentration['top_1pct_net_share'],
        'top_2pct_net_share': concentration['top_2pct_net_share'],
        'top_5pct_net_share': concentration['top_5pct_net_share'],
        'top_10pct_net_share': concentration['top_10pct_net_share'],
        'remove_top5_mean_bps': concentration['remove_top5_mean_bps'],
        'remove_top_bottom5_mean_bps':
            concentration['remove_top_bottom5_mean_bps'],
        'loyo_mean_bps': concentration['loyo_mean_bps'],
        'ci_low_bps': concentration['ci_low_bps'],
        'ci_high_bps': concentration['ci_high_bps'],
        'concentration': concentration,
    }


def _grid_rows(dataset: str, trades_by_cell: dict[tuple[int, int], list[dict]],
               *, apply_funding: bool, cost_bps: float) -> list[dict]:
    rows: list[dict] = []
    for n in LOOKBACKS:
        for h in HOLDS:
            trades = trades_by_cell.get((n, h), [])
            gross = [float(t['gross_bps']) for t in trades]
            known_rows = []
            unknown = 0
            if apply_funding:
                for trade in trades:
                    if trade['funding_known']:
                        known_rows.append(trade)
                    else:
                        unknown += 1
                known = len(known_rows)
                funding_costs = [float(t['funding_bps']) for t in known_rows]
            else:
                known_rows = list(trades)
                known = None
                funding_costs = []
            def net_mean(cost: float):
                if apply_funding:
                    values = [float(t['gross_bps']) - cost
                              - float(t['funding_bps']) for t in known_rows]
                else:
                    values = [float(t['gross_bps']) - cost for t in trades]
                return _mean(values)
            gross_mean = _mean(gross)
            net_before = (gross_mean - cost_bps
                          if gross_mean is not None else None)
            rows.append({
                'dataset': dataset,
                'rule': f'donchian_1d_lb{n}',
                'lookback': n,
                'horizon_minutes': h,
                'side': 'LONG',
                'scored_trades': len(trades),
                'gross_mean_bps': gross_mean,
                'net_before_funding_bps': net_before,
                'funding_known': known,
                'funding_unknown': unknown if apply_funding else None,
                'funding_mean_bps': _mean(funding_costs) if apply_funding else None,
                'net_mean_bps': net_mean(cost_bps),
                'net_11bps_mean_bps': net_mean(11.0),
                'net_20bps_mean_bps': net_mean(20.0),
            })
    return rows


def _per_year_rows(dataset: str, trades: list[dict], labels: list[str],
                   pooled_label: str, *, apply_funding: bool, years_loyo: list[str],
                   cost_bps: float, draws: int, seed: int) -> list[dict]:
    rows: list[dict] = []
    for label in labels + [pooled_label]:
        selected = (trades if label == pooled_label
                    else [t for t in trades if t['year'] == label])
        stats = _trade_stats(
            selected, apply_funding=apply_funding, years=years_loyo,
            cost_bps=cost_bps, draws=draws, seed=seed)
        net_11_rows, _, _ = _net_values(
            selected, apply_funding=apply_funding, cost_bps=11.0)
        net_20_rows, _, _ = _net_values(
            selected, apply_funding=apply_funding, cost_bps=20.0)
        rows.append({
            'dataset': dataset,
            'window': label,
            'scored_trades': stats['scored'],
            'funding_known': stats['funding_known'],
            'funding_unknown': stats['funding_unknown'],
            'gross_mean_bps': stats['gross_mean_bps'],
            'net_mean_bps': stats['net_mean_bps'],
            'net_median_bps': stats['net_median_bps'],
            'win_rate': stats['win_rate'],
            'net_ci_low_bps': stats['ci_low_bps'],
            'net_ci_high_bps': stats['ci_high_bps'],
            'net_11bps_mean_bps': _mean([r['net_bps'] for r in net_11_rows]),
            'net_20bps_mean_bps': _mean([r['net_bps'] for r in net_20_rows]),
        })
    return rows


def _stop_rows(dataset: str, primary_trades: list[dict], *,
               apply_funding: bool, year_labels: list[str],
               cost_bps: float, draws: int, seed: int) -> list[dict]:
    rows: list[dict] = []
    mae_values = [float(t['mae_bps']) for t in primary_trades
                  if t.get('mae_bps') is not None]
    mae = {
        'mae_p50_bps': _percentile(mae_values, 50),
        'mae_p90_bps': _percentile(mae_values, 90),
        'mae_p95_bps': _percentile(mae_values, 95),
        'mae_max_bps': max(mae_values) if mae_values else None,
    }
    for k in (0.0,) + STOP_KS:
        variant_trades = []
        hits = 0
        for trade in primary_trades:
            if k == 0.0:
                gross = float(trade['gross_bps'])
                known = trade['funding_known']
                funding_bps = trade['funding_bps']
                hit = False
            else:
                variant = trade['stops'][float(k)]
                gross = float(variant['gross_bps'])
                known = variant['funding_known']
                funding_bps = variant['funding_bps']
                hit = bool(variant['hit'])
                if hit:
                    hits += 1
            if apply_funding and not known:
                net_bps = None
            else:
                net_bps = gross - cost_bps - (
                    float(funding_bps) if apply_funding else 0.0)
            variant_trades.append({
                'window': trade['year'],
                'entry_abs': trade['entry_abs'],
                'net_bps': net_bps,
            })
        concentration = compute_concentration(
            variant_trades, years=year_labels, draws=draws, seed=seed)
        hit_rate = (hits / len(primary_trades)
                    if k != 0.0 and primary_trades else None)
        rows.append({
            'dataset': dataset,
            'stop_k': _fmt_stop(k),
            'scored_trades': len(primary_trades),
            'funding_known': (sum(1 for t in variant_trades
                                  if t['net_bps'] is not None)
                              if apply_funding else None),
            'funding_unknown': (
                sum(1 for t in variant_trades if t['net_bps'] is None)
                if apply_funding else None),
            'stop_hit_rate': hit_rate,
            'net_mean_bps': concentration['mean_bps'],
            'net_median_bps': concentration['median_bps'],
            'win_rate': concentration['win_rate'],
            'profit_factor': concentration['profit_factor'],
            'worst_bps': concentration['worst_bps'],
            'max_drawdown_bps': concentration['max_drawdown_bps'],
            'top_1pct_net_share': concentration['top_1pct_net_share'],
            'top_2pct_net_share': concentration['top_2pct_net_share'],
            'top_5pct_net_share': concentration['top_5pct_net_share'],
            'top_10pct_net_share': concentration['top_10pct_net_share'],
            'remove_top5_mean_bps': concentration['remove_top5_mean_bps'],
            'remove_top_bottom5_mean_bps':
                concentration['remove_top_bottom5_mean_bps'],
            'net_ci_low_bps': concentration['ci_low_bps'],
            'net_ci_high_bps': concentration['ci_high_bps'],
            **mae,
        })
    return rows


def _trades_rows(dataset: str, primary_trades: list[dict]) -> list[dict]:
    rows: list[dict] = []
    ordered = sorted(primary_trades,
                     key=lambda t: (int(t['entry_abs']), int(t['n']),
                                    int(t['horizon'])))
    for trade in ordered:
        for k in (0.0,) + STOP_KS:
            if k == 0.0:
                hit = False
                exit_abs = int(trade['exit_abs'])
                exit_price = float(trade['exit_price'])
                gross = float(trade['gross_bps'])
                funding_known = bool(trade['funding_known'])
                funding_bps = trade['funding_bps']
                stop_price = None
            else:
                variant = trade['stops'][float(k)]
                hit = bool(variant['hit'])
                exit_abs = int(variant['exit_abs'])
                exit_price = float(variant['exit_price'])
                gross = float(variant['gross_bps'])
                funding_known = bool(variant['funding_known'])
                funding_bps = variant['funding_bps']
                stop_price = variant.get('stop_price')
            net_bps = (gross - COST_BPS - float(funding_bps)
                       if funding_known else None)
            rows.append({
                'dataset': dataset,
                'window': trade['window'],
                'year': trade['year'],
                'rule': trade['rule'],
                'lookback': trade['n'],
                'side': 'LONG',
                'horizon_minutes': trade['horizon'],
                'decision_day': trade['decision_day'].isoformat(),
                'entry_time': abs_to_iso(trade['entry_abs']),
                'exit_time': abs_to_iso(exit_abs),
                'entry_price': float(trade['entry_price']),
                'exit_price': float(exit_price),
                'stop_k': _fmt_stop(k),
                'stop_price': stop_price,
                'stop_hit': hit,
                'atr14': trade.get('atr14'),
                'mae_bps': trade.get('mae_bps'),
                'gross_bps': gross,
                'cost_bps': COST_BPS,
                'funding_known': funding_known,
                'funding_bps': (float(funding_bps)
                                if funding_known and funding_bps is not None
                                else None),
                'net_bps': net_bps,
                'net_before_funding_bps': gross - COST_BPS,
                'net_11bps': (gross - 11.0 - float(funding_bps)
                              if funding_known else None),
                'net_20bps': (gross - 20.0 - float(funding_bps)
                              if funding_known else None),
            })
    return rows


def _null_rows(timing: dict) -> list[dict]:
    rows = []
    for statistic, prefix in (('a_primary', 'primary'), ('b_max_25', 'max')):
        rows.append({
            'statistic': statistic,
            'observed_bps': timing[f'observed_{prefix}_bps'],
            'null_mean_bps': timing[f'null_{prefix}_mean_bps'],
            'null_p95_bps': timing[f'null_{prefix}_p95_bps'],
            'null_max_bps': timing[f'null_{prefix}_max_bps'],
            'exceedances': timing[f'exceed_{statistic[0]}'],
            'draws': timing['draws'],
            'seed': timing['seed'],
            'p_value': timing[f'p_{statistic[0]}'],
        })
    return rows


def _summary_stats(trades: list[dict], *, apply_funding: bool,
                   years: list[str], cost_bps: float,
                   draws: int, seed: int) -> dict:
    stats = _trade_stats(trades, apply_funding=apply_funding, years=years,
                         cost_bps=cost_bps, draws=draws, seed=seed)
    stats.pop('concentration', None)
    return stats


# ------------------------------------------------------------------ reconciliation


def _csv_rows(path: Path) -> list[dict]:
    import csv as _csv
    with path.open(encoding='utf-8', newline='') as file:
        return list(_csv.DictReader(file))


def _approx_equal(actual: float | None, expected: float | None) -> bool:
    if actual is None or expected is None:
        return actual is None and expected is None
    return math.isclose(float(actual), float(expected),
                        rel_tol=1e-6, abs_tol=1e-6)


def _row_scored(row: dict) -> int:
    value = row.get('scored', '')
    return int(value) if value not in (None, '') else 0


def _row_gross(row: dict) -> float | None:
    return _safe_float(row.get('gross_mean_bps'))


def reconcile_plateau(report_dir: Path, seen_primary: list[dict],
                      seen_by_year: dict[str, list[dict]]) -> dict:
    directory = Path(report_dir)
    if not directory.is_dir():
        raise ValueError(f'--reconcile-dir must be an existing directory: {directory}')
    pooled_path = directory / 'pooled.csv'
    results_path = directory / 'results.csv'
    if not pooled_path.is_file() and not results_path.is_file():
        raise ValueError(
            f'--reconcile-dir contains neither pooled.csv nor results.csv: {directory}')

    def matches(row: dict) -> bool:
        return (str(row.get('rule')) == 'donchian_1d_lb20'
                and str(row.get('side')) == 'LONG'
                and str(row.get('horizon_minutes')) in ('720', '720.0')
                and str(row.get('group')) == 'base')

    pooled_count = len(seen_primary)
    pooled_gross = _mean([float(t['gross_bps']) for t in seen_primary])
    checked: list[str] = []
    if pooled_path.is_file():
        rows = [row for row in _csv_rows(pooled_path) if matches(row)]
        if not rows:
            raise ValueError('pooled.csv has no primary base cell row')
        pooled_rows = [row for row in rows if str(row.get('window')) == 'pooled']
        row = pooled_rows[0] if pooled_rows else rows[0]
        if _row_scored(row) != pooled_count:
            raise ValueError(
                f'reconciliation mismatch: pooled scored {_row_scored(row)} '
                f'!= {pooled_count}')
        if not _approx_equal(_row_gross(row), pooled_gross):
            raise ValueError(
                f'reconciliation mismatch: pooled gross {_row_gross(row)} '
                f'!= {pooled_gross}')
        checked.append('pooled.csv')
    if results_path.is_file():
        rows = [row for row in _csv_rows(results_path) if matches(row)]
        by_window = {str(row.get('window')): row for row in rows}
        for year in SEEN_YEAR_LABELS:
            if year not in by_window:
                raise ValueError(
                    f'results.csv has no primary base row for window {year}')
            row = by_window[year]
            trades = seen_by_year.get(year, [])
            expected_count = len(trades)
            expected_gross = _mean([
                float(t['gross_bps']) for t in trades
            ]) if trades else None
            if _row_scored(row) != expected_count:
                raise ValueError(
                    f'reconciliation mismatch: {year} scored '
                    f'{_row_scored(row)} != {expected_count}')
            if not _approx_equal(_row_gross(row), expected_gross):
                raise ValueError(
                    f'reconciliation mismatch: {year} gross '
                    f'{_row_gross(row)} != {expected_gross}')
        checked.append('results.csv')
    return {
        'matched': True,
        'checked': checked,
        'pooled_scored': pooled_count,
        'pooled_gross_mean_bps': pooled_gross,
        'year_scored': {year: len(seen_by_year.get(year, []))
                        for year in SEEN_YEAR_LABELS},
    }


# ------------------------------------------------------------------ study run


def run_study(data_dir: Path, extra_dir: Path, spot_dir: Path,
              funding_rates: dict[int, float],
              config: Config,
              *, reconcile_dir: Path | None = None,
              safety_check: Callable[[], None] = lambda: None) -> StudyResult:
    if (not isinstance(config.bootstrap_draws, int)
            or config.bootstrap_draws < 1):
        raise ValueError('bootstrap draws must be a positive integer')
    if (not isinstance(config.timing_null_draws, int)
            or config.timing_null_draws < 1):
        raise ValueError('timing null draws must be a positive integer')
    if not isinstance(config.seed, int) or config.seed < 0:
        raise ValueError('seed must be a non-negative integer')
    if not math.isfinite(config.cost_bps) or config.cost_bps < 0:
        raise ValueError('cost must be finite and non-negative')

    seen_source = CompressionMarketSource(Path(data_dir), Path(extra_dir))
    seen_evals: list[WindowEvaluation] = []
    null_years: list[YearNullData] = []
    seen_by_cell: dict[tuple[int, int], list[dict]] = defaultdict(list)
    for window in SEEN_WINDOWS:
        safety_check()
        warm_start = max(
            DATA_START, window.first - timedelta(days=PLATEAU_WARMUP_DAYS))
        evaluation = evaluate_window(
            seen_source.day, window, dataset='seen',
            funding_rates=funding_rates, accept_rule='strict',
            warmup_start=warm_start, collect_null=True,
            safety_check=safety_check)
        seen_evals.append(evaluation)
        if evaluation.null_data is not None:
            null_years.append(evaluation.null_data)
        for key, trades in evaluation.trades_by_cell.items():
            seen_by_cell[key].extend(trades)

    spot_source = SpotKlineSource(Path(spot_dir))
    spot_primary_eval = evaluate_window(
        spot_source.day, SPOT_WINDOW, dataset='spot',
        funding_rates=None, accept_rule='spot_primary', warmup_start=None,
        collect_null=False, safety_check=safety_check)
    safety_check()
    spot_secondary_eval = evaluate_window(
        spot_source.day, SPOT_WINDOW, dataset='spot_secondary_strict',
        funding_rates=None, accept_rule='strict', warmup_start=None,
        collect_null=False, safety_check=safety_check)

    timing = timing_null(
        null_years, draws=config.timing_null_draws,
        seed=config.seed + TIMING_SEED_OFFSET, cost_bps=config.cost_bps)

    seen_primary = seen_by_cell.get((PRIMARY_N, PRIMARY_H), [])
    seen_by_year = {
        window.name: [t for t in seen_primary if t['year'] == window.name]
        for window in SEEN_WINDOWS
    }
    spot_primary_trades = spot_primary_eval.trades_by_cell.get(
        (PRIMARY_N, PRIMARY_H), [])
    spot_secondary_trades = spot_secondary_eval.trades_by_cell.get(
        (PRIMARY_N, PRIMARY_H), [])
    spot_year_labels = ['y2017', 'y2018', 'y2019']
    spot_all_year_labels = sorted({
        t['year'] for t in spot_primary_trades + spot_secondary_trades})
    spot_year_labels = sorted(set(spot_year_labels) | set(spot_all_year_labels))

    seen_stats = _summary_stats(
        seen_primary, apply_funding=True, years=list(SEEN_YEAR_LABELS),
        cost_bps=config.cost_bps, draws=config.bootstrap_draws,
        seed=config.seed)
    spot_stats = _summary_stats(
        spot_primary_trades, apply_funding=False, years=spot_year_labels,
        cost_bps=config.cost_bps, draws=config.bootstrap_draws,
        seed=config.seed)
    spot_secondary_stats = _summary_stats(
        spot_secondary_trades, apply_funding=False, years=spot_year_labels,
        cost_bps=config.cost_bps, draws=config.bootstrap_draws,
        seed=config.seed)

    per_year_rows: list[dict] = []
    per_year_rows.extend(_per_year_rows(
        'seen', seen_primary, list(SEEN_YEAR_LABELS), 'seen',
        apply_funding=True, years_loyo=list(SEEN_YEAR_LABELS),
        cost_bps=config.cost_bps, draws=config.bootstrap_draws,
        seed=config.seed))
    per_year_rows.extend(_per_year_rows(
        'spot', spot_primary_trades, spot_year_labels, 'spot_2017_2019',
        apply_funding=False, years_loyo=spot_year_labels,
        cost_bps=config.cost_bps, draws=config.bootstrap_draws,
        seed=config.seed))
    per_year_rows.extend(_per_year_rows(
        'spot_secondary_strict', spot_secondary_trades, spot_year_labels,
        'spot_2017_2019', apply_funding=False, years_loyo=spot_year_labels,
        cost_bps=config.cost_bps, draws=config.bootstrap_draws,
        seed=config.seed))

    grid_rows = _grid_rows('seen', seen_by_cell, apply_funding=True,
                           cost_bps=config.cost_bps)
    grid_rows.extend(_grid_rows(
        'spot', spot_primary_eval.trades_by_cell, apply_funding=False,
        cost_bps=config.cost_bps))
    grid_rows.extend(_grid_rows(
        'spot_secondary_strict', spot_secondary_eval.trades_by_cell,
        apply_funding=False, cost_bps=config.cost_bps))

    stops_rows: list[dict] = []
    stops_rows.extend(_stop_rows(
        'seen', seen_primary, apply_funding=True,
        year_labels=list(SEEN_YEAR_LABELS), cost_bps=config.cost_bps,
        draws=config.bootstrap_draws, seed=config.seed))
    stops_rows.extend(_stop_rows(
        'spot', spot_primary_trades, apply_funding=False,
        year_labels=spot_year_labels, cost_bps=config.cost_bps,
        draws=config.bootstrap_draws, seed=config.seed))
    stops_rows.extend(_stop_rows(
        'spot_secondary_strict', spot_secondary_trades, apply_funding=False,
        year_labels=spot_year_labels, cost_bps=config.cost_bps,
        draws=config.bootstrap_draws, seed=config.seed))

    trades_rows = _trades_rows('seen', seen_primary)
    trades_rows.extend(_trades_rows('spot', spot_primary_trades))

    # Gate inputs from the computed tables.
    seen_stop_none = next(row for row in stops_rows
                          if row['dataset'] == 'seen' and row['stop_k'] == '0')
    seen_stops = {float(row['stop_k']): row['net_mean_bps']
                  for row in stops_rows
                  if row['dataset'] == 'seen' and row['stop_k'] != '0'}
    metrics = {
        'seen_net_mean': seen_stats['net_mean_bps'],
        'seen_net_ci_low': seen_stats['ci_low_bps'],
        'seen_remove_top5_mean': seen_stats['remove_top5_mean_bps'],
        'seen_loyo_means': seen_stats['loyo_mean_bps'],
        'timing_null_p_b': timing['p_b'],
        'stop_no_net_mean': seen_stop_none['net_mean_bps'],
        'stop_primary_net_mean': seen_stops.get(PRIMARY_K),
        'stop_net_means': seen_stops,
        'spot_net_mean': spot_stats['net_mean_bps'],
        'spot_scored': len(spot_primary_trades),
    }
    gate_result = evaluate_gates(metrics)

    reconciliation = None
    if reconcile_dir is not None:
        reconciliation = reconcile_plateau(
            reconcile_dir, seen_primary, seen_by_year)

    spot_primary_summary = dict(spot_stats)
    spot_primary_summary['scored'] = len(spot_primary_trades)
    spot_primary_summary['window'] = SPOT_WINDOW.name
    spot_primary_summary['accept_rule'] = 'primary: >=800 of 1440 slots and slot 23:59 exists'
    spot_secondary_summary = dict(spot_secondary_stats)
    spot_secondary_summary['scored'] = len(spot_secondary_trades)
    spot_secondary_summary['window'] = SPOT_WINDOW.name
    spot_secondary_summary['accept_rule'] = 'strict: all 1440 slots'
    seen_primary_summary = dict(seen_stats)
    seen_primary_summary['scored'] = len(seen_primary)
    seen_primary_summary['window'] = 'seen (y2020..y2026 pooled)'

    return StudyResult(
        config=config,
        gates=gate_result,
        timing=timing,
        reconciliation=reconciliation,
        seen_primary=seen_primary_summary,
        spot_primary=spot_primary_summary,
        spot_secondary=spot_secondary_summary,
        per_year_rows=per_year_rows,
        grid_rows=grid_rows,
        stops_rows=stops_rows,
        trades_rows=trades_rows,
        null_rows=_null_rows(timing),
    )
