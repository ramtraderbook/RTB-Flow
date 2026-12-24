"""Verifier reverify cases for the BTC combo live logger (R1-R10).

Synthetic only: fake HTTP/clock, temp state dirs, no network.
"""
from __future__ import annotations

from datetime import date, timedelta
import importlib.util
import json
import math
import os
from pathlib import Path
import random
from urllib.parse import urlparse

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

_HERE = Path(__file__).parent
_spec1 = importlib.util.spec_from_file_location(
    'cl_reverify_main', _HERE / 'test_combo_live.py')
_cl = importlib.util.module_from_spec(_spec1)
_spec1.loader.exec_module(_cl)
_spec2 = importlib.util.spec_from_file_location(
    'cl_reverify_reg', _HERE / 'test_combo_live_regressions.py')
_reg = importlib.util.module_from_spec(_spec2)
_spec2.loader.exec_module(_reg)

FakeClock = _cl.FakeClock
END_DAY = _cl.END_DAY
START_DAY = _cl.START_DAY
MS_MIN = _cl.MS_MIN
MS_HOUR = _cl.MS_HOUR
MS_DAY = _cl.MS_DAY
FUNDING_URL = _cl.FUNDING_URL
TOP_URL = _cl.TOP_URL
GLOBAL_URL = _cl.GLOBAL_URL
SPOT_URL = _cl.SPOT_URL
COINBASE_URL = _cl.COINBASE_URL
KLINES_URL = _cl.KLINES_URL
TIME_URL = _cl.TIME_URL

abs_min = _cl.abs_min
abs_ms = _cl.abs_ms
utc_ms = _cl.utc_ms


class ReverifyTransport(_reg.RegressionTransport):
    def __init__(self, clock, source=None):
        super().__init__(clock, source)
        self.held_kline: dict[int, int] = {}
        self.held_spot: dict[int, int] = {}

    def get_json(self, url: str, params: dict, timeout_s: float):
        payload = super().get_json(url, params, timeout_s)
        if isinstance(payload, list):
            now = self.clock.now_ms()
            if url == KLINES_URL and self.held_kline:
                payload = [
                    row for row in payload
                    if not (row and row[0] in self.held_kline
                            and now < self.held_kline[row[0]])
                ]
            elif url == SPOT_URL and self.held_spot:
                payload = [
                    row for row in payload
                    if not (row and row[0] in self.held_spot
                            and now < self.held_spot[row[0]])
                ]
        return payload


def _clock(day: date, hour: int, minute: int = 0):
    return _cl._make_clock(day, hour, minute)


def _read_records(state: Path):
    return _cl._read_records(state)


@pytest.fixture(scope='module')
def base_paths(tmp_path_factory):
    root = tmp_path_factory.mktemp('combo_live_reverify_base')
    return _reg._make_paths(_cl._build_stored_fixture(root))


# ------------------------------------------------------------- verifier cases


def test_a_13_consecutive_runs_c1_valid_on_time_three_midnights(
        base_paths, tmp_path):
    from backend_nautilus.analysis.combo_live import (
        LiveConfig, init_command, run_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    start_ms = utc_ms(END_DAY, 0, 1)
    clock = FakeClock(start_ms)
    transport = ReverifyTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    for step in range(13):
        clock.now = start_ms + step * 4 * MS_HOUR
        assert run_command(state, config=cfg, clock=clock,
                           transport=transport) == 0
    records = _read_records(state)
    by_key = {(r.get('component'), int(r.get('T_abs', -1))): r
              for r in records if r.get('record_type') == 'decision'}
    for offset in range(3):
        midnight = abs_min(END_DAY + timedelta(days=offset), 0)
        rec = by_key.get(('C1', midnight))
        assert rec is not None, f'missing C1 decision at midnight +{offset}'
        assert rec['valid'] is True
        assert rec['late'] is False
        assert rec['validity_reason'] != 'invalid_bar'


@pytest.mark.parametrize(
    ('source_url', 'component', 'step_minutes'),
    [
        (COINBASE_URL, 'C4', 240),
        (SPOT_URL, 'C4', 240),
        (FUNDING_URL, 'C2', 480),
        (TOP_URL, 'C3', 240),
    ])
def test_b_source_outage_runs_1_4_recovers_all_history_points(
        base_paths, tmp_path, source_url, component, step_minutes):
    from backend_nautilus.analysis.combo_live import (
        HistoryState, LiveConfig, init_command, run_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    start_ms = utc_ms(END_DAY, 0, 1)
    clock = FakeClock(start_ms)
    transport = ReverifyTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    for run_index in range(10):
        clock.now = start_ms + run_index * 4 * MS_HOUR
        if run_index < 4:
            transport.fail_always.add(source_url)
        else:
            transport.fail_always.discard(source_url)
        assert run_command(state, config=cfg, clock=clock,
                           transport=transport) == 0
    history = HistoryState.load(state, cfg)
    points = {int(stamp) for stamp, _ in
              history.feature_histories[component]}
    T0 = abs_min(END_DAY, 0)
    expected = [T0 + k * step_minutes
                for k in range(2160 // step_minutes + 1)]
    missing = [T for T in expected if T not in points]
    assert not missing, (component, source_url, missing)


def test_c_removed_last_four_lines_blocks_next_run(base_paths, tmp_path):
    from backend_nautilus.analysis.combo_live import (
        LiveConfig, init_command, run_command, verify_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    start_ms = utc_ms(END_DAY, 0, 1)
    clock = FakeClock(start_ms)
    transport = ReverifyTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    for step in range(3):
        clock.now = start_ms + step * 4 * MS_HOUR
        assert run_command(state, config=cfg, clock=clock,
                           transport=transport) == 0
    path = state / 'records.jsonl'
    lines = path.read_bytes().splitlines(keepends=True)
    assert len(lines) > 4
    path.write_bytes(b''.join(lines[:-4]))
    after_cut = len(_read_records(state))
    clock.now = start_ms + 3 * 4 * MS_HOUR
    rc = run_command(state, config=cfg, clock=clock, transport=transport)
    assert rc != 0
    assert len(_read_records(state)) == after_cut
    hb = json.loads((state / 'heartbeat.json').read_text(encoding='utf-8'))
    assert hb['exit_code'] != 0
    assert hb['reason']
    assert verify_command(state) != 0


def test_d_withheld_2359_minute_refetched_after_release(base_paths, tmp_path):
    from backend_nautilus.analysis.combo_live import (
        HistoryState, LiveConfig, init_command, run_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    start_ms = utc_ms(END_DAY, 0, 1)
    clock = FakeClock(start_ms)
    transport = ReverifyTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    withheld_ts = abs_ms(END_DAY, 23, 59)
    transport.held_kline[withheld_ts] = utc_ms(END_DAY + timedelta(days=1),
                                               0, 3)
    for step in range(8):
        clock.now = start_ms + step * 4 * MS_HOUR
        assert run_command(state, config=cfg, clock=clock,
                           transport=transport) == 0
    history = HistoryState.load(state, cfg)
    assert END_DAY.toordinal() in history.daily_bars


def test_e_coinbase_down_12_runs_health_fails_naming_c4(
        base_paths, tmp_path, capsys):
    from backend_nautilus.analysis.combo_live import (
        LiveConfig, health_command, init_command, run_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    start_ms = utc_ms(END_DAY, 0, 1)
    clock = FakeClock(start_ms)
    transport = ReverifyTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    transport.fail_always.add(COINBASE_URL)
    for step in range(12):
        clock.now = start_ms + step * 4 * MS_HOUR
        assert run_command(state, config=cfg, clock=clock,
                           transport=transport) == 0
    capsys.readouterr()
    rc = health_command(state, clock=clock)
    out = capsys.readouterr().out
    assert rc == 3
    assert 'C4' in out
    assert len(out.strip().splitlines()) == 1


# --------------------------------------------------------------- R1/R3/R6


def test_r3_health_and_status_component_validity(base_paths, tmp_path,
                                                 capsys):
    from backend_nautilus.analysis.combo_live import (
        LiveConfig, health_command, init_command, run_command,
        status_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    start_ms = utc_ms(END_DAY, 0, 1)
    clock = FakeClock(start_ms)
    transport = ReverifyTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    # One healthy on-time run then status shows last valid per component.
    clock.now = start_ms
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    capsys.readouterr()
    status_command(state, clock=clock)
    status_out = capsys.readouterr().out
    for comp in ('C1', 'C2', 'C3', 'C4'):
        assert comp in status_out
    assert 'last_valid' in status_out.lower()
    # Funding down for all on-time decisions of C2 in last 24h.
    transport.fail_always.add(FUNDING_URL)
    for step in range(1, 9):
        clock.now = start_ms + step * 4 * MS_HOUR
        assert run_command(state, config=cfg, clock=clock,
                           transport=transport) == 0
    capsys.readouterr()
    rc = health_command(state, clock=clock)
    out = capsys.readouterr().out
    assert rc == 3
    assert 'C2' in out
    assert 'C4' not in out.split('health: FAIL', 1)[1]


def test_r6_corrupt_history_rebuild_still_records_missed_slots(
        base_paths, tmp_path):
    from backend_nautilus.analysis.combo_live import (
        LiveConfig, init_command, run_command, verify_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    start_ms = utc_ms(END_DAY, 0, 1)
    clock = FakeClock(start_ms)
    transport = ReverifyTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    for step in range(2):
        clock.now = start_ms + step * 4 * MS_HOUR
        assert run_command(state, config=cfg, clock=clock,
                           transport=transport) == 0
    (state / 'history.json').write_text('{corrupt', encoding='utf-8')
    clock.now = utc_ms(END_DAY, 12, 1)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    records = _read_records(state)
    keys = {(r.get('component'), int(r.get('T_abs', -1))): r
            for r in records if r.get('record_type') == 'decision'}
    for T_abs in (abs_min(END_DAY, 8), abs_min(END_DAY, 12)):
        for comp in ('C1', 'C2', 'C3', 'C4'):
            assert (comp, T_abs) in keys, (comp, T_abs)
    assert keys[('C3', abs_min(END_DAY, 8))]['late'] is True
    assert verify_command(state) == 0


# ------------------------------------------------------------------ R4/R7/R8/R9


def test_r4_init_with_old_1m_files_fills_or_reports_hole(tmp_path):
    from backend_nautilus.analysis.combo_live import (
        HistoryState, LiveConfig, init_command,
    )
    root = tmp_path / 'stored'
    raw = _cl._build_stored_fixture(root)
    paths = _reg._make_paths(raw)
    # Init 9 days after the latest stored 1m kline (newest files >5 days old).
    clock = _clock(END_DAY + timedelta(days=10), 12, 1)
    transport = ReverifyTransport(clock)
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    assert init_command(paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    history = HistoryState.load(state, cfg)
    gaps = history.gaps.get('klines') or []
    missing = []
    for offset in range(2, 10):
        day = END_DAY + timedelta(days=offset)
        day_ord = day.toordinal()
        day_start_ms = abs_ms(day)
        day_end_ms = day_start_ms + MS_DAY
        if day_ord in history.daily_bars and day_ord in history.daily_marks:
            continue
        covered = any(int(a) <= day_start_ms and int(b) >= day_end_ms
                      for a, b in gaps)
        if not covered:
            missing.append(day.isoformat())
    assert not missing, missing


def test_r7_request_cap_bounded_ratio_refetch_and_range_merge(
        base_paths, tmp_path):
    from backend_nautilus.analysis.combo_live import (
        HistoryState, LiveConfig, init_command, run_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    start_ms = utc_ms(END_DAY, 0, 1)
    clock = FakeClock(start_ms)
    transport = ReverifyTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    # Normal run request count is capped.
    clock.now = start_ms + 4 * MS_HOUR
    transport.calls.clear()
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    assert 0 < len(transport.calls) <= 60
    # A ratio bar that never arrives is refetched only a bounded number of runs.
    T_missing = abs_min(END_DAY + timedelta(days=1), 0)
    expected_ts = abs_ms(END_DAY + timedelta(days=1), 0) - 10 * MS_MIN
    transport.held_ratio[(TOP_URL, expected_ts)] = 10**18
    touched_runs = []
    for run_index in range(10):
        clock.now = utc_ms(END_DAY + timedelta(days=1), 0, 1) + \
            run_index * 4 * MS_HOUR
        transport.calls.clear()
        assert run_command(state, config=cfg, clock=clock,
                           transport=transport) == 0
        touched = False
        for url, params in transport.calls:
            if url not in (TOP_URL, GLOBAL_URL):
                continue
            st = int(params.get('startTime', 0))
            en = int(params.get('endTime', 0))
            if st <= expected_ts <= en:
                touched = True
        touched_runs.append(touched)
    assert any(touched_runs)
    assert not any(touched_runs[-2:]), touched_runs
    history = HistoryState.load(state, cfg)
    assert expected_ts not in history.metrics_pending_ts


def test_r8_klines_first_per_source_time_share(base_paths, tmp_path):
    from backend_nautilus.analysis.combo_live import (
        LiveConfig, init_command, run_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    start_ms = utc_ms(END_DAY, 0, 1)
    clock = FakeClock(start_ms)
    transport = ReverifyTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    T_day = END_DAY + timedelta(days=1)
    T_abs = abs_min(T_day, 4)
    clock.now = utc_ms(T_day, 4, 3) + 40_000
    transport.fail_always.add(FUNDING_URL)
    transport.calls.clear()
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    non_time = [url for url, _ in transport.calls if url != TIME_URL]
    assert non_time and non_time[0] == KLINES_URL, non_time[:5]
    records = _read_records(state)
    c1 = [r for r in records if r.get('record_type') == 'decision'
          and r.get('component') == 'C1' and r.get('T_abs') == T_abs][0]
    assert c1['validity_reason'] != 'input_unavailable:klines'
    # One hanging provider (funding) does not eat the other sources' time.
    records = _read_records(state)
    c2 = [r for r in records if r.get('record_type') == 'decision'
          and r.get('component') == 'C2' and r.get('T_abs') == T_abs]
    if c2:
        assert c2[0]['valid'] is False


def test_r9_spot_coinbase_outage_over_40_days_is_paged(base_paths,
                                                       tmp_path):
    from backend_nautilus.analysis.combo_live import (
        HistoryState, LiveConfig, init_command, run_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    start_ms = utc_ms(END_DAY, 0, 1)
    clock = FakeClock(start_ms)
    transport = ReverifyTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    history = HistoryState.load(state, cfg)
    old = clock.now_ms() - 50 * MS_DAY
    history.spot_through_ms = old
    history.coinbase_through_ms = old
    history.save(state)
    clock.now = start_ms + 4 * MS_HOUR
    transport.calls.clear()
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    spot_calls = [p for u, p in transport.calls if u == SPOT_URL]
    coin_calls = [p for u, p in transport.calls if u == COINBASE_URL]
    assert spot_calls and coin_calls
    assert min(int(p.get('startTime', 10**18)) for p in spot_calls) <= old + MS_HOUR
    assert any(
        _cl.datetime.fromisoformat(str(p.get('start', '')).replace('Z', '+00:00')).timestamp() * 1000
        <= old + MS_HOUR for p in coin_calls)
    h2 = HistoryState.load(state, cfg)
    assert not h2.gaps.get('spot')
    assert not h2.gaps.get('coinbase')


def test_persisted_retry_after_skips_host_next_run(base_paths, tmp_path):
    from backend_nautilus.analysis.combo_live import (
        LiveConfig, init_command, run_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    start_ms = utc_ms(END_DAY, 0, 1)
    clock = FakeClock(start_ms)
    transport = ReverifyTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    clock.now = utc_ms(END_DAY, 4, 1)
    transport.rate_limit_url = COINBASE_URL
    transport.rate_limit_retry_after = '3600'
    transport.calls.clear()
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    assert sum(1 for u, _ in transport.calls if u == COINBASE_URL) == 1
    # Next run 10 minutes later must skip the persisted rate-limited host.
    transport.rate_limit_url = None
    transport._rate_limited = False
    clock.now = utc_ms(END_DAY, 4, 11)
    transport.calls.clear()
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    assert not any(urlparse(u).netloc == 'api.exchange.coinbase.com'
                   for u, _ in transport.calls)
    # After Retry-After expires the next run may call Coinbase again.
    clock.now = utc_ms(END_DAY, 5, 2)
    transport.calls.clear()
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    assert any(u == COINBASE_URL for u, _ in transport.calls)


# ------------------------------------------------------- randomized simulation


def _write_kline_day(path: Path, day: date) -> None:
    day_start = abs_ms(day)
    ts = [day_start + m * MS_MIN for m in range(1440)]
    vals = [_cl._kline_ohlcv(t) for t in ts]
    pq.write_table(pa.table({
        'open_time': pa.array(ts, type=pa.int64()),
        'open': pa.array([v[0] for v in vals], type=pa.float64()),
        'high': pa.array([v[1] for v in vals], type=pa.float64()),
        'low': pa.array([v[2] for v in vals], type=pa.float64()),
        'close': pa.array([v[3] for v in vals], type=pa.float64()),
        'volume': pa.array([v[4] for v in vals], type=pa.float64()),
        'close_time': pa.array([t + MS_MIN - 1 for t in ts],
                               type=pa.int64()),
        'quote_volume': pa.array([v[5] for v in vals], type=pa.float64()),
        'trades': pa.array([1] * 1440, type=pa.int64()),
        'taker_buy_volume': pa.array([5.0] * 1440, type=pa.float64()),
        'taker_buy_quote_volume': pa.array([500.0] * 1440,
                                           type=pa.float64()),
    }), path)


def _build_extended_fixture(root: Path):
    raw = _cl._build_stored_fixture(root)
    extra_end = END_DAY + timedelta(days=27)
    # Extend 1m klines.
    day = END_DAY + timedelta(days=2)
    while day <= extra_end:
        _write_kline_day(raw['data_dir'] / 'btcusdt' / 'klines_1m' /
                         f'{day.isoformat()}.parquet', day)
        day += timedelta(days=1)
    # Extend metrics.
    metrics_path = raw['metrics_file']
    table = pq.read_table(metrics_path)
    last_ts = int(max(table['ts'].to_pylist()))
    extra_ts = []
    ts = last_ts + 5 * MS_MIN
    end_ms = abs_ms(extra_end)
    while ts <= end_ms:
        extra_ts.append(ts)
        ts += 5 * MS_MIN
    if extra_ts:
        top = []
        glob = []
        for stamp in extra_ts:
            a, b = _cl._ratio_values(stamp)
            top.append(a)
            glob.append(b)
        n = len(extra_ts)
        extra = pa.table({
            'ts': pa.array(extra_ts, type=pa.int64()),
            'sum_open_interest': pa.array([1000.0] * n, type=pa.float64()),
            'sum_open_interest_value': pa.array([1000.0] * n,
                                                type=pa.float64()),
            'count_toptrader_long_short_ratio': pa.array([1.0] * n,
                                                         type=pa.float64()),
            'sum_toptrader_long_short_ratio': pa.array(top, type=pa.float64()),
            'count_long_short_ratio': pa.array(glob, type=pa.float64()),
            'sum_taker_long_short_vol_ratio': pa.array([1.0] * n,
                                                       type=pa.float64()),
        })
        pq.write_table(pa.concat_tables([table, extra]), metrics_path)
    # Extend funding.
    funding_path = raw['funding_file']
    payload = json.loads(funding_path.read_text(encoding='utf-8'))
    rows = payload['rows']
    last_stamp = int(rows[-1][0])
    for stamp in _cl._funding_range(last_stamp + 1, abs_ms(extra_end)):
        rows.append([stamp, _cl._funding_rate(stamp)])
    funding_path.write_text(json.dumps({'schema_version': 1, 'rows': rows}),
                            encoding='utf-8')
    # Rebuild hourly spot/premium/coinbase through extended end.
    h_start = abs_ms(START_DAY - timedelta(days=10))
    h_end = abs_ms(extra_end + timedelta(days=1))
    hourly = [(ts, 100.0) for ts in _cl._hour_range(h_start, h_end)]
    _cl._write_hourly_parquet(raw['spot_1h_file'], hourly)
    _cl._write_hourly_parquet(raw['premium_file'], hourly)
    n = len(hourly)
    pq.write_table(pa.table({
        'ts': pa.array([r[0] for r in hourly], type=pa.int64()),
        'low': pa.array([99.5] * n, type=pa.float64()),
        'high': pa.array([100.5] * n, type=pa.float64()),
        'open': pa.array([100.0] * n, type=pa.float64()),
        'close': pa.array([100.0] * n, type=pa.float64()),
        'volume': pa.array([10.0] * n, type=pa.float64()),
    }), Path(raw['external_dir']) / 'coinbase_btcusd_1h.parquet')
    return _reg._make_paths(raw)


def test_randomized_21_day_multifailure_equals_study(tmp_path, monkeypatch):
    from backend_nautilus.analysis.combo_live import (
        HistoryState, LiveConfig, init_command, run_command,
    )
    from backend_nautilus.analysis.combo_study import engine as combo_engine
    from backend_nautilus.analysis.combo_study.models import (
        Config as ComboConfig, StudyPaths as ComboPaths,
    )
    paths = _build_extended_fixture(tmp_path / 'extended')
    cfg = LiveConfig(history_days=200, raw_days=40)
    T0 = abs_min(END_DAY, 0)
    SIM_SLOTS = 21 * 6
    RECOVERY_SLOTS = 3
    LAST_SLOT = SIM_SLOTS + RECOVERY_SLOTS - 1
    start_ms = utc_ms(END_DAY, 0, 1)

    def slot_clock(slot: int) -> int:
        return utc_ms(END_DAY, 0, 1) + slot * 4 * MS_HOUR

    # Clean reference logger.
    clean_state = tmp_path / 'clean'
    clean_clock = FakeClock(start_ms)
    clean_transport = ReverifyTransport(clean_clock)
    assert init_command(paths, clean_state, config=cfg, clock=clean_clock,
                        transport=clean_transport) == 0
    for slot in range(LAST_SLOT + 1):
        clean_clock.now = slot_clock(slot)
        assert run_command(clean_state, config=cfg, clock=clean_clock,
                           transport=clean_transport) == 0

    # Failure/chaos logger with fixed seed.
    rng = random.Random(20261224)
    sources = [
        ('coinbase', COINBASE_URL), ('spot', SPOT_URL),
        ('funding', FUNDING_URL), ('top_ratio', TOP_URL),
        ('klines', KLINES_URL),
    ]
    rng.shuffle(sources)
    outage_blocks = []
    cursor = 15
    for name, url in sources:
        gap = rng.randint(8, 15)
        length = rng.randint(2, 5)
        start = cursor + gap
        if start + length >= SIM_SLOTS - 10:
            start = max(10, SIM_SLOTS - 20 - length)
        outage_blocks.append((start, start + length, name, url))
        cursor = start + length
    skip_slots = set(rng.sample(range(4, SIM_SLOTS - 6), 5))
    kill_slots = set(rng.sample(range(8, SIM_SLOTS - 8), 3))
    fail_state = tmp_path / 'failure'
    fail_clock = FakeClock(start_ms)
    fail_transport = ReverifyTransport(fail_clock)
    assert init_command(paths, fail_state, config=cfg, clock=fail_clock,
                        transport=fail_transport) == 0
    # Late publications.
    for slot in range(SIM_SLOTS):
        slot_T_ms = abs_ms(END_DAY, 0) + slot * 4 * MS_HOUR
        hour_ts = slot_T_ms - MS_HOUR
        if rng.random() < 0.12:
            delay = rng.choice([30, 60, 90, 360, 540])
            fail_transport.held_coinbase[hour_ts] = slot_T_ms + delay * 1000
        if rng.random() < 0.08:
            delay = rng.choice([30, 90, 420])
            fail_transport.held_spot[hour_ts] = slot_T_ms + delay * 1000
        expected_ratio = slot_T_ms - 10 * MS_MIN
        if rng.random() < 0.08:
            delay = rng.choice([30, 90, 420])
            fail_transport.held_ratio[(TOP_URL, expected_ratio)] = (
                slot_T_ms + delay * 1000)
    for slot in range(LAST_SLOT + 1):
        if slot in skip_slots:
            continue
        fail_clock.now = slot_clock(slot)
        fail_transport.fail_always = {
            url for start, end, _, url in outage_blocks
            if start <= slot <= end
        }
        killed = slot in kill_slots
        prev_history = (fail_state / 'history.json').read_bytes() \
            if killed else None
        assert run_command(fail_state, config=cfg, clock=fail_clock,
                           transport=fail_transport) == 0
        if killed:
            (fail_state / 'history.json').write_bytes(prev_history)

    clean_hist = HistoryState.load(clean_state, cfg)
    fail_hist = HistoryState.load(fail_state, cfg)
    for comp in ('C2', 'C3', 'C4'):
        clean_pts = dict(clean_hist.feature_histories[comp])
        fail_pts = dict(fail_hist.feature_histories[comp])
        assert set(fail_pts) == set(clean_pts), comp
        for stamp in clean_pts:
            assert math.isclose(float(fail_pts[stamp]),
                                float(clean_pts[stamp]),
                                rel_tol=1e-12, abs_tol=1e-12)
    for day_ord in clean_hist.daily_bars:
        if day_ord >= END_DAY.toordinal():
            assert day_ord in fail_hist.daily_bars, day_ord
            assert fail_hist.daily_bars[day_ord] == pytest.approx(
                clean_hist.daily_bars[day_ord])
    for day_ord in clean_hist.daily_marks:
        if day_ord >= END_DAY.toordinal():
            assert day_ord in fail_hist.daily_marks, day_ord
            assert fail_hist.daily_marks[day_ord] == pytest.approx(
                clean_hist.daily_marks[day_ord])
    # Raw maps for the simulation window match (after recovery).
    T_final = T0 + LAST_SLOT * 240
    for attr, transform in (
            ('funding_rates', lambda k: k),
            ('metrics_raw', lambda k: k),
            ('spot_rows', lambda k: k),
            ('coinbase_rows', lambda k: k)):
        clean_map = getattr(clean_hist, attr)
        fail_map = getattr(fail_hist, attr)
        clean_keys = {transform(k) for k in clean_map
                      if transform(k) >= T0 - MS_HOUR}
        fail_keys = {transform(k) for k in fail_map
                     if transform(k) >= T0 - MS_HOUR}
        assert fail_keys == clean_keys, (attr, len(clean_keys - fail_keys),
                                         len(fail_keys - clean_keys))
    # No slot unaccounted for in decision records.
    records = _read_records(fail_state)
    by_key = {(r.get('component'), int(r.get('T_abs', -1))): r
              for r in records if r.get('record_type') == 'decision'}
    from backend_nautilus.analysis.combo_live.engine import _is_scheduled
    for T_abs in range(T0, T_final + 1, 240):
        for comp in ('C1', 'C2', 'C3', 'C4'):
            if _is_scheduled(comp, T_abs):
                assert (comp, T_abs) in by_key, (comp, T_abs)
    # Batch reference decisions for the extended window.
    captured = {}
    original_eval = combo_engine.evaluate_component_signal
    original_offsets = combo_engine.sample_null_offsets

    def recorder(component, T_abs, inputs=None):
        dec = original_eval(component, T_abs, inputs)
        captured[(str(component), int(T_abs))] = dec
        return dec
    try:
        combo_engine.evaluate_component_signal = recorder
        combo_engine.sample_null_offsets = (
            lambda *a, **k: np.array([0], dtype=np.int64))
        combo_cfg = ComboConfig(
            first_day=END_DAY, last_day=END_DAY + timedelta(days=21),
            bootstrap_draws=1, timing_null_draws=1, seed=12345,
            cost_bps=6.5, min_free_ram_gb=0.0, max_rss_gb=1e6,
            low_priority=False)
        combo_engine.run_study(
            ComboPaths(
                data_dir=paths.data_dir,
                extra_klines_dir=paths.extra_klines_dir,
                metrics_file=paths.metrics_file,
                funding_file=paths.funding_file,
                premium_file=paths.premium_file,
                spot_1h_file=paths.spot_1h_file,
                spot_prehistory_dir=paths.spot_prehistory_dir,
                external_dir=paths.external_dir),
            combo_cfg)
    finally:
        combo_engine.evaluate_component_signal = original_eval
        combo_engine.sample_null_offsets = original_offsets
    # Every on-time decision whose inputs were complete equals batch.
    checked = 0
    for (comp, T_abs), rec in by_key.items():
        if rec.get('late') is not False or T_abs < T0 or T_abs > T_final:
            continue
        if rec.get('valid') is not True or rec.get('feature') is None:
            continue
        if comp == 'C1':
            complete = rec.get('validity_reason') not in (
                'invalid_bar', 'state_not_ready')
        elif comp == 'C2':
            complete = len(rec.get('input_timestamps_used', {}).get(
                'funding_stamps_ms', [])) == 3
        elif comp == 'C3':
            expected = abs_ms(END_DAY, 0) + (T_abs - T0) * MS_MIN - 10 * MS_MIN
            complete = rec.get('input_timestamps_used', {}).get(
                'metric_snapshot_ts_ms') == expected
        else:
            expected = abs_ms(END_DAY, 0) + (T_abs - T0) * MS_MIN - MS_HOUR
            paired = rec.get('input_timestamps_used', {}).get(
                'paired_hour_ts_ms') or []
            complete = bool(paired) and max(paired) == expected
        if not complete:
            continue
        batch = captured.get((comp, T_abs))
        assert batch is not None, (comp, T_abs)
        assert int(rec['side']) == int(batch.side), (comp, T_abs)
        assert rec['valid'] == batch.valid, (comp, T_abs)
        if batch.feature is not None:
            assert math.isclose(float(rec['feature']),
                                float(batch.feature),
                                rel_tol=1e-9, abs_tol=1e-9), (comp, T_abs)
        else:
            assert rec['feature'] is None
        if batch.thresholds is None:
            assert rec['thresholds'] is None
        else:
            assert set(rec['thresholds']) == set(batch.thresholds)
            for key in batch.thresholds:
                assert math.isclose(float(rec['thresholds'][key]),
                                    float(batch.thresholds[key]),
                                    rel_tol=1e-9, abs_tol=1e-9)
        checked += 1
    assert checked > 0
