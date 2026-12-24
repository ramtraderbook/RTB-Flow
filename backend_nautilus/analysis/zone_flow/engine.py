"""Causal zone + order-flow study engine (synthetic-testable, bounded)."""
from __future__ import annotations

from collections import defaultdict, deque
from datetime import date, datetime, timedelta, timezone
import math
from pathlib import Path
from typing import Callable, Mapping, Sequence

import numpy as np

from backend_nautilus.analysis.compression_study.source import (
    CompressionMarketSource,
)
from backend_nautilus.analysis.positioning_study.engine import (
    funding_rate_sum, holm_reject,
)
from backend_nautilus.analysis.positioning_study.inputs import (
    abs_to_iso,
)
from backend_nautilus.analysis.external_study.engine import min_quarter_removal
from backend_nautilus.analysis.positioning_study.report import (
    _csv_value, _json_safe,
)

from .inputs import (
    CONFIG_COST_BPS, DISCOVERY_CUTOFF_DATE, MINUTES, MINUTE_MS,
    STAGES, compute_fingerprints, load_footprint_day, load_funding,
    require_directory, require_file, resolved_stage, validate_inputs,
    abs_minute as _abs_minute, abs_minutes_to_ms,
)
from .models import Config, StudyPaths, StudyResult
from .profile import value_area_levels

EPOCH_ORD = date(1970, 1, 1).toordinal()
TRIGGERS = ('G0', 'G1', 'G2', 'G3', 'G4')
TRIGGER_NAMES = {
    'G0': 'zone_only', 'G1': 'absorption', 'G2': 'delta_flip',
    'G3': 'big_vs_small', 'G4': 'failed_break',
}
CONFIGS = ('primary', 'hold_24h', 'hold_48h', 'hold_120h', 'window_2h',
           'stop_buffer_0.25atr')
NEIGHBOUR_VARIANTS = ('hold_24h', 'hold_48h', 'hold_120h', 'window_2h',
                      'stop_buffer_0.25atr')
CONFIG_SPECS = {
    'primary': {'hold_minutes': 4320, 'window_bars': 48,
                'stop_buffer_atr': 0.10, 'description': 'primary'},
    'hold_24h': {'hold_minutes': 1440, 'window_bars': 48,
                 'stop_buffer_atr': 0.10, 'description': 'hold 24 h'},
    'hold_48h': {'hold_minutes': 2880, 'window_bars': 48,
                 'stop_buffer_atr': 0.10, 'description': 'hold 48 h'},
    'hold_120h': {'hold_minutes': 7200, 'window_bars': 48,
                  'stop_buffer_atr': 0.10, 'description': 'hold 120 h'},
    'window_2h': {'hold_minutes': 4320, 'window_bars': 24,
                  'stop_buffer_atr': 0.10,
                  'description': 'trigger window 2 h'},
    'stop_buffer_0.25atr': {'hold_minutes': 4320, 'window_bars': 48,
                            'stop_buffer_atr': 0.25,
                            'description': 'stop buffer 0.25 ATR'},
}
STAGE_YEARS = {
    'discovery': (2020, 2021, 2022, 2023),
    'confirmation': (2024, 2025, 2026),
}
DISCOVERY_FLOOR = 80
CONFIRMATION_FLOOR = 50
G1_P_THRESHOLD = 0.0125
G0_P_THRESHOLD = 0.05
HOLM_ALPHA = 0.05
VALUE_FRACTION = 0.7
BUCKET_WIDTH = 10.0
TRAILING_DAYS = 30
TRAILING_EXPECTED = TRAILING_DAYS * 288
TRAILING_MIN = math.ceil(0.8 * TRAILING_EXPECTED)
TOUCH_ATR = 0.05
MERGE_ATR = 0.10
DEATH_ATR = 0.25
STOP_SLIP_BPS = 5.0
Z_SIDE_MAP = {1: 'long', -1: 'short'}


# ------------------------------------------------------------------ pure helpers


def _finite(*values) -> bool:
    for value in values:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return False
        if not math.isfinite(number):
            return False
    return True


def _positive(value) -> bool:
    if value is None:
        return False
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(number) and number > 0.0


def _quarter_key(day: date) -> str:
    return f'{day.year}Q{(day.month - 1) // 3 + 1}'


def _month_label(day: date) -> str:
    return f'{day.year:04d}-{day.month:02d}'


def _stage_months(first: date, last: date) -> list[str]:
    labels = []
    year, month = first.year, first.month
    while (year, month) <= (last.year, last.month):
        labels.append(f'{year:04d}-{month:02d}')
        month += 1
        if month > 12:
            month = 1
            year += 1
    return labels


def trend_direction(closes: Sequence[float]) -> int | None:
    """S3 trend from 25 completed daily closes D-25..D-1 (oldest..newest)."""
    if len(closes) != 25:
        return None
    vals = np.asarray(closes, dtype=np.float64)
    if not bool(np.isfinite(vals).all()) or bool(np.any(vals <= 0.0)):
        return None
    last = float(vals[24])
    sma_prev = float(vals[5:25].mean())
    sma_old = float(vals[0:20].mean())
    if last > sma_prev and sma_prev > sma_old:
        return 1
    if last < sma_prev and sma_prev < sma_old:
        return -1
    return None


def atr_14(daily: Sequence[tuple[float, float, float]]) -> float | None:
    """Simple mean of the true ranges of 14 days, prior close per day.

    `daily` must hold the 15 consecutive completed days D-15..D-1 as
    (high, low, close), oldest first; TR starts with the second record.
    """
    if len(daily) != 15:
        return None
    for item in daily:
        if len(item) != 3 or not _finite(*item):
            return None
    vals = [(float(h), float(l), float(c)) for h, l, c in daily]
    if any(low <= 0.0 or high < low or close <= 0.0
           for high, low, close in vals):
        return None
    trs = []
    for idx in range(1, 15):
        high, low, _close = vals[idx]
        prev_close = vals[idx - 1][2]
        tr = max(high - low, abs(high - prev_close),
                 abs(low - prev_close))
        if not math.isfinite(tr) or tr <= 0.0:
            return None
        trs.append(tr)
    value = float(np.mean(trs))
    return value if math.isfinite(value) and value > 0.0 else None


def touch_hit(side: int, bar_low: float, bar_high: float, prev_close: float,
              zone: float, atr: float) -> bool:
    if not _finite(bar_low, bar_high, prev_close, zone, atr) or atr <= 0.0:
        return False
    if side == 1:
        threshold = zone + TOUCH_ATR * atr
        return bar_low <= threshold and prev_close > threshold
    if side == -1:
        threshold = zone - TOUCH_ATR * atr
        return bar_high >= threshold and prev_close < threshold
    return False


def find_touches(side: int, zones: Sequence[tuple[str, float]],
                 touched_prices: Sequence[float], bar_low: float,
                 bar_high: float, prev_close: float,
                 atr: float) -> list[tuple[str, float]]:
    """Return new first-touch zones for this bar; merge near touched zones."""
    if not _finite(atr, bar_low, bar_high, prev_close) or atr <= 0.0:
        return []
    local_touched = [float(p) for p in touched_prices if _finite(p)]
    tolerance = MERGE_ATR * atr
    hits: list[tuple[str, float]] = []
    for name, raw_price in zones:
        if not _finite(raw_price):
            continue
        price = float(raw_price)
        if any(abs(price - touched) < tolerance for touched in local_touched):
            continue
        if not touch_hit(side, bar_low, bar_high, prev_close, price, atr):
            continue
        hits.append((name, price))
        local_touched.append(price)
    return hits


def trigger_g0(side: int, close: float, zone: float, atr: float) -> bool:
    if not _finite(close, zone, atr) or atr <= 0.0:
        return False
    if side == 1:
        return close > zone - DEATH_ATR * atr
    if side == -1:
        return close < zone + DEATH_ATR * atr
    return False


def trigger_g1(side: int, close: float, zone: float, ratio15: float,
               p10: float, p90: float, low15: float,
               high15: float) -> bool:
    if not _finite(close, zone, ratio15, p10, p90, low15, high15):
        return False
    if high15 < low15:
        return False
    if side == 1:
        if not (ratio15 <= p10 and close >= zone):
            return False
        return close >= low15 + 0.5 * (high15 - low15)
    if side == -1:
        if not (ratio15 >= p90 and close <= zone):
            return False
        return close <= high15 - 0.5 * (high15 - low15)
    return False


def trigger_g2(side: int, close: float, zone: float, prior_delta2h: float,
               ratio15: float, p10: float, p90: float) -> bool:
    if not _finite(close, zone, prior_delta2h, ratio15, p10, p90):
        return False
    if side == 1:
        return prior_delta2h < 0.0 and ratio15 >= p90 and close > zone
    if side == -1:
        return prior_delta2h > 0.0 and ratio15 <= p10 and close < zone
    return False


def trigger_g3(side: int, close: float, zone: float, large60: float,
               small60: float, p20: float, p80: float) -> bool:
    if not _finite(close, zone, large60, small60, p20, p80):
        return False
    if side == 1:
        return (large60 > 0.0 and large60 >= p80 and small60 < 0.0
                and close > zone)
    if side == -1:
        return (large60 < 0.0 and large60 <= p20 and small60 > 0.0
                and close < zone)
    return False


def trigger_g4(side: int, close: float, zone: float, broke_before: bool,
               ratio15: float) -> bool:
    if not _finite(close, zone, ratio15):
        return False
    if side == 1:
        return bool(broke_before) and close > zone and ratio15 > 0.0
    if side == -1:
        return bool(broke_before) and close < zone and ratio15 < 0.0
    return False


def stop_level(side: int, min_low_since_touch: float,
               max_high_since_touch: float, zone: float, atr: float,
               buffer_atr: float = 0.10) -> float | None:
    if not _finite(min_low_since_touch, max_high_since_touch, zone, atr,
                   buffer_atr):
        return None
    if side == 1:
        return float(min(min_low_since_touch, zone) - buffer_atr * atr)
    if side == -1:
        return float(max(max_high_since_touch, zone) + buffer_atr * atr)
    return None


def stop_fill_price(side: int, stop: float, bar_open: float,
                    slip_bps: float = STOP_SLIP_BPS) -> float:
    if side == 1:
        raw = min(stop, bar_open)
        return float(raw * (1.0 - slip_bps / 10_000.0))
    raw = max(stop, bar_open)
    return float(raw * (1.0 + slip_bps / 10_000.0))


def stop_distance_atr(side: int, entry_price: float, stop: float,
                      atr: float) -> float | None:
    if not _finite(entry_price, stop, atr) or atr <= 0.0 or entry_price <= 0.0:
        return None
    return float(abs(entry_price - stop) / atr)


def stop_distance_allowed(distance_atr: float | None) -> bool:
    if distance_atr is None or not _finite(distance_atr):
        return False
    return 0.15 <= float(distance_atr) <= 1.0


def simulate_stop_exit(side: int, entry_rel: int, entry_price: float,
                       stop_price: float, hold_minutes: int,
                       opens: np.ndarray, lows: np.ndarray,
                       highs: np.ndarray, closes: np.ndarray,
                       valid: np.ndarray) -> dict:
    """Scalar stop/timeout/stage-end simulator over a contiguous minute array."""
    n = int(opens.size)
    entry_rel = int(entry_rel)
    if entry_rel < 0 or entry_rel >= n:
        return {'invalid': True, 'exit_reason': 'path_unavailable',
                'exit_rel': None, 'exit_price': None}
    timeout_rel = entry_rel + int(hold_minutes)
    if timeout_rel <= n - 1:
        scan_end = timeout_rel - 1
    else:
        scan_end = n - 1
    if scan_end < entry_rel:
        return {'invalid': True, 'exit_reason': 'path_unavailable',
                'exit_rel': None, 'exit_price': None}
    if not bool(valid[entry_rel:scan_end + 1].all()):
        return {'invalid': True, 'exit_reason': 'path_unavailable',
                'exit_rel': None, 'exit_price': None}
    for minute in range(entry_rel, scan_end + 1):
        if side == 1 and float(lows[minute]) <= stop_price:
            return {'invalid': False, 'exit_reason': 'stop',
                    'exit_rel': minute,
                    'exit_price': stop_fill_price(
                        side, stop_price, float(opens[minute]))}
        if side == -1 and float(highs[minute]) >= stop_price:
            return {'invalid': False, 'exit_reason': 'stop',
                    'exit_rel': minute,
                    'exit_price': stop_fill_price(
                        side, stop_price, float(opens[minute]))}
    if timeout_rel <= n - 1:
        if not bool(valid[timeout_rel]):
            return {'invalid': True, 'exit_reason': 'path_unavailable',
                    'exit_rel': None, 'exit_price': None}
        return {'invalid': False, 'exit_reason': 'timeout',
                'exit_rel': timeout_rel,
                'exit_price': float(opens[timeout_rel])}
    if not bool(valid[n - 1]):
        return {'invalid': True, 'exit_reason': 'path_unavailable',
                'exit_rel': None, 'exit_price': None}
    return {'invalid': False, 'exit_reason': 'stage_end',
            'exit_rel': n - 1, 'exit_price': float(closes[n - 1])}


# ------------------------------------------------------------------ funding / null pure


def funding_for_trade(side: int, entry_abs: int, exit_abs: int,
                      rates: Mapping[int, float]) -> tuple[bool, float | None]:
    known, total = funding_rate_sum(entry_abs, exit_abs, rates)
    if not known or total is None:
        return False, None
    return True, float(side) * float(total) * 10_000.0


def build_null_pools(stage_days: Sequence[date], trends: Sequence[int | None],
                     atrs: Sequence[float | None], opens: np.ndarray,
                     valid: np.ndarray
                     ) -> dict[tuple[str, int], tuple[np.ndarray, np.ndarray]]:
    """Eligible (entry_rel, day_atr) slots per (quarter, side) trend pool."""
    pools: dict[tuple[str, int], tuple[list[int], list[float]]] = {}
    n_minutes = int(opens.size)
    for day_index, day in enumerate(stage_days):
        side = trends[day_index]
        atr = atrs[day_index]
        if side not in (1, -1) or atr is None or not _finite(atr) or atr <= 0.0:
            continue
        key = (_quarter_key(day), int(side))
        entry_list, atr_list = pools.setdefault(key, ([], []))
        base = day_index * MINUTES
        for k in range(288):
            entry_rel = base + 5 * k + 5
            if entry_rel >= n_minutes:
                continue
            if not bool(valid[entry_rel]):
                continue
            price = float(opens[entry_rel])
            if not _finite(price) or price <= 0.0:
                continue
            entry_list.append(int(entry_rel))
            atr_list.append(float(atr))
    return {
        key: (np.asarray(entry_list, dtype=np.int64),
              np.asarray(atr_list, dtype=np.float64))
        for key, (entry_list, atr_list) in pools.items() if entry_list
    }


def null_stop_price(side: int, entry_price: float, stop_distance_atr_value: float,
                    day_atr: float) -> float:
    return float(entry_price - float(side) * float(stop_distance_atr_value)
                 * float(day_atr))


def null_admit(candidates: Sequence[dict]) -> list[dict]:
    ordered = []
    for index, candidate in enumerate(candidates):
        if not candidate.get('valid', True):
            continue
        value = candidate.get('net_bps')
        if value is None or not _finite(value):
            continue
        ordered.append((int(candidate['entry_rel']), index, candidate))
    ordered.sort(key=lambda item: (item[0], item[1]))
    admitted: list[dict] = []
    block_until: int | None = None
    for entry_rel, _index, candidate in ordered:
        if block_until is not None and entry_rel <= block_until:
            continue
        admitted.append(candidate)
        block_until = int(candidate['block_until_rel'])
    return admitted


# ------------------------------------------------------------------ gate helpers


def _gate(passed: bool, requirement: str, observed) -> dict:
    return {
        'status': 'PASS' if passed else 'FAIL',
        'passed': bool(passed),
        'requirement': requirement,
        'observed': observed,
    }


def evaluate_discovery_gates(trigger: str, stats: Mapping, null_p,
                             positive_neighbours: int,
                             positive_years: int) -> dict:
    scored = int(stats.get('scored_trades') or 0)
    net_mean = stats.get('net_mean_bps')
    quarter_mean = stats.get('min_quarter_removal_mean_bps')
    p_threshold = G0_P_THRESHOLD if trigger == 'G0' else G1_P_THRESHOLD
    p_ok = (null_p is not None and _finite(null_p)
            and float(null_p) <= p_threshold)
    gates = {
        'a': _gate(scored >= DISCOVERY_FLOOR,
                   f'scored trades >= {DISCOVERY_FLOOR}',
                   {'scored_trades': scored}),
        'b': _gate(_positive(net_mean), 'net mean bps > 0',
                   {'net_mean_bps': net_mean}),
        'c': _gate(p_ok, f'matched-null p <= {p_threshold}',
                   {'matched_null_p': null_p, 'threshold': p_threshold}),
        'd': _gate(int(positive_neighbours) >= 4,
                   '>= 4 of 5 neighbours net > 0',
                   {'positive_neighbours': int(positive_neighbours)}),
        'e': _gate(_positive(quarter_mean),
                   'least-favourable quarter removal net mean > 0',
                   {'min_quarter_removal_mean_bps': quarter_mean}),
        'f': _gate(int(positive_years) >= 3,
                   '>= 3 of 4 years net > 0',
                   {'positive_years': int(positive_years)}),
    }
    survivor = all(gate['passed'] for gate in gates.values())
    if trigger == 'G0':
        label = 'zone and trend only'
    else:
        label = 'SURVIVOR' if survivor else 'NOT SURVIVOR'
    return {'gates': gates, 'survivor': bool(survivor), 'label': label}


def evaluate_confirmation_gates(records: Mapping[str, Mapping],
                                alpha: float = HOLM_ALPHA) -> dict:
    triggers = sorted(records)
    pvals: list[float | None] = []
    for trigger in triggers:
        record = records[trigger]
        pvals.append(record.get('null_p'))
        pvals.append(record.get('uplift_p'))
    rejected = holm_reject(pvals, alpha=alpha)
    ideas: dict[str, dict] = {}
    cursor = 0
    for trigger in triggers:
        record = records[trigger]
        stats = record.get('stats', {})
        null_rej = bool(rejected[cursor]) if cursor < len(rejected) else False
        uplift_rej = (bool(rejected[cursor + 1])
                      if cursor + 1 < len(rejected) else False)
        cursor += 2
        scored = int(stats.get('scored_trades') or 0)
        net_mean = stats.get('net_mean_bps')
        quarter_mean = stats.get('min_quarter_removal_mean_bps')
        gate_c_pass = bool(null_rej and uplift_rej)
        gates = {
            'a': _gate(scored >= CONFIRMATION_FLOOR,
                       f'scored trades >= {CONFIRMATION_FLOOR}',
                       {'scored_trades': scored}),
            'b': _gate(_positive(net_mean), 'net mean bps > 0',
                       {'net_mean_bps': net_mean}),
            'c': _gate(gate_c_pass,
                       'Holm-adjusted matched-null p and uplift bootstrap p <= 0.05',
                       {'null_p': record.get('null_p'),
                        'uplift_p': record.get('uplift_p'),
                        'null_p_holm_reject': null_rej,
                        'uplift_p_holm_reject': uplift_rej}),
            'd': _gate(int(record.get('positive_neighbours', 0)) >= 4,
                       '>= 4 of 5 neighbours net > 0',
                       {'positive_neighbours':
                        int(record.get('positive_neighbours', 0))}),
            'e': _gate(_positive(quarter_mean),
                       'least-favourable quarter removal net mean > 0',
                       {'min_quarter_removal_mean_bps': quarter_mean}),
            'f': _gate(int(record.get('positive_years', 0)) >= 2,
                       '>= 2 of 3 years net > 0',
                       {'positive_years': int(record.get('positive_years', 0))}),
        }
        verdict = ('CONFIRMED' if all(gate['passed']
                                      for gate in gates.values())
                   else 'NOT CONFIRMED')
        ideas[trigger] = {
            'gates': gates, 'verdict': verdict,
            'null_p_holm_reject': null_rej,
            'uplift_p_holm_reject': uplift_rej,
        }
    return {
        'ideas': ideas, 'holm_alpha': float(alpha),
        'holm_family_size': len(pvals),
    }


def _gate_passed(gate) -> bool:
    if isinstance(gate, bool):
        return gate
    if not isinstance(gate, dict):
        raise ValueError('discovery gate entry is not an object')
    status = gate.get('status')
    if isinstance(status, bool):
        return status
    if isinstance(status, str) and status in ('PASS', 'FAIL'):
        return status == 'PASS'
    raise ValueError('discovery gate has invalid status')


def _recompute_gate_passed(trigger: str, key: str, observed) -> bool | None:
    if not isinstance(observed, dict) or not observed:
        return None
    if key == 'a':
        return int(observed.get('scored_trades', 0)) >= DISCOVERY_FLOOR
    if key == 'b':
        return _positive(observed.get('net_mean_bps'))
    if key == 'c':
        threshold = G0_P_THRESHOLD if trigger == 'G0' else G1_P_THRESHOLD
        p = observed.get('matched_null_p')
        return p is not None and _finite(p) and float(p) <= threshold
    if key == 'd':
        return int(observed.get('positive_neighbours', 0)) >= 4
    if key == 'e':
        return _positive(observed.get('min_quarter_removal_mean_bps'))
    if key == 'f':
        return int(observed.get('positive_years', 0)) >= 3
    return None


def recompute_discovery_survivors(payload: dict) -> list[str]:
    """Validate internal gate consistency and recompute discovery survivors."""
    if not isinstance(payload, dict) or payload.get('stage') != 'discovery':
        raise ValueError('discovery gates.json is not a discovery report')
    triggers = payload.get('triggers')
    if not isinstance(triggers, dict):
        raise ValueError('discovery gates missing triggers object')
    for trigger in TRIGGERS:
        if trigger not in triggers:
            raise ValueError(f'discovery gates missing trigger {trigger}')
    survivors: list[str] = []
    for trigger in TRIGGERS:
        item = triggers[trigger]
        if not isinstance(item, dict):
            raise ValueError(f'discovery trigger {trigger} is not an object')
        gates = item.get('gates')
        if not isinstance(gates, dict):
            raise ValueError(f'discovery trigger {trigger} missing gates')
        passed_all = True
        for key in 'abcdef':
            if key not in gates:
                raise ValueError(
                    f'discovery trigger {trigger} gate {key} missing')
            gate = gates[key]
            passed = _gate_passed(gate)
            if isinstance(gate, dict):
                observed = gate.get('observed')
                recomputed = _recompute_gate_passed(trigger, key, observed)
                if recomputed is not None and recomputed != passed:
                    raise ValueError(
                        f'discovery trigger {trigger} gate {key} status '
                        'disagrees with its observed values')
                if passed and recomputed is None and trigger in ('G1', 'G2',
                                                                 'G3', 'G4',
                                                                 'G0'):
                    raise ValueError(
                        f'discovery trigger {trigger} gate {key} PASS lacks '
                        'observed values')
            if not passed:
                passed_all = False
        stored_survivor = item.get('survivor')
        if not isinstance(stored_survivor, bool):
            raise ValueError(
                f'discovery trigger {trigger} missing survivor boolean')
        if stored_survivor != passed_all:
            raise ValueError(
                f'discovery trigger {trigger} survivor disagrees with gates')
        if trigger != 'G0' and passed_all:
            survivors.append(trigger)
    stored = payload.get('survivors')
    if not isinstance(stored, list) or any(
            not isinstance(item, str) for item in stored):
        raise ValueError('discovery survivors must be a list of ids')
    if len(set(stored)) != len(stored):
        raise ValueError('discovery survivors contains duplicates')
    if set(stored) != set(survivors):
        raise ValueError(
            'confirmation refused: discovery survivor list disagrees with '
            'stored gates')
    return [item for item in TRIGGERS if item in set(survivors)]


# ------------------------------------------------------------------ simulation stats


def _trade_year(trade: Mapping) -> int:
    return date.fromordinal(int(trade['decision_abs']) // MINUTES).year


def _summarize_trades(trades: Sequence[Mapping], stage_first: date,
                      stage_last: date, years: Sequence[int],
                      draws: int = 0, seed: int = 12345) -> dict:
    usable = [t for t in trades
              if t.get('net_bps') is not None
              and _finite(t.get('net_bps'))]
    nets = np.asarray([float(t['net_bps']) for t in usable],
                      dtype=np.float64)
    n = int(nets.size)
    long_count = sum(1 for t in usable if int(t.get('side', 0)) == 1)
    short_count = sum(1 for t in usable if int(t.get('side', 0)) == -1)
    wins = nets[nets > 0.0] if n else np.asarray([], dtype=float)
    losses = nets[nets < 0.0] if n else np.asarray([], dtype=float)
    avg_win = float(wins.mean()) if wins.size else None
    avg_loss = float(-losses.mean()) if losses.size else None
    payoff = (avg_win / avg_loss
              if avg_win is not None and avg_loss is not None
              and avg_loss > 0.0 else None)
    positive_sum = float(nets[nets > 0.0].sum()) if n else 0.0
    negative_sum = float(nets[nets < 0.0].sum()) if n else 0.0
    profit_factor = (positive_sum / abs(negative_sum)
                     if n and positive_sum > 0.0 and negative_sum < 0.0
                     else None)
    ordered = sorted(usable, key=lambda t: (
        int(t.get('entry_abs', 0)), int(t.get('decision_abs', 0))))
    cumulative = peak = max_dd = 0.0
    product = 1.0
    for trade in ordered:
        net = float(trade['net_bps'])
        cumulative += net
        peak = max(peak, cumulative)
        max_dd = max(max_dd, peak - cumulative)
        product *= (1.0 + net / 10_000.0)
    stage_days = (stage_last - stage_first).days + 1
    annualized = None
    if n:
        years_count = max(stage_days / 365.25, 1e-9)
        annualized = (product ** (1.0 / years_count) - 1.0
                      if product > 0.0 else -1.0)
    gross_vals = [float(t['gross_bps']) for t in usable
                  if t.get('gross_bps') is not None
                  and _finite(t.get('gross_bps'))]
    funding_vals = [float(t['funding_bps']) for t in usable
                    if t.get('funding_bps') is not None
                    and _finite(t.get('funding_bps'))]
    net8 = [float(t['net_8bps']) for t in usable
            if t.get('net_8bps') is not None and _finite(t.get('net_8bps'))]
    net20 = [float(t['net_20bps']) for t in usable
             if t.get('net_20bps') is not None and _finite(t.get('net_20bps'))]
    rs = [float(t['avg_r']) for t in usable
          if t.get('avg_r') is not None and _finite(t.get('avg_r'))]
    stop_count = sum(1 for t in usable if t.get('exit_reason') == 'stop')
    hours = [float(t['hours_held']) for t in usable
             if t.get('hours_held') is not None
             and _finite(t.get('hours_held'))]
    mfes = [float(t['mfe_atr']) for t in usable
            if t.get('mfe_atr') is not None
            and _finite(t.get('mfe_atr'))]
    maes = [float(t['mae_atr']) for t in usable
            if t.get('mae_atr') is not None
            and _finite(t.get('mae_atr'))]
    adapted = [{'net_bps': float(t['net_bps']),
                'entry_abs': int(t['decision_abs'])} for t in usable]
    q_mean, q_label, q_count, q_share = min_quarter_removal(adapted)
    year_means: dict[str, float | None] = {}
    positive_years = 0
    for year in years:
        subset = [t for t in usable if _trade_year(t) == int(year)]
        if subset:
            mean_value = float(np.mean([float(t['net_bps'])
                                        for t in subset]))
            year_means[str(year)] = mean_value
            if mean_value > 0.0:
                positive_years += 1
        else:
            year_means[str(year)] = None
    funding_known = sum(1 for t in trades if bool(t.get('funding_known')))
    funding_unknown = len(trades) - funding_known
    return {
        'scored_trades': n, 'total_trades': len(trades),
        'long_trades': long_count, 'short_trades': short_count,
        'gross_mean_bps': float(np.mean(gross_vals)) if gross_vals else None,
        'funding_mean_bps': float(np.mean(funding_vals)) if funding_vals else None,
        'net_mean_bps': float(nets.mean()) if n else None,
        'net_median_bps': float(np.median(nets)) if n else None,
        'net_8bps_mean_bps': float(np.mean(net8)) if net8 else None,
        'net_20bps_mean_bps': float(np.mean(net20)) if net20 else None,
        'win_rate': float(np.mean(nets > 0.0)) if n else None,
        'avg_win_bps': avg_win, 'avg_loss_bps': avg_loss,
        'payoff': payoff, 'profit_factor': profit_factor,
        'worst_bps': float(nets.min()) if n else None,
        'max_drawdown_bps': float(max_dd) if n else None,
        'avg_r': float(np.mean(rs)) if rs else None,
        'stop_rate': float(stop_count / n) if n else None,
        'median_hours_held': float(np.median(hours)) if hours else None,
        'mfe_atr_mean': float(np.mean(mfes)) if mfes else None,
        'mae_atr_mean': float(np.mean(maes)) if maes else None,
        'annualized_return': annualized,
        'min_quarter_removal_mean_bps': q_mean,
        'min_quarter_removal_quarter': q_label,
        'min_quarter_removal_trades': q_count,
        'min_quarter_removal_net_share': q_share,
        'positive_years': positive_years,
        'year_net_means': year_means,
        'funding_known': funding_known, 'funding_unknown': funding_unknown,
        'bootstrap_draws': draws, 'bootstrap_seed': seed,
    }


# ------------------------------------------------------------------ null / bootstrap


def _sparse_minmax(values: np.ndarray, is_min: bool):
    n = int(values.size)
    levels = max(1, n.bit_length())
    table = np.empty((levels, n), dtype=np.float64)
    table[0] = values
    for level in range(1, levels):
        span = 1 << (level - 1)
        length = n - (1 << level) + 1
        if length > 0:
            if is_min:
                table[level, :length] = np.minimum(
                    table[level - 1, :length],
                    table[level - 1, span:span + length])
            else:
                table[level, :length] = np.maximum(
                    table[level - 1, :length],
                    table[level - 1, span:span + length])
            if length < n:
                table[level, length:] = table[level - 1, length:]
        else:
            table[level] = table[level - 1]
    return table


def _range_query(table: np.ndarray, left: np.ndarray,
                 right_excl: np.ndarray, is_min: bool) -> np.ndarray:
    length = right_excl - left
    k = np.frexp(length.astype(np.float64))[1] - 1
    k = k.astype(np.int64)
    span = np.left_shift(1, k)
    a = table[k, left]
    b = table[k, right_excl - span]
    return np.minimum(a, b) if is_min else np.maximum(a, b)


def _build_funding_prefix(stage_start_abs: int, n_minutes: int,
                          rates: Mapping[int, float]
                          ) -> tuple[np.ndarray, np.ndarray]:
    rate_at = np.zeros(n_minutes, dtype=np.float64)
    missing_at = np.zeros(n_minutes, dtype=np.int8)
    first = (-stage_start_abs) % 480
    for rel in range(first, n_minutes, 480):
        stamp_abs = stage_start_abs + rel
        stamp_ms = abs_minutes_to_ms(stamp_abs)
        if stamp_ms in rates:
            rate_at[rel] = float(rates[stamp_ms])
        else:
            missing_at[rel] = 1
    prefix_rate = np.concatenate(([0.0], np.cumsum(rate_at)))
    prefix_missing = np.concatenate(([0], np.cumsum(missing_at)))
    return prefix_rate, prefix_missing


def _build_null_tables(m_low: np.ndarray, m_high: np.ndarray,
                       m_valid: np.ndarray):
    invalid_prefix = np.concatenate(
        ([0], np.cumsum((~m_valid).astype(np.int64))))
    low_for_tree = np.where(m_valid, m_low, np.inf)
    high_for_tree = np.where(m_valid, m_high, -np.inf)
    low_table = _sparse_minmax(low_for_tree, True)
    high_table = _sparse_minmax(high_for_tree, False)
    return low_table, high_table, invalid_prefix


def _run_matched_null(observed_trades: Sequence[Mapping],
                      pools: Mapping[tuple[str, int],
                                     tuple[np.ndarray, np.ndarray]],
                      m_open: np.ndarray, m_low: np.ndarray,
                      m_high: np.ndarray, m_close: np.ndarray,
                      m_valid: np.ndarray,
                      fund_prefix_rate: np.ndarray,
                      fund_prefix_missing: np.ndarray,
                      *, draws: int, seed: int, cost_bps: float,
                      hold_minutes: int = 4320,
                      null_tables=None) -> dict:
    observed = [t for t in observed_trades
                if t.get('net_bps') is not None
                and _finite(t.get('net_bps'))
                and t.get('stop_distance_atr') is not None
                and _finite(t.get('stop_distance_atr'))]
    empty = {
        'observed_bps': None, 'null_mean_bps': None, 'null_std_bps': None,
        'null_p05_bps': None, 'null_p95_bps': None, 'null_max_bps': None,
        'exceedances': None, 'valid_draws': 0, 'draws': int(draws),
        'seed': int(seed), 'p_value': None, 'mde_bps': None,
        'mde_bps_1_25pct': None,
    }
    if not observed:
        return empty
    observed_mean = float(np.mean([float(t['net_bps']) for t in observed]))
    keys = []
    for trade in observed:
        day = date.fromordinal(int(trade['decision_abs']) // MINUTES)
        keys.append((_quarter_key(day), int(trade['side'])))
    if any(key not in pools or pools[key][0].size == 0 for key in keys):
        out = dict(empty)
        out['observed_bps'] = observed_mean
        return out
    n_minutes = int(m_open.size)
    if null_tables is None:
        null_tables = _build_null_tables(m_low, m_high, m_valid)
    low_table, high_table, invalid_prefix = null_tables
    sides = np.asarray([int(t['side']) for t in observed], dtype=np.int64)
    dists = np.asarray([float(t['stop_distance_atr']) for t in observed],
                       dtype=np.float64)
    n_trades = len(observed)
    pool_entries = [pools[key][0] for key in keys]
    pool_atrs = [pools[key][1] for key in keys]
    rng = np.random.default_rng(int(seed))
    draw_means = []
    batch = 128
    remaining = int(draws)
    while remaining > 0:
        size = min(batch, remaining)
        entries = np.empty((size, n_trades), dtype=np.int64)
        atr_days = np.empty((size, n_trades), dtype=np.float64)
        for idx in range(n_trades):
            pool_entry = pool_entries[idx]
            pool_atr = pool_atrs[idx]
            picks = rng.integers(0, pool_entry.size, size=size)
            entries[:, idx] = pool_entry[picks]
            atr_days[:, idx] = pool_atr[picks]
        flat_entry = entries.ravel()
        flat_atr = atr_days.ravel()
        flat_side = np.tile(sides, size)
        flat_dist = np.tile(dists, size)
        flat_entry_price = m_open[flat_entry]
        flat_stop = (flat_entry_price
                     - flat_side.astype(np.float64) * flat_dist * flat_atr)
        timeout_rel = flat_entry + int(hold_minutes)
        stop_end = np.minimum(flat_entry + int(hold_minutes) - 1,
                              n_minutes - 1)
        range_left = flat_entry
        range_right = stop_end + 1
        invalid_count = (invalid_prefix[range_right]
                         - invalid_prefix[range_left])
        path_ok = (invalid_count == 0)
        long_mask = flat_side == 1
        min_low = _range_query(low_table, range_left, range_right, True)
        max_high = _range_query(high_table, range_left, range_right, False)
        triggered = np.where(long_mask, min_low <= flat_stop,
                             max_high >= flat_stop)
        exit_price = np.full(flat_entry.size, np.nan, dtype=np.float64)
        exit_rel_funding = np.full(flat_entry.size, -1, dtype=np.int64)
        block_until = np.full(flat_entry.size, -1, dtype=np.int64)
        # Not triggered: timeout or forced stage end.
        not_trig = ~triggered
        within = timeout_rel <= n_minutes - 1
        timeout_exit_rel = np.minimum(timeout_rel, n_minutes - 1)
        exit_price = np.where(
            not_trig,
            np.where(within, m_open[timeout_exit_rel], m_close[n_minutes - 1]),
            exit_price)
        exit_rel_funding = np.where(
            not_trig, np.where(within, timeout_exit_rel, n_minutes - 1),
            exit_rel_funding)
        block_until = np.where(
            not_trig, np.where(within, timeout_rel, n_minutes - 1),
            block_until)
        path_ok &= np.where(not_trig & within,
                            m_valid[timeout_exit_rel], True)
        # Triggered: binary search first crossing minute.
        trig_idx = np.flatnonzero(triggered)
        if trig_idx.size:
            lo = flat_entry[trig_idx].copy()
            hi = stop_end[trig_idx].copy()
            start = flat_entry[trig_idx].copy()
            side_t = flat_side[trig_idx]
            stop_t = flat_stop[trig_idx]
            long_t = side_t == 1
            while bool(np.any(lo < hi)):
                mid = (lo + hi) // 2
                active = lo < hi
                right = mid + 1
                left_all = start
                length = right - left_all
                k = np.frexp(length.astype(np.float64))[1] - 1
                k = k.astype(np.int64)
                span = np.left_shift(1, k)
                min_l = np.minimum(low_table[k, left_all],
                                   low_table[k, right - span])
                max_h = np.maximum(high_table[k, left_all],
                                   high_table[k, right - span])
                crossed = np.where(long_t, min_l <= stop_t,
                                   max_h >= stop_t)
                hi = np.where(active & crossed, mid, hi)
                lo = np.where(active & ~crossed, mid + 1, lo)
            raw = np.where(long_t, np.minimum(stop_t, m_open[lo]),
                           np.maximum(stop_t, m_open[lo]))
            slip = (1.0 - side_t.astype(np.float64) * STOP_SLIP_BPS / 10_000.0)
            exit_price[trig_idx] = raw * slip
            exit_rel_funding[trig_idx] = lo
            block_until[trig_idx] = lo
        gross_bps = flat_side.astype(np.float64) * (
            exit_price / flat_entry_price - 1.0) * 10_000.0
        valid_exit = exit_rel_funding >= 0
        safe_exit = np.where(valid_exit, exit_rel_funding, 0)
        rate_sum = (fund_prefix_rate[safe_exit + 1]
                    - fund_prefix_rate[flat_entry + 1])
        missing = (fund_prefix_missing[safe_exit + 1]
                   - fund_prefix_missing[flat_entry + 1])
        funding_known = path_ok & valid_exit & (missing == 0)
        funding_cost = flat_side.astype(np.float64) * rate_sum * 10_000.0
        net = np.where(funding_known,
                       gross_bps - float(cost_bps) - funding_cost, np.nan)
        net2 = net.reshape(size, n_trades)
        block2 = block_until.reshape(size, n_trades)
        valid2 = funding_known.reshape(size, n_trades)
        entries2 = entries
        for row in range(size):
            entries_row = entries2[row]
            order = np.argsort(entries_row, kind='stable')
            block_limit: int | None = None
            total = 0.0
            count = 0
            for col in order.tolist():
                if not bool(valid2[row, col]):
                    continue
                value = float(net2[row, col])
                if not math.isfinite(value):
                    continue
                entry_rel = int(entries_row[col])
                if block_limit is not None and entry_rel <= block_limit:
                    continue
                total += value
                count += 1
                block_limit = int(block2[row, col])
            if count:
                draw_means.append(total / count)
        remaining -= size
    means = np.asarray(draw_means, dtype=np.float64)
    means = means[np.isfinite(means)]
    valid_draws = int(means.size)
    if valid_draws == 0:
        out = dict(empty)
        out['observed_bps'] = observed_mean
        return out
    exceed = int(np.sum(means >= observed_mean))
    p_value = float((1.0 + exceed) / (valid_draws + 1.0))
    std = float(means.std(ddof=1)) if valid_draws > 1 else 0.0
    mde = float((1.6448536269514722 + 0.8416212335729143) * std)
    mde_1_25 = float((2.2414027276049464 + 0.8416212335729143) * std)
    return {
        'observed_bps': observed_mean,
        'null_mean_bps': float(means.mean()),
        'null_std_bps': std,
        'null_p05_bps': float(np.percentile(means, 5)),
        'null_p95_bps': float(np.percentile(means, 95)),
        'null_max_bps': float(means.max()),
        'exceedances': exceed, 'valid_draws': valid_draws,
        'draws': int(draws), 'seed': int(seed),
        'p_value': p_value, 'mde_bps': mde,
        'mde_bps_1_25pct': mde_1_25,
    }


def _bootstrap_uplift(trigger_trades: Sequence[Mapping],
                      g0_trades: Sequence[Mapping], stage_first: date,
                      stage_last: date, *, draws: int, seed: int) -> dict:
    usable_t = [t for t in trigger_trades
                if t.get('net_bps') is not None
                and _finite(t.get('net_bps'))]
    usable_g = [t for t in g0_trades
                if t.get('net_bps') is not None
                and _finite(t.get('net_bps'))]
    if not usable_t or not usable_g:
        return {
            'observed_diff_bps': None, 'ci_low': None, 'ci_high': None,
            'draw_mean': None, 'draw_std': None, 'valid_draws': 0,
            'draws': int(draws), 'seed': int(seed), 'p_value': None,
        }
    observed = (float(np.mean([float(t['net_bps']) for t in usable_t]))
                - float(np.mean([float(t['net_bps']) for t in usable_g])))
    months = _stage_months(stage_first, stage_last)
    index = {label: pos for pos, label in enumerate(months)}
    n_months = len(months)
    sums_t = np.zeros(n_months, dtype=np.float64)
    counts_t = np.zeros(n_months, dtype=np.int64)
    sums_g = np.zeros(n_months, dtype=np.float64)
    counts_g = np.zeros(n_months, dtype=np.int64)
    for trades, sums, counts in ((usable_t, sums_t, counts_t),
                                 (usable_g, sums_g, counts_g)):
        for trade in trades:
            d = date.fromordinal(int(trade['decision_abs']) // MINUTES)
            pos = index[_month_label(d)]
            sums[pos] += float(trade['net_bps'])
            counts[pos] += 1
    rng = np.random.default_rng(int(seed))
    means = []
    remaining = int(draws)
    batch = 256
    while remaining > 0:
        size = min(batch, remaining)
        idx = rng.integers(0, n_months, size=(size, n_months))
        sum_t = sums_t[idx].sum(axis=1)
        cnt_t = counts_t[idx].sum(axis=1)
        sum_g = sums_g[idx].sum(axis=1)
        cnt_g = counts_g[idx].sum(axis=1)
        ok = (cnt_t > 0) & (cnt_g > 0)
        if bool(np.any(ok)):
            diff = sum_t[ok] / cnt_t[ok] - sum_g[ok] / cnt_g[ok]
            means.extend(diff.tolist())
        remaining -= size
    draws_arr = np.asarray(means, dtype=np.float64)
    draws_arr = draws_arr[np.isfinite(draws_arr)]
    valid = int(draws_arr.size)
    if valid == 0:
        return {
            'observed_diff_bps': observed, 'ci_low': None, 'ci_high': None,
            'draw_mean': None, 'draw_std': None, 'valid_draws': 0,
            'draws': int(draws), 'seed': int(seed), 'p_value': None,
        }
    low, high = np.percentile(draws_arr, [2.5, 97.5])
    exceed = int(np.sum(draws_arr <= 0.0))
    p_value = float((1.0 + exceed) / (valid + 1.0))
    return {
        'observed_diff_bps': observed,
        'ci_low': float(low), 'ci_high': float(high),
        'draw_mean': float(draws_arr.mean()),
        'draw_std': float(draws_arr.std(ddof=1)) if valid > 1 else 0.0,
        'valid_draws': valid, 'draws': int(draws), 'seed': int(seed),
        'p_value': p_value,
    }


# ------------------------------------------------------------------ daily features


def _empty_day_features() -> tuple[np.ndarray, np.ndarray, np.ndarray,
                                   np.ndarray]:
    shape = (288,)
    nan = lambda: np.full(shape, np.nan, dtype=np.float64)
    return nan(), nan(), nan(), nan()


def _window_ratio(prev_buy: np.ndarray, prev_sell: np.ndarray,
                  curr_buy: np.ndarray, curr_sell: np.ndarray,
                  length: int) -> np.ndarray:
    buy = np.concatenate((prev_buy, curr_buy))
    sell = np.concatenate((prev_sell, curr_sell))
    valid = (np.isfinite(buy) & np.isfinite(sell)
             & (buy >= 0.0) & (sell >= 0.0))
    buy_safe = np.where(valid, buy, 0.0)
    sell_safe = np.where(valid, sell, 0.0)
    prefix_buy = np.concatenate(([0.0], np.cumsum(buy_safe)))
    prefix_sell = np.concatenate(([0.0], np.cumsum(sell_safe)))
    prefix_valid = np.concatenate(([0], np.cumsum(valid.astype(np.int64))))
    out = np.full(288, np.nan, dtype=np.float64)
    ends = 1440 + np.arange(288) * 5 + 4
    starts = ends - length + 1
    cb = prefix_buy[ends + 1] - prefix_buy[starts]
    cs = prefix_sell[ends + 1] - prefix_sell[starts]
    cv = prefix_valid[ends + 1] - prefix_valid[starts]
    total = cb + cs
    ok = (cv == length) & (total > 0.0)
    out[ok] = (cb[ok] - cs[ok]) / total[ok]
    return out


def _window_delta(prev_buy: np.ndarray, prev_sell: np.ndarray,
                  curr_buy: np.ndarray, curr_sell: np.ndarray,
                  length: int) -> np.ndarray:
    buy = np.concatenate((prev_buy, curr_buy))
    sell = np.concatenate((prev_sell, curr_sell))
    valid = (np.isfinite(buy) & np.isfinite(sell)
             & (buy >= 0.0) & (sell >= 0.0))
    delta = np.where(valid, buy - sell, 0.0)
    prefix_delta = np.concatenate(([0.0], np.cumsum(delta)))
    prefix_valid = np.concatenate(([0], np.cumsum(valid.astype(np.int64))))
    out = np.full(288, np.nan, dtype=np.float64)
    # For G2 2h before the touch bar start: window [start-120, start-1].
    starts = 1440 + np.arange(288) * 5 - 120
    ends = starts + length
    sums = prefix_delta[ends] - prefix_delta[starts]
    counts = prefix_valid[ends] - prefix_valid[starts]
    ok = counts == length
    out[ok] = sums[ok]
    return out


def _price_range_15(prev_valid: np.ndarray, prev_high: np.ndarray,
                    prev_low: np.ndarray, curr_valid: np.ndarray,
                    curr_high: np.ndarray, curr_low: np.ndarray
                    ) -> tuple[np.ndarray, np.ndarray]:
    highs = np.concatenate((
        np.where(prev_valid, prev_high, np.nan),
        np.where(curr_valid, curr_high, np.nan)))
    lows = np.concatenate((
        np.where(prev_valid, prev_low, np.nan),
        np.where(curr_valid, curr_low, np.nan)))
    starts = 1440 + np.arange(288) * 5 + 4 - 14
    high_out = np.full(288, np.nan, dtype=np.float64)
    low_out = np.full(288, np.nan, dtype=np.float64)
    if starts.size and starts[-1] + 15 <= highs.size:
        high_win = np.lib.stride_tricks.sliding_window_view(highs, 15)[starts]
        low_win = np.lib.stride_tricks.sliding_window_view(lows, 15)[starts]
        ok = np.isfinite(high_win).all(axis=1) & np.isfinite(low_win).all(axis=1)
        if bool(ok.any()):
            high_out[ok] = high_win[ok].max(axis=1)
            low_out[ok] = low_win[ok].min(axis=1)
    return low_out, high_out


def _footprint_arrays(day):
    if day is None or not getattr(day, 'complete', False):
        nan1440 = np.full(MINUTES, np.nan, dtype=np.float64)
        nan4 = np.full((4, MINUTES), np.nan, dtype=np.float64)
        return nan1440, nan1440, nan4, nan4
    return day.buy, day.sell, day.buy_t, day.sell_t


def _day_flow_features(prev_day, day
                       ) -> tuple[np.ndarray, np.ndarray, np.ndarray,
                                  np.ndarray]:
    if day is None or not day.complete:
        return _empty_day_features()
    prev_buy, prev_sell, prev_buy_t, prev_sell_t = _footprint_arrays(prev_day)
    curr_buy, curr_sell, curr_buy_t, curr_sell_t = _footprint_arrays(day)
    d15 = _window_ratio(prev_buy, prev_sell, curr_buy, curr_sell, 15)
    large_prev_buy = prev_buy_t[2] + prev_buy_t[3]
    large_prev_sell = prev_sell_t[2] + prev_sell_t[3]
    large_curr_buy = curr_buy_t[2] + curr_buy_t[3]
    large_curr_sell = curr_sell_t[2] + curr_sell_t[3]
    l60 = _window_ratio(large_prev_buy, large_prev_sell,
                        large_curr_buy, large_curr_sell, 60)
    s60 = _window_ratio(prev_buy_t[0], prev_sell_t[0],
                        curr_buy_t[0], curr_sell_t[0], 60)
    prior_delta = _window_delta(prev_buy, prev_sell, curr_buy, curr_sell, 120)
    return d15, l60, s60, prior_delta


def _history_thresholds(history: deque):
    if not history:
        return (None, None, None, None)
    d15_all = np.concatenate([item[0] for item in history])
    l60_all = np.concatenate([item[1] for item in history])
    d15_vals = d15_all[np.isfinite(d15_all)]
    l60_vals = l60_all[np.isfinite(l60_all)]
    if d15_vals.size < TRAILING_MIN:
        p10 = p90 = None
    else:
        p10, p90 = np.percentile(d15_vals, [10, 90])
        p10, p90 = float(p10), float(p90)
    if l60_vals.size < TRAILING_MIN:
        p20 = p80 = None
    else:
        p20, p80 = np.percentile(l60_vals, [20, 80])
        p20, p80 = float(p20), float(p80)
    return p10, p90, p20, p80


# ------------------------------------------------------------------ main engine


def run_study(paths: StudyPaths, config: Config, *,
              discovery_payload: dict | None = None,
              repo_root: Path | None = None,
              safety_check: Callable[[], None] = lambda: None
              ) -> StudyResult:
    validate_inputs(paths)
    stage = config.stage
    stage_first, stage_last = resolved_stage(config)
    if config.null_draws < 1 or config.bootstrap_draws < 1:
        raise ValueError('draws must be positive integers')
    if config.seed < 0:
        raise ValueError('seed must be >= 0')
    if not _finite(config.cost_bps) or config.cost_bps < 0:
        raise ValueError('cost_bps must be finite and non-negative')
    repo = Path(repo_root) if repo_root is not None else Path(__file__).resolve().parents[3]

    survivors_from_discovery: list[str] = []
    recorded_fingerprints: dict | None = None
    if stage == 'confirmation':
        if discovery_payload is None or not isinstance(discovery_payload, dict):
            raise ValueError('confirmation requires --discovery-dir')
        survivors = recompute_discovery_survivors(discovery_payload)
        if not survivors:
            raise ValueError('no discovery survivor; confirmation is not run')
        recorded_fingerprints = discovery_payload.get('fingerprints')
        if not isinstance(recorded_fingerprints, dict):
            raise ValueError('discovery gates missing fingerprints')
        survivors_from_discovery = list(survivors)
    # Fingerprints: discovery hashes its stage prefix; test stage overrides use
    # the overridden stage end, the production discovery stage ends exactly at
    # the fixed cutoff. Confirmation checks the discovery-prefix fingerprint.
    if stage == 'discovery' and (config.stage_first is not None
                                 or config.stage_last is not None):
        effective_cutoff = min(DISCOVERY_CUTOFF_DATE, stage_last)
    else:
        effective_cutoff = DISCOVERY_CUTOFF_DATE
    fingerprints = compute_fingerprints(paths, config, repo,
                                        discovery_cutoff=effective_cutoff)
    if stage == 'confirmation':
        for key in ('config_sha256', 'code_sha256', 'input_sha256'):
            if recorded_fingerprints.get(key) != fingerprints.get(key):
                raise ValueError(
                    f'confirmation refused: {key} differs from discovery')
        if recorded_fingerprints.get('input_cutoff') not in (
                None, DISCOVERY_CUTOFF_DATE.isoformat()):
            raise ValueError('confirmation refused: invalid discovery input cutoff')
        evaluated_triggers = [t for t in TRIGGERS
                              if t in set(survivors_from_discovery)
                              or t == 'G0']
    else:
        evaluated_triggers = list(TRIGGERS)
    evaluated_set = set(evaluated_triggers)
    rates = load_funding(paths, stage_last)
    stage_days = (stage_last - stage_first).days + 1
    stage_start_abs = _abs_minute(stage_first)
    stage_last_minute_abs = _abs_minute(stage_last, 1439)
    stage_end_boundary_abs = _abs_minute(stage_last + timedelta(days=1))
    if stage_end_boundary_abs <= stage_start_abs:
        raise ValueError('invalid stage range')
    n_stage_minutes = stage_days * MINUTES
    stage_opens = np.full(n_stage_minutes, np.nan, dtype=np.float64)
    stage_lows = np.full(n_stage_minutes, np.nan, dtype=np.float64)
    stage_highs = np.full(n_stage_minutes, np.nan, dtype=np.float64)
    stage_closes = np.full(n_stage_minutes, np.nan, dtype=np.float64)
    stage_valid = np.zeros(n_stage_minutes, dtype=bool)
    stage_dates: list[date] = []
    stage_trends: list[int | None] = []
    stage_atrs: list[float | None] = []

    sources = CompressionMarketSource(paths.data_dir,
                                     paths.extra_klines_dir)
    warmup_start = stage_first - timedelta(days=40)
    daily_records: dict[date, dict] = {}
    feat_history: deque = deque(maxlen=TRAILING_DAYS)
    prev_fp_obj = None
    prev_bars = np.full((MINUTES, 5), np.nan, dtype=np.float64)
    prev_min_valid = np.zeros(MINUTES, dtype=bool)
    prev_5m_close = np.full(288, np.nan, dtype=np.float64)
    active_setups: list[dict] = []
    slots: dict[tuple[str, str], dict | None] = {
        (cfg, trigger): None for cfg in CONFIGS for trigger in TRIGGERS
    }
    trades_by_config: dict[tuple[str, str], list[dict]] = {
        (cfg, trigger): [] for cfg in CONFIGS for trigger in TRIGGERS
    }
    monthly_data: dict[str, dict] = {}
    monthly_trigger: dict[tuple[str, str], dict] = {}
    for month in _stage_months(stage_first, stage_last):
        monthly_data[month] = {
            'days_total': 0, 'days_klines_complete': 0,
            'days_footprint_present': 0, 'days_footprint_missing': 0,
            'days_trend_up': 0, 'days_trend_down': 0, 'days_atr_ready': 0,
            'days_day_zones_ready': 0, 'days_week_zones_ready': 0,
            'zones_touched': 0, 'setups': 0,
        }
        for trigger in evaluated_triggers:
            monthly_trigger[(month, trigger)] = {
                'signals': 0, 'trades_admitted': 0, 'trades_scored': 0,
                'skipped_stop_distance': 0,
                'skipped_entry_unavailable': 0, 'path_unavailable': 0,
            }

    stage_trigger_names = evaluated_triggers

    def _month_data(day: date) -> dict | None:
        if stage_first <= day <= stage_last:
            return monthly_data[_month_label(day)]
        return None

    def _month_trigger(day: date, trigger: str) -> dict | None:
        if stage_first <= day <= stage_last and trigger in evaluated_set:
            return monthly_trigger[(_month_label(day), trigger)]
        return None

    def _new_trade(pos: dict, exit_abs: int, exit_price: float,
                   exit_reason: str, mfe_price: float,
                   mae_price: float) -> None:
        side = int(pos['side'])
        entry_price = float(pos['entry_price'])
        gross = float(side * (exit_price / entry_price - 1.0) * 10_000.0)
        known, funding_cost = funding_for_trade(
            side, int(pos['entry_abs']), int(exit_abs), rates)
        if known:
            net13 = gross - float(config.cost_bps) - float(funding_cost)
            net8 = gross - 8.0 - float(funding_cost)
            net20 = gross - 20.0 - float(funding_cost)
        else:
            net13 = net8 = net20 = None
        stop_dist_bps = abs(entry_price - float(pos['stop_price'])) \
            / entry_price * 10_000.0
        avg_r = (net13 / stop_dist_bps
                 if net13 is not None and stop_dist_bps > 0.0 else None)
        atr = float(pos['atr'])
        values = pos.get('trigger_values', {})
        trade = {
            'stage': stage, 'trigger': pos['trigger'],
            'name': TRIGGER_NAMES[pos['trigger']],
            'side': side, 'direction': Z_SIDE_MAP[side],
            'decision_date': date.fromordinal(
                int(pos['decision_abs']) // MINUTES).isoformat(),
            'decision_time': abs_to_iso(int(pos['decision_abs'])),
            'decision_abs': int(pos['decision_abs']),
            'entry_time': abs_to_iso(int(pos['entry_abs'])),
            'entry_abs': int(pos['entry_abs']),
            'exit_time': abs_to_iso(int(exit_abs)),
            'exit_abs': int(exit_abs),
            'entry_price': entry_price, 'exit_price': float(exit_price),
            'stop_price': float(pos['stop_price']),
            'stop_distance_atr': float(pos['stop_distance_atr']),
            'stop_distance_bps': float(stop_dist_bps),
            'atr': atr,
            'zone_type': pos['zone_type'], 'zone_price': float(pos['zone_price']),
            'touch_time': abs_to_iso(int(pos['touch_abs'])),
            'touch_abs': int(pos['touch_abs']),
            'trigger_bar_abs': pos.get('trigger_bar_abs'),
            'bar_close': values.get('bar_close'),
            'prev_5m_close': values.get('prev_5m_close'),
            'delta_ratio_15m': values.get('delta_ratio_15m'),
            'p10_15m': values.get('p10_15m'),
            'p90_15m': values.get('p90_15m'),
            'prior_delta_2h': values.get('prior_delta_2h'),
            'large_ratio_60m': values.get('large_ratio_60m'),
            'small_ratio_60m': values.get('small_ratio_60m'),
            'p20_60m': values.get('p20_60m'),
            'p80_60m': values.get('p80_60m'),
            'low_15m': values.get('low_15m'),
            'high_15m': values.get('high_15m'),
            'gross_bps': gross,
            'funding_known': bool(known),
            'funding_bps': float(funding_cost) if known else None,
            'net_bps': net13, 'net_8bps': net8, 'net_20bps': net20,
            'avg_r': avg_r, 'exit_reason': exit_reason,
            'hours_held': float((exit_abs - int(pos['entry_abs'])) / 60.0),
            'mfe_atr': float(max(0.0, mfe_price) / atr) if atr > 0 else None,
            'mae_atr': float(max(0.0, mae_price) / atr) if atr > 0 else None,
        }
        trades_by_config[(pos['config'], pos['trigger'])].append(trade)
        if pos['config'] == 'primary':
            bucket = _month_trigger(
                date.fromordinal(int(pos['decision_abs']) // MINUTES),
                pos['trigger'])
            if bucket is not None:
                bucket['trades_admitted'] += 1
                if net13 is not None:
                    bucket['trades_scored'] += 1

    def _accumulate(pos: dict, side: int, high_slice: np.ndarray,
                    low_slice: np.ndarray) -> None:
        if high_slice.size == 0:
            return
        entry_price = float(pos['entry_price'])
        if side == 1:
            fav = float(np.max(high_slice) - entry_price) if high_slice.size else 0.0
            adv = float(entry_price - np.min(low_slice)) if low_slice.size else 0.0
        else:
            fav = float(entry_price - np.min(low_slice)) if low_slice.size else 0.0
            adv = float(np.max(high_slice) - entry_price) if high_slice.size else 0.0
        pos['mfe_price'] = max(float(pos.get('mfe_price', 0.0)), fav, 0.0)
        pos['mae_price'] = max(float(pos.get('mae_price', 0.0)), adv, 0.0)

    def _plan_position_day(pos: dict, day_start_abs: int, bars: np.ndarray,
                           valid_min: np.ndarray, start_rel: int) -> str:
        """Plan and maybe finalize a position over the current day.

        Returns 'planned' (finalized, keep block_until), 'continue' (carried)
        or 'invalid' (path unavailable, drop).
        """
        side = int(pos['side'])
        entry_abs = int(pos['entry_abs'])
        entry_price = float(pos['entry_price'])
        stop_price = float(pos['stop_price'])
        hold = int(pos['hold_minutes'])
        timeout_abs = entry_abs + hold
        if timeout_abs <= stage_last_minute_abs:
            scan_end_abs = min(day_start_abs + 1439, timeout_abs - 1)
        else:
            scan_end_abs = min(day_start_abs + 1439, stage_last_minute_abs)
        start_abs = day_start_abs + start_rel
        if scan_end_abs >= start_abs:
            end_rel = scan_end_abs - day_start_abs
            if not bool(valid_min[start_rel:end_rel + 1].all()):
                return 'invalid'
            lows = bars[start_rel:end_rel + 1, 2]
            highs = bars[start_rel:end_rel + 1, 1]
            if side == 1:
                hit = lows <= stop_price
            else:
                hit = highs >= stop_price
            if bool(hit.any()):
                offset = int(np.argmax(hit))
                exit_rel = start_rel + offset
                exit_abs = day_start_abs + exit_rel
                exit_price = stop_fill_price(
                    side, stop_price, float(bars[exit_rel, 0]))
                _accumulate(pos, side,
                            bars[start_rel:exit_rel + 1, 1],
                            bars[start_rel:exit_rel + 1, 2])
                _new_trade(pos, exit_abs, exit_price, 'stop',
                           pos.get('mfe_price', 0.0),
                           pos.get('mae_price', 0.0))
                pos['planned'] = True
                pos['block_until'] = exit_abs
                pos['finalized'] = True
                return 'planned'
        # No stop hit in scanned range.
        if timeout_abs <= stage_last_minute_abs and timeout_abs <= day_start_abs + 1439:
            exit_rel = timeout_abs - day_start_abs
            if exit_rel < 0 or not bool(valid_min[exit_rel]):
                return 'invalid'
            if exit_rel - 1 >= start_rel:
                _accumulate(pos, side,
                            bars[start_rel:exit_rel, 1],
                            bars[start_rel:exit_rel, 2])
            _new_trade(pos, timeout_abs, float(bars[exit_rel, 0]),
                       'timeout', pos.get('mfe_price', 0.0),
                       pos.get('mae_price', 0.0))
            pos['planned'] = True
            pos['block_until'] = timeout_abs
            pos['finalized'] = True
            return 'planned'
        if timeout_abs > stage_last_minute_abs:
            # Forced close at the last minute of the stage.
            if day_start_abs + 1439 >= stage_last_minute_abs:
                last_rel = stage_last_minute_abs - day_start_abs
                if start_rel <= last_rel:
                    _accumulate(pos, side,
                                bars[start_rel:last_rel + 1, 1],
                                bars[start_rel:last_rel + 1, 2])
                exit_abs = stage_last_minute_abs
                exit_price = float(bars[last_rel, 3])
                _new_trade(pos, exit_abs, exit_price, 'stage_end',
                           pos.get('mfe_price', 0.0),
                           pos.get('mae_price', 0.0))
                pos['planned'] = True
                pos['block_until'] = exit_abs
                pos['finalized'] = True
                return 'planned'
        # Still open: accumulate today's excursions and carry.
        end_rel = 1439
        if end_rel >= start_rel:
            _accumulate(pos, side,
                        bars[start_rel:end_rel + 1, 1],
                        bars[start_rel:end_rel + 1, 2])
        pos['planned'] = False
        pos['block_until'] = None
        return 'continue'

    day = warmup_start
    while day <= stage_last:
        safety_check()
        month = _month_label(day)
        in_stage = stage_first <= day <= stage_last
        market = sources.day(day)
        bars = np.asarray(market.bars, dtype=np.float64)
        if bars.shape[0] < MINUTES:
            full_bars = np.full((MINUTES, 5), np.nan, dtype=np.float64)
            full_bars[:bars.shape[0]] = bars
            bars = full_bars
        else:
            bars = bars[:MINUTES]
        valid_min = (np.isfinite(bars[:, :4]).all(axis=1)
                     & (bars[:, 0] > 0.0) & (bars[:, 2] > 0.0)
                     & (bars[:, 1] >= np.maximum(bars[:, 0], bars[:, 3]))
                     & (bars[:, 2] <= np.minimum(bars[:, 0], bars[:, 3])))
        klines_ok = bool(valid_min.all())
        day_low = float(bars[:, 2].min()) if klines_ok else None
        day_high = float(bars[:, 1].max()) if klines_ok else None
        day_close = float(bars[1439, 3]) if klines_ok else None
        try:
            fpday = load_footprint_day(paths.footprint_dir, day)
        except ValueError:
            raise
        fp_present = bool(fpday is not None and fpday.complete)
        if in_stage:
            data_cov = _month_data(day)
            data_cov['days_total'] += 1
            if klines_ok:
                data_cov['days_klines_complete'] += 1
            if fp_present:
                data_cov['days_footprint_present'] += 1
            else:
                data_cov['days_footprint_missing'] += 1
        # Daily prerequisites from completed days only.
        trend = None
        atr = None
        zones: list[tuple[str, float]] = []
        day_zones_ready = False
        week_zones_ready = False
        if in_stage or day >= stage_first:
            closes = []
            ok = True
            for offset in range(25, 0, -1):
                rec = daily_records.get(day - timedelta(days=offset))
                if rec is None or not rec['ok']:
                    ok = False
                    break
                closes.append(rec['close'])
            if ok:
                trend = trend_direction(closes)
            daily15 = []
            ok = True
            for offset in range(15, 0, -1):
                rec = daily_records.get(day - timedelta(days=offset))
                if rec is None or not rec['ok']:
                    ok = False
                    break
                daily15.append((rec['high'], rec['low'], rec['close']))
            if ok:
                atr = atr_14(daily15)
            if trend is not None and atr is not None and atr > 0.0:
                prior = daily_records.get(day - timedelta(days=1))
                day_val = day_vah = day_vpoc = None
                day_low_zone = day_high_zone = None
                if (prior is not None and prior['ok']
                        and prior['footprint_present']
                        and prior['bucket_volumes']):
                    day_val, day_vah, day_vpoc = value_area_levels(
                        prior['bucket_volumes'], BUCKET_WIDTH, VALUE_FRACTION)
                    day_low_zone = prior['low']
                    day_high_zone = prior['high']
                day_zones_ready = bool(
                    _finite(day_val, day_vah, day_vpoc,
                            day_low_zone, day_high_zone))
                week_val = week_vah = week_vpoc = None
                monday = day - timedelta(days=day.weekday() + 7)
                combined: dict[int, float] = defaultdict(float)
                week_ok = True
                for weekday in range(7):
                    wday = monday + timedelta(days=weekday)
                    rec = daily_records.get(wday)
                    if (rec is None or not rec['footprint_present']
                            or not rec['bucket_volumes']):
                        week_ok = False
                        break
                    for key, value in rec['bucket_volumes'].items():
                        combined[key] += value
                if week_ok and combined:
                    week_val, week_vah, week_vpoc = value_area_levels(
                        combined, BUCKET_WIDTH, VALUE_FRACTION)
                week_zones_ready = bool(
                    _finite(week_val, week_vah, week_vpoc))
                if trend == 1:
                    raw_zones = [
                        ('day_val', day_val), ('day_vpoc', day_vpoc),
                        ('day_low', day_low_zone),
                        ('week_val', week_val),
                        ('week_vpoc', week_vpoc),
                    ]
                else:
                    raw_zones = [
                        ('day_vah', day_vah), ('day_vpoc', day_vpoc),
                        ('day_high', day_high_zone),
                        ('week_vah', week_vah),
                        ('week_vpoc', week_vpoc),
                    ]
                zones = [(name, float(price)) for name, price in raw_zones
                         if _finite(price)]
            if in_stage:
                data_cov = _month_data(day)
                if trend == 1:
                    data_cov['days_trend_up'] += 1
                elif trend == -1:
                    data_cov['days_trend_down'] += 1
                if atr is not None:
                    data_cov['days_atr_ready'] += 1
                if day_zones_ready:
                    data_cov['days_day_zones_ready'] += 1
                if week_zones_ready:
                    data_cov['days_week_zones_ready'] += 1
        # Build 5m bars.
        reshaped = bars[:, :4].reshape(288, 5, 4)
        valid5 = valid_min.reshape(288, 5).all(axis=1)
        open5 = np.where(valid5, reshaped[:, 0, 0], np.nan)
        close5 = np.where(valid5, reshaped[:, 4, 3], np.nan)
        high5 = np.where(valid5, reshaped[:, :, 1].max(axis=1), np.nan)
        low5 = np.where(valid5, reshaped[:, :, 2].min(axis=1), np.nan)
        prev_last = float(prev_5m_close[-1]) if _finite(prev_5m_close[-1]) \
            else np.nan
        prev5 = np.concatenate(([prev_last], close5[:-1]))
        # Flow features and thresholds.
        cur_d15, cur_l60, cur_s60, cur_prior = _day_flow_features(
            prev_fp_obj, fpday)
        if in_stage:
            p10, p90, p20, p80 = _history_thresholds(feat_history)
        else:
            p10 = p90 = p20 = p80 = None
        if in_stage and bool(valid5.any()):
            low15, high15 = _price_range_15(
                prev_min_valid, prev_bars[:, 1], prev_bars[:, 2],
                valid_min, bars[:, 1], bars[:, 2])
        else:
            low15 = np.full(288, np.nan, dtype=np.float64)
            high15 = np.full(288, np.nan, dtype=np.float64)
        day_start_abs = _abs_minute(day)
        day_end_boundary = day_start_abs + MINUTES
        if in_stage:
            day_index = (day - stage_first).days
            stage_dates.append(day)
            stage_trends.append(trend)
            stage_atrs.append(atr)
            sl = slice(day_index * MINUTES, (day_index + 1) * MINUTES)
            stage_opens[sl] = np.where(valid_min, bars[:, 0], np.nan)
            stage_lows[sl] = np.where(valid_min, bars[:, 2], np.nan)
            stage_highs[sl] = np.where(valid_min, bars[:, 1], np.nan)
            stage_closes[sl] = np.where(valid_min, bars[:, 3], np.nan)
            stage_valid[sl] = valid_min
        # ---- process carried positions at day start (entries pending, plans)
        if in_stage:
            for cfg in CONFIGS:
                for trigger in evaluated_triggers:
                    key = (cfg, trigger)
                    pos = slots[key]
                    if pos is None:
                        continue
                    if pos.get('pending'):
                        entry_abs = int(pos['entry_abs'])
                        if entry_abs != day_start_abs:
                            slots[key] = None
                            continue
                        if not bool(valid_min[0]):
                            slots[key] = None
                            bucket = _month_trigger(day, trigger)
                            if bucket is not None and cfg == 'primary':
                                bucket['skipped_entry_unavailable'] += 1
                            continue
                        entry_price = float(bars[0, 0])
                        dist_atr = stop_distance_atr(
                            int(pos['side']), entry_price,
                            float(pos['stop_price']), float(pos['atr']))
                        if not stop_distance_allowed(dist_atr):
                            slots[key] = None
                            bucket = _month_trigger(day, trigger)
                            if bucket is not None and cfg == 'primary':
                                bucket['skipped_stop_distance'] += 1
                            continue
                        pos.pop('pending', None)
                        pos['entry_price'] = entry_price
                        pos['entry_abs'] = entry_abs
                        pos['stop_distance_atr'] = float(dist_atr)
                        result_plan = _plan_position_day(
                            pos, day_start_abs, bars, valid_min, 0)
                        if result_plan == 'invalid':
                            slots[key] = None
                            bucket = _month_trigger(day, trigger)
                            if bucket is not None and cfg == 'primary':
                                bucket['path_unavailable'] += 1
                        else:
                            slots[key] = pos
                        continue
                    result_plan = _plan_position_day(
                        pos, day_start_abs, bars, valid_min, 0)
                    if result_plan == 'invalid':
                        slots[key] = None
                        bucket = _month_trigger(day, trigger)
                        if bucket is not None and cfg == 'primary':
                            bucket['path_unavailable'] += 1
                    else:
                        slots[key] = pos
            # At this point active positions from previous days have a plan
            # for today; events below consult block_until.
            touched_today: list[float] = []
            day_start_abs = day_start_abs
            any_valid5 = bool(valid5.any())
            for k in range(288):
                if not any_valid5:
                    active_setups = []
                    break
                bar_abs = day.toordinal() * 288 + k
                decision_abs = day_start_abs + 5 * k + 4
                entry_boundary = day_start_abs + 5 * k + 5
                bar_valid = bool(valid5[k])
                # Touch creation.
                if (bar_valid and trend in (1, -1) and atr is not None
                        and zones and _finite(prev5[k])):
                    hits = find_touches(
                        trend, zones, touched_today, float(low5[k]),
                        float(high5[k]), float(prev5[k]), float(atr))
                    for zone_name, zone_price in hits:
                        touched_today.append(zone_price)
                        data_cov = _month_data(day)
                        data_cov['zones_touched'] += 1
                        data_cov['setups'] += 1
                        prior_delta = cur_prior[k] \
                            if _finite(cur_prior[k]) else None
                        active_setups.append({
                            'side': trend,
                            'zone_type': zone_name,
                            'zone': float(zone_price),
                            'atr': float(atr),
                            'touch_bar_abs': int(bar_abs),
                            'touch_abs': int(day_start_abs + 5 * k),
                            'prior_delta_2h': prior_delta,
                            'min_low': float(low5[k]),
                            'max_high': float(high5[k]),
                            'broke': False,
                            'triggered': set(),
                        })
                events: list[dict] = []
                if bar_valid:
                    kept: list[dict] = []
                    close_val = float(close5[k])
                    low_val = float(low5[k])
                    high_val = float(high5[k])
                    for setup in active_setups:
                        age = int(bar_abs - setup['touch_bar_abs'])
                        if age >= 48:
                            continue
                        side = int(setup['side'])
                        zone = float(setup['zone'])
                        atr_s = float(setup['atr'])
                        # Death rule strict beyond zone -/+ 0.25 ATR.
                        dead = (side == 1 and close_val < zone - DEATH_ATR * atr_s) \
                            or (side == -1 and close_val > zone + DEATH_ATR * atr_s)
                        if dead:
                            continue
                        setup['min_low'] = min(float(setup['min_low']), low_val)
                        setup['max_high'] = max(float(setup['max_high']), high_val)
                        base_level = (min(float(setup['min_low']), zone)
                                      if side == 1 else
                                      max(float(setup['max_high']), zone))
                        ratio15 = float(cur_d15[k]) \
                            if _finite(cur_d15[k]) else None
                        large60 = float(cur_l60[k]) \
                            if _finite(cur_l60[k]) else None
                        small60 = float(cur_s60[k]) \
                            if _finite(cur_s60[k]) else None
                        low15k = float(low15[k]) if _finite(low15[k]) else None
                        high15k = float(high15[k]) if _finite(high15[k]) else None
                        values = {
                            'bar_close': close_val,
                            'prev_5m_close': float(prev5[k])
                            if _finite(prev5[k]) else None,
                            'delta_ratio_15m': ratio15,
                            'p10_15m': p10, 'p90_15m': p90,
                            'prior_delta_2h': setup['prior_delta_2h'],
                            'large_ratio_60m': large60,
                            'small_ratio_60m': small60,
                            'p20_60m': p20, 'p80_60m': p80,
                            'low_15m': low15k, 'high_15m': high15k,
                        }
                        for trigger in TRIGGERS:
                            if trigger not in evaluated_set:
                                continue
                            if trigger in setup['triggered']:
                                continue
                            if trigger == 'G0':
                                if age != 0:
                                    continue
                                fired = trigger_g0(side, close_val, zone,
                                                   atr_s)
                            elif trigger == 'G1':
                                fired = (ratio15 is not None
                                         and p10 is not None and p90 is not None
                                         and low15k is not None
                                         and high15k is not None
                                         and trigger_g1(
                                             side, close_val, zone, ratio15,
                                             p10, p90, low15k, high15k))
                            elif trigger == 'G2':
                                fired = (ratio15 is not None
                                         and setup['prior_delta_2h'] is not None
                                         and p10 is not None and p90 is not None
                                         and trigger_g2(
                                             side, close_val, zone,
                                             setup['prior_delta_2h'], ratio15,
                                             p10, p90))
                            elif trigger == 'G3':
                                fired = (large60 is not None
                                         and small60 is not None
                                         and p20 is not None and p80 is not None
                                         and trigger_g3(
                                             side, close_val, zone, large60,
                                             small60, p20, p80))
                            else:
                                fired = (ratio15 is not None
                                         and trigger_g4(
                                             side, close_val, zone,
                                             bool(setup['broke']), ratio15))
                            if fired:
                                setup['triggered'].add(trigger)
                                events.append({
                                    'trigger': trigger,
                                    'side': side, 'zone_type': setup['zone_type'],
                                    'zone': zone, 'atr': atr_s,
                                    'touch_abs': setup['touch_abs'],
                                    'touch_bar_abs': setup['touch_bar_abs'],
                                    'base_level': base_level,
                                    'age': age,
                                    'decision_abs': decision_abs,
                                    'bar_abs': bar_abs,
                                    'values': dict(values),
                                    'configs': [cfg for cfg in CONFIGS
                                                if not (cfg == 'window_2h'
                                                        and age >= 24)],
                                })
                        if side == 1 and close_val < zone:
                            setup['broke'] = True
                        elif side == -1 and close_val > zone:
                            setup['broke'] = True
                        if len(setup['triggered']) >= len(
                                [t for t in TRIGGERS if t in evaluated_set]):
                            continue
                        kept.append(setup)
                    active_setups = kept
                else:
                    # Invalid 5m bar kills all live setups (fail closed).
                    active_setups = []
                # Apply events to configs.
                for event in events:
                    trigger = event['trigger']
                    bucket_signal = _month_trigger(day, trigger)
                    if bucket_signal is not None:
                        bucket_signal['signals'] += 1
                    side = int(event['side'])
                    for cfg in event['configs']:
                        key = (cfg, trigger)
                        pos = slots[key]
                        if pos is not None:
                            if (pos.get('planned')
                                    and entry_boundary > int(pos.get('block_until', -1))):
                                slots[key] = None
                            else:
                                continue
                        spec = CONFIG_SPECS[cfg]
                        stop_price = stop_level(
                            side, event['base_level'], event['base_level'],
                            event['zone'], event['atr'],
                            spec['stop_buffer_atr'])
                        if stop_price is None:
                            continue
                        entry_abs = entry_boundary
                        if entry_abs > stage_last_minute_abs:
                            continue
                        new_pos = {
                            'config': cfg, 'trigger': trigger,
                            'side': side, 'zone_type': event['zone_type'],
                            'zone_price': event['zone'],
                            'atr': event['atr'],
                            'stop_price': stop_price,
                            'hold_minutes': spec['hold_minutes'],
                            'touch_abs': event['touch_abs'],
                            'trigger_bar_abs': event['bar_abs'],
                            'decision_abs': event['decision_abs'],
                            'trigger_values': event['values'],
                            'entry_abs': entry_abs,
                            'mfe_price': 0.0, 'mae_price': 0.0,
                            'planned': False, 'block_until': None,
                            'finalized': False,
                        }
                        if entry_abs < day_end_boundary:
                            entry_rel = entry_abs - day_start_abs
                            if not bool(valid_min[entry_rel]):
                                bucket = _month_trigger(day, trigger)
                                if bucket is not None and cfg == 'primary':
                                    bucket['skipped_entry_unavailable'] += 1
                                continue
                            entry_price = float(bars[entry_rel, 0])
                            dist_atr = stop_distance_atr(
                                side, entry_price, stop_price, float(event['atr']))
                            if not stop_distance_allowed(dist_atr):
                                bucket = _month_trigger(day, trigger)
                                if bucket is not None and cfg == 'primary':
                                    bucket['skipped_stop_distance'] += 1
                                continue
                            new_pos['entry_price'] = entry_price
                            new_pos['stop_distance_atr'] = float(dist_atr)
                            plan = _plan_position_day(
                                new_pos, day_start_abs, bars, valid_min,
                                entry_rel)
                            if plan == 'invalid':
                                bucket = _month_trigger(day, trigger)
                                if bucket is not None and cfg == 'primary':
                                    bucket['path_unavailable'] += 1
                                continue
                            slots[key] = new_pos
                        else:
                            if entry_abs > stage_last_minute_abs:
                                continue
                            new_pos['pending'] = True
                            new_pos['entry_price'] = None
                            new_pos['stop_distance_atr'] = None
                            slots[key] = new_pos
                # End of bar loop: clear slots whose position closed today
                # after each bar if planned and current boundary passed.
            # End of day: clear positions that exited today.
            for cfg in CONFIGS:
                for trigger in evaluated_triggers:
                    key = (cfg, trigger)
                    pos = slots[key]
                    if pos is not None and pos.get('planned'):
                        slots[key] = None
        # ---- end-of-day state updates
        daily_records[day] = {
            'ok': klines_ok, 'high': day_high, 'low': day_low,
            'close': day_close, 'footprint_present': fp_present,
            'bucket_volumes': fpday.bucket_volumes if fp_present else None,
        }
        old = day - timedelta(days=50)
        for stale in [d for d in daily_records if d < old]:
            daily_records.pop(stale, None)
        feat_history.append((cur_d15, cur_l60, cur_s60))
        prev_fp_obj = fpday
        prev_bars = bars.copy()
        prev_min_valid = valid_min.copy()
        prev_5m_close = close5.copy()
        day += timedelta(days=1)

    # ---- collect stats, neighbours, nulls and gates
    years = list(range(stage_first.year, stage_last.year + 1))
    business_years = STAGE_YEARS.get(stage, tuple(years))
    if stage == 'discovery' and (config.stage_first or config.stage_last):
        business_years = tuple(years)
    if stage == 'confirmation' and (config.stage_first or config.stage_last):
        business_years = tuple(years)
    # Pools and funding prefix for matched null.
    pools = build_null_pools(stage_dates, stage_trends, stage_atrs,
                             stage_opens, stage_valid)
    fund_prefix_rate, fund_prefix_missing = _build_funding_prefix(
        stage_start_abs, n_stage_minutes, rates)
    need_null_tables = any(
        trades_by_config[('primary', t)] for t in evaluated_triggers)
    null_tables = (_build_null_tables(stage_lows, stage_highs, stage_valid)
                   if need_null_tables else None)
    trigger_stats: dict[str, dict] = {}
    trigger_trades_primary: dict[str, list[dict]] = {}
    null_by_trigger: dict[str, dict] = {}
    uplift_by_trigger: dict[str, dict] = {}
    neighbours_rows: list[dict] = []
    null_rows: list[dict] = []
    per_year_rows: list[dict] = []
    trades_rows: list[dict] = []
    breakdowns: dict[str, dict] = {}
    positive_neighbours: dict[str, int] = {}
    # Build G0 primary list first for uplift.
    for trigger in evaluated_triggers:
        primary_trades = list(trades_by_config[('primary', trigger)])
        trigger_trades_primary[trigger] = primary_trades
        stats = _summarize_trades(primary_trades, stage_first, stage_last,
                                  years, draws=config.bootstrap_draws,
                                  seed=config.seed)
        # Matched null.
        seed_null = int(config.seed) + 101 + TRIGGERS.index(trigger) * 17
        matched = _run_matched_null(
            primary_trades, pools, stage_opens, stage_lows, stage_highs,
            stage_closes, stage_valid, fund_prefix_rate, fund_prefix_missing,
            draws=config.null_draws, seed=seed_null,
            cost_bps=config.cost_bps, null_tables=null_tables)
        null_by_trigger[trigger] = matched
        stats['mde_bps'] = matched.get('mde_bps')
        stats['mde_bps_1_25pct'] = matched.get('mde_bps_1_25pct')
        trigger_stats[trigger] = stats
        # Neighbours.
        positive_count = 0
        for variant in NEIGHBOUR_VARIANTS:
            vtrades = trades_by_config[(variant, trigger)]
            vstats = _summarize_trades(vtrades, stage_first, stage_last,
                                       years)
            positive = _positive(vstats.get('net_mean_bps'))
            if positive:
                positive_count += 1
            neighbours_rows.append({
                'stage': stage, 'trigger': trigger,
                'name': TRIGGER_NAMES[trigger], 'variant': variant,
                'description': CONFIG_SPECS[variant]['description'],
                'scored_trades': vstats.get('scored_trades', 0),
                'net_mean_bps': vstats.get('net_mean_bps'),
                'win_rate': vstats.get('win_rate'),
                'positive': bool(positive),
            })
        positive_neighbours[trigger] = positive_count
        # Null CSV matched row (uplift row added later).
        null_rows.append({
            'stage': stage, 'trigger': trigger,
            'name': TRIGGER_NAMES[trigger],
            'statistic': 'matched_null_mean_net_bps',
            'observed': matched.get('observed_bps'),
            'null_mean': matched.get('null_mean_bps'),
            'null_sd': matched.get('null_std_bps'),
            'null_p05': matched.get('null_p05_bps'),
            'null_p95': matched.get('null_p95_bps'),
            'null_max': matched.get('null_max_bps'),
            'exceedances': matched.get('exceedances'),
            'valid_draws': matched.get('valid_draws'),
            'draws': matched.get('draws'), 'seed': matched.get('seed'),
            'p_value': matched.get('p_value'),
            'mde_bps': matched.get('mde_bps'),
            'mde_bps_1_25pct': matched.get('mde_bps_1_25pct'),
            'bootstrap_ci_low': None, 'bootstrap_ci_high': None,
        })
        # Per-year rows for every stage year.
        for year in business_years:
            subset = [t for t in primary_trades
                      if _trade_year(t) == int(year)]
            ystats = _summarize_trades(subset, stage_first, stage_last,
                                       [year])
            per_year_rows.append({
                'stage': stage, 'trigger': trigger,
                'name': TRIGGER_NAMES[trigger], 'year': int(year),
                'scored_trades': ystats.get('scored_trades', 0),
                'long_trades': ystats.get('long_trades'),
                'short_trades': ystats.get('short_trades'),
                'win_rate': ystats.get('win_rate'),
                'avg_win_bps': ystats.get('avg_win_bps'),
                'avg_loss_bps': ystats.get('avg_loss_bps'),
                'payoff': ystats.get('payoff'),
                'profit_factor': ystats.get('profit_factor'),
                'gross_mean_bps': ystats.get('gross_mean_bps'),
                'net_mean_bps': ystats.get('net_mean_bps'),
                'net_median_bps': ystats.get('net_median_bps'),
                'net_8bps_mean_bps': ystats.get('net_8bps_mean_bps'),
                'net_20bps_mean_bps': ystats.get('net_20bps_mean_bps'),
                'avg_r': ystats.get('avg_r'),
                'stop_rate': ystats.get('stop_rate'),
                'median_hours_held': ystats.get('median_hours_held'),
                'mfe_atr_mean': ystats.get('mfe_atr_mean'),
                'mae_atr_mean': ystats.get('mae_atr_mean'),
                'worst_bps': ystats.get('worst_bps'),
                'max_drawdown_bps': ystats.get('max_drawdown_bps'),
                'annualized_return': ystats.get('annualized_return'),
                'funding_known': ystats.get('funding_known'),
                'funding_unknown': ystats.get('funding_unknown'),
            })
        # Descriptive breakdown by zone type and direction.
        by_zone = {}
        for zone_name in sorted({t['zone_type'] for t in primary_trades}):
            subset = [t for t in primary_trades if t['zone_type'] == zone_name]
            zstats = _summarize_trades(subset, stage_first, stage_last, years)
            by_zone[zone_name] = {
                'scored_trades': zstats.get('scored_trades'),
                'net_mean_bps': zstats.get('net_mean_bps'),
                'win_rate': zstats.get('win_rate'),
            }
        by_direction = {}
        for side, label in ((1, 'long'), (-1, 'short')):
            subset = [t for t in primary_trades if int(t['side']) == side]
            dstats = _summarize_trades(subset, stage_first, stage_last, years)
            by_direction[label] = {
                'scored_trades': dstats.get('scored_trades'),
                'net_mean_bps': dstats.get('net_mean_bps'),
                'win_rate': dstats.get('win_rate'),
            }
        breakdowns[trigger] = {'by_zone': by_zone,
                               'by_direction': by_direction}
        trades_rows.extend(sorted(primary_trades, key=lambda t: (
            TRIGGERS.index(t['trigger']),
            int(t['decision_abs']), int(t['entry_abs']))))
    null_tables = None
    # Uplift over G0 for G1..G4 (computed after all primaries exist).
    g0_primary = trigger_trades_primary.get('G0', [])
    for idx, trigger in enumerate(t for t in evaluated_triggers if t != 'G0'):
        seed_boot = int(config.seed) + 1000 + TRIGGERS.index(trigger) * 19
        uplift = _bootstrap_uplift(
            trigger_trades_primary.get(trigger, []), g0_primary,
            stage_first, stage_last, draws=config.bootstrap_draws,
            seed=seed_boot)
        uplift_by_trigger[trigger] = uplift
        null_rows.append({
            'stage': stage, 'trigger': trigger,
            'name': TRIGGER_NAMES[trigger],
            'statistic': 'uplift_over_G0_bootstrap_mean_net_bps',
            'observed': uplift.get('observed_diff_bps'),
            'null_mean': uplift.get('draw_mean'),
            'null_sd': uplift.get('draw_std'),
            'null_p05': None, 'null_p95': None, 'null_max': None,
            'exceedances': None,
            'valid_draws': uplift.get('valid_draws'),
            'draws': uplift.get('draws'), 'seed': uplift.get('seed'),
            'p_value': uplift.get('p_value'),
            'mde_bps': None,
            'mde_bps_1_25pct': None,
            'bootstrap_ci_low': uplift.get('ci_low'),
            'bootstrap_ci_high': uplift.get('ci_high'),
        })
    if stage == 'discovery':
        triggers_payload: dict[str, dict] = {}
        survivors: list[str] = []
        for trigger in evaluated_triggers:
            stats = trigger_stats[trigger]
            matched = null_by_trigger[trigger]
            gates_result = evaluate_discovery_gates(
                trigger, stats, matched.get('p_value'),
                positive_neighbours.get(trigger, 0),
                int(stats.get('positive_years', 0)))
            entry = {
                'name': TRIGGER_NAMES[trigger],
                'gated': trigger != 'G0',
                'stats': stats,
                'matched_null': matched,
                'uplift': uplift_by_trigger.get(trigger),
                'positive_neighbours': positive_neighbours.get(trigger, 0),
                'positive_years': int(stats.get('positive_years', 0)),
                'breakdowns': breakdowns.get(trigger),
                'gates': gates_result['gates'],
                'label': gates_result['label'],
                'survivor': bool(gates_result['survivor']),
            }
            if trigger == 'G0':
                entry['label'] = 'zone and trend only'
            triggers_payload[trigger] = entry
            if trigger != 'G0' and gates_result['survivor']:
                survivors.append(trigger)
        survivors = [t for t in ('G1', 'G2', 'G3', 'G4') if t in survivors]
        gates_payload = {
            'schema_version': 1, 'stage': stage,
            'fingerprints': {**fingerprints,
                             'input_cutoff': effective_cutoff.isoformat()},
            'config': _config_payload(config, stage_first, stage_last),
            'triggers': triggers_payload,
            'survivors': survivors,
            'disclosure': (
                'Confirmation is not pristine: BTC prices of both stages '
                '(2020-2026) were used by many earlier studies; only this '
                'zone/order-flow study is new. Discovery outcomes do not read '
                'klines or footprint after the discovery cutoff. This is '
                'research-only, not execution evidence, strategy approval or '
                'promotion evidence.'
            ),
        }
    else:
        records: dict[str, dict] = {}
        for trigger in survivors_from_discovery:
            stats = trigger_stats[trigger]
            records[trigger] = {
                'stats': stats,
                'null_p': null_by_trigger[trigger].get('p_value'),
                'uplift_p': (uplift_by_trigger.get(trigger) or {}).get('p_value'),
                'positive_neighbours': positive_neighbours.get(trigger, 0),
                'positive_years': int(stats.get('positive_years', 0)),
            }
        conf = evaluate_confirmation_gates(records, alpha=HOLM_ALPHA)
        triggers_payload = {}
        confirmed: list[str] = []
        for trigger in evaluated_triggers:
            if trigger == 'G0':
                triggers_payload[trigger] = {
                    'name': TRIGGER_NAMES[trigger], 'gated': False,
                    'control': True, 'stats': trigger_stats[trigger],
                    'matched_null': null_by_trigger[trigger],
                    'uplift': None,
                    'positive_neighbours': positive_neighbours.get(trigger, 0),
                    'positive_years': int(trigger_stats[trigger].get(
                        'positive_years', 0)),
                    'breakdowns': breakdowns.get(trigger),
                    'gates': None, 'label': 'zone and trend only (control)',
                    'verdict': 'CONTROL (not gated)',
                }
                continue
            result_idea = conf['ideas'][trigger]
            entry = {
                'name': TRIGGER_NAMES[trigger], 'gated': True,
                'stats': trigger_stats[trigger],
                'matched_null': null_by_trigger[trigger],
                'uplift': uplift_by_trigger.get(trigger),
                'positive_neighbours': positive_neighbours.get(trigger, 0),
                'positive_years': int(trigger_stats[trigger].get(
                    'positive_years', 0)),
                'breakdowns': breakdowns.get(trigger),
                'gates': result_idea['gates'],
                'verdict': result_idea['verdict'],
                'null_p_holm_reject': result_idea['null_p_holm_reject'],
                'uplift_p_holm_reject': result_idea['uplift_p_holm_reject'],
            }
            triggers_payload[trigger] = entry
            if result_idea['verdict'] == 'CONFIRMED':
                confirmed.append(trigger)
        gates_payload = {
            'schema_version': 1, 'stage': stage,
            'fingerprints': {**fingerprints,
                             'input_cutoff': DISCOVERY_CUTOFF_DATE.isoformat()},
            'config': _config_payload(config, stage_first, stage_last),
            'triggers': triggers_payload,
            'discovery_survivors': survivors_from_discovery,
            'confirmed': confirmed,
            'holm_alpha': conf['holm_alpha'],
            'holm_family_size': conf['holm_family_size'],
            'disclosure': (
                'Confirmation is not pristine: BTC prices of both stages '
                '(2020-2026) were used by many earlier studies; only this '
                'zone/order-flow study is new. Only discovery survivors were '
                'gated, once, with G0 kept as control for uplift context. '
                'Even CONFIRMED is research-only, not execution evidence, '
                'strategy approval or promotion evidence.'
            ),
        }
    # Coverage rows.
    coverage_rows: list[dict] = []
    for month in _stage_months(stage_first, stage_last):
        data_cov = monthly_data[month]
        for trigger in evaluated_triggers:
            bucket = monthly_trigger[(month, trigger)]
            coverage_rows.append({
                'stage': stage, 'month': month, 'trigger': trigger,
                'days_total': data_cov['days_total'],
                'days_klines_complete': data_cov['days_klines_complete'],
                'days_footprint_present': data_cov['days_footprint_present'],
                'days_footprint_missing': data_cov['days_footprint_missing'],
                'days_trend_up': data_cov['days_trend_up'],
                'days_trend_down': data_cov['days_trend_down'],
                'days_atr_ready': data_cov['days_atr_ready'],
                'days_day_zones_ready': data_cov['days_day_zones_ready'],
                'days_week_zones_ready': data_cov['days_week_zones_ready'],
                'zones_touched': data_cov['zones_touched'],
                'setups': data_cov['setups'],
                'signals': bucket['signals'],
                'trades_admitted': bucket['trades_admitted'],
                'trades_scored': bucket['trades_scored'],
                'skipped_stop_distance': bucket['skipped_stop_distance'],
                'skipped_entry_unavailable':
                    bucket['skipped_entry_unavailable'],
                'path_unavailable': bucket['path_unavailable'],
            })
    result = StudyResult(
        stage=stage, config=config, gates_payload=gates_payload,
        summary='', trades_rows=trades_rows, per_year_rows=per_year_rows,
        neighbours_rows=neighbours_rows, null_rows=null_rows,
        coverage_rows=coverage_rows)
    from .report import build_summary
    result.summary = build_summary(result)
    return result


def _config_payload(config: Config, stage_first: date,
                    stage_last: date) -> dict:
    return {
        'stage': config.stage,
        'stage_first': stage_first.isoformat(),
        'stage_last': stage_last.isoformat(),
        'null_draws': int(config.null_draws),
        'bootstrap_draws': int(config.bootstrap_draws),
        'seed': int(config.seed),
        'cost_bps': float(config.cost_bps),
        'report_costs': [8.0, 13.0, 20.0],
        'primary_hold_minutes': 4320,
        'neighbours': list(NEIGHBOUR_VARIANTS),
        'triggers': list(TRIGGERS),
    }
