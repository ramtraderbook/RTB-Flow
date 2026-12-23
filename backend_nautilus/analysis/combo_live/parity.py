"""Parity check: live code path vs combo_study batch signal path."""
from __future__ import annotations

from datetime import date, timedelta
import math
from pathlib import Path

import numpy as np
from backend_nautilus.analysis import combo_study as _cs_pkg  # noqa: F401
from backend_nautilus.analysis.combo_study import engine as combo_engine
from backend_nautilus.analysis.combo_study.models import (
    Config as ComboConfig, StudyPaths as ComboStudyPaths,
)
from backend_nautilus.analysis.combo_study.portfolio import COMPONENT_SPECS

from .engine import (
    _append_history, _is_scheduled, _trim_history, evaluate_component_live,
)
from .history import HistoryState
from .models import COMPONENT_IDS, MS_DAY, WINDOW_DAYS, LiveConfig
from .sources import (
    COINBASE_FILE, LiveData, load_stored_coinbase, load_stored_daily,
    load_stored_funding, load_stored_metrics, load_stored_spot,
)
from .timeutil import MINUTES, abs_minutes_to_ms, abs_to_date
from .timeutil import ms_to_abs_minutes

PERFORMANCE_FORBIDDEN = True


def _values_equal(a, b) -> bool:
    if a is None or b is None:
        return a is None and b is None
    try:
        fa = float(a)
        fb = float(b)
    except (TypeError, ValueError):
        return a == b
    if not (math.isfinite(fa) and math.isfinite(fb)):
        return fa == fb
    return abs(fa - fb) <= 1e-9 * max(1.0, abs(fa), abs(fb))


def _thresholds_equal(a, b) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if set(a) != set(b):
        return False
    return all(_values_equal(a[key], b[key]) for key in a)


def _build_paths(paths) -> ComboStudyPaths:
    return ComboStudyPaths(
        data_dir=Path(paths.data_dir),
        extra_klines_dir=Path(paths.extra_klines_dir),
        metrics_file=Path(paths.metrics_file),
        funding_file=Path(paths.funding_file),
        premium_file=Path(paths.premium_file),
        spot_1h_file=Path(paths.spot_1h_file),
        spot_prehistory_dir=Path(paths.spot_prehistory_dir),
        external_dir=Path(paths.external_dir),
    )


def parity_command(paths, from_day: date, to_day: date, *,
                   config: LiveConfig | None = None) -> int:
    config = config or LiveConfig()
    if from_day > to_day:
        print('parity: error: --from must be <= --to')
        return 2
    window_end_abs = (to_day + timedelta(days=1)).toordinal() * MINUTES
    cutoff_ms = abs_minutes_to_ms(window_end_abs)
    warm_start_day = from_day - timedelta(days=WINDOW_DAYS)
    warm_start_abs = warm_start_day.toordinal() * MINUTES
    from_start_abs = from_day.toordinal() * MINUTES
    to_end_abs = window_end_abs

    # Capture every batch decision by wrapping combo_study.engine's imported
    # pure function; combo_study itself is never edited.
    batch_decisions: dict[tuple[str, int], object] = {}
    original = combo_engine.evaluate_component_signal
    original_offsets = combo_engine.sample_null_offsets
    original_require = combo_engine.require_file
    original_hourly = combo_engine.load_hourly
    original_unused = {
        name: getattr(combo_engine, name)
        for name in ('load_dvol_1h', 'load_cm_1h', 'load_stablecoin_1d',
                     'load_qqq_1d')
    }
    unused_suffixes = (
        'deribit_dvol_1h.parquet', 'cm_btcusd_1h.parquet',
        'stablecoin_supply_1d.parquet', 'qqq_1d.parquet')

    def require_wrap(value, option):
        if isinstance(option, str) and option.endswith(unused_suffixes):
            return Path(value)
        return original_require(value, option)

    def hourly_wrap(path, option, cutoff_ms):
        if option == '--premium-file' and not Path(path).is_file():
            return None
        return original_hourly(path, option, cutoff_ms)

    def recorder(component, T_abs, inputs=None):
        decision = original(component, T_abs, inputs)
        batch_decisions[(str(component), int(T_abs))] = decision
        return decision
    batch_admitted: set[tuple[str, int]] = set()
    try:
        combo_engine.evaluate_component_signal = recorder
        # The batch null is post-processing only; a single offset keeps short
        # parity windows valid without changing any signal or admission.
        combo_engine.sample_null_offsets = (
            lambda *a, **k: np.array([0], dtype=np.int64))
        # Unused external inputs are not read by any signal; allow minimal
        # synthetic parity inputs to omit them while preserving validation of
        # every file the batch path actually uses (klines/metrics/funding/
        # spot/coinbase).
        combo_engine.require_file = require_wrap
        combo_engine.load_hourly = hourly_wrap
        for name in original_unused:
            setattr(combo_engine, name, lambda *a, **k: None)
        combo_config = ComboConfig(
            first_day=from_day, last_day=to_day,
            bootstrap_draws=1, timing_null_draws=1, seed=config.evaluate_seed,
            cost_bps=6.5, min_free_ram_gb=0.0, max_rss_gb=1e6,
            low_priority=False)
        batch_result = combo_engine.run_study(
            _build_paths(paths), combo_config)
        for row in batch_result.components_rows:
            batch_admitted.add((str(row['component']),
                                int(row['decision_abs'])))
    finally:
        combo_engine.evaluate_component_signal = original
        combo_engine.sample_null_offsets = original_offsets
        combo_engine.require_file = original_require
        combo_engine.load_hourly = original_hourly
        for name, func in original_unused.items():
            setattr(combo_engine, name, func)

    # Build the live path's inputs from stored files, truncated per T.
    state = HistoryState(config)
    state.funding_rates = load_stored_funding(paths.funding_file, cutoff_ms)
    metrics_start_ms = abs_minutes_to_ms(
        (warm_start_day - timedelta(days=1)).toordinal() * MINUTES)
    state.metrics_raw = load_stored_metrics(
        paths.metrics_file, metrics_start_ms, cutoff_ms)
    hourly_lower = abs_minutes_to_ms(
        (warm_start_day - timedelta(days=8)).toordinal() * MINUTES)
    spot = load_stored_spot(paths.spot_1h_file, cutoff_ms)
    coin = load_stored_coinbase(
        Path(paths.external_dir) / COINBASE_FILE, cutoff_ms)
    state.spot_rows = {ts: val for ts, val in spot.items()
                       if hourly_lower <= ts < cutoff_ms}
    state.coinbase_rows = {ts: val for ts, val in coin.items()
                           if hourly_lower <= ts < cutoff_ms}
    first_bar_day = from_day - timedelta(days=25)
    last_bar_day = to_day - timedelta(days=1)
    if first_bar_day <= last_bar_day:
        bars, marks, opens = load_stored_daily(
            paths, first_bar_day, last_bar_day, now_ms=None,
            recent_opens_from_day=None)
        state.daily_bars = bars
        state.daily_marks = marks
    data = LiveData.from_history(state)
    histories = {
        'C2': state.feature_histories['C2'],
        'C3': state.feature_histories['C3'],
        'C4': state.feature_histories['C4'],
    }
    # Warm the feature histories over the batch's 180-day stream window.
    T_warm = warm_start_abs
    T_main = from_start_abs
    while T_warm < T_main:
        for comp in ('C2', 'C3', 'C4'):
            if not _is_scheduled(comp, T_warm):
                continue
            hist = histories[comp]
            _trim_history(hist, T_warm)
            decision, _ = evaluate_component_live(
                comp, T_warm, histories, data, None)
            if decision.feature is not None and math.isfinite(
                    float(decision.feature)):
                _append_history(hist, T_warm, float(decision.feature))
        T_warm += 240

    matches = 0
    mismatches = 0
    next_allowed: dict[str, int] = {}
    T_abs = from_start_abs
    while T_abs < to_end_abs:
        for comp in COMPONENT_IDS:
            if comp in ('C2', 'C3', 'C4'):
                _trim_history(histories[comp], T_abs)
            if not _is_scheduled(comp, T_abs):
                decision, _ = evaluate_component_live(
                    comp, T_abs, histories, data, None)
                if comp in ('C2', 'C3', 'C4') and decision.feature is not None:
                    pass
                continue
            decision, _ = evaluate_component_live(
                comp, T_abs, histories, data, None)
            if comp in ('C2', 'C3', 'C4') and decision.feature is not None \
                    and math.isfinite(float(decision.feature)):
                _append_history(histories[comp], T_abs,
                                float(decision.feature))
            side = int(decision.side)
            admitted = False
            if side != 0:
                entry_abs = int(T_abs) + 5
                previous = next_allowed.get(comp)
                if previous is None or entry_abs >= previous:
                    admitted = True
                    next_allowed[comp] = (
                        entry_abs + COMPONENT_SPECS[comp].hold_minutes)
            batch = batch_decisions.get((comp, int(T_abs)))
            if batch is None:
                batch_feature = None
                batch_thresholds = None
                batch_side = 0
            else:
                batch_feature = batch.feature
                batch_thresholds = batch.thresholds
                batch_side = int(batch.side)
            batch_adm = (comp, int(T_abs)) in batch_admitted
            matches_all = (
                _values_equal(decision.feature, batch_feature)
                and _thresholds_equal(decision.thresholds, batch_thresholds)
                and side == batch_side
                and bool(admitted) == bool(batch_adm)
            )
            if matches_all:
                matches += 1
            else:
                mismatches += 1
        T_abs += 240
    print(f'matches: {matches}')
    print(f'mismatches: {mismatches}')
    return 0


__all__ = ['parity_command']
