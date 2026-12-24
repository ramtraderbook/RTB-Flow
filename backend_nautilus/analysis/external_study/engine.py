"""Research-only BTC external-feature study engine (synthetic-testable)."""
from __future__ import annotations

from collections import defaultdict, deque
from datetime import date, timedelta
import math
from pathlib import Path
from typing import Callable, Sequence

import numpy as np

from backend_nautilus.analysis.compression_study.source import (
    CompressionMarketSource,
)
from backend_nautilus.analysis.positioning_study.engine import (
    COST_BPS, HOLDS, PRIMARY_HOLD, REPORT_COSTS, STATUS_ENTRY_UNAVAILABLE,
    STATUS_PATH_UNAVAILABLE, STATUS_SCORED, STATUS_SPLIT_CENSORED,
    WINDOW_DAYS, _OutcomeTable, _finalize_outcome, _month_label,
    _positive, _stage_months, threshold_from_history,
    admit_trades, holm_reject, summarize_trades, timing_null_for_idea,
)
from backend_nautilus.analysis.positioning_study.engine import (
    _hourly_coverage_rows, _valid_bar_mask,
)
from backend_nautilus.analysis.positioning_study.inputs import (
    HOUR_MS, MINUTE_MS, MINUTES, abs_minutes_to_ms, abs_to_iso,
    load_funding_rates, load_hourly,
)
from backend_nautilus.analysis.positioning_study.models import (
    StudyPaths as PositioningStudyPaths,
)

from .features import (
    HourlyRing, q1_d_value, q1_signal, q2_signal, q2_v_value, q3_b_value,
    q3_signal, q4_g_value, q4_signal, q5_feature_at, q5_signal,
    q5_threshold_from_history,
)
from .inputs import (
    CM_FILE, COINBASE_FILE, DVOL_FILE, QQQ_FILE, STABLE_FILE,
    CmMarket, HourlyCloseRows, QqqSeries, compute_fingerprints,
    external_file, load_cm_1h, load_coinbase_1h, load_dvol_1h,
    load_qqq_1d, load_stablecoin_1d,
)
from .models import Config, StudyPaths, StudyResult

IDEAS = ('Q1', 'Q2', 'Q3', 'Q4', 'Q5')
IDEA_NAMES = {
    'Q1': 'coinbase_premium',
    'Q2': 'vol_premium_long',
    'Q3': 'basis_crowding',
    'Q4': 'stablecoin_growth',
    'Q5': 'us_equity_lead',
}
STAGES = {
    'discovery': (date(2021, 3, 1), date(2023, 12, 31)),
    'confirmation': (date(2024, 1, 1), date(2026, 12, 20)),
}
HOURS_4H = (0, 4, 8, 12, 16, 20)
SCHED_FOR_IDEA = {
    'Q1': '4h', 'Q2': '4h', 'Q3': '4h', 'Q4': 'd0', 'Q5': 'q5',
}
SLOTS_PER_DAY = {'4h': 6, 'd0': 1, 'q5': 1}
PREVIOUS_CONFIRMATION_P_VALUES = (0.07529, 0.2176, 0.08529, 0.3228)
RUNNING_IDEAS_THIS_STUDY = 5
RUNNING_IDEAS_WITH_POSITIONING_STUDY = 11
RUNNING_COUNT_CAVEAT = (
    'Earlier studies in this search screened thousands of rule variants on '
    'the same BTC prices, so nominal p-values understate the chance of a '
    'false positive.'
)
FEATURE_LEVELS = {
    'Q1': (5, 10, 15, 85, 90, 95),
    'Q2': (85, 90, 95),
    'Q3': (5, 10, 15, 85, 90, 95),
    'Q4': (10, 20, 30, 70, 80, 90),
    'Q5': (10, 20, 30, 70, 80, 90),
}
EXPECTED_FIXED = {'Q1': 1080, 'Q2': 1080, 'Q3': 1080, 'Q4': 180}
Q4_LEVELS = (10, 20, 30, 70, 80, 90)
Q5_LEVELS = (10, 20, 30, 70, 80, 90)


# ------------------------------------------------------------------ pure helpers


def _gate(status: bool, requirement: str, observed) -> dict:
    return {
        'status': 'PASS' if status else 'FAIL',
        'requirement': requirement,
        'observed': observed,
    }


def same_day_gross_bps(bars, valid_mask, day_start_abs: int,
                       entry_abs: int, exit_abs: int) -> float | None:
    rel_entry = int(entry_abs) - int(day_start_abs)
    rel_exit = int(exit_abs) - int(day_start_abs)
    if not (0 <= rel_entry < MINUTES and 0 <= rel_exit < MINUTES):
        return None
    if rel_exit < rel_entry:
        return None
    mask = np.asarray(valid_mask, dtype=bool)
    if rel_exit >= mask.size or not bool(mask[rel_entry:rel_exit + 1].all()):
        return None
    entry_price = float(bars[rel_entry, 0])
    exit_price = float(bars[rel_exit, 0])
    if not (math.isfinite(entry_price) and math.isfinite(exit_price)
            and entry_price > 0.0 and exit_price > 0.0):
        return None
    gross = (exit_price / entry_price - 1.0) * 10_000.0
    return float(gross) if math.isfinite(gross) else None


def symmetric_trimmed_mean(values: Sequence[float]) -> float | None:
    arr = np.asarray([float(v) for v in values if v is not None
                      and math.isfinite(float(v))], dtype=np.float64)
    n = int(arr.size)
    if n == 0:
        return None
    k = int(math.ceil(0.05 * n))
    if n <= 2 * k:
        return None
    ordered = np.sort(arr)
    remaining = ordered[k:n - k]
    if remaining.size == 0:
        return None
    return float(remaining.mean())


def min_quarter_removal(
        trades: Sequence[dict]) -> tuple[float | None, str | None, int, float | None]:
    """Least-favourable quarter removal: minimum remaining mean over all quarters."""
    grouped: dict[str, list[float]] = defaultdict(list)
    for trade in trades:
        value = trade.get('net_bps')
        if value is None:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(number):
            continue
        entry_abs = int(trade.get('entry_abs', 0))
        day = date.fromordinal(entry_abs // MINUTES)
        quarter = (day.month - 1) // 3 + 1
        grouped[f'{day.year}Q{quarter}'].append(number)
    if not grouped:
        return None, None, 0, None
    total_count = sum(len(vals) for vals in grouped.values())
    total_sum = float(math.fsum(value for vals in grouped.values()
                                for value in vals))
    chosen_label = None
    chosen_mean: float | None = None
    chosen_count = 0
    chosen_sum = 0.0
    for label in sorted(grouped):
        vals = grouped[label]
        quarter_sum = float(math.fsum(vals))
        remaining_count = total_count - len(vals)
        if remaining_count <= 0:
            remaining_mean = None
        else:
            remaining_mean = float(
                (total_sum - quarter_sum) / remaining_count)
        if chosen_label is None:
            chosen_label = label
            chosen_mean = remaining_mean
            chosen_count = len(vals)
            chosen_sum = quarter_sum
        elif remaining_mean is None:
            if chosen_mean is not None:
                chosen_label = label
                chosen_mean = None
                chosen_count = len(vals)
                chosen_sum = quarter_sum
        elif chosen_mean is not None and remaining_mean < chosen_mean:
            chosen_label = label
            chosen_mean = remaining_mean
            chosen_count = len(vals)
            chosen_sum = quarter_sum
    share = None
    if total_sum != 0.0 and math.isfinite(total_sum):
        candidate = chosen_sum / total_sum
        if math.isfinite(candidate):
            share = float(candidate)
    return chosen_mean, chosen_label, int(chosen_count), share


def summarize_external_trades(trades: Sequence[dict], *, draws: int = 0,
                              seed: int = 12345) -> dict:
    stats = dict(summarize_trades(trades, draws=draws, seed=seed))
    values = []
    for trade in trades:
        value = trade.get('net_bps')
        if value is None:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            values.append(number)
    removed, quarter, count, share = min_quarter_removal(trades)
    stats['symmetric_trimmed_mean_bps'] = symmetric_trimmed_mean(values)
    stats['min_quarter_removal_mean_bps'] = removed
    stats['min_quarter_removal_quarter'] = quarter
    stats['min_quarter_removal_trades'] = count
    stats['min_quarter_removal_net_share'] = share
    return stats


def net_mean_by_year(trades: Sequence[dict],
                     years: Sequence[int]) -> dict[int, float | None]:
    result: dict[int, float | None] = {}
    for year in years:
        values = []
        for trade in trades:
            value = trade.get('net_bps')
            if value is None:
                continue
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(number):
                continue
            entry_abs = int(trade.get('entry_abs', 0))
            if date.fromordinal(entry_abs // MINUTES).year == int(year):
                values.append(number)
        result[int(year)] = float(np.mean(values)) if values else None
    return result


def evaluate_discovery_gates(idea: str, stats: dict,
                             timing_p: float | None,
                             positive_neighbours: int) -> dict:
    floor = 60 if idea in ('Q4', 'Q5') else 80
    scored = stats.get('scored_trades')
    scored_int = int(scored) if scored is not None else 0
    gate_a = _gate(scored_int >= floor, f'scored trades >= {floor}',
                   {'scored_trades': scored_int})
    gate_b = _gate(_positive(stats.get('net_mean_bps')),
                   'net mean bps > 0',
                   {'net_mean_bps': stats.get('net_mean_bps')})
    p_ok = (timing_p is not None and math.isfinite(float(timing_p))
            and float(timing_p) <= 0.05)
    gate_c = _gate(p_ok, 'timing-null p <= 0.05',
                   {'timing_null_p': timing_p})
    gate_d = _gate(int(positive_neighbours) >= 3,
                   '>= 3 of 4 neighbours positive',
                   {'positive_neighbours': int(positive_neighbours)})
    gate_e = _gate(_positive(stats.get('min_quarter_removal_mean_bps')),
                   'minimum net mean after removing each calendar quarter > 0',
                   {'min_quarter_removal_mean_bps':
                    stats.get('min_quarter_removal_mean_bps'),
                    'min_quarter_removal_quarter':
                    stats.get('min_quarter_removal_quarter'),
                    'min_quarter_removal_trades':
                    stats.get('min_quarter_removal_trades'),
                    'min_quarter_removal_net_share':
                    stats.get('min_quarter_removal_net_share')})
    gates = {'a': gate_a, 'b': gate_b, 'c': gate_c,
             'd': gate_d, 'e': gate_e}
    survivor = all(g['status'] == 'PASS' for g in gates.values())
    only_a_fails = (gate_a['status'] == 'FAIL'
                    and all(gates[k]['status'] == 'PASS'
                            for k in ('b', 'c', 'd', 'e')))
    if survivor:
        label = 'SURVIVOR'
    elif only_a_fails:
        label = 'INSUFFICIENT DATA'
    else:
        label = 'NOT SURVIVOR'
    return {'gates': gates, 'survivor': bool(survivor), 'label': label}


def recompute_discovery_survivors(payload: dict) -> list[str]:
    if not isinstance(payload, dict) or payload.get('stage') != 'discovery':
        raise ValueError('discovery gates.json is not a discovery report')
    ideas = payload.get('ideas')
    if not isinstance(ideas, dict):
        raise ValueError('discovery gates missing ideas object')

    def gate_passed(gate) -> bool:
        if isinstance(gate, bool):
            return gate
        if not isinstance(gate, dict):
            raise ValueError('discovery gate entry is not an object')
        status = gate.get('status')
        if isinstance(status, bool):
            return status
        if isinstance(status, str) and status in ('PASS', 'FAIL'):
            return status == 'PASS'
        raise ValueError('discovery gate has invalid stored status/boolean')

    ordered_keys = [idea for idea in IDEAS if idea in ideas] + sorted(
        key for key in ideas if key not in IDEAS)
    computed: list[str] = []
    for idea in ordered_keys:
        item = ideas[idea]
        if not isinstance(item, dict):
            raise ValueError(f'discovery idea {idea} is not an object')
        gates = item.get('gates')
        if not isinstance(gates, dict):
            raise ValueError(f'discovery idea {idea} is missing gates')
        passed = True
        for key in ('a', 'b', 'c', 'd', 'e'):
            if key not in gates:
                raise ValueError(f'discovery idea {idea} gate {key} missing')
            if not gate_passed(gates[key]):
                passed = False
        if 'survivor' in item and bool(item['survivor']) != passed:
            raise ValueError(
                f'discovery idea {idea} stored survivor boolean disagrees '
                'with its gates')
        if passed:
            computed.append(idea)
    stored = payload.get('survivors')
    if not isinstance(stored, list) or any(
            not isinstance(value, str) for value in stored):
        raise ValueError('discovery survivors must be a list of idea ids')
    if len(set(stored)) != len(stored):
        raise ValueError('discovery survivors contains duplicates')
    if stored != computed:
        raise ValueError(
            'confirmation refused: discovery survivor list disagrees with '
            'stored gates')
    return computed


def evaluate_confirmation_gates(records: dict[str, dict],
                                alpha: float = 0.05) -> dict:
    idea_keys = [idea for idea in IDEAS if idea in records] + sorted(
        key for key in records if key not in IDEAS)
    pvals: list[float | None] = list(PREVIOUS_CONFIRMATION_P_VALUES)
    for idea in idea_keys:
        pvals.append(records[idea].get('timing_p'))
        pvals.append(records[idea].get('bootstrap_p'))
    rejected = holm_reject(pvals, alpha=alpha)
    out_ideas: dict[str, dict] = {}
    cursor = len(PREVIOUS_CONFIRMATION_P_VALUES)
    for idea in idea_keys:
        record = records[idea]
        stats = record.get('stats', {})
        timing_p = record.get('timing_p')
        bootstrap_p = record.get('bootstrap_p')
        timing_rej = rejected[cursor] if cursor < len(rejected) else False
        boot_rej = rejected[cursor + 1] if cursor + 1 < len(rejected) else False
        cursor += 2
        scored = stats.get('scored_trades')
        scored_int = int(scored) if scored is not None else 0
        gate_a = _gate(scored_int >= 60, 'scored trades >= 60',
                       {'scored_trades': scored_int})
        gate_b = _gate(_positive(stats.get('net_mean_bps')),
                       'net mean bps > 0',
                       {'net_mean_bps': stats.get('net_mean_bps')})
        gate_c = _gate(
            bool(timing_rej and boot_rej),
            'Holm-adjusted timing-null p and bootstrap p both <= 0.05',
            {'timing_p': timing_p, 'bootstrap_p': bootstrap_p,
             'timing_p_holm_reject': bool(timing_rej),
             'bootstrap_p_holm_reject': bool(boot_rej)})
        gate_d = _gate(_positive(stats.get('min_quarter_removal_mean_bps')),
                       'minimum net mean after removing each calendar quarter > 0',
                       {'min_quarter_removal_mean_bps':
                        stats.get('min_quarter_removal_mean_bps'),
                        'min_quarter_removal_quarter':
                        stats.get('min_quarter_removal_quarter'),
                        'min_quarter_removal_trades':
                        stats.get('min_quarter_removal_trades'),
                        'min_quarter_removal_net_share':
                        stats.get('min_quarter_removal_net_share')})
        gate_e = _gate(int(record.get('positive_neighbours', 0)) >= 3,
                       '>= 3 of 4 neighbours positive',
                       {'positive_neighbours':
                        int(record.get('positive_neighbours', 0))})
        gate_f = _gate(int(record.get('positive_years', 0)) >= 2,
                       'net mean > 0 in at least 2 of 3 years',
                       {'positive_years': int(record.get('positive_years', 0))})
        gates = {'a': gate_a, 'b': gate_b, 'c': gate_c, 'd': gate_d,
                 'e': gate_e, 'f': gate_f}
        verdict = ('CONFIRMED' if all(g['status'] == 'PASS'
                                      for g in gates.values())
                   else 'NOT CONFIRMED')
        out_ideas[idea] = {
            'gates': gates,
            'verdict': verdict,
            'timing_p': timing_p,
            'bootstrap_p': bootstrap_p,
            'timing_p_holm_reject': bool(timing_rej),
            'bootstrap_p_holm_reject': bool(boot_rej),
        }
    return {
        'ideas': out_ideas,
        'holm_alpha': float(alpha),
        'holm_family_size': len(pvals),
        'previous_confirmation_p_values': list(
            PREVIOUS_CONFIRMATION_P_VALUES),
    }


# ------------------------------------------------------------------ report row helpers


def _trade_row(trade: dict, stage: str, idea: str) -> dict:
    return {
        'stage': stage,
        'row_kind': 'trade',
        'idea': idea,
        'name': IDEA_NAMES[idea],
        'side': int(trade['side']),
        'decision_time': abs_to_iso(int(trade['decision_abs'])),
        'entry_time': abs_to_iso(int(trade['entry_abs'])),
        'exit_time': abs_to_iso(int(trade['exit_abs'])),
        'decision_abs': int(trade['decision_abs']),
        'entry_abs': int(trade['entry_abs']),
        'exit_abs': int(trade['exit_abs']),
        'status': trade['status'],
        'entry_price': trade.get('entry_price'),
        'exit_price': trade.get('exit_price'),
        'exposure': None,
        'gross_bps': trade.get('gross_bps'),
        'cost_bps': COST_BPS if trade.get('gross_bps') is not None else None,
        'funding_known': bool(trade.get('funding_known')),
        'funding_bps': trade.get('funding_bps'),
        'net_bps': trade.get('net_bps'),
        'net_11bps': trade.get('net_11bps'),
        'net_20bps': trade.get('net_20bps'),
        'gross_return': None,
        'cost_return': None,
        'funding_return': None,
        'net_return': None,
        'timing_excess': None,
    }


def _null_row(stage: str, idea: str, timing: dict, stats: dict) -> dict:
    return {
        'stage': stage,
        'idea': idea,
        'name': IDEA_NAMES[idea],
        'statistic': 'mean_net_bps',
        'observed': timing.get('observed_bps'),
        'observed_unit': 'bps',
        'null_mean': timing.get('null_mean_bps'),
        'null_sd': timing.get('null_std_bps'),
        'null_p05': timing.get('null_p05_bps'),
        'null_p95': timing.get('null_p95_bps'),
        'null_max': timing.get('null_max_bps'),
        'exceedances': timing.get('exceedances'),
        'valid_draws': timing.get('valid_draws'),
        'draws': timing.get('draws'),
        'seed': timing.get('seed'),
        'p_value': timing.get('p_value'),
        'mde_bps': timing.get('mde_bps'),
        'bootstrap_ci_low': stats.get('bootstrap_ci_low_bps'),
        'bootstrap_ci_high': stats.get('bootstrap_ci_high_bps'),
        'bootstrap_p': stats.get('bootstrap_p'),
    }


def _per_year_holder(idea: str, stage: str, stats: dict, year: int) -> dict:
    return {
        'stage': stage,
        'idea': idea,
        'name': IDEA_NAMES[idea],
        'year': int(year),
        'scored_trades': stats.get('scored_trades', 0),
        'long_trades': stats.get('long_trades'),
        'short_trades': stats.get('short_trades'),
        'gross_mean_bps': stats.get('gross_mean_bps'),
        'funding_mean_bps': stats.get('funding_mean_bps'),
        'net_mean_bps': stats.get('net_mean_bps'),
        'net_median_bps': stats.get('net_median_bps'),
        'net_11bps_mean_bps': stats.get('net_11bps_mean_bps'),
        'net_20bps_mean_bps': stats.get('net_20bps_mean_bps'),
        'win_rate': stats.get('win_rate'),
        'profit_factor': stats.get('profit_factor'),
        'worst_bps': stats.get('worst_bps'),
        'max_drawdown_bps': stats.get('max_drawdown_bps'),
        'annualized_return': stats.get('annualized_return'),
        'sharpe': stats.get('sharpe'),
        'max_drawdown': stats.get('max_drawdown'),
        'time_in_market': stats.get('time_in_market'),
        'turnover': stats.get('turnover'),
        'timing_excess_mean_bps': stats.get('timing_excess_mean_bps'),
    }


def _empty_coverage() -> dict:
    return {
        'decision_slots': 0, 'feature_available': 0,
        'threshold_ready': 0, 'signals': 0, 'trades_scored': 0,
    }


def _coverage_inc(coverage: dict, idea: str, month: str,
                  field: str, amount: int = 1) -> None:
    key = (idea, month)
    bucket = coverage.get(key)
    if bucket is None:
        bucket = _empty_coverage()
        coverage[key] = bucket
    bucket[field] += int(amount)


def _build_4h_slots(stage_first: date, stage_last: date) -> np.ndarray:
    days = (stage_last - stage_first).days + 1
    arr = np.empty(days * 6, dtype=np.int64)
    idx = 0
    day = stage_first
    while day <= stage_last:
        base = day.toordinal() * MINUTES
        for hour in HOURS_4H:
            arr[idx] = base + hour * 60
            idx += 1
        day += timedelta(days=1)
    return arr


def _stage_days(stage_first: date, stage_last: date) -> list[date]:
    days = []
    day = stage_first
    while day <= stage_last:
        days.append(day)
        day += timedelta(days=1)
    return days


# ------------------------------------------------------------------ engine


def run_study(paths: StudyPaths, config: Config, *,
              discovery_payload: dict | None = None,
              repo_root: Path | None = None,
              safety_check: Callable[[], None] = lambda: None) -> StudyResult:
    if config.stage not in STAGES:
        raise ValueError(f'unsupported stage: {config.stage}')
    stage = config.stage
    stage_first, stage_last = STAGES[stage]
    if config.bootstrap_draws < 1 or config.timing_null_draws < 1:
        raise ValueError('draws must be positive integers')
    if config.seed < 0:
        raise ValueError('seed must be >= 0')
    if not math.isfinite(config.cost_bps) or config.cost_bps < 0:
        raise ValueError('cost_bps must be finite and non-negative')
    repo = repo_root or Path(__file__).resolve().parents[3]
    survivors_from_discovery: list[str] = []
    if stage == 'confirmation':
        if discovery_payload is None or not isinstance(discovery_payload, dict):
            raise ValueError('confirmation requires --discovery-dir')
        survivors = recompute_discovery_survivors(discovery_payload)
        if not survivors:
            raise ValueError('no discovery survivor; confirmation is not run')
        for idea in survivors:
            if idea not in IDEAS:
                raise ValueError(f'unknown survivor in discovery gates: {idea!r}')
        recorded = discovery_payload.get('fingerprints')
        if not isinstance(recorded, dict):
            raise ValueError('discovery gates missing fingerprints')
    fingerprints = compute_fingerprints(paths, config, repo)
    evaluated_ideas = list(IDEAS)
    if stage == 'confirmation':
        for key in ('config_sha256', 'code_sha256', 'input_sha256'):
            if recorded.get(key) != fingerprints.get(key):
                raise ValueError(
                    f'confirmation refused: {key} differs from discovery')
        evaluated_ideas = [idea for idea in IDEAS
                           if idea in set(survivors)]
        survivors_from_discovery = list(evaluated_ideas)

    stage_days = (stage_last - stage_first).days + 1
    stage_end_abs = (stage_last.toordinal() + 1) * MINUTES
    cutoff_ms = abs_minutes_to_ms(stage_end_abs)
    sources = CompressionMarketSource(paths.data_dir, paths.extra_klines_dir)
    rates = load_funding_rates(paths.funding_file, cutoff_ms)
    spot_series = load_hourly(paths.spot_1h_file, '--spot-1h-file', cutoff_ms)
    spot_rows = {
        int(spot_series.open_time_ms[i]): (
            float(spot_series.close[i])
            if bool(spot_series.valid[i])
            and math.isfinite(float(spot_series.close[i]))
            and float(spot_series.close[i]) > 0.0 else None)
        for i in range(spot_series.open_time_ms.size)
    }
    spot_map = HourlyCloseRows(spot_rows)

    evaluated_set = set(evaluated_ideas)
    coinbase_map = (load_coinbase_1h(
        external_file(paths, COINBASE_FILE), cutoff_ms)
        if 'Q1' in evaluated_set else None)
    dvol_map = (load_dvol_1h(
        external_file(paths, DVOL_FILE), cutoff_ms)
        if 'Q2' in evaluated_set else None)
    cm_market = (load_cm_1h(
        external_file(paths, CM_FILE), cutoff_ms)
        if 'Q3' in evaluated_set else None)
    stable_map = (load_stablecoin_1d(
        external_file(paths, STABLE_FILE), cutoff_ms)
        if 'Q4' in evaluated_set else None)
    qqq_series = (load_qqq_1d(
        external_file(paths, QQQ_FILE), cutoff_ms)
        if 'Q5' in evaluated_set else None)

    need_4h = any(idea in evaluated_set for idea in ('Q1', 'Q2', 'Q3'))
    need_d0 = 'Q4' in evaluated_set
    need_q5 = 'Q5' in evaluated_set

    q5_dates: list[date] = []
    if need_q5:
        assert qqq_series is not None
        for session in qqq_series.sessions:
            if stage_first <= session.date <= stage_last:
                T_ms = abs_minutes_to_ms(
                    session.date.toordinal() * MINUTES + 22 * 60)
                if int(session.close_ms) <= T_ms:
                    q5_dates.append(session.date)
    q5_date_to_index = {d: i for i, d in enumerate(q5_dates)}

    slot_times: dict[str, np.ndarray] = {}
    if need_4h:
        slot_times['4h'] = _build_4h_slots(stage_first, stage_last)
    if need_d0:
        slot_times['d0'] = np.array(
            [day.toordinal() * MINUTES for day in
             _stage_days(stage_first, stage_last)], dtype=np.int64)
    if need_q5:
        slot_times['q5'] = np.array(
            [d.toordinal() * MINUTES + 22 * 60 for d in q5_dates],
            dtype=np.int64)
        slot_times['q5cal'] = np.array(
            [day.toordinal() * MINUTES + 22 * 60 for day in
             _stage_days(stage_first, stage_last)], dtype=np.int64)

    signals_primary: dict[str, np.ndarray] = {}
    signals_loose: dict[str, np.ndarray] = {}
    signals_tight: dict[str, np.ndarray] = {}
    for idea in evaluated_ideas:
        sched = SCHED_FOR_IDEA[idea]
        n_slots = int(slot_times[sched].size)
        signals_primary[idea] = np.zeros(n_slots, dtype=np.int8)
        signals_loose[idea] = np.zeros(n_slots, dtype=np.int8)
        signals_tight[idea] = np.zeros(n_slots, dtype=np.int8)
    signals_q5_cal = (
        np.zeros(stage_days, dtype=np.int8) if need_q5 else None)

    outcome_tables: dict[tuple[str, int], _OutcomeTable] = {}
    if need_4h:
        for hold in HOLDS:
            outcome_tables[('4h', hold)] = _OutcomeTable.create(
                int(slot_times['4h'].size))
    if need_d0:
        for hold in HOLDS:
            outcome_tables[('d0', hold)] = _OutcomeTable.create(stage_days)
    if need_q5:
        for hold in HOLDS:
            outcome_tables[('q5', hold)] = _OutcomeTable.create(
                int(slot_times['q5'].size))
        outcome_tables[('q5cal', PRIMARY_HOLD)] = _OutcomeTable.create(
            stage_days)

    histories = {idea: deque() for idea in evaluated_ideas}
    coverage: dict[tuple[str, str], dict] = {}
    stage_months = _stage_months(stage_first, stage_last)
    for idea in evaluated_ideas:
        for month in stage_months:
            coverage[(idea, month)] = _empty_coverage()
    hourly_ring = HourlyRing() if 'Q2' in evaluated_set else None

    emit_start = stage_first - timedelta(days=WINDOW_DAYS)
    stream_start = stage_first - timedelta(days=WINDOW_DAYS + 2 + 31)
    if stream_start < date(2020, 1, 1):
        stream_start = date(2020, 1, 1)

    trades_rows: list[dict] = []
    per_year_rows: list[dict] = []
    neighbours_rows: list[dict] = []
    null_rows: list[dict] = []
    idea_stats: dict[str, dict] = {}
    idea_timing: dict[str, dict] = {}
    idea_positive_neighbours: dict[str, int] = {}
    idea_positive_years: dict[str, int] = {}

    pending_outcomes: list[dict] = []

    def create_events(sched: str, hold: int, slot: int, T_abs: int) -> None:
        table = outcome_tables[(sched, hold)]
        entry_abs = int(T_abs) + 5
        exit_abs = entry_abs + int(hold)
        if entry_abs >= stage_end_abs or exit_abs >= stage_end_abs:
            table.status[slot] = STATUS_SPLIT_CENSORED
            return
        rel_entry = entry_abs - day_start
        if not (0 <= rel_entry < MINUTES and bool(valid_mask[rel_entry])):
            table.status[slot] = STATUS_ENTRY_UNAVAILABLE
            return
        entry_price = float(bars[rel_entry, 0])
        if not (math.isfinite(entry_price) and entry_price > 0.0):
            table.status[slot] = STATUS_ENTRY_UNAVAILABLE
            return
        if exit_abs < day_end:
            gross = same_day_gross_bps(
                bars, valid_mask, day_start, entry_abs, exit_abs)
            if gross is None:
                table.status[slot] = STATUS_PATH_UNAVAILABLE
                return
            exit_price = float(bars[exit_abs - day_start, 0])
            _finalize_outcome(table, slot, gross, entry_abs, exit_abs,
                              rates, entry_price, exit_price)
        else:
            if not bool(valid_mask[rel_entry:].all()):
                table.status[slot] = STATUS_PATH_UNAVAILABLE
                return
            pending_outcomes.append({
                'sched': sched, 'hold': hold, 'slot': slot,
                'entry_abs': entry_abs, 'exit_abs': exit_abs,
                'entry_price': entry_price,
            })

    def emit_4h_idea(idea: str, value: float | None, T_abs: int,
                     slot: int, month: str) -> None:
        hist = histories[idea]
        thresholds = None
        if is_stage_day:
            thresholds = threshold_from_history(
                hist, T_abs, EXPECTED_FIXED[idea], FEATURE_LEVELS[idea])
            _coverage_inc(coverage, idea, month, 'decision_slots')
            if value is not None:
                _coverage_inc(coverage, idea, month, 'feature_available')
            if thresholds is not None:
                _coverage_inc(coverage, idea, month, 'threshold_ready')
        primary = loose = tight = 0
        if is_stage_day and thresholds is not None and value is not None:
            if idea == 'Q1':
                primary = q1_signal(value, thresholds[10], thresholds[90])
                loose = q1_signal(value, thresholds[15], thresholds[85])
                tight = q1_signal(value, thresholds[5], thresholds[95])
            elif idea == 'Q2':
                primary = q2_signal(value, thresholds[90])
                loose = q2_signal(value, thresholds[85])
                tight = q2_signal(value, thresholds[95])
            else:
                primary = q3_signal(value, thresholds[10], thresholds[90])
                loose = q3_signal(value, thresholds[15], thresholds[85])
                tight = q3_signal(value, thresholds[5], thresholds[95])
        if is_stage_day:
            signals_primary[idea][slot] = primary
            signals_loose[idea][slot] = loose
            signals_tight[idea][slot] = tight
            if primary != 0:
                _coverage_inc(coverage, idea, month, 'signals')
        if value is not None and math.isfinite(float(value)):
            hist.append((int(T_abs), float(value)))

    day = stream_start
    while day <= stage_last:
        safety_check()
        market = sources.day(day)
        bars = market.bars
        day_ord = day.toordinal()
        day_start = day_ord * MINUTES
        day_end = day_start + MINUTES
        valid_mask = _valid_bar_mask(bars)
        is_stage_day = stage_first <= day <= stage_last
        day_index = (day - stage_first).days if is_stage_day else None

        # 1) Resolve pending outcome events crossing from earlier days.
        if pending_outcomes:
            remaining: list[dict] = []
            for ev in pending_outcomes:
                table = outcome_tables[(ev['sched'], ev['hold'])]
                exit_abs = ev['exit_abs']
                end_abs = min(exit_abs, day_end - 1)
                rel_start = max(ev['entry_abs'], day_start) - day_start
                rel_end = end_abs - day_start
                if rel_end < rel_start:
                    table.status[ev['slot']] = STATUS_PATH_UNAVAILABLE
                    continue
                if not bool(valid_mask[rel_start:rel_end + 1].all()):
                    table.status[ev['slot']] = STATUS_PATH_UNAVAILABLE
                    continue
                if exit_abs < day_end:
                    rel_exit = exit_abs - day_start
                    exit_price = float(bars[rel_exit, 0])
                    if (math.isfinite(exit_price) and exit_price > 0.0
                            and ev['entry_price'] > 0.0):
                        gross = (exit_price / ev['entry_price'] - 1.0) * 10_000.0
                        _finalize_outcome(
                            table, ev['slot'], gross, ev['entry_abs'],
                            exit_abs, rates, ev['entry_price'], exit_price)
                    else:
                        table.status[ev['slot']] = STATUS_PATH_UNAVAILABLE
                else:
                    remaining.append(ev)
            pending_outcomes = remaining

        # 2) Create all scheduled stage outcome events for this day.
        if is_stage_day:
            assert day_index is not None
            if need_4h:
                for k, hour in enumerate(HOURS_4H):
                    T_abs = day_start + hour * 60
                    slot = day_index * 6 + k
                    for hold in HOLDS:
                        create_events('4h', hold, slot, T_abs)
            if need_d0:
                slot = day_index
                for hold in HOLDS:
                    create_events('d0', hold, slot, day_start)
            if need_q5:
                if day in q5_date_to_index:
                    slot = q5_date_to_index[day]
                    T_abs = day_start + 22 * 60
                    for hold in HOLDS:
                        create_events('q5', hold, slot, T_abs)
                create_events('q5cal', PRIMARY_HOLD, day_index,
                              day_start + 22 * 60)

        # 3) Hourly perpetual closes + 4h features (causal: append hours < T).
        if need_4h:
            hour_cursor = 0
            for k, hour in enumerate(HOURS_4H):
                if 'Q2' in evaluated_set:
                    assert hourly_ring is not None
                    while hour_cursor < hour:
                        h = hour_cursor
                        start_m = h * 60
                        stop_m = (h + 1) * 60
                        value: float | None = None
                        if bool(valid_mask[start_m:stop_m].all()):
                            close_v = float(bars[stop_m - 1, 3])
                            if math.isfinite(close_v) and close_v > 0.0:
                                value = close_v
                        hourly_ring.set(
                            abs_minutes_to_ms(day_start + h * 60), value)
                        hour_cursor += 1
                if day < emit_start:
                    continue
                T_abs = day_start + hour * 60
                month = _month_label(day)
                slot = day_index * 6 + k if is_stage_day else -1
                if 'Q1' in evaluated_set:
                    val = q1_d_value(coinbase_map, spot_map, T_abs)
                    emit_4h_idea('Q1', val, T_abs, slot, month)
                if 'Q2' in evaluated_set:
                    assert hourly_ring is not None
                    val = q2_v_value(dvol_map, hourly_ring, T_abs)
                    emit_4h_idea('Q2', val, T_abs, slot, month)
                if 'Q3' in evaluated_set:
                    assert cm_market is not None
                    val = q3_b_value(
                        cm_market.perp, cm_market.contracts, T_abs)
                    emit_4h_idea('Q3', val, T_abs, slot, month)
            if 'Q2' in evaluated_set:
                assert hourly_ring is not None
                while hour_cursor < 24:
                    h = hour_cursor
                    start_m = h * 60
                    stop_m = (h + 1) * 60
                    value = None
                    if bool(valid_mask[start_m:stop_m].all()):
                        close_v = float(bars[stop_m - 1, 3])
                        if math.isfinite(close_v) and close_v > 0.0:
                            value = close_v
                    hourly_ring.set(
                        abs_minutes_to_ms(day_start + h * 60), value)
                    hour_cursor += 1

        # 4) Q4 daily feature at 00:00 UTC.
        if need_d0 and day >= emit_start:
            T_abs = day_start
            month = _month_label(day)
            val = q4_g_value(stable_map, T_abs)
            hist = histories['Q4']
            thresholds = None
            if is_stage_day:
                thresholds = threshold_from_history(
                    hist, T_abs, EXPECTED_FIXED['Q4'], Q4_LEVELS)
                _coverage_inc(coverage, 'Q4', month, 'decision_slots')
                if val is not None:
                    _coverage_inc(coverage, 'Q4', month,
                                  'feature_available')
                if thresholds is not None:
                    _coverage_inc(coverage, 'Q4', month, 'threshold_ready')
            primary = loose = tight = 0
            if is_stage_day and thresholds is not None and val is not None:
                primary = q4_signal(val, thresholds[20], thresholds[80])
                loose = q4_signal(val, thresholds[30], thresholds[70])
                tight = q4_signal(val, thresholds[10], thresholds[90])
            if is_stage_day:
                assert day_index is not None
                signals_primary['Q4'][day_index] = primary
                signals_loose['Q4'][day_index] = loose
                signals_tight['Q4'][day_index] = tight
                if primary != 0:
                    _coverage_inc(coverage, 'Q4', month, 'signals')
            if val is not None and math.isfinite(float(val)):
                hist.append((int(T_abs), float(val)))

        # 5) Q5 session feature at 22:00 UTC on US trading days.
        if need_q5 and day >= emit_start:
            assert qqq_series is not None
            T_abs = day_start + 22 * 60
            is_trading, r_val = q5_feature_at(
                qqq_series, qqq_series.returns_by_date, day, T_abs)
            if is_trading:
                hist = histories['Q5']
                month = _month_label(day)
                thresholds = None
                if is_stage_day:
                    thresholds = q5_threshold_from_history(
                        hist, T_abs, Q5_LEVELS)
                    _coverage_inc(coverage, 'Q5', month, 'decision_slots')
                    if r_val is not None:
                        _coverage_inc(coverage, 'Q5', month,
                                      'feature_available')
                    if thresholds is not None:
                        _coverage_inc(coverage, 'Q5', month,
                                      'threshold_ready')
                primary = loose = tight = 0
                if is_stage_day and thresholds is not None and r_val is not None:
                    primary = q5_signal(r_val, thresholds[20], thresholds[80])
                    loose = q5_signal(r_val, thresholds[30], thresholds[70])
                    tight = q5_signal(r_val, thresholds[10], thresholds[90])
                if is_stage_day:
                    slot = q5_date_to_index.get(day)
                    if slot is not None:
                        signals_primary['Q5'][slot] = primary
                        signals_loose['Q5'][slot] = loose
                        signals_tight['Q5'][slot] = tight
                    if signals_q5_cal is not None and day_index is not None:
                        signals_q5_cal[day_index] = primary
                    if primary != 0:
                        _coverage_inc(coverage, 'Q5', month, 'signals')
                hist.append((int(T_abs),
                             float(r_val) if r_val is not None else None))

        day += timedelta(days=1)

    if pending_outcomes:
        raise ValueError('unresolved outcome events at stage end')

    # ---- stats, neighbours, nulls
    for idea in evaluated_ideas:
        sched = SCHED_FOR_IDEA[idea]
        table = outcome_tables[(sched, PRIMARY_HOLD)]
        slots = slot_times[sched]
        primary_sides = signals_primary[idea]
        trades = admit_trades(
            idea, primary_sides, slots, PRIMARY_HOLD, table.status,
            table.gross_long, table.funding_known, table.funding_rate_bps,
            cost_bps=config.cost_bps, entry_prices=table.entry_price,
            exit_prices=table.exit_price)
        scored = [t for t in trades
                  if t['status'] == 'scored' and t['net_bps'] is not None]
        stats = summarize_external_trades(
            scored, draws=config.bootstrap_draws, seed=config.seed)
        years = list(range(stage_first.year, stage_last.year + 1))
        year_means = net_mean_by_year(scored, years)
        stats['year_net_means'] = {str(y): v for y, v in year_means.items()}
        positive_years = sum(1 for v in year_means.values() if _positive(v))
        stats['positive_years'] = int(positive_years)
        if idea == 'Q5':
            cal_table = outcome_tables[('q5cal', PRIMARY_HOLD)]
            timing = timing_null_for_idea(
                signals_q5_cal, slot_times['q5cal'], PRIMARY_HOLD,
                cal_table.status, cal_table.gross_long,
                cal_table.funding_known, cal_table.funding_rate_bps,
                cost_bps=config.cost_bps, draws=config.timing_null_draws,
                seed=config.seed + 1, slots_per_day=1, min_days=10)
        else:
            timing = timing_null_for_idea(
                primary_sides, slots, PRIMARY_HOLD, table.status,
                table.gross_long, table.funding_known,
                table.funding_rate_bps, cost_bps=config.cost_bps,
                draws=config.timing_null_draws, seed=config.seed + 1,
                slots_per_day=SLOTS_PER_DAY[sched], min_days=10)
        idea_stats[idea] = stats
        idea_timing[idea] = timing
        idea_positive_years[idea] = int(positive_years)
        for trade in trades:
            trades_rows.append(_trade_row(trade, stage, idea))
        for trade in scored:
            d = date.fromordinal(int(trade['decision_abs']) // MINUTES)
            _coverage_inc(coverage, idea, _month_label(d), 'trades_scored')
        for year in years:
            subset = [t for t in scored
                      if date.fromordinal(
                          int(t['entry_abs']) // MINUTES).year == year]
            ystats = summarize_external_trades(
                subset, draws=0, seed=config.seed)
            per_year_rows.append(_per_year_holder(idea, stage, ystats, year))
        variants = [
            ('h12', 'H=12h', primary_sides, 720),
            ('h48', 'H=48h', primary_sides, 2880),
            ('loose_thresholds', 'looser thresholds',
             signals_loose[idea], 1440),
            ('tight_thresholds', 'tighter thresholds',
             signals_tight[idea], 1440),
        ]
        positive_count = 0
        for variant_name, description, sides, hold in variants:
            vtable = outcome_tables[(sched, hold)]
            vtrades = admit_trades(
                idea, sides, slots, hold, vtable.status, vtable.gross_long,
                vtable.funding_known, vtable.funding_rate_bps,
                cost_bps=config.cost_bps,
                entry_prices=vtable.entry_price,
                exit_prices=vtable.exit_price)
            vscored = [t for t in vtrades
                       if t['status'] == 'scored' and t['net_bps'] is not None]
            vstats = summarize_external_trades(
                vscored, draws=0, seed=config.seed)
            positive = _positive(vstats.get('net_mean_bps'))
            if positive:
                positive_count += 1
            neighbours_rows.append({
                'stage': stage, 'idea': idea, 'name': IDEA_NAMES[idea],
                'variant': variant_name, 'description': description,
                'scored': vstats.get('scored_trades', 0),
                'long_trades': vstats.get('long_trades'),
                'short_trades': vstats.get('short_trades'),
                'net_mean_bps': vstats.get('net_mean_bps'),
                'timing_excess_mean_bps': None,
                'positive': bool(positive),
            })
        idea_positive_neighbours[idea] = positive_count
        null_rows.append(_null_row(stage, idea, timing, stats))

    # ---- gates assembly
    ideas_payload: dict[str, dict] = {}
    survivors: list[str] = []
    if stage == 'discovery':
        for idea in evaluated_ideas:
            stats = idea_stats[idea]
            timing = idea_timing[idea]
            gate_payload = evaluate_discovery_gates(
                idea, stats, timing.get('p_value'),
                idea_positive_neighbours.get(idea, 0))
            ideas_payload[idea] = {
                'name': IDEA_NAMES[idea],
                'stats': stats,
                'timing': timing,
                'bootstrap_p': stats.get('bootstrap_p'),
                'positive_neighbours':
                    idea_positive_neighbours.get(idea, 0),
                'gates': gate_payload['gates'],
                'label': gate_payload['label'],
                'survivor': gate_payload['survivor'],
            }
            if gate_payload['survivor']:
                survivors.append(idea)
        survivors = [idea for idea in IDEAS if idea in survivors]
        gates_payload = {
            'schema_version': 1,
            'stage': stage,
            'fingerprints': fingerprints,
            'config': _config_payload(config, stage),
            'ideas': ideas_payload,
            'survivors': survivors,
            'previous_confirmation_p_values':
                list(PREVIOUS_CONFIRMATION_P_VALUES),
            'running_ideas_this_study': RUNNING_IDEAS_THIS_STUDY,
            'running_ideas_with_positioning_study': RUNNING_IDEAS_WITH_POSITIONING_STUDY,
            'disclosure': (
                'Confirmation is not pristine: BTC prices 2021-2026 were '
                'already used by many earlier studies; only these external '
                'features are new. Discovery outcomes do not read BTC '
                'prices after 2023-12-31 23:59 UTC. Stablecoin supply '
                'history may have been revised by the provider and is not '
                'point-in-time. Running count: 5 ideas here, 11 with the '
                'positioning study; earlier studies in this search screened '
                'thousands of rule variants on the same BTC prices, so '
                'nominal p-values understate the chance of a false positive.'
            ),
        }
    else:
        records: dict[str, dict] = {}
        for idea in evaluated_ideas:
            stats = idea_stats[idea]
            records[idea] = {
                'stats': stats,
                'timing_p': idea_timing[idea].get('p_value'),
                'bootstrap_p': stats.get('bootstrap_p'),
                'positive_neighbours':
                    idea_positive_neighbours.get(idea, 0),
                'positive_years': idea_positive_years.get(idea, 0),
            }
        conf = evaluate_confirmation_gates(records, alpha=0.05)
        for idea in evaluated_ideas:
            result_idea = conf['ideas'][idea]
            stats = idea_stats[idea]
            ideas_payload[idea] = {
                'name': IDEA_NAMES[idea],
                'stats': stats,
                'timing': idea_timing[idea],
                'bootstrap_p': stats.get('bootstrap_p'),
                'positive_neighbours':
                    idea_positive_neighbours.get(idea, 0),
                'positive_years': idea_positive_years.get(idea, 0),
                'gates': result_idea['gates'],
                'verdict': result_idea['verdict'],
                'timing_p_holm_reject':
                    result_idea['timing_p_holm_reject'],
                'bootstrap_p_holm_reject':
                    result_idea['bootstrap_p_holm_reject'],
            }
        confirmed = [idea for idea in IDEAS
                     if idea in ideas_payload
                     and ideas_payload[idea]['verdict'] == 'CONFIRMED']
        gates_payload = {
            'schema_version': 1,
            'stage': stage,
            'fingerprints': fingerprints,
            'config': _config_payload(config, stage),
            'discovery_survivors': survivors_from_discovery,
            'ideas': ideas_payload,
            'confirmed': confirmed,
            'holm_alpha': conf['holm_alpha'],
            'holm_family_size': conf['holm_family_size'],
            'previous_confirmation_p_values':
                conf['previous_confirmation_p_values'],
            'running_ideas_this_study': RUNNING_IDEAS_THIS_STUDY,
            'running_ideas_with_positioning_study': RUNNING_IDEAS_WITH_POSITIONING_STUDY,
            'disclosure': (
                'Confirmation is not pristine: BTC prices 2024-2026 (and '
                '2021-2023) were already used by many earlier studies; only '
                'these external features are new. Only discovery survivors '
                'were evaluated; no parameter changes after results. '
                'Stablecoin supply may have been revised by the provider '
                'and is not point-in-time. Even CONFIRMED only warrants '
                'building a tradable version with new data feeds, a stop '
                'and a fresh Replay. Running count: 5 ideas here, 11 with '
                'the positioning study; earlier studies in this search '
                'screened thousands of rule variants on the same BTC prices, '
                'so nominal p-values understate the chance of a false '
                'positive.'
            ),
        }

    # ---- coverage rows
    coverage_rows: list[dict] = []
    for idea in evaluated_ideas:
        for month in stage_months:
            bucket = coverage.get((idea, month), _empty_coverage())
            coverage_rows.append({
                'stage': stage, 'month': month, 'idea': idea,
                'decision_slots': bucket['decision_slots'],
                'feature_available': bucket['feature_available'],
                'threshold_ready': bucket['threshold_ready'],
                'signals': bucket['signals'],
                'trades_scored': bucket['trades_scored'],
            })
    coverage_rows.extend(_hourly_coverage_rows(
        spot_series, stage, 'spot_klines_1h', stage_first, stage_last))

    from .report import build_summary
    result = StudyResult(
        stage=stage, config=config, gates_payload=gates_payload,
        summary='', trades_rows=trades_rows, per_year_rows=per_year_rows,
        neighbours_rows=neighbours_rows, null_rows=null_rows,
        coverage_rows=coverage_rows)
    result.summary = build_summary(result)
    return result


def _config_payload(config: Config, stage: str) -> dict:
    return {
        'stage': stage,
        'bootstrap_draws': int(config.bootstrap_draws),
        'timing_null_draws': int(config.timing_null_draws),
        'seed': int(config.seed),
        'cost_bps': float(config.cost_bps),
        'report_costs': list(REPORT_COSTS),
        'primary_hold_minutes': PRIMARY_HOLD,
        'holds': list(HOLDS),
        'ideas': list(IDEAS),
        'stage_first': STAGES[stage][0].isoformat(),
        'stage_last': STAGES[stage][1].isoformat(),
        'discovery_floors': {'default': 80, 'Q4': 60, 'Q5': 60},
        'confirmation_floor': 60,
        'previous_confirmation_p_values':
            list(PREVIOUS_CONFIRMATION_P_VALUES),
        'running_ideas_this_study': RUNNING_IDEAS_THIS_STUDY,
        'running_ideas_with_positioning_study': RUNNING_IDEAS_WITH_POSITIONING_STUDY,
    }
