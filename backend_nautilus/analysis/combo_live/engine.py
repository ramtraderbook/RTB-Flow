"""Live signal evaluation, init history construction and one-shot run engine."""
from __future__ import annotations

from collections import deque
from datetime import date, timedelta
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess

import numpy as np

from backend_nautilus.analysis.combo_study.portfolio import COMPONENT_SPECS
from backend_nautilus.analysis.combo_study.signals import (
    C2_EXPECTED, C3_EXPECTED, C4_EXPECTED, ComponentDecision, SignalInputs,
    evaluate_component_signal,
)
from backend_nautilus.analysis.external_study.inputs import HourlyCloseRows
from backend_nautilus.analysis.positioning_study.engine import (
    lookup_snapshot,
)
from backend_nautilus.analysis.positioning_study.inputs import MetricSeries

from .chain import ChainWriter, append_record, load_chain
from .evaluation import compute_funding_settlements
from .history import HistoryState, dedupe_history
from .models import (
    COMPONENT_IDS, FUNDING_GRID_MS, LiveConfig, MS_DAY, MS_HOUR, MS_MINUTE,
    WINDOW_DAYS, ClockSkewError, FatalRunError, FetchError, HistoryError,
    LiveError, RateLimitError, SchemaError, TailIntegrityError,
)
from .sources import (
    COINBASE_FILE, LiveData, RetryingFetcher, SystemClock,
    UrllibTransport, _classify_source_error, fetch_server_time,
    load_stored_init_raw, topup_all, topup_coinbase, topup_metrics,
    topup_spot,
)
from .timeutil import (
    MINUTES, abs_min, abs_minutes_to_ms, abs_to_date, abs_to_iso,
    current_4h_slot, ms_to_abs_minutes, ms_to_iso,
)

COMPONENT_SOURCES = {
    'C1': ('klines',),
    'C2': ('funding',),
    'C3': ('metrics',),
    'C4': ('spot', 'coinbase'),
}
_FEATURE_EXPECTED = {'C2': C2_EXPECTED, 'C3': C3_EXPECTED, 'C4': C4_EXPECTED}
GENESIS_HASH = '0' * 64


def signal_code_hash() -> str:
    path = Path(__file__).resolve().parents[1] / 'combo_study' / 'signals.py'
    try:
        data = path.read_bytes()
    except OSError:
        return '0' * 64
    return hashlib.sha256(data).hexdigest()


def git_sha() -> str | None:
    repo = Path(__file__).resolve().parents[3]
    creationflags = (getattr(subprocess, 'CREATE_NO_WINDOW', 0)
                     if os.name == 'nt' else 0)
    try:
        result = subprocess.run(
            ['git', 'rev-parse', 'HEAD'], cwd=str(repo),
            capture_output=True, text=True, timeout=2.0, check=False,
            creationflags=creationflags)
    except Exception:
        return None
    if result.returncode != 0:
        return None
    value = result.stdout.strip()
    return value if value else None


def _is_scheduled(component: str, T_abs: int) -> bool:
    minute_of_day = int(T_abs) % MINUTES
    if minute_of_day % 60 != 0:
        return False
    hour = minute_of_day // 60
    return hour in COMPONENT_SPECS[component].hours


def _unique_history_list(entries) -> list[tuple[int, float]]:
    out: list[tuple[int, float]] = []
    previous: int | None = None
    needs_fallback = False
    for item in entries:
        try:
            stamp = int(item[0])
            raw_value = item[1]
        except (TypeError, ValueError, IndexError):
            continue
        if raw_value is None:
            continue
        try:
            value = float(raw_value)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(value):
            continue
        if previous is not None and stamp <= previous:
            needs_fallback = True
            break
        out.append((stamp, value))
        previous = stamp
    if needs_fallback:
        return dedupe_history(entries)
    return out


def _trim_history(hist: deque, T_abs: int) -> None:
    lower = int(T_abs) - WINDOW_DAYS * MINUTES
    while hist and _valid_stamp(hist[0]) and int(hist[0][0]) < lower:
        hist.popleft()
    while hist and not _valid_stamp(hist[0]):
        hist.popleft()


def _valid_stamp(item) -> bool:
    try:
        int(item[0])
        float(item[1])
    except (TypeError, ValueError, IndexError):
        return False
    return True


def _append_history(hist: deque, T_abs: int, feature: float) -> None:
    stamp = int(T_abs)
    value = float(feature)
    if not math.isfinite(value):
        return
    if hist and _valid_stamp(hist[-1]):
        last_stamp = int(hist[-1][0])
        if last_stamp == stamp:
            hist[-1] = (stamp, value)
            return
        if last_stamp < stamp:
            hist.append((stamp, value))
            return
    merged = dedupe_history(list(hist) + [(stamp, value)])
    hist.clear()
    hist.extend(merged)


def _c1_daily_inputs(data: LiveData, T_abs: int):
    decision_ord = int(T_abs) // MINUTES - 1
    decision_bar = data.daily_bars.get(decision_ord)
    if decision_bar is None:
        return SignalInputs(), {}, False
    prior: list[tuple[float, float, float, float]] = []
    prior_starts: list[int] = []
    ordinal = decision_ord - 1
    contiguous = True
    while len(prior) < 20:
        bar = data.daily_bars.get(ordinal)
        if bar is None:
            contiguous = False
            break
        prior.append(bar)
        prior_starts.append(abs_minutes_to_ms(ordinal * MINUTES))
        ordinal -= 1
    prior.reverse()
    prior_starts.reverse()
    stamps = {
        'decision_bar_start_ms': int(
            abs_minutes_to_ms(decision_ord * MINUTES)),
        'prior_bar_starts_ms': prior_starts,
    }
    if len(prior) < 20:
        contiguous = False
    inputs = SignalInputs(
        prior_daily_bars=tuple(prior),
        decision_daily_bar=decision_bar,
    )
    return inputs, stamps, contiguous


def _valid_positive(value) -> bool:
    if value is None:
        return False
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(number) and number > 0.0


def _valid_hour_pair(mapping_a: dict, mapping_b: dict,
                     ts_ms: int) -> bool:
    return (_valid_positive(mapping_a.get(ts_ms))
            and _valid_positive(mapping_b.get(ts_ms)))


def evaluate_component_live(component: str, T_abs: int,
                            histories: dict, data: LiveData,
                            source_statuses: dict | None = None
                            ) -> tuple[ComponentDecision, dict]:
    """Evaluate one component at T with data truncated to what was known."""
    if not _is_scheduled(component, T_abs):
        return ComponentDecision(
            component=component, decision_abs=int(T_abs), feature=None,
            thresholds=None, side=0, valid=False,
            reason='not_decision_slot'), {}
    if source_statuses:
        for source in COMPONENT_SOURCES[component]:
            status = source_statuses.get(source)
            if status and not status.get('ok', True):
                error_type = status.get('error_type', 'input_unavailable')
                return ComponentDecision(
                    component=component, decision_abs=int(T_abs),
                    feature=None, thresholds=None, side=0, valid=False,
                    reason=f'{error_type}:{source}'), {}
    T_ms = abs_minutes_to_ms(T_abs)
    if component == 'C1':
        inputs, stamps, _contiguous = _c1_daily_inputs(data, T_abs)
        decision = evaluate_component_signal('C1', T_abs, inputs)
        return decision, stamps
    history = _unique_history_list(histories.get(component, ()))
    if component == 'C2':
        cutoff = T_ms - MS_MINUTE
        last_index = (cutoff - 1) // FUNDING_GRID_MS
        candidates = [(last_index - i) * FUNDING_GRID_MS for i in range(3)]
        view = {stamp: float(data.funding_rates[stamp])
                for stamp in candidates
                if stamp in data.funding_rates and stamp <= T_ms}
        stamps = {'funding_stamps_ms': sorted(view)}
        inputs = SignalInputs(history=history, funding_rates=view)
        decision = evaluate_component_signal('C2', T_abs, inputs)
        return decision, stamps
    if component == 'C3':
        lo_ms = T_ms - 61 * MS_MINUTE
        lo = int(np.searchsorted(data.metrics_ts, lo_ms, side='left'))
        hi = int(np.searchsorted(data.metrics_ts, T_ms, side='right'))
        ts_slice = data.metrics_ts[lo:hi]
        cols = {name: values[lo:hi]
                for name, values in data.metrics_cols.items()}
        metrics = MetricSeries(ts_slice, cols)
        stamps = {}
        if ts_slice.size:
            idx = lookup_snapshot(ts_slice, T_abs)
            if idx is not None:
                snapshot_ts = int(ts_slice[idx])
                if snapshot_ts <= T_ms:
                    stamps = {'metric_snapshot_ts_ms': snapshot_ts}
        inputs = SignalInputs(history=history, metrics=metrics)
        decision = evaluate_component_signal('C3', T_abs, inputs)
        return decision, stamps
    # C4: the latest T-1h spot and Coinbase candle must be published.
    latest_hour = T_ms - MS_HOUR
    if not _valid_hour_pair(data.coinbase_rows, data.spot_rows, latest_hour):
        return ComponentDecision(
            component='C4', decision_abs=int(T_abs), feature=None,
            thresholds=None, side=0, valid=False,
            reason='latest_hour_unpublished'), {
                'missing_latest_hour_ts_ms': int(latest_hour),
            }
    coin: dict[int, float] = {}
    spot: dict[int, float] = {}
    paired: list[int] = []
    for back in range(1, 169):
        stamp = T_ms - back * MS_HOUR
        if stamp >= T_ms:
            continue
        c_val = data.coinbase_rows.get(stamp)
        s_val = data.spot_rows.get(stamp)
        c_ok = _valid_positive(c_val)
        s_ok = _valid_positive(s_val)
        if c_ok:
            coin[stamp] = float(c_val)
        if s_ok:
            spot[stamp] = float(s_val)
        if c_ok and s_ok:
            paired.append(stamp)
    paired.sort()
    stamps = {'paired_hour_ts_ms': paired}
    inputs = SignalInputs(
        history=history,
        coinbase=HourlyCloseRows(coin),
        spot=HourlyCloseRows(spot),
    )
    decision = evaluate_component_signal('C4', T_abs, inputs)
    return decision, stamps


def build_feature_histories(history: HistoryState, data: LiveData,
                            start_T_abs: int, end_T_abs: int) -> None:
    for comp in ('C2', 'C3', 'C4'):
        history.feature_histories[comp] = deque()
    if end_T_abs < start_T_abs:
        return
    for T_abs in range(int(start_T_abs), int(end_T_abs) + 1, 240):
        for comp in ('C2', 'C3', 'C4'):
            if not _is_scheduled(comp, T_abs):
                continue
            hist = history.feature_histories[comp]
            _trim_history(hist, T_abs)
            decision, _ = evaluate_component_live(
                comp, T_abs, history.feature_histories, data, None)
            if decision.feature is not None and math.isfinite(
                    float(decision.feature)):
                _append_history(hist, T_abs, float(decision.feature))


def _append_pending_recompute(history: HistoryState, component: str,
                              T_abs: int, missing_ts_ms: int,
                              now_ms: int) -> None:
    for item in history.pending_recompute:
        if (item.get('component') == component
                and int(item.get('T_abs', -10**18)) == int(T_abs)):
            if not item.get('missing_ts_ms'):
                item['missing_ts_ms'] = int(missing_ts_ms)
            return
    if (component, int(T_abs)) in history.permanent_missing:
        return
    history.pending_recompute.append({
        'component': component, 'T_abs': int(T_abs),
        'missing_ts_ms': int(missing_ts_ms), 'added_at_ms': int(now_ms),
        'attempts': 0,
    })


def _deps_failed(component: str, statuses: dict | None) -> bool:
    if not statuses:
        return False
    for source in COMPONENT_SOURCES.get(component, ()):
        status = statuses.get(source)
        if status and not status.get('ok', True):
            return True
    return False


def _missing_hint(history: HistoryState, component: str,
                  T_abs: int) -> int:
    T_ms = abs_minutes_to_ms(T_abs)
    if component == 'C4':
        return T_ms - MS_HOUR
    if component == 'C3':
        return T_ms - 10 * MS_MINUTE
    return 0


def _ratio_pair_complete(history: HistoryState, ts_ms: int) -> bool:
    pair = history.metrics_raw.get(int(ts_ms))
    return (pair is not None and pair[0] is not None
            and pair[1] is not None)


def _process_pending_recompute(history: HistoryState, data: LiveData,
                               now_ms: int,
                               statuses: dict | None = None) -> None:
    if not history.pending_recompute:
        return
    cap = max(1, int(history.config.pending_recompute_max_runs))
    remaining: list[dict] = []
    for item in history.pending_recompute:
        component = str(item.get('component'))
        try:
            T_abs = int(item.get('T_abs'))
        except (TypeError, ValueError):
            continue
        missing_ts = int(item.get('missing_ts_ms') or
                         _missing_hint(history, component, T_abs))
        if _deps_failed(component, statuses):
            remaining.append(item)
            continue
        retriable = False
        available = True
        if component == 'C4':
            latest_hour = missing_ts or (abs_minutes_to_ms(T_abs) - MS_HOUR)
            available = _valid_hour_pair(
                history.coinbase_rows, history.spot_rows, latest_hour)
            retriable = not available
        elif component == 'C3':
            expected_ratio = missing_ts or (
                abs_minutes_to_ms(T_abs) - 10 * MS_MINUTE)
            available = _ratio_pair_complete(history, expected_ratio)
            retriable = not available
        if not available:
            decision, _ = evaluate_component_live(
                component, T_abs, history.feature_histories, data, None)
            if decision.feature is not None and math.isfinite(
                    float(decision.feature)):
                _append_history(history.feature_histories[component], T_abs,
                                float(decision.feature))
        else:
            decision, _ = evaluate_component_live(
                component, T_abs, history.feature_histories, data, None)
            if decision.feature is not None and math.isfinite(
                    float(decision.feature)):
                _append_history(history.feature_histories[component], T_abs,
                                float(decision.feature))
                history.permanent_missing.discard((component, T_abs))
                continue
            retriable = decision.reason == 'latest_hour_unpublished'
            if component == 'C3':
                expected_ratio = missing_ts or (
                    abs_minutes_to_ms(T_abs) - 10 * MS_MINUTE)
                retriable = retriable or not _ratio_pair_complete(
                    history, expected_ratio)
        if retriable:
            attempts = int(item.get('attempts', 0)) + 1
            if attempts < cap:
                item['attempts'] = attempts
                remaining.append(item)
            else:
                history.permanent_missing.add((component, T_abs))
        else:
            # The study itself marks this point missing (not a late input).
            history.permanent_missing.add((component, T_abs))
    history.pending_recompute = remaining


def _expected_slots(component: str, lower_abs: int, upper_abs: int):
    hours = COMPONENT_SPECS[component].hours
    first_day = int(lower_abs) // MINUTES
    last_day = int(upper_abs) // MINUTES
    for day in range(first_day, last_day + 1):
        base = day * MINUTES
        for hour in hours:
            stamp = base + hour * 60
            if int(lower_abs) <= stamp <= int(upper_abs):
                yield stamp


def _rebuild_missing_history(history: HistoryState, data: LiveData,
                             now_ms: int,
                             statuses: dict | None = None) -> None:
    cutoff = history.history_cutoff_T_abs
    if cutoff is None:
        return
    lower = int(cutoff) - WINDOW_DAYS * MINUTES
    pending_keys = {
        (str(item.get('component')), int(item.get('T_abs', -10**18)))
        for item in history.pending_recompute
    }
    for component in ('C2', 'C3', 'C4'):
        stamps = {int(stamp) for stamp, _ in
                  history.feature_histories[component]}
        for T_abs in _expected_slots(component, lower, int(cutoff)):
            if T_abs in stamps:
                continue
            key = (component, int(T_abs))
            if key in history.permanent_missing or key in pending_keys:
                continue
            hint = _missing_hint(history, component, T_abs)
            if _deps_failed(component, statuses):
                _append_pending_recompute(history, component, T_abs, hint,
                                          now_ms)
                pending_keys.add(key)
                continue
            decision, _ = evaluate_component_live(
                component, T_abs, history.feature_histories, data, None)
            if decision.feature is not None and math.isfinite(
                    float(decision.feature)):
                _append_history(history.feature_histories[component], T_abs,
                                float(decision.feature))
                continue
            if decision.reason == 'latest_hour_unpublished':
                _append_pending_recompute(history, component, T_abs, hint,
                                          now_ms)
                pending_keys.add(key)
                continue
            if (component == 'C3'
                    and not _ratio_pair_complete(history, hint)):
                history.metrics_pending_ts.add(int(hint))
                _append_pending_recompute(history, component, T_abs, hint,
                                          now_ms)
                pending_keys.add(key)
                continue
            history.permanent_missing.add(key)


def _retry_latest_for_T(history: HistoryState, fetcher: RetryingFetcher,
                        clock, statuses: dict, T_abs: int,
                        deadline_ms: int) -> None:
    T_ms = abs_minutes_to_ms(T_abs)
    latest_hour = T_ms - MS_HOUR
    expected_ratio = T_ms - 10 * MS_MINUTE

    def missing() -> tuple[bool, bool]:
        c4_missing = not _valid_hour_pair(
            history.coinbase_rows, history.spot_rows, latest_hour)
        pair = history.metrics_raw.get(expected_ratio)
        c3_missing = not (pair is not None and pair[0] is not None
                          and pair[1] is not None)
        return c4_missing, c3_missing

    while True:
        c4_missing, c3_missing = missing()
        if not c4_missing and not c3_missing:
            return
        if int(clock.now_ms()) >= int(deadline_ms):
            return
        if c4_missing:
            for name, action, rows in (
                    ('spot', topup_spot, history.spot_rows),
                    ('coinbase', topup_coinbase, history.coinbase_rows)):
                if _valid_positive(rows.get(latest_hour)):
                    continue
                status = statuses.get(name, {'ok': True})
                if status.get('ok') or status.get('error_type') in (
                        'input_unavailable', 'rate_limited'):
                    try:
                        action(history, fetcher, int(clock.now_ms()))
                    except (FetchError, RateLimitError, SchemaError,
                            ValueError) as exc:
                        statuses[name] = _classify_source_error(name, exc)
                    else:
                        statuses[name] = {'ok': True}
        if c3_missing:
            pair = history.metrics_raw.get(expected_ratio)
            if not (pair is not None and pair[0] is not None
                    and pair[1] is not None):
                history.metrics_pending_ts.add(int(expected_ratio))
                status = statuses.get('metrics', {'ok': True})
                if status.get('ok') or status.get('error_type') in (
                        'input_unavailable', 'rate_limited'):
                    try:
                        topup_metrics(history, fetcher,
                                      int(clock.now_ms()))
                    except (FetchError, RateLimitError, SchemaError,
                            ValueError) as exc:
                        statuses['metrics'] = _classify_source_error(
                            'metrics', exc)
                    else:
                        statuses['metrics'] = {'ok': True}
        new_c4, new_c3 = missing()
        if not new_c4 and not new_c3:
            return
        remaining = int(deadline_ms) - int(clock.now_ms())
        if remaining <= 0:
            return
        sleep_ms = min(10_000, remaining)
        if sleep_ms <= 0:
            return
        clock.sleep(sleep_ms / 1000.0)


def _pending_needed_ms(records: list[dict]) -> list[int]:
    decisions = {}
    entries = set()
    final_exits = set()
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
            entries.add(key)
        elif kind == 'exit' and record.get('funding_known') is True:
            final_exits.add(key)
    needed: list[int] = []
    for key, dec in decisions.items():
        if dec.get('late') is not False or dec.get('admitted') is not True:
            continue
        comp, T_abs = key
        if comp not in COMPONENT_SPECS:
            continue
        entry_abs = T_abs + 5
        exit_abs = entry_abs + COMPONENT_SPECS[comp].hold_minutes
        if key not in entries:
            needed.append(abs_minutes_to_ms(entry_abs))
        if key not in final_exits:
            needed.append(abs_minutes_to_ms(exit_abs))
    return needed


def _pending_funding_needed(history: HistoryState, records: list[dict],
                            now_ms: int) -> list[int]:
    decisions = {}
    entries = {}
    final_exits = set()
    for record in records:
        kind = record.get('record_type')
        comp = str(record.get('component'))
        try:
            T_abs = int(record.get('T_abs'))
        except (TypeError, ValueError):
            continue
        key = (comp, T_abs)
        if kind == 'decision':
            decisions[key] = record
        elif kind == 'entry':
            entries[key] = record
        elif kind == 'exit' and record.get('funding_known') is True:
            final_exits.add(key)
    now_abs = ms_to_abs_minutes(now_ms)
    missing: set[int] = set()
    for key, dec in decisions.items():
        if dec.get('late') is not False or dec.get('admitted') is not True:
            continue
        comp, T_abs = key
        if comp not in COMPONENT_SPECS or key not in entries:
            continue
        if key in final_exits:
            continue
        entry_abs = int(entries[key].get('entry_abs', T_abs + 5))
        exit_abs = entry_abs + COMPONENT_SPECS[comp].hold_minutes
        if exit_abs > now_abs:
            continue
        entry_ms = abs_minutes_to_ms(entry_abs)
        exit_ms = abs_minutes_to_ms(exit_abs)
        stamp = (entry_ms // FUNDING_GRID_MS + 1) * FUNDING_GRID_MS
        while stamp <= exit_ms:
            if stamp not in history.funding_rates:
                missing.add(int(stamp))
            stamp += FUNDING_GRID_MS
    return sorted(missing)


def _record_base_times(record: dict, T_abs: int, clock,
                       code_hash: str, sha: str | None) -> dict:
    now_ms = int(clock.now_ms())
    record.update({
        'T_abs': int(T_abs),
        'decision_time': abs_to_iso(int(T_abs)),
        'recorded_at_ms': now_ms,
        'recorded_at': ms_to_iso(now_ms),
        'git_sha': sha,
        'signal_code_hash': code_hash,
    })
    return record


def _reconstruct_admission(records: list[dict]) -> dict[str, int]:
    on_time = [
        r for r in records
        if r.get('record_type') == 'decision'
        and r.get('late') is False and r.get('admitted') is True
    ]
    on_time.sort(key=lambda r: (int(r.get('T_abs', 0)),
                                int(r.get('seq', 0))))
    next_allowed: dict[str, int] = {}
    for record in on_time:
        comp = str(record.get('component'))
        if comp not in COMPONENT_SPECS:
            continue
        entry_abs = int(record['T_abs']) + 5
        next_allowed[comp] = entry_abs + COMPONENT_SPECS[comp].hold_minutes
    return next_allowed


def _process_outcomes(history: HistoryState, writer: ChainWriter,
                      records: list[dict], clock, code_hash: str,
                      sha: str | None) -> int:
    decisions = {}
    entries: dict[tuple[str, int], dict] = {}
    final_exits: set[tuple[str, int]] = set()
    for record in records:
        kind = record.get('record_type')
        comp = str(record.get('component'))
        try:
            T_abs = int(record.get('T_abs'))
        except (TypeError, ValueError):
            continue
        key = (comp, T_abs)
        if kind == 'decision':
            decisions[key] = record
        elif kind == 'entry':
            entries[key] = record
        elif kind == 'exit' and record.get('funding_known') is True:
            final_exits.add(key)
    appended = 0
    ordered = sorted(
        decisions.items(),
        key=lambda item: (int(item[1]['T_abs']) + 5, item[0][0],
                          int(item[1].get('seq', 0))))
    for (comp, T_abs), decision in ordered:
        if (decision.get('late') is not False
                or decision.get('admitted') is not True):
            continue
        side = int(decision.get('side') or 0)
        if side not in (-1, 1) or comp not in COMPONENT_SPECS:
            continue
        entry_abs = T_abs + 5
        exit_abs = entry_abs + COMPONENT_SPECS[comp].hold_minutes
        key = (comp, T_abs)
        entry_price = history.recent_opens.get(abs_minutes_to_ms(entry_abs))
        if key not in entries:
            if _valid_positive(entry_price):
                now_ms = int(clock.now_ms())
                record = {
                    'record_type': 'entry',
                    'component': comp,
                    'T_abs': int(T_abs),
                    'decision_time': abs_to_iso(T_abs),
                    'entry_abs': int(entry_abs),
                    'entry_time': abs_to_iso(entry_abs),
                    'side': int(side),
                    'entry_price': float(entry_price),
                    'recorded_at_ms': now_ms,
                    'recorded_at': ms_to_iso(now_ms),
                    'git_sha': sha,
                    'signal_code_hash': code_hash,
                }
                appended_record = writer.append(record)
                records.append(appended_record)
                entries[key] = appended_record
                appended += 1
        entry_record = entries.get(key)
        if entry_record is None or key in final_exits:
            continue
        exit_price = history.recent_opens.get(abs_minutes_to_ms(exit_abs))
        if not _valid_positive(exit_price):
            continue
        entry_val = float(entry_record['entry_price'])
        exit_val = float(exit_price)
        gross = float(side) * (exit_val / entry_val - 1.0) * 10_000.0
        if not math.isfinite(gross):
            continue
        funding = compute_funding_settlements(
            side, entry_abs, exit_abs, history.funding_rates)
        if not funding['funding_known']:
            # Pending settlement: append exit only once funding is known.
            continue
        now_ms = int(clock.now_ms())
        record = {
            'record_type': 'exit',
            'component': comp,
            'T_abs': int(T_abs),
            'decision_time': abs_to_iso(T_abs),
            'entry_abs': int(entry_abs),
            'entry_time': abs_to_iso(entry_abs),
            'exit_abs': int(exit_abs),
            'exit_time': abs_to_iso(exit_abs),
            'side': int(side),
            'entry_price': entry_val,
            'exit_price': exit_val,
            'status': 'scored',
            'gross_bps': float(gross),
            'gross_bps_quarter': float(gross / 4.0),
            'funding_known': True,
            'funding_rate_sum': funding['funding_rate_sum'],
            'funding_bps': funding['funding_bps'],
            'funding_bps_quarter': funding['funding_bps_quarter'],
            'funding_settlements': funding['funding_settlements'],
            'missing_funding_ts_ms': [],
            'recorded_at_ms': now_ms,
            'recorded_at': ms_to_iso(now_ms),
            'git_sha': sha,
            'signal_code_hash': code_hash,
        }
        appended_record = writer.append(record)
        records.append(appended_record)
        final_exits.add(key)
        appended += 1
    return appended


def _write_heartbeat(state_dir: Path, clock, records: list[dict],
                     exit_code: int, reason: str) -> None:
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    now_ms = int(clock.now_ms())
    on_time = [
        r for r in records
        if r.get('record_type') == 'decision' and r.get('late') is False
    ]
    last_T = max((int(r['T_abs']) for r in on_time), default=None)
    payload = {
        'last_run_ms': now_ms,
        'last_run': ms_to_iso(now_ms),
        'last_on_time_T_abs': last_T,
        'last_on_time_T': abs_to_iso(last_T) if last_T is not None else None,
        'exit_code': int(exit_code),
        'reason': str(reason),
    }
    temp = state_dir / f'.heartbeat.json.tmp.{os.getpid()}'
    data = json.dumps(payload, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=False, allow_nan=False).encode('utf-8')
    with open(temp, 'wb') as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, state_dir / 'heartbeat.json')


def _merge_blocked_hosts(history: HistoryState,
                         fetcher: RetryingFetcher, now_ms: int) -> None:
    merged: dict[str, dict] = {}
    for host, info in history.blocked_hosts.items():
        if isinstance(info, dict) and int(info.get('until_ms', 0)) > now_ms:
            merged[str(host)] = dict(info)
    for host, info in fetcher.rate_limit_until.items():
        if int(info.get('until_ms', 0)) > now_ms:
            existing = merged.get(str(host))
            if existing is None or int(info.get('until_ms', 0)) >= int(
                    existing.get('until_ms', 0)):
                merged[str(host)] = dict(info)
    history.blocked_hosts = merged


def _outage_detected(history: HistoryState, now_ms: int) -> bool:
    for attr in ('kline_through_ms', 'metrics_through_ms',
                 'spot_through_ms', 'coinbase_through_ms',
                 'funding_through_ms'):
        value = getattr(history, attr, None)
        if value is not None and int(now_ms) - int(value) > 2 * MS_DAY:
            return True
    return False


def _successfully_initialized(state_dir: Path) -> bool:
    if not (Path(state_dir) / 'history.json').is_file():
        return False
    try:
        history = HistoryState.load(state_dir)
    except Exception:
        return False
    return history.initialized_at_ms is not None


def init_locked(paths, state_dir: Path, config: LiveConfig, clock,
                transport) -> int:
    state_dir = Path(state_dir)
    records_path = state_dir / 'records.jsonl'
    if _successfully_initialized(state_dir):
        raise ValueError('state already initialized; init refused')
    chain = load_chain(records_path)
    if not chain.valid:
        raise HistoryError('; '.join(chain.issues))
    now_ms = int(clock.now_ms())
    fetcher = RetryingFetcher(
        transport, clock, now_ms + 120_000,
        max_attempts=config.max_attempts, backoff_s=config.backoff_s,
        request_timeout_s=config.request_timeout_s,
        max_requests=config.outage_max_requests)
    server_ms = fetch_server_time(fetcher)
    local_ms = int(clock.now_ms())
    if abs(local_ms - server_ms) > int(config.clock_skew_ms):
        raise ClockSkewError(
            f'local clock skew {local_ms - server_ms} ms exceeds '
            f'{config.clock_skew_ms} ms vs Binance server time')
    T_init = current_4h_slot(now_ms)
    cutoff_target = T_init - 240
    cutoff_day = abs_to_date(cutoff_target)
    history_start_day = cutoff_day - timedelta(days=int(config.history_days))
    history = load_stored_init_raw(paths, history_start_day, now_ms, config)
    history.initialized_at_ms = now_ms
    history.updated_at_ms = now_ms
    statuses = topup_all(history, fetcher, clock, now_ms)
    failures = {name: status for name, status in statuses.items()
                if not status.get('ok')}
    for name, status in failures.items():
        history.source_errors.append({
            'recorded_at_ms': int(clock.now_ms()),
            'command': 'init', 'source': name,
            'error_type': status.get('error_type'),
            'message': status.get('message'),
        })
    if failures:
        summary = ', '.join(f'{name}:{status.get("error_type")}'
                            for name, status in sorted(failures.items()))
        raise FatalRunError(f'init refused: source unavailable: {summary}')
    data = LiveData.from_history(history)
    start_T = history_start_day.toordinal() * MINUTES
    build_feature_histories(history, data, start_T, cutoff_target)
    history.history_cutoff_T_abs = int(cutoff_target)
    history.last_record_seq = len(chain.records)
    history.last_record_hash = (str(chain.records[-1]['hash'])
                                if chain.records else GENESIS_HASH)
    history.updated_at_ms = int(clock.now_ms())
    history.prune(now_ms)
    history.save(state_dir)
    gap_text = ''
    if history.gaps.get('ratios'):
        gap_text = ' ratios_gap=' + ','.join(
            f'{abs_to_iso(ms_to_abs_minutes(a))}..'
            f'{abs_to_iso(ms_to_abs_minutes(b))}'
            for a, b in history.gaps['ratios'])
    print(f'init: history_cutoff={abs_to_iso(cutoff_target)} '
          f'features=C2:{len(history.feature_histories["C2"])},'
          f'C3:{len(history.feature_histories["C3"])},'
          f'C4:{len(history.feature_histories["C4"])} '
          f'daily_bars={len(history.daily_bars)}'
          f'{gap_text}')
    return 0


def run_locked(state_dir: Path, config: LiveConfig, clock,
               transport) -> int:
    state_dir = Path(state_dir)
    records_path = state_dir / 'records.jsonl'
    chain = load_chain(records_path)
    if not chain.valid:
        raise HistoryError('; '.join(chain.issues))
    history = HistoryState.load(state_dir, config)
    if history.history_cutoff_T_abs is None:
        raise HistoryError('history missing cutoff; run init first')
    stored_seq = int(history.last_record_seq or 0)
    actual_seq = len(chain.records)
    if stored_seq > 0:
        if actual_seq < stored_seq:
            raise TailIntegrityError(
                f'records log shorter than stored tail: log seq={actual_seq} '
                f'< history last_record_seq={stored_seq}')
        expected_hash = str(history.last_record_hash or '')
        if expected_hash and chain.records[stored_seq - 1].get(
                'hash') != expected_hash:
            raise TailIntegrityError(
                f'records hash at stored sequence {stored_seq} differs from '
                'history last_record_hash')
    writer = ChainWriter.from_chain(records_path, chain)
    now_ms = int(clock.now_ms())
    T_current = current_4h_slot(now_ms)
    deadline_t4 = abs_minutes_to_ms(T_current + 4)
    if now_ms < deadline_t4:
        deadline = deadline_t4
    else:
        # Late run: preserve time for every source/outcome, still short-lived.
        deadline = now_ms + 120_000
    max_requests = (config.outage_max_requests
                    if _outage_detected(history, now_ms)
                    else config.max_requests)
    fetcher = RetryingFetcher(
        transport, clock, deadline,
        max_attempts=config.max_attempts, backoff_s=config.backoff_s,
        request_timeout_s=config.request_timeout_s,
        max_requests=max_requests,
        blocked_hosts=history.blocked_hosts)
    try:
        server_ms = fetch_server_time(fetcher)
    except RateLimitError:
        _merge_blocked_hosts(history, fetcher, int(clock.now_ms()))
        history.save(state_dir)
        raise
    local_ms = int(clock.now_ms())
    if abs(local_ms - server_ms) > int(config.clock_skew_ms):
        raise ClockSkewError(
            f'local clock skew {local_ms - server_ms} ms exceeds '
            f'{config.clock_skew_ms} ms vs Binance server time')
    records = list(chain.records)
    needed_ms = _pending_needed_ms(records)
    needed_funding_ms = _pending_funding_needed(history, records, now_ms)
    statuses = topup_all(history, fetcher, clock, now_ms,
                         needed_ms=needed_ms,
                         needed_funding_ms=needed_funding_ms)
    _merge_blocked_hosts(history, fetcher, int(clock.now_ms()))
    failed = {name: status for name, status in statuses.items()
              if not status.get('ok')}
    if len(failed) == len(statuses):
        history.save(state_dir)
        raise FatalRunError('all data sources failed in this run')
    for name, status in failed.items():
        history.source_errors.append({
            'recorded_at_ms': int(clock.now_ms()),
            'command': 'run', 'source': name,
            'error_type': status.get('error_type'),
            'message': status.get('message'),
            'status_code': status.get('status_code'),
            'retry_after_s': status.get('retry_after_s'),
        })
    history.source_errors = history.source_errors[-50:]
    existing_keys = {
        (str(r.get('component')), int(r.get('T_abs')))
        for r in records if r.get('record_type') == 'decision'
    }
    last_cutoff = int(history.history_cutoff_T_abs)
    decision_Ts = [
        int(r['T_abs']) for r in records
        if r.get('record_type') == 'decision'
        and r.get('T_abs') is not None
    ]
    normal_start = last_cutoff + 240
    if decision_Ts and max(decision_Ts) + 240 < normal_start:
        slots_start = max(decision_Ts) + 240
    else:
        slots_start = normal_start
    slots = (list(range(slots_start, T_current + 1, 240))
             if slots_start <= T_current else [])
    if (slots and slots[-1] == T_current
            and any((comp, T_current) not in existing_keys
                    for comp in ('C3', 'C4'))):
        _retry_latest_for_T(history, fetcher, clock, statuses, T_current,
                            deadline)
    _merge_blocked_hosts(history, fetcher, int(clock.now_ms()))
    data = LiveData.from_history(history)
    _process_pending_recompute(history, data, int(clock.now_ms()), statuses)
    _rebuild_missing_history(history, data, int(clock.now_ms()), statuses)
    existing_decisions = {
        (str(r.get('component')), int(r.get('T_abs'))): r
        for r in records if r.get('record_type') == 'decision'
    }
    next_allowed = _reconstruct_admission(records)
    code_hash = signal_code_hash()
    sha = git_sha()
    for slot_T in slots:
        for comp in COMPONENT_IDS:
            key = (comp, slot_T)
            if comp in ('C2', 'C3', 'C4'):
                _trim_history(history.feature_histories[comp], slot_T)
            if key in existing_decisions:
                record = existing_decisions[key]
                if comp in ('C2', 'C3', 'C4'):
                    feat = record.get('feature')
                    if feat is not None and math.isfinite(float(feat)):
                        hist = history.feature_histories[comp]
                        if not (hist and _valid_stamp(hist[-1])
                                and int(hist[-1][0]) == slot_T):
                            _append_history(hist, slot_T, float(feat))
                    elif _is_scheduled(comp, slot_T):
                        reason = str(record.get('validity_reason') or '')
                        if reason.startswith(('input_', 'rate_limited:')) \
                                or reason == 'latest_hour_unpublished':
                            _append_pending_recompute(
                                history, comp, slot_T,
                                _missing_hint(history, comp, slot_T),
                                int(clock.now_ms()))
                continue
            decision, input_ts = evaluate_component_live(
                comp, slot_T, history.feature_histories, data, statuses)
            if comp in ('C2', 'C3', 'C4') and decision.feature is not None \
                    and math.isfinite(float(decision.feature)):
                _append_history(history.feature_histories[comp], slot_T,
                                float(decision.feature))
            if comp in ('C2', 'C3', 'C4') and _is_scheduled(comp, slot_T):
                if _deps_failed(comp, statuses) and decision.feature is None:
                    _append_pending_recompute(
                        history, comp, slot_T,
                        _missing_hint(history, comp, slot_T),
                        int(clock.now_ms()))
                elif comp == 'C4' and \
                        decision.reason == 'latest_hour_unpublished':
                    _append_pending_recompute(
                        history, 'C4', slot_T,
                        abs_minutes_to_ms(slot_T) - MS_HOUR,
                        int(clock.now_ms()))
                elif comp == 'C3':
                    expected_ratio = abs_minutes_to_ms(slot_T) - 10 * MS_MINUTE
                    if not _ratio_pair_complete(history, expected_ratio):
                        history.metrics_pending_ts.add(expected_ratio)
                        _append_pending_recompute(
                            history, 'C3', slot_T, expected_ratio,
                            int(clock.now_ms()))
            now_rec = int(clock.now_ms())
            if slot_T < T_current:
                late = True
            else:
                late = now_rec >= abs_minutes_to_ms(slot_T + 5)
            scheduled = _is_scheduled(comp, slot_T)
            side = int(decision.side)
            valid = bool(decision.valid)
            admitted = False
            blocked_reason: str | None = None
            if not scheduled:
                admission_status = 'blocked'
                blocked_reason = 'not_slot'
            elif late:
                admission_status = 'blocked'
                blocked_reason = 'late_missed'
            elif not valid:
                admission_status = 'blocked'
                blocked_reason = decision.reason or 'invalid'
            elif side == 0:
                admission_status = 'blocked'
                blocked_reason = decision.reason or 'no_signal'
            else:
                entry_abs = slot_T + 5
                hold = COMPONENT_SPECS[comp].hold_minutes
                previous = next_allowed.get(comp)
                if previous is None or entry_abs >= previous:
                    admitted = True
                    admission_status = 'admitted'
                    blocked_reason = None
                    next_allowed[comp] = entry_abs + hold
                else:
                    admission_status = 'blocked'
                    blocked_reason = 'overlap'
            record = {
                'record_type': 'decision',
                'component': comp,
                'feature': decision.feature,
                'thresholds': decision.thresholds,
                'side': side,
                'valid': valid,
                'validity_reason': decision.reason,
                'reason': decision.reason,
                'admitted': bool(admitted),
                'admission_status': admission_status,
                'blocked_reason': blocked_reason,
                'late': bool(late),
                'input_timestamps_used': input_ts,
            }
            _record_base_times(record, slot_T, clock, code_hash, sha)
            appended_record = writer.append(record)
            records.append(appended_record)
            existing_decisions[key] = appended_record
        history.history_cutoff_T_abs = int(slot_T)
        history.updated_at_ms = int(clock.now_ms())
    _process_pending_recompute(history, data, int(clock.now_ms()), statuses)
    _rebuild_missing_history(history, data, int(clock.now_ms()), statuses)
    _process_outcomes(history, writer, records, clock, code_hash, sha)
    _merge_blocked_hosts(history, fetcher, int(clock.now_ms()))
    history.history_cutoff_T_abs = int(history.history_cutoff_T_abs)
    history.last_record_seq = writer.last_seq
    history.last_record_hash = writer.last_hash
    history.updated_at_ms = int(clock.now_ms())
    history.prune(int(clock.now_ms()))
    history.save(state_dir)
    _write_heartbeat(state_dir, clock, records, 0, 'ok')
    return 0


__all__ = [
    'COMPONENT_SOURCES', '_write_heartbeat', 'build_feature_histories',
    'evaluate_component_live', 'git_sha', 'init_locked', 'run_locked',
    'signal_code_hash',
]
