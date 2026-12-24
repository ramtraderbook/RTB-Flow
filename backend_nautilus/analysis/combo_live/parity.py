"""Parity check: live code path vs combo_study batch signal path."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from datetime import date, timedelta
import math
from pathlib import Path

import numpy as np

from backend_nautilus.analysis.compression_study.source import (
    CompressionMarketSource,
)
from backend_nautilus.analysis import combo_study as _cs_pkg  # noqa: F401
from backend_nautilus.analysis.combo_study import engine as combo_engine
from backend_nautilus.analysis.combo_study.models import (
    Config as ComboConfig, StudyPaths as ComboStudyPaths,
)
from backend_nautilus.analysis.combo_study.portfolio import COMPONENT_SPECS

from . import sources as live_sources
from .engine import (
    _append_history, _is_scheduled, _trim_history, build_feature_histories,
    evaluate_component_live,
)
from .history import HistoryState
from .models import (
    COMPONENT_IDS, MS_DAY, MS_HOUR, MS_MINUTE, WINDOW_DAYS, LiveConfig,
)
from .sources import (
    COINBASE_FILE, load_stored_coinbase, load_stored_daily,
    load_stored_funding, load_stored_metrics, load_stored_spot,
)
from .timeutil import (
    MINUTES, abs_minutes_to_ms, abs_to_date, current_4h_slot,
    ms_to_abs_minutes,
)

PERFORMANCE_FORBIDDEN = True


class _ReplayClock:
    def __init__(self, now_ms: int):
        self.now = int(now_ms)

    def now_ms(self) -> int:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += int(round(float(seconds) * 1000))


class _StoredReplayTransport:
    """Fake public REST serving the stored research files over ranges."""

    def __init__(self, clock: _ReplayClock, *, funding: dict, metrics: dict,
                 spot: dict, coinbase: dict,
                 kline_source: CompressionMarketSource):
        self.clock = clock
        self.funding = funding
        self.funding_keys = sorted(funding)
        self.metrics = metrics
        self.metrics_keys = sorted(metrics)
        self.spot = spot
        self.spot_keys = sorted(spot)
        self.coinbase = coinbase
        self.coinbase_keys = sorted(coinbase)
        self.kline_source = kline_source

    @staticmethod
    def _range(keys: list[int], start: int, end: int) -> list[int]:
        lo = bisect_left(keys, int(start))
        hi = bisect_right(keys, int(end))
        return keys[lo:hi]

    def get_json(self, url: str, params: dict, timeout_s: float = 10.0):
        p = params or {}
        if url == live_sources.TIME_URL:
            return {'serverTime': self.clock.now_ms()}
        if url == live_sources.FUNDING_URL:
            start = int(p.get('startTime', 0))
            end = int(p.get('endTime', start))
            limit = int(p.get('limit', 1000))
            keys = self._range(self.funding_keys, start, end)[:limit]
            return [{'symbol': 'BTCUSDT', 'fundingTime': int(ts),
                     'fundingRate': repr(float(self.funding[ts]))}
                    for ts in keys]
        if url in (live_sources.TOP_POSITION_URL,
                   live_sources.GLOBAL_ACCOUNT_URL):
            start = int(p.get('startTime', 0))
            end = int(p.get('endTime', start))
            limit = int(p.get('limit', 500))
            keys = self._range(self.metrics_keys, start, end)
            rows = []
            for ts in keys:
                pair = self.metrics[ts]
                val = pair[0] if url == live_sources.TOP_POSITION_URL \
                    else pair[1]
                if val is None:
                    continue
                rows.append({'symbol': 'BTCUSDT', 'timestamp': int(ts),
                             'longShortRatio': repr(float(val))})
            if len(rows) > limit:
                rows = rows[-limit:]
            return rows
        if url == live_sources.KLINES_URL:
            start = int(p.get('startTime', 0))
            end = int(p.get('endTime', start))
            limit = int(p.get('limit', 1500))
            rows = []
            ts = ((start + MS_MINUTE - 1) // MS_MINUTE) * MS_MINUTE
            while ts <= end and len(rows) < limit:
                abs_m = ms_to_abs_minutes(ts)
                day = date.fromordinal(abs_m // MINUTES)
                minute = abs_m % MINUTES
                market = self.kline_source.day(day)
                bars = market.bars
                if bars.shape[0] > minute:
                    o = float(bars[minute, 0])
                    h = float(bars[minute, 1])
                    l = float(bars[minute, 2])
                    c = float(bars[minute, 3])
                    v = float(bars[minute, 4])
                    qv = float(market.quote_volume[minute])
                    if (math.isfinite(o) and math.isfinite(h)
                            and math.isfinite(l) and math.isfinite(c)
                            and math.isfinite(v) and math.isfinite(qv)
                            and l > 0.0):
                        rows.append([
                            int(ts), repr(o), repr(h), repr(l), repr(c),
                            repr(v), int(ts) + MS_MINUTE - 1, repr(qv),
                            1, '1', '1', '0',
                        ])
                ts += MS_MINUTE
            return rows
        if url == live_sources.SPOT_KLINES_URL:
            start = int(p.get('startTime', 0))
            end = int(p.get('endTime', start))
            limit = int(p.get('limit', 1000))
            keys = self._range(self.spot_keys, start, end)
            rows = []
            for ts in keys:
                close = self.spot[ts]
                if close is None:
                    continue
                close = float(close)
                rows.append([int(ts), repr(close), repr(close + 0.5),
                             repr(close - 0.5), repr(close), '10.0',
                             int(ts) + MS_HOUR - 1, '1000.0', 1, '5.0',
                             '500.0', '0'])
                if len(rows) >= limit:
                    break
            return rows
        if url == live_sources.COINBASE_URL:
            start = int(live_sources.datetime.fromisoformat(
                str(p.get('start', '')).replace('Z', '+00:00')).timestamp()
                * 1000)
            end = int(live_sources.datetime.fromisoformat(
                str(p.get('end', '')).replace('Z', '+00:00')).timestamp()
                * 1000)
            keys = self._range(self.coinbase_keys, start, end)
            rows = []
            for ts in keys:
                close = self.coinbase[ts]
                if close is None:
                    continue
                close = float(close)
                rows.append([int(ts) // 1000, close - 0.5, close + 0.5,
                             close, close, 10.0])
                if len(rows) >= 300:
                    break
            return rows
        raise AssertionError(f'unexpected URL {url}')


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

    def hourly_wrap(path, option, cutoff):
        if option == '--premium-file' and not Path(path).is_file():
            return None
        return original_hourly(path, option, cutoff)

    def recorder(component, T_abs, inputs=None):
        decision = original(component, T_abs, inputs)
        batch_decisions[(str(component), int(T_abs))] = decision
        return decision
    batch_admitted: set[tuple[str, int]] = set()
    try:
        combo_engine.evaluate_component_signal = recorder
        combo_engine.sample_null_offsets = (
            lambda *a, **k: np.array([0], dtype=np.int64))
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

    # Load stored inputs once (full maps also back the replay transport).
    early_day = from_day - timedelta(days=205)
    metrics_start_ms = abs_minutes_to_ms(early_day.toordinal() * MINUTES)
    full_funding = load_stored_funding(paths.funding_file, cutoff_ms)
    full_metrics = load_stored_metrics(
        paths.metrics_file, metrics_start_ms, cutoff_ms)
    full_spot = load_stored_spot(paths.spot_1h_file, cutoff_ms)
    full_coin = load_stored_coinbase(
        Path(paths.external_dir) / COINBASE_FILE, cutoff_ms)

    matches = 0
    mismatches = 0

    def compare(comp: str, T_abs: int, decision, admitted: bool) -> None:
        nonlocal matches, mismatches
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
        ok = (
            _values_equal(decision.feature, batch_feature)
            and _thresholds_equal(decision.thresholds, batch_thresholds)
            and int(decision.side) == batch_side
            and bool(admitted) == bool(batch_adm)
        )
        if ok:
            matches += 1
        else:
            mismatches += 1

    # ---- Direct stored-file path (truncated per T logically).
    state = HistoryState(config)
    state.funding_rates = dict(full_funding)
    state.metrics_raw = dict(full_metrics)
    hourly_lower = abs_minutes_to_ms(
        (warm_start_day - timedelta(days=8)).toordinal() * MINUTES)
    state.spot_rows = {ts: val for ts, val in full_spot.items()
                       if hourly_lower <= ts < cutoff_ms}
    state.coinbase_rows = {ts: val for ts, val in full_coin.items()
                           if hourly_lower <= ts < cutoff_ms}
    first_bar_day = from_day - timedelta(days=25)
    last_bar_day = to_day - timedelta(days=1)
    if first_bar_day <= last_bar_day:
        bars, marks, opens = load_stored_daily(
            paths, first_bar_day, last_bar_day, now_ms=None,
            recent_opens_from_day=None)
        state.daily_bars = bars
        state.daily_marks = marks
    data = live_sources.LiveData.from_history(state)
    histories = {
        'C2': state.feature_histories['C2'],
        'C3': state.feature_histories['C3'],
        'C4': state.feature_histories['C4'],
    }
    T_warm = warm_start_abs
    while T_warm < from_start_abs:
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

    next_allowed: dict[str, int] = {}
    T_abs = from_start_abs
    while T_abs < to_end_abs:
        for comp in COMPONENT_IDS:
            if comp in ('C2', 'C3', 'C4'):
                _trim_history(histories[comp], T_abs)
            if not _is_scheduled(comp, T_abs):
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
            compare(comp, int(T_abs), decision, admitted)
        T_abs += 240

    # ---- Live top-up path: seed truncated to an earlier date, then page in
    # stored data through a fake transport in 4-hour runs.
    seed_day = from_day - timedelta(days=3)
    seed_now = abs_ms_day(seed_day, 0, 1)
    seed_T = current_4h_slot(seed_now)
    cutoff_target = seed_T - 240
    cutoff_day = abs_to_date(cutoff_target)
    history_start_day = cutoff_day - timedelta(days=int(config.history_days))
    seed_state = HistoryState(config)
    seed_state.funding_rates = {
        ts: val for ts, val in full_funding.items() if ts <= seed_now
    }
    seed_state.metrics_raw = {
        ts: pair for ts, pair in full_metrics.items() if ts <= seed_now
    }
    hourly_low = abs_minutes_to_ms(
        (history_start_day - timedelta(days=8)).toordinal() * MINUTES)
    seed_state.spot_rows = {
        ts: val for ts, val in full_spot.items()
        if hourly_low <= ts and ts + MS_HOUR <= seed_now
    }
    seed_state.coinbase_rows = {
        ts: val for ts, val in full_coin.items()
        if hourly_low <= ts and ts + MS_HOUR <= seed_now
    }
    bar_start = history_start_day - timedelta(days=25)
    seed_last_day = seed_day - timedelta(days=1)
    if bar_start <= seed_last_day:
        bars, marks, opens = load_stored_daily(
            paths, bar_start, seed_last_day, now_ms=seed_now,
            recent_opens_from_day=seed_day - timedelta(
                days=int(config.recent_kline_days)))
        seed_state.daily_bars = bars
        seed_state.daily_marks = marks
        seed_state.recent_opens = opens
        seed_state.kline_through_ms = max(opens) if opens else None
    seed_state.funding_through_ms = (
        max(seed_state.funding_rates) if seed_state.funding_rates else None)
    seed_state.metrics_through_ms = (
        max(seed_state.metrics_raw) if seed_state.metrics_raw else None)
    seed_state.spot_through_ms = (
        max(seed_state.spot_rows) if seed_state.spot_rows else None)
    seed_state.coinbase_through_ms = (
        max(seed_state.coinbase_rows) if seed_state.coinbase_rows else None)
    seed_state.initialized_at_ms = seed_now
    seed_data = live_sources.LiveData.from_history(seed_state)
    build_feature_histories(
        seed_state, seed_data,
        history_start_day.toordinal() * MINUTES, cutoff_target)
    seed_state.history_cutoff_T_abs = int(cutoff_target)

    clock = _ReplayClock(seed_now)
    kline_source = CompressionMarketSource(
        Path(paths.data_dir), Path(paths.extra_klines_dir))
    transport = _StoredReplayTransport(
        clock, funding=full_funding, metrics=full_metrics,
        spot=full_spot, coinbase=full_coin, kline_source=kline_source)
    topup_next: dict[str, int] = {}
    T_abs = from_start_abs
    while T_abs < to_end_abs:
        now_ms = abs_minutes_to_ms(T_abs) + MS_MINUTE
        clock.now = now_ms
        fetcher = live_sources.RetryingFetcher(
            transport, clock, abs_minutes_to_ms(T_abs + 4),
            max_attempts=config.max_attempts, backoff_s=config.backoff_s,
            request_timeout_s=config.request_timeout_s)
        statuses = live_sources.topup_all(
            seed_state, fetcher, clock, now_ms)
        data = live_sources.LiveData.from_history(seed_state)
        last_cutoff = int(seed_state.history_cutoff_T_abs)
        slots = (list(range(last_cutoff + 240, T_abs + 1, 240))
                 if T_abs > last_cutoff else [])
        for slot_T in slots:
            for comp in COMPONENT_IDS:
                if comp in ('C2', 'C3', 'C4'):
                    _trim_history(seed_state.feature_histories[comp], slot_T)
                decision, _ = evaluate_component_live(
                    comp, slot_T, seed_state.feature_histories, data,
                    statuses)
                if comp in ('C2', 'C3', 'C4') and decision.feature is not None \
                        and math.isfinite(float(decision.feature)):
                    _append_history(seed_state.feature_histories[comp],
                                    slot_T, float(decision.feature))
                if slot_T < from_start_abs or not _is_scheduled(comp, slot_T):
                    continue
                side = int(decision.side)
                admitted = False
                if side != 0:
                    entry_abs = int(slot_T) + 5
                    previous = topup_next.get(comp)
                    if previous is None or entry_abs >= previous:
                        admitted = True
                        topup_next[comp] = (
                            entry_abs + COMPONENT_SPECS[comp].hold_minutes)
                compare(comp, int(slot_T), decision, admitted)
            seed_state.history_cutoff_T_abs = int(slot_T)
        T_abs += 240

    print(f'matches: {matches}')
    print(f'mismatches: {mismatches}')
    return 0


def abs_ms_day(day: date, hour: int = 0, minute: int = 0) -> int:
    return abs_minutes_to_ms(day.toordinal() * MINUTES + hour * 60 + minute)


__all__ = ['parity_command']
