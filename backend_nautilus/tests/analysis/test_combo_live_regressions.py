"""Verifier regressions for the BTC combo live logger.

Synthetic-only: fake HTTP/clock, temp state dirs, no network and no printed
historical performance (E2E compares synthetic live vs batch values only).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import time
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import urlparse

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

# Reuse the synthetic fixture generators and clock from the main live tests.
_spec = importlib.util.spec_from_file_location(
    'combo_live_main_tests', Path(__file__).with_name('test_combo_live.py'))
_cl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_cl)

FakeClock = _cl.FakeClock
TransportError = _cl.TransportError
abs_min = _cl.abs_min
abs_ms = _cl.abs_ms
utc_ms = _cl.utc_ms
ms_to_abs = _cl.ms_to_abs
END_DAY = _cl.END_DAY
START_DAY = _cl.START_DAY
MS_MIN = _cl.MS_MIN
MS_HOUR = _cl.MS_HOUR
MS_DAY = _cl.MS_DAY
TIME_URL = _cl.TIME_URL
KLINES_URL = _cl.KLINES_URL
FUNDING_URL = _cl.FUNDING_URL
TOP_URL = _cl.TOP_URL
GLOBAL_URL = _cl.GLOBAL_URL
SPOT_URL = _cl.SPOT_URL
COINBASE_URL = _cl.COINBASE_URL


class BaseSource:
    funding_rate = staticmethod(_cl._funding_rate)
    ratio_values = staticmethod(_cl._ratio_values)
    kline_ohlcv = staticmethod(_cl._kline_ohlcv)

    @staticmethod
    def spot_close(ts_ms: int) -> float:
        return 100.0

    @staticmethod
    def coinbase_close(ts_ms: int) -> float:
        return 100.0


class RegressionTransport:
    """Fake public REST with window/publish/rate-limit/gap knobs."""

    def __init__(self, clock: FakeClock, source=None):
        self.clock = clock
        self.source = source or BaseSource()
        self.calls: list[tuple[str, dict]] = []
        self.fail_first: dict[str, int] = {}
        self.fail_always: set[str] = set()
        self.bad_schema: set[str] = set()
        self.timeout_advance_ratio = 1.0
        self.funding_stamp_offset_ms = 0
        self.ratio_latest_only = True
        self.server_offset_ms = 0
        self.held_coinbase: dict[int, int] = {}
        self.held_ratio: dict[tuple[str, int], int] = {}
        self.offgrid_funding_stamp: int | None = None
        self.missing_funding_ts: set[int] = set()
        self.rate_limit_url: str | None = None
        self.rate_limit_code = 429
        self.rate_limit_retry_after = '120'
        self._rate_limited = False

    def fail_next(self, url: str, count: int) -> None:
        self.fail_first[url] = int(count)

    def _check_fail(self, url: str, timeout_s: float):
        if url in self.fail_always or self.fail_first.get(url, 0) > 0:
            if self.fail_first.get(url, 0) > 0:
                self.fail_first[url] -= 1
            advance = int(round(float(timeout_s) * 1000.0 *
                                self.timeout_advance_ratio))
            self.clock.advance(max(1, advance))
            raise TransportError('simulated timeout')

    def get_json(self, url: str, params: dict, timeout_s: float):
        self.calls.append((url, dict(params or {})))
        if (self.rate_limit_url is not None and url == self.rate_limit_url
                and not self._rate_limited):
            self._rate_limited = True
            headers = {'Retry-After': self.rate_limit_retry_after}
            raise HTTPError(url, self.rate_limit_code, 'rate limited',
                            headers, None)
        self._check_fail(url, timeout_s)
        if url in self.bad_schema:
            return {'unexpected': 'schema'}
        if url == TIME_URL:
            return {'serverTime': self.clock.now_ms() + self.server_offset_ms}
        p = params or {}
        now = self.clock.now_ms()
        if url == FUNDING_URL:
            start = int(p.get('startTime', 0))
            end = int(p.get('endTime', start))
            limit = int(p.get('limit', 1000))
            rows = []
            for ts in _cl._funding_range(start, end):
                if len(rows) >= limit:
                    break
                if ts in self.missing_funding_ts:
                    continue
                rows.append({'symbol': 'BTCUSDT',
                             'fundingTime': ts + self.funding_stamp_offset_ms,
                             'fundingRate': repr(self.source.funding_rate(ts))})
                if (self.offgrid_funding_stamp is not None
                        and len(rows) == 1):
                    off = int(self.offgrid_funding_stamp)
                    rows.append({'symbol': 'BTCUSDT', 'fundingTime': off,
                                 'fundingRate': '0.0001'})
            return rows
        if url in (TOP_URL, GLOBAL_URL):
            start = int(p.get('startTime', 0))
            end = int(p.get('endTime', start))
            limit = int(p.get('limit', 500))
            earliest = now - 29 * MS_DAY
            start = max(start, earliest)
            all_rows = []
            for ts in _cl._five_min_range(start, end):
                release = self.held_ratio.get((url, ts))
                if release is not None and now < release:
                    continue
                top, glob = self.source.ratio_values(ts)
                val = top if url == TOP_URL else glob
                all_rows.append({'symbol': 'BTCUSDT', 'timestamp': ts,
                                 'longShortRatio': repr(val)})
            if self.ratio_latest_only and len(all_rows) > limit:
                return all_rows[-limit:]
            return all_rows[:limit]
        if url == KLINES_URL:
            start = int(p.get('startTime', 0))
            end = int(p.get('endTime', start))
            limit = int(p.get('limit', 1500))
            rows = []
            ts = ((start + MS_MIN - 1) // MS_MIN) * MS_MIN
            while ts <= end and len(rows) < limit:
                o, h, l, c, v, qv = self.source.kline_ohlcv(ts)
                rows.append([ts, repr(o), repr(h), repr(l), repr(c), repr(v),
                             ts + MS_MIN - 1, repr(qv), 1, '1', '1', '0'])
                ts += MS_MIN
            return rows
        if url == SPOT_URL:
            start = int(p.get('startTime', 0))
            end = int(p.get('endTime', start))
            limit = int(p.get('limit', 1000))
            rows = []
            for ts in _cl._hour_range(start, end):
                if len(rows) >= limit:
                    break
                close = self.source.spot_close(ts)
                rows.append([ts, repr(close), repr(close + 0.5),
                             repr(close - 0.5), repr(close), '10.0',
                             ts + MS_HOUR - 1, '1000.0', 1, '5.0',
                             '500.0', '0'])
            return rows
        if url == COINBASE_URL:
            start_raw = str(p.get('start', ''))
            end_raw = str(p.get('end', ''))
            start = int(datetime.fromisoformat(
                start_raw.replace('Z', '+00:00')).timestamp() * 1000)
            end = int(datetime.fromisoformat(
                end_raw.replace('Z', '+00:00')).timestamp() * 1000)
            rows = []
            for ts in _cl._hour_range(start, end):
                if len(rows) >= 299:
                    break
                release = self.held_coinbase.get(ts)
                if release is not None and now < release:
                    continue
                close = self.source.coinbase_close(ts)
                rows.append([ts // 1000, close - 0.5, close + 0.5,
                             close, close, 10.0])
            return rows
        raise AssertionError(f'unexpected URL {url}')


def _make_paths(raw) -> object:
    from backend_nautilus.analysis.combo_live import StoredPaths
    return StoredPaths(
        data_dir=raw['data_dir'], extra_klines_dir=raw['extra_klines_dir'],
        metrics_file=raw['metrics_file'], funding_file=raw['funding_file'],
        premium_file=raw['premium_file'], spot_1h_file=raw['spot_1h_file'],
        spot_prehistory_dir=raw['spot_prehistory_dir'],
        external_dir=raw['external_dir'])


@pytest.fixture(scope='module')
def base_paths(tmp_path_factory):
    root = tmp_path_factory.mktemp('combo_live_reg_base')
    raw = _cl._build_stored_fixture(root)
    return _make_paths(raw)


def _clock(day: date, hour: int, minute: int = 0, second: int = 0):
    return _cl._make_clock(day, hour, minute, second)


def _read_records(state: Path):
    return _cl._read_records(state)


# ------------------------------------------------------------------ verifier tests


def test_1_c1_valid_and_daily_bar_after_seven_4h_runs(base_paths, tmp_path):
    from backend_nautilus.analysis.combo_live import (
        HistoryState, LiveConfig, init_command, run_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    clock = _clock(END_DAY, 0, 1)
    transport = RegressionTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    start_ms = utc_ms(END_DAY, 0, 1)
    for step in range(7):
        clock.now = start_ms + step * 4 * MS_HOUR
        assert run_command(state, config=cfg, clock=clock,
                           transport=transport) == 0
    history = HistoryState.load(state, cfg)
    assert END_DAY.toordinal() in history.daily_bars
    records = _read_records(state)
    T_next = abs_min(END_DAY + timedelta(days=1), 0)
    c1 = [r for r in records if r.get('record_type') == 'decision'
          and r.get('component') == 'C1' and r.get('T_abs') == T_next][0]
    assert c1['valid'] is True
    assert c1['late'] is False
    assert c1['validity_reason'] != 'invalid_bar'


def test_2_ratio_paging_latest500_three_day_outage(base_paths, tmp_path):
    from backend_nautilus.analysis.combo_live import (
        HistoryState, LiveConfig, init_command, run_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    clock = _clock(END_DAY, 12, 1)
    transport = RegressionTransport(clock)
    transport.ratio_latest_only = True
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    clock.now = utc_ms(END_DAY + timedelta(days=3), 12, 1)
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    history = HistoryState.load(state, cfg)
    assert not history.gaps.get('ratios')
    stamps = sorted(history.metrics_raw)
    assert len(stamps) > 1000
    spacings = {int(b - a) for a, b in zip(stamps, stamps[1:])
                if int(b - a) > 0}
    assert spacings == {300_000}


def test_3_deadline_t_plus_four_minutes_all_sources(base_paths, tmp_path):
    from backend_nautilus.analysis.combo_live import (
        LiveConfig, init_command, run_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    clock = _clock(END_DAY, 12, 1)
    transport = RegressionTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    T_day = END_DAY + timedelta(days=1)
    clock.now = utc_ms(T_day, 4, 3)
    T_abs = abs_min(T_day, 4)
    t4_ms = abs_ms(T_day, 4, 4)
    for url in (FUNDING_URL, TOP_URL, GLOBAL_URL, SPOT_URL, COINBASE_URL):
        transport.fail_always.add(url)
    transport.calls.clear()
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    assert clock.now <= t4_ms + 1000, (
        clock.now - t4_ms, T_abs, transport.calls)


def test_4_exit_pending_until_funding_arrives(base_paths, tmp_path):
    from backend_nautilus.analysis.combo_live import (
        LiveConfig, init_command, run_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    day = END_DAY + timedelta(days=1)
    clock = _clock(day, 0, 1)
    transport = RegressionTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    run_times = [(0, 1), (4, 1), (8, 1), (12, 6), (12, 11), (16, 1)]
    for index, (hour, minute) in enumerate(run_times):
        clock.now = utc_ms(day, hour, minute)
        if index in (2, 3):
            transport.fail_always.add(FUNDING_URL)
        else:
            transport.fail_always.discard(FUNDING_URL)
        assert run_command(state, config=cfg, clock=clock,
                           transport=transport) == 0
    records = _read_records(state)
    T_c1 = abs_min(day, 0)
    exits = [r for r in records if r.get('record_type') == 'exit'
             and r.get('component') == 'C1' and r.get('T_abs') == T_c1]
    assert exits, 'expected a C1 exit record'
    assert exits[-1]['funding_known'] is True


def test_5_failed_init_then_successful_init(base_paths, tmp_path):
    from backend_nautilus.analysis.combo_live import (
        LiveConfig, init_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    clock = _clock(END_DAY, 12, 1)
    transport = RegressionTransport(clock)
    transport.fail_always.add(TIME_URL)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) != 0
    transport.fail_always.discard(TIME_URL)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0


def test_6_late_coinbase_candle_retry_or_invalid(base_paths, tmp_path):
    from backend_nautilus.analysis.combo_live import (
        LiveConfig, init_command, run_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    init_day = END_DAY + timedelta(days=2)
    clock = _clock(init_day, 12, 1)
    transport = RegressionTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    T_day = END_DAY + timedelta(days=3)
    T_abs = abs_min(T_day, 4)
    T_ms = abs_ms(T_day, 4)
    hour_ts = T_ms - MS_HOUR
    clock.now = utc_ms(T_day, 4, 1)
    # 90 seconds late: published at T+1:30 (clock starts at T+1:00).
    transport.held_coinbase[hour_ts] = utc_ms(T_day, 4, 1) + 30_000
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    records = _read_records(state)
    c4 = [r for r in records if r.get('record_type') == 'decision'
          and r.get('component') == 'C4' and r.get('T_abs') == T_abs][0]
    if c4['valid']:
        paired = c4['input_timestamps_used'].get('paired_hour_ts_ms') or []
        assert max(paired) == hour_ts


def test_late_latest_hour_invalid_and_history_recomputed(base_paths, tmp_path):
    from backend_nautilus.analysis.combo_live import (
        HistoryState, LiveConfig, init_command, run_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    init_day = END_DAY + timedelta(days=2)
    clock = _clock(init_day, 12, 1)
    transport = RegressionTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    T_day = END_DAY + timedelta(days=3)
    T_abs = abs_min(T_day, 4)
    hour_ts = abs_ms(T_day, 4) - MS_HOUR
    clock.now = utc_ms(T_day, 4, 1)
    release = utc_ms(T_day, 4, 10)
    transport.held_coinbase[hour_ts] = release
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    records = _read_records(state)
    first = [r for r in records if r.get('record_type') == 'decision'
             and r.get('component') == 'C4' and r.get('T_abs') == T_abs][0]
    assert first['valid'] is False
    assert first['validity_reason'] == 'latest_hour_unpublished'
    # Later run after hour arrives: recorded decision unchanged, trailing
    # history point recomputed with the hour available.
    clock.now = utc_ms(T_day, 4, 11)
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    records2 = _read_records(state)
    again = [r for r in records2 if r.get('record_type') == 'decision'
             and r.get('component') == 'C4' and r.get('T_abs') == T_abs]
    assert len(again) == 1
    assert again[0]['valid'] is False
    assert again[0]['validity_reason'] == 'latest_hour_unpublished'
    history = HistoryState.load(state, cfg)
    points = dict(history.feature_histories['C4'])
    assert T_abs in points


def test_7_six_day_outage_fills_all_daily_bars_and_marks(base_paths, tmp_path):
    from backend_nautilus.analysis.combo_live import (
        HistoryState, LiveConfig, init_command, run_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    clock = _clock(END_DAY, 0, 1)
    transport = RegressionTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    clock.now = utc_ms(END_DAY + timedelta(days=6), 0, 1)
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    history = HistoryState.load(state, cfg)
    for offset in range(6):
        day_ord = (END_DAY + timedelta(days=offset)).toordinal()
        assert day_ord in history.daily_bars, f'daily bar day +{offset}'
        assert day_ord in history.daily_marks, f'daily mark day +{offset}'


def test_8_removed_tail_records_fail_verify(base_paths, tmp_path):
    from backend_nautilus.analysis.combo_live import (
        LiveConfig, init_command, run_command, verify_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    clock = _clock(END_DAY, 0, 1)
    transport = RegressionTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    path = state / 'records.jsonl'
    lines = path.read_bytes().splitlines(keepends=True)
    assert len(lines) >= 2
    path.write_bytes(b''.join(lines[:-2]))
    assert verify_command(state) != 0
    payload = json.loads((state / 'history.json').read_text(encoding='utf-8'))
    assert 'last_record_seq' in payload and 'last_record_hash' in payload


def test_9_corrupt_history_status_mentions_history(base_paths, tmp_path,
                                                   capsys):
    from backend_nautilus.analysis.combo_live import (
        LiveConfig, init_command, run_command, status_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    clock = _clock(END_DAY, 0, 1)
    transport = RegressionTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    (state / 'history.json').write_text('{corrupt', encoding='utf-8')
    capsys.readouterr()
    status_command(state, clock=clock)
    out = capsys.readouterr().out.lower()
    assert 'history' in out
    assert 'unreadable' in out or 'corrupt' in out or 'error' in out


def test_10_git_sha_uses_create_no_window(monkeypatch):
    from backend_nautilus.analysis.combo_live import engine as live_engine
    captured = {}

    def fake_run(args, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(returncode=0, stdout='deadbeef\n',
                               stderr='')
    monkeypatch.setattr(live_engine.subprocess, 'run', fake_run)
    assert live_engine.git_sha() == 'deadbeef'
    if os.name == 'nt':
        flag = getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)
        assert captured.get('creationflags', 0) & flag


def test_11_chain_load_called_at_most_twice_after_outage(
        base_paths, tmp_path, monkeypatch):
    from backend_nautilus.analysis.combo_live import (
        LiveConfig, chain as chain_mod, engine as engine_mod, init_command,
        run_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    clock = _clock(END_DAY, 0, 1)
    transport = RegressionTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    before = len(_read_records(state))
    counter = {'n': 0}
    orig_chain = chain_mod.load_chain
    orig_engine = engine_mod.load_chain

    def wrapped(*args, **kwargs):
        counter['n'] += 1
        return orig_chain(*args, **kwargs)
    monkeypatch.setattr(chain_mod, 'load_chain', wrapped)
    monkeypatch.setattr(engine_mod, 'load_chain', wrapped)
    clock.now = utc_ms(END_DAY + timedelta(days=2), 0, 1)
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    after = len(_read_records(state))
    assert after - before >= 52
    assert counter['n'] <= 2


# ------------------------------------------------------------------ other fixes


def test_n5_missing_ratio_endpoint_bar_refetched_later(base_paths, tmp_path):
    from backend_nautilus.analysis.combo_live import (
        HistoryState, LiveConfig, init_command, run_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    clock = _clock(END_DAY, 12, 1)
    transport = RegressionTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    T_day = END_DAY + timedelta(days=1)
    T_abs = abs_min(T_day, 0)
    expected_ts = abs_ms(T_day, 0) - 10 * MS_MIN
    clock.now = utc_ms(T_day, 0, 1)
    release = utc_ms(T_day, 0, 10)
    transport.held_ratio[(TOP_URL, expected_ts)] = release
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    clock.now = utc_ms(T_day, 0, 11)
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    history = HistoryState.load(state, cfg)
    row = history.metrics_raw.get(expected_ts)
    assert row is not None and row[0] is not None and row[1] is not None
    records = _read_records(state)
    c3 = [r for r in records if r.get('record_type') == 'decision'
          and r.get('component') == 'C3' and r.get('T_abs') == T_abs]
    assert len(c3) == 1  # decision never rewritten
    points = dict(history.feature_histories['C3'])
    assert T_abs in points


def test_n6_off_grid_funding_row_skipped_not_fatal(base_paths, tmp_path):
    from backend_nautilus.analysis.combo_live import (
        LiveConfig, init_command, run_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    clock = _clock(END_DAY, 12, 1)
    transport = RegressionTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    T_day = END_DAY + timedelta(days=1)
    # Off-grid row inside the fetch window; valid needed settlements remain.
    transport.offgrid_funding_stamp = abs_ms(END_DAY, 16) + 5 * MS_MIN
    clock.now = utc_ms(T_day, 0, 1)
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    records = _read_records(state)
    T_abs = abs_min(T_day, 0)
    c2 = [r for r in records if r.get('record_type') == 'decision'
          and r.get('component') == 'C2' and r.get('T_abs') == T_abs][0]
    assert c2['valid'] is True
    assert c2['feature'] is not None
    history_text = (state / 'history.json').read_text(encoding='utf-8')
    assert 'off-grid' in history_text or 'skip' in history_text.lower()


def test_n6_missing_needed_settlement_invalidates_c2(base_paths, tmp_path):
    from backend_nautilus.analysis.combo_live import (
        LiveConfig, init_command, run_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    clock = _clock(END_DAY, 12, 1)
    transport = RegressionTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    T_day = END_DAY + timedelta(days=1)
    # Needed last 3 settlements at T=00:00: prev 16, prev 08, prev 00.
    transport.missing_funding_ts.add(abs_ms(END_DAY, 16))
    clock.now = utc_ms(T_day, 0, 1)
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    records = _read_records(state)
    T_abs = abs_min(T_day, 0)
    c2 = [r for r in records if r.get('record_type') == 'decision'
          and r.get('component') == 'C2' and r.get('T_abs') == T_abs][0]
    assert c2['valid'] is False
    assert c2['feature'] is None
    assert c2['side'] == 0


def test_n7_rate_limit_429_stops_host_for_run(base_paths, tmp_path,
                                              capsys):
    from backend_nautilus.analysis.combo_live import (
        LiveConfig, init_command, run_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    clock = _clock(END_DAY, 12, 1)
    transport = RegressionTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    T_day = END_DAY + timedelta(days=1)
    clock.now = utc_ms(T_day, 0, 1)
    transport.calls.clear()
    transport.rate_limit_url = FUNDING_URL
    transport.rate_limit_retry_after = '120'
    run_command(state, config=cfg, clock=clock, transport=transport)
    fapi_calls = [url for url, _ in transport.calls
                  if urlparse(url).netloc == 'fapi.binance.com']
    # Klines are fetched first (R8); the first rate-limited attempt on the
    # shared fapi host stops all later fapi requests for this run.
    assert fapi_calls and fapi_calls[0] == TIME_URL
    assert fapi_calls.count(FUNDING_URL) == 1
    idx = fapi_calls.index(FUNDING_URL)
    assert all(u == KLINES_URL for u in fapi_calls[1:idx])
    assert fapi_calls[idx + 1:] == []
    assert not any(url in (TOP_URL, GLOBAL_URL)
                   for url, _ in transport.calls)
    # Same host is never retried within seconds during the run.
    assert sum(1 for url, _ in transport.calls
               if url == FUNDING_URL) == 1
    history_text = (state / 'history.json').read_text(encoding='utf-8')
    assert '429' in history_text or 'rate' in history_text.lower()
    assert '120' in history_text


def test_n8_spot_coinbase_gaps_older_than_40_days_reported(
        base_paths, tmp_path):
    from backend_nautilus.analysis.combo_live import (
        HistoryState, LiveConfig, init_command, run_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    clock = _clock(END_DAY, 12, 1)
    transport = RegressionTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    history = HistoryState.load(state, cfg)
    old = clock.now_ms() - 50 * MS_DAY
    history.spot_through_ms = old
    history.coinbase_through_ms = old
    history.save(state)
    clock.now = utc_ms(END_DAY, 16, 1)
    transport.calls.clear()
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    history2 = HistoryState.load(state, cfg)
    assert not history2.gaps.get('spot')
    assert not history2.gaps.get('coinbase')
    spot_calls = [p for u, p in transport.calls if u == SPOT_URL]
    coin_calls = [p for u, p in transport.calls if u == COINBASE_URL]
    assert spot_calls and coin_calls
    assert min(int(p.get('startTime', 10**18)) for p in spot_calls) \
        <= old + MS_HOUR
    assert any(datetime.fromisoformat(
        str(p.get('start', '')).replace('Z', '+00:00')).timestamp() * 1000
        <= old + MS_HOUR for p in coin_calls)


def test_n10_init_fails_if_needed_source_unavailable(base_paths, tmp_path):
    from backend_nautilus.analysis.combo_live import (
        LiveConfig, init_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    clock = _clock(END_DAY, 12, 1)
    transport = RegressionTransport(clock)
    transport.fail_always.add(COINBASE_URL)
    rc = init_command(base_paths, state, config=cfg, clock=clock,
                      transport=transport)
    assert rc != 0
    assert not (state / 'history.json').exists()


def test_health_heartbeat_chain_history(base_paths, tmp_path, capsys):
    from backend_nautilus.analysis.combo_live import (
        LiveConfig, health_command, init_command, run_command,
    )
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    clock = _clock(END_DAY, 0, 1)
    transport = RegressionTransport(clock)
    assert init_command(base_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    heartbeat_path = state / 'heartbeat.json'
    assert heartbeat_path.is_file()
    hb = json.loads(heartbeat_path.read_text(encoding='utf-8'))
    assert 'last_run_ms' in hb
    assert 'last_on_time_T_abs' in hb
    assert hb['exit_code'] == 0
    assert hb['reason']
    assert health_command(state, clock=clock) == 0
    capsys.readouterr()
    clock.now = utc_ms(END_DAY, 9, 2)
    assert health_command(state, clock=clock) == 3
    out = capsys.readouterr().out.strip()
    assert len(out.splitlines()) == 1
    assert 'on-time' in out.lower() or 'last' in out.lower() or \
        'hour' in out.lower()
    # Failed run also updates heartbeat (nonzero exit code + reason).
    transport.server_offset_ms = 31_000
    clock.now = utc_ms(END_DAY + timedelta(days=1), 0, 1)
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) != 0
    hb2 = json.loads(heartbeat_path.read_text(encoding='utf-8'))
    assert hb2['exit_code'] != 0
    assert 'clock' in hb2['reason'].lower() or 'skew' in hb2['reason'].lower()
    transport.server_offset_ms = 0
    # Corrupt history -> health fails with history reason.
    (state / 'history.json').write_text('{bad', encoding='utf-8')
    assert health_command(state, clock=clock) == 3
    out2 = capsys.readouterr().out.lower()
    assert 'history' in out2


def test_evaluate_missing_mark_reports_clear_error(tmp_path, capsys):
    from backend_nautilus.analysis.combo_live import (
        append_record, evaluate_command,
    )
    state = tmp_path / 'state'
    state.mkdir()
    day0 = date(2021, 7, 20)
    T = abs_min(day0, 0)
    entry = abs_min(day0, 0, 5)
    exit_ = entry + 1440
    recs = [
        {'record_type': 'decision', 'component': 'C2', 'T_abs': T,
         'recorded_at_ms': utc_ms(day0, 0, 1), 'late': False,
         'admitted': True, 'side': 1, 'valid': True,
         'validity_reason': 'signal_long'},
        {'record_type': 'entry', 'component': 'C2', 'T_abs': T,
         'entry_abs': entry, 'entry_price': 100.0, 'side': 1,
         'recorded_at_ms': utc_ms(day0, 0, 6)},
        {'record_type': 'exit', 'component': 'C2', 'T_abs': T,
         'entry_abs': entry, 'exit_abs': exit_, 'entry_price': 100.0,
         'exit_price': 101.0, 'side': 1, 'status': 'scored',
         'funding_known': True, 'gross_bps': 100.0,
         'funding_settlements': [
             {'ts_abs': abs_min(day0, 8), 'rate': 0.0001},
             {'ts_abs': abs_min(day0, 16), 'rate': 0.0001},
             {'ts_abs': abs_min(day0 + timedelta(days=1), 0),
              'rate': 0.0001}],
         'recorded_at_ms': utc_ms(day0, 12, 6)},
    ]
    for rec in recs:
        append_record(state / 'records.jsonl', rec)
    clock = _clock(day0 + timedelta(days=1), 0, 10)
    rc = evaluate_command(state, clock=clock, descriptive=True)
    err = capsys.readouterr().err.lower()
    assert rc != 0
    assert 'missing 00:00 mark' in err
    assert 'Traceback' not in err


def test_docs_install_detached_s4u_health_recovery(base_paths):
    docs = (Path(__file__).resolve().parents[3] / 'docs' /
            'COMBO_LIVE_LOGGER.md').read_text(encoding='utf-8')
    assert 'S4U' in docs
    assert 'git worktree add --detach' in docs
    assert 'health' in docs
    assert 'heartbeat' in docs.lower()
    assert 'CREATE_NO_WINDOW' in docs or 'no console' in docs.lower()
    assert 're-basing' in docs or 'rebasing' in docs
    assert 'Recovery' in docs and 'torn last line' in docs.lower()


def test_parity_exercises_topup_path(base_paths, tmp_path, monkeypatch,
                                     capsys):
    from backend_nautilus.analysis.combo_live import parity as parity_mod
    from backend_nautilus.analysis.combo_live import parity_command
    from backend_nautilus.analysis.combo_live import sources as sources_mod
    count = {'topup': 0}
    original = sources_mod.topup_all

    def wrapped(*args, **kwargs):
        count['topup'] += 1
        return original(*args, **kwargs)
    monkeypatch.setattr(parity_mod, 'live_sources', sources_mod,
                        raising=False)
    monkeypatch.setattr(sources_mod, 'topup_all', wrapped)
    assert parity_command(base_paths, END_DAY, END_DAY) == 0
    out = capsys.readouterr().out
    mismatches = int([line for line in out.splitlines()
                      if line.startswith('mismatches:')][0].split(':', 1)[1])
    assert mismatches == 0
    assert count['topup'] > 0


# ------------------------------------------------------------------ dense E2E


SIM_START = date(2022, 3, 1)
SIM_END = SIM_START + timedelta(days=13)
HORIZON_START = SIM_START - timedelta(days=205)
HORIZON_END = SIM_END + timedelta(days=4)


class DenseSource:
    @staticmethod
    def funding_rate(stamp_ms: int) -> float:
        hs = abs_ms(HORIZON_START)
        he = abs_ms(HORIZON_END + timedelta(days=1))
        x = (int(stamp_ms) - hs) / max(1.0, float(he - hs))
        return float(0.0005 - 0.0010 * max(-0.2, min(1.2, x)))

    @staticmethod
    def ratio_values(stamp_ms: int) -> tuple[float, float]:
        day = datetime.fromtimestamp(int(stamp_ms) / 1000.0,
                                     tz=timezone.utc).date()
        top = 20.0 if day.toordinal() % 2 == 0 else 0.2
        return float(top), 1.0

    @staticmethod
    def kline_ohlcv(open_ms: int):
        abs_m = ms_to_abs(open_ms)
        day_ord = abs_m // 1440
        minute = abs_m % 1440
        day_index = day_ord - SIM_START.toordinal()
        day_close = 5000.0 + day_index * 10.0
        price = day_close - 1.0 + (minute / 1439.0)
        return (float(price), float(price + 0.5), float(price - 0.5),
                float(price), 10.0, 1000.0)

    @staticmethod
    def spot_close(ts_ms: int) -> float:
        return 100.0

    @staticmethod
    def coinbase_close(ts_ms: int) -> float:
        day = datetime.fromtimestamp(int(ts_ms) / 1000.0,
                                     tz=timezone.utc).date()
        return 120.0 if day.toordinal() % 2 == 0 else 80.0


def _build_dense_fixture(root: Path):
    source = DenseSource()
    data = root / 'data'
    klines = data / 'btcusdt' / 'klines_1m'
    klines.mkdir(parents=True)
    extra = root / 'extra'
    extra.mkdir()
    ext = root / 'external'
    ext.mkdir()
    spot_pre = root / 'spot_pre'
    spot_pre.mkdir()
    research = root / 'research'
    research.mkdir()

    # 1m daily kline files: 25 days before SIM_START through HORIZON_END.
    day = SIM_START - timedelta(days=25)
    while day <= HORIZON_END:
        day_start = abs_ms(day)
        ts = [day_start + m * MS_MIN for m in range(1440)]
        vals = [source.kline_ohlcv(t) for t in ts]
        pq.write_table(pa.table({
            'open_time': pa.array(ts, type=pa.int64()),
            'open': pa.array([v[0] for v in vals], type=pa.float64()),
            'high': pa.array([v[1] for v in vals], type=pa.float64()),
            'low': pa.array([v[2] for v in vals], type=pa.float64()),
            'close': pa.array([v[3] for v in vals], type=pa.float64()),
            'volume': pa.array([v[4] for v in vals], type=pa.float64()),
            'close_time': pa.array([t + MS_MIN - 1 for t in ts],
                                   type=pa.int64()),
            'quote_volume': pa.array([v[5] for v in vals],
                                     type=pa.float64()),
            'trades': pa.array([1] * 1440, type=pa.int64()),
            'taker_buy_volume': pa.array([5.0] * 1440,
                                         type=pa.float64()),
            'taker_buy_quote_volume': pa.array([500.0] * 1440,
                                               type=pa.float64()),
        }), klines / f'{day.isoformat()}.parquet')
        day += timedelta(days=1)

    # Funding JSON across full horizon.
    funding_rows = [
        [ts, source.funding_rate(ts)]
        for ts in _cl._funding_range(
            abs_ms(HORIZON_START - timedelta(days=10)),
            abs_ms(HORIZON_END + timedelta(days=1)))
    ]
    funding = research / 'funding.json'
    funding.write_text(json.dumps({'schema_version': 1,
                                   'rows': funding_rows}), encoding='utf-8')

    # Metrics 5m across full horizon.
    ts_list = list(_cl._five_min_range(
        abs_ms(HORIZON_START - timedelta(days=1)),
        abs_ms(HORIZON_END + timedelta(days=1))))
    top = []
    glob = []
    for ts in ts_list:
        a, b = source.ratio_values(ts)
        top.append(a)
        glob.append(b)
    n = len(ts_list)
    metrics = research / 'metrics.parquet'
    pq.write_table(pa.table({
        'ts': pa.array(ts_list, type=pa.int64()),
        'sum_open_interest': pa.array([1000.0] * n, type=pa.float64()),
        'sum_open_interest_value': pa.array([1000.0] * n,
                                            type=pa.float64()),
        'count_toptrader_long_short_ratio': pa.array([1.0] * n,
                                                     type=pa.float64()),
        'sum_toptrader_long_short_ratio': pa.array(top, type=pa.float64()),
        'count_long_short_ratio': pa.array(glob, type=pa.float64()),
        'sum_taker_long_short_vol_ratio': pa.array([1.0] * n,
                                                   type=pa.float64()),
    }), metrics)

    # Hourly spot, premium and coinbase rows.
    h_start = abs_ms(HORIZON_START - timedelta(days=10))
    h_end = abs_ms(HORIZON_END + timedelta(days=1))
    hours = list(_cl._hour_range(h_start, h_end))
    _cl._write_hourly_parquet(research / 'spot1h.parquet',
                              [(ts, 100.0) for ts in hours])
    _cl._write_hourly_parquet(research / 'premium.parquet',
                              [(ts, 100.0) for ts in hours])
    coin = [source.coinbase_close(ts) for ts in hours]
    n_h = len(hours)
    pq.write_table(pa.table({
        'ts': pa.array(hours, type=pa.int64()),
        'low': pa.array([c - 0.5 for c in coin], type=pa.float64()),
        'high': pa.array([c + 0.5 for c in coin], type=pa.float64()),
        'open': pa.array(coin, type=pa.float64()),
        'close': pa.array(coin, type=pa.float64()),
        'volume': pa.array([10.0] * n_h, type=pa.float64()),
    }), ext / 'coinbase_btcusd_1h.parquet')
    _cl._write_empty_external(ext / 'deribit_dvol_1h.parquet', {
        'ts': pa.array([], type=pa.int64()),
        'open': pa.array([], type=pa.float64()),
        'high': pa.array([], type=pa.float64()),
        'low': pa.array([], type=pa.float64()),
        'close': pa.array([], type=pa.float64()),
    })
    _cl._write_empty_external(ext / 'cm_btcusd_1h.parquet', {
        'ts': pa.array([], type=pa.int64()),
        'open': pa.array([], type=pa.float64()),
        'high': pa.array([], type=pa.float64()),
        'low': pa.array([], type=pa.float64()),
        'close': pa.array([], type=pa.float64()),
        'volume': pa.array([], type=pa.float64()),
        'symbol': pa.array([], type=pa.string()),
    })
    _cl._write_empty_external(ext / 'stablecoin_supply_1d.parquet', {
        'ts': pa.array([], type=pa.int64()),
        'usd_pegged': pa.array([], type=pa.float64()),
    })
    _cl._write_empty_external(ext / 'qqq_1d.parquet', {
        'ts': pa.array([], type=pa.int64()),
        'close': pa.array([], type=pa.float64()),
        'adjclose': pa.array([], type=pa.float64()),
    })
    return _make_paths({
        'data_dir': data, 'extra_klines_dir': extra, 'metrics_file': metrics,
        'funding_file': funding, 'premium_file': research / 'premium.parquet',
        'spot_1h_file': research / 'spot1h.parquet',
        'spot_prehistory_dir': spot_pre, 'external_dir': ext})


def test_14_day_end_to_end_matches_combo_study_batch(tmp_path, monkeypatch,
                                                      capsys):
    from backend_nautilus.analysis.combo_live import (
        LiveConfig, evaluate_s8, init_command, run_command,
    )
    from backend_nautilus.analysis.combo_live.evaluation import (
        build_portfolio_ledger, select_contributing_trades,
    )
    from backend_nautilus.analysis.combo_study import engine as combo_engine
    from backend_nautilus.analysis.combo_study.models import (
        Config as ComboConfig, StudyPaths as ComboPaths,
    )

    root = tmp_path / 'dense_stored'
    paths = _build_dense_fixture(root)
    source = DenseSource()
    # Batch result over the 14-day window.
    captured = {}

    def recorder(component, T_abs, inputs=None):
        dec = original_eval(component, T_abs, inputs)
        captured[(str(component), int(T_abs))] = dec
        return dec
    original_eval = combo_engine.evaluate_component_signal
    original_offsets = combo_engine.sample_null_offsets
    try:
        combo_engine.evaluate_component_signal = recorder
        combo_engine.sample_null_offsets = (
            lambda *a, **k: np.array([0], dtype=np.int64))
        combo_cfg = ComboConfig(
            first_day=SIM_START, last_day=SIM_END,
            bootstrap_draws=1, timing_null_draws=1, seed=12345,
            cost_bps=6.5, min_free_ram_gb=0.0, max_rss_gb=1e6,
            low_priority=False)
        batch = combo_engine.run_study(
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
    # Batch contributing trades in the 14-day window.
    batch_trades = [
        r for r in batch.components_rows
        if r.get('status') == 'scored' and r.get('funding_known') is True
    ]
    assert batch_trades, 'dense simulation produced no contributing trades'
    comps_present = {r['component'] for r in batch_trades}
    assert comps_present == {'C1', 'C2', 'C3', 'C4'}

    # Live logger: init at SIM_START+1min, then one run every 4h for 14 days.
    state = tmp_path / 'state'
    cfg = LiveConfig(history_days=200, raw_days=40)
    clock = _clock(SIM_START, 0, 1)
    transport = RegressionTransport(clock, source=source)
    assert init_command(paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    total_slots = 14 * 6
    for step in range(total_slots):
        days, slot = divmod(step, 6)
        clock.now = utc_ms(SIM_START + timedelta(days=days),
                           slot * 4, 1)
        assert run_command(state, config=cfg, clock=clock,
                           transport=transport) == 0
    records = _read_records(state)
    # Decisions match batch for every scheduled slot in the window.
    window_end_abs = abs_min(SIM_END + timedelta(days=1), 0)
    live_decisions = {}
    for r in records:
        if (r.get('record_type') == 'decision'
                and r.get('late') is False
                and abs_min(SIM_START, 0) <= int(r['T_abs']) < window_end_abs):
            live_decisions[(r['component'], int(r['T_abs']))] = r
    assert live_decisions
    for (comp, T_abs), bdec in captured.items():
        if not (abs_min(SIM_START, 0) <= int(T_abs) < window_end_abs):
            continue
        from backend_nautilus.analysis.combo_live.engine import (
            _is_scheduled,
        )
        if not _is_scheduled(comp, T_abs):
            continue
        live = live_decisions[(comp, T_abs)]
        assert live['side'] == int(bdec.side), (comp, T_abs)
        assert live['feature'] == bdec.feature or (
            live['feature'] is not None and bdec.feature is not None
            and abs(float(live['feature']) - float(bdec.feature)) < 1e-9)
        if bdec.thresholds is None:
            assert live['thresholds'] is None
        else:
            assert set(live['thresholds']) == set(bdec.thresholds)
            for key in bdec.thresholds:
                assert abs(float(live['thresholds'][key])
                           - float(bdec.thresholds[key])) < 1e-9
    # Trades match contributing batch trades.
    live_trades = select_contributing_trades(records)
    assert {(t['component'], t['T_abs']) for t in live_trades} == {
        (r['component'], int(r['decision_abs'])) for r in batch_trades}
    by_key = {(r['component'], int(r['decision_abs'])): r
              for r in batch_trades}
    for trade in live_trades:
        b = by_key[(trade['component'], trade['T_abs'])]
        assert trade['side'] == int(b['side'])
        assert trade['entry_abs'] == int(b['entry_abs'])
        assert trade['exit_abs'] == int(b['exit_abs'])
        assert trade['entry_price'] == pytest.approx(float(b['entry_price']))
        assert trade['exit_price'] == pytest.approx(float(b['exit_price']))
    # Ledger events / daily costs / funding / exposure match batch.
    first_day = SIM_START
    last_day = SIM_END
    marks = {}
    from backend_nautilus.analysis.combo_live import HistoryState
    history = HistoryState.load(state, cfg)
    marks = dict(history.daily_marks)
    ledger = build_portfolio_ledger(
        records, marks, first_day=first_day, last_day=last_day)
    batch_events = batch.exposure_changes_rows
    live_events = ledger['events']
    # Filter to events inside the 14-day window.
    window_start_abs = abs_min(SIM_START, 0)
    live_events = [e for e in live_events
                   if window_start_abs < e['timestamp_abs'] < window_end_abs]
    assert len(live_events) == len(batch_events)
    for le, be in zip(live_events, batch_events):
        assert le['timestamp_abs'] == int(be['timestamp_abs'])
        assert le['delta'] == pytest.approx(float(be['delta']))
        assert le['exposure_before'] == pytest.approx(
            float(be['exposure_before']))
        assert le['exposure_after'] == pytest.approx(
            float(be['exposure_after']))
        assert le['cost_bps'] == pytest.approx(float(be['cost_bps']))
        assert le['raw_cost_bps'] == pytest.approx(
            float(be['raw_cost_bps']))
        assert le['cost_with_full_round_trips'] == pytest.approx(
            float(be['raw_cost_bps']))
        if 'standalone_cost_bps' in le:
            assert le['standalone_cost_bps'] == pytest.approx(
                float(be['standalone_cost_bps']))
    # Daily cost/funding/exposure figures match (gross/net can differ per N1).
    batch_daily = {r['date']: r for r in batch.daily_rows}
    live_daily = {r['date']: r for r in ledger['daily_rows']}
    assert set(live_daily) == set(batch_daily)
    for key, le in live_daily.items():
        be = batch_daily[key]
        assert le['cost_bps'] == pytest.approx(float(be['cost_bps']))
        assert le['cost_with_full_round_trips'] == pytest.approx(
            float(be['raw_cost_bps']))
        assert le['funding_bps'] == pytest.approx(float(be['funding_bps']))
        if 'exposure' in be:
            assert le['exposure'] == pytest.approx(float(be['exposure']),
                                                   abs=1e-9)
