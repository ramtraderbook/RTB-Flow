"""Synthetic-only tests for the BTC combo live logger (T2/S9).

No real network access and no historical performance is computed here.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import builtins
import io
import json
import math
import os
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

EPOCH_ORD = date(1970, 1, 1).toordinal()
MS_MIN = 60_000
MS_HOUR = 3_600_000
MS_DAY = 86_400_000
END_DAY = date(2021, 7, 20)
START_DAY = date(2021, 1, 1)  # exactly 200 days before END_DAY
SPIKE_TIMES = ((15, 50), (19, 50))

FAPI = 'https://fapi.binance.com'
TIME_URL = FAPI + '/fapi/v1/time'
KLINES_URL = FAPI + '/fapi/v1/klines'
FUNDING_URL = FAPI + '/fapi/v1/fundingRate'
TOP_URL = FAPI + '/futures/data/topLongShortPositionRatio'
GLOBAL_URL = FAPI + '/futures/data/globalLongShortAccountRatio'
SPOT_URL = 'https://api.binance.com/api/v3/klines'
COINBASE_URL = 'https://api.exchange.coinbase.com/products/BTC-USD/candles'


def abs_min(day: date, hour: int = 0, minute: int = 0) -> int:
    return day.toordinal() * 1440 + hour * 60 + minute


def abs_ms(day: date, hour: int = 0, minute: int = 0) -> int:
    return (abs_min(day, hour, minute) - EPOCH_ORD * 1440) * MS_MIN


def ms_to_abs(ms: int) -> int:
    return int(ms) // MS_MIN + EPOCH_ORD * 1440


def utc_ms(day: date, hour: int = 0, minute: int = 0) -> int:
    dt = datetime(day.year, day.month, day.day, hour, minute,
                  tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


class FakeClock:
    def __init__(self, now_ms: int):
        self.now = int(now_ms)

    def now_ms(self) -> int:
        return self.now

    def advance(self, ms: int) -> None:
        self.now += int(ms)

    def sleep(self, seconds: float) -> None:
        self.now += int(round(float(seconds) * 1000))


class TransportError(Exception):
    pass


# ------------------------------------------------------------------ synthetic data


def _funding_rate(stamp_ms: int) -> float:
    base = abs_ms(START_DAY - timedelta(days=10))
    hours = (int(stamp_ms) - base) / MS_HOUR
    return float(0.00005 + max(0.0, hours) * 1.5e-8)


def _ratio_values(stamp_ms: int) -> tuple[float, float]:
    dt = datetime.fromtimestamp(stamp_ms / 1000.0, tz=timezone.utc)
    top = 2.0
    if (dt.date() == END_DAY and dt.hour == 15 and dt.minute == 50) or (
            dt.date() == END_DAY and dt.hour == 19 and dt.minute == 50):
        top = 20.0
    return top, 1.0


def _kline_ohlcv(open_ms: int) -> tuple[float, float, float, float, float, float]:
    abs_m = ms_to_abs(open_ms)
    day = date.fromordinal(abs_m // 1440)
    minute = abs_m % 1440
    if day < END_DAY - timedelta(days=1):
        return 100.0, 101.0, 99.0, 100.0, 10.0, 1000.0
    if day == END_DAY - timedelta(days=1):
        return 100.0, 106.0, 99.0, 105.0, 10.0, 1000.0
    base = 200.0 + max(0, abs_m - abs_min(END_DAY)) * 0.001
    return (float(base), float(base + 0.5), float(base - 0.5),
            float(base), 10.0, 1000.0)


def _hour_range(start_ms: int, end_ms: int):
    ts = ((int(start_ms) + MS_HOUR - 1) // MS_HOUR) * MS_HOUR
    while ts <= int(end_ms):
        yield ts
        ts += MS_HOUR


def _five_min_range(start_ms: int, end_ms: int):
    ts = ((int(start_ms) + 300_000 - 1) // 300_000) * 300_000
    while ts <= int(end_ms):
        yield ts
        ts += 300_000


def _funding_range(start_ms: int, end_ms: int):
    step = 8 * MS_HOUR
    ts = ((int(start_ms) + step - 1) // step) * step
    while ts <= int(end_ms):
        yield ts
        ts += step


class FakeTransport:
    """In-memory public REST double honoring ranges, limits and failures."""

    def __init__(self, clock: FakeClock, *, server_offset_ms: int = 0):
        self.clock = clock
        self.server_offset_ms = int(server_offset_ms)
        self.calls: list[tuple[str, dict]] = []
        self.fail_first: dict[str, int] = {}
        self.fail_always: set[str] = set()
        self.bad_schema: set[str] = set()
        self.timeout_advance_ratio: float = 1.0
        self.funding_stamp_offset_ms: int = 0

    def fail_next(self, url: str, count: int) -> None:
        self.fail_first[url] = int(count)

    def get_json(self, url: str, params: dict, timeout_s: float):
        self.calls.append((url, dict(params or {})))
        if url in self.fail_always or self.fail_first.get(url, 0) > 0:
            if self.fail_first.get(url, 0) > 0:
                self.fail_first[url] -= 1
            advance = int(round(float(timeout_s) * 1000.0 *
                                self.timeout_advance_ratio))
            self.clock.advance(max(1, advance))
            raise TransportError('simulated timeout')
        if url in self.bad_schema:
            return {'unexpected': 'schema'}
        if url == TIME_URL:
            return {'serverTime': self.clock.now_ms() + self.server_offset_ms}
        p = params or {}
        if url == KLINES_URL:
            start = int(p.get('startTime', 0))
            end = int(p.get('endTime', start))
            limit = int(p.get('limit', 500))
            rows = []
            ts = ((start + MS_MIN - 1) // MS_MIN) * MS_MIN
            while ts <= end and len(rows) < limit:
                o, h, l, c, v, qv = _kline_ohlcv(ts)
                rows.append([
                    ts, f'{o:.8f}', f'{h:.8f}', f'{l:.8f}', f'{c:.8f}',
                    f'{v:.8f}', ts + MS_MIN - 1, f'{qv:.8f}', 1, '1', '1',
                    '0',
                ])
                ts += MS_MIN
            return rows
        if url == FUNDING_URL:
            start = int(p.get('startTime', 0))
            end = int(p.get('endTime', start))
            limit = int(p.get('limit', 1000))
            rows = []
            for ts in _funding_range(start, end):
                if len(rows) >= limit:
                    break
                rows.append({'symbol': 'BTCUSDT',
                             'fundingTime': ts + self.funding_stamp_offset_ms,
                             'fundingRate': repr(_funding_rate(ts))})
            return rows
        if url in (TOP_URL, GLOBAL_URL):
            start = int(p.get('startTime', 0))
            end = int(p.get('endTime', start))
            limit = int(p.get('limit', 500))
            # Ratios endpoints only serve roughly the last 30 days.
            earliest = self.clock.now_ms() - 29 * MS_DAY
            start = max(start, earliest)
            rows = []
            for ts in _five_min_range(start, end):
                if len(rows) >= limit:
                    break
                top, glob = _ratio_values(ts)
                val = top if url == TOP_URL else glob
                rows.append({'symbol': 'BTCUSDT', 'timestamp': ts,
                             'longShortRatio': repr(val)})
            return rows
        if url == SPOT_URL:
            start = int(p.get('startTime', 0))
            end = int(p.get('endTime', start))
            limit = int(p.get('limit', 1000))
            rows = []
            for ts in _hour_range(start, end):
                if len(rows) >= limit:
                    break
                rows.append([ts, '100.0', '100.5', '99.5', '100.0',
                             '10.0', ts + MS_HOUR - 1, '1000.0', 1,
                             '5.0', '500.0', '0'])
            return rows
        if url == COINBASE_URL:
            start_raw = str(p.get('start', ''))
            end_raw = str(p.get('end', ''))
            try:
                start = int(datetime.fromisoformat(
                    start_raw.replace('Z', '+00:00')).timestamp() * 1000)
                end = int(datetime.fromisoformat(
                    end_raw.replace('Z', '+00:00')).timestamp() * 1000)
            except ValueError as exc:
                raise ValueError(f'bad coinbase params {p}') from exc
            rows = []
            for ts in _hour_range(start, end):
                if len(rows) >= 300:
                    break
                rows.append([ts // 1000, 99.5, 100.5, 100.0, 100.0, 10.0])
            return rows
        raise AssertionError(f'unexpected URL {url}')


def _write_hourly_parquet(path: Path, rows: list[tuple[int, float]]) -> None:
    n = len(rows)
    pq.write_table(pa.table({
        'open_time': pa.array([r[0] for r in rows], type=pa.int64()),
        'open': pa.array([r[1] for r in rows], type=pa.float64()),
        'high': pa.array([r[1] + 0.5 for r in rows], type=pa.float64()),
        'low': pa.array([r[1] - 0.5 for r in rows], type=pa.float64()),
        'close': pa.array([r[1] for r in rows], type=pa.float64()),
        'volume': pa.array([10.0] * n, type=pa.float64()),
        'close_time': pa.array([r[0] + MS_HOUR - 1 for r in rows],
                               type=pa.int64()),
        'quote_volume': pa.array([1000.0] * n, type=pa.float64()),
        'trades': pa.array([1] * n, type=pa.int64()),
        'taker_buy_volume': pa.array([5.0] * n, type=pa.float64()),
        'taker_buy_quote_volume': pa.array([500.0] * n, type=pa.float64()),
    }), path)


def _write_empty_external(path: Path, columns: dict) -> None:
    pq.write_table(pa.table(columns), path)


def _build_stored_fixture(root: Path):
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

    # Daily stored 1m klines: 30 days before END_DAY through END_DAY+1.
    first_k = END_DAY - timedelta(days=30)
    last_k = END_DAY + timedelta(days=1)
    d = first_k
    while d <= last_k:
        day_start = abs_ms(d)
        rows = []
        for minute in range(1440):
            ts = day_start + minute * MS_MIN
            o, h, l, c, v, qv = _kline_ohlcv(ts)
            rows.append((ts, o, h, l, c, v, ts + MS_MIN - 1, qv))
        pq.write_table(pa.table({
            'open_time': pa.array([r[0] for r in rows], type=pa.int64()),
            'open': pa.array([r[1] for r in rows], type=pa.float64()),
            'high': pa.array([r[2] for r in rows], type=pa.float64()),
            'low': pa.array([r[3] for r in rows], type=pa.float64()),
            'close': pa.array([r[4] for r in rows], type=pa.float64()),
            'volume': pa.array([r[5] for r in rows], type=pa.float64()),
            'close_time': pa.array([r[6] for r in rows], type=pa.int64()),
            'quote_volume': pa.array([r[7] for r in rows], type=pa.float64()),
            'trades': pa.array([1] * len(rows), type=pa.int64()),
            'taker_buy_volume': pa.array([5.0] * len(rows),
                                         type=pa.float64()),
            'taker_buy_quote_volume': pa.array([500.0] * len(rows),
                                               type=pa.float64()),
        }), klines / f'{d.isoformat()}.parquet')
        d += timedelta(days=1)

    # Funding JSON.
    funding_rows = []
    for ts in _funding_range(abs_ms(START_DAY - timedelta(days=10)),
                             abs_ms(END_DAY + timedelta(days=1))):
        funding_rows.append([ts, _funding_rate(ts)])
    funding = research / 'funding.json'
    funding.write_text(json.dumps(
        {'schema_version': 1, 'rows': funding_rows}), encoding='utf-8')

    # Metrics 5m (all required columns for combo_study batch loaders).
    m_start = abs_ms(START_DAY - timedelta(days=1))
    m_end = abs_ms(END_DAY + timedelta(days=1))
    ts_list = list(_five_min_range(m_start, m_end))
    n_m = len(ts_list)
    top_arr = []
    glob_arr = []
    for ts in ts_list:
        top, glob = _ratio_values(ts)
        top_arr.append(top)
        glob_arr.append(glob)
    metrics = research / 'metrics.parquet'
    pq.write_table(pa.table({
        'ts': pa.array(ts_list, type=pa.int64()),
        'sum_open_interest': pa.array([1000.0] * n_m, type=pa.float64()),
        'sum_open_interest_value': pa.array([1000.0] * n_m,
                                            type=pa.float64()),
        'count_toptrader_long_short_ratio': pa.array([1.0] * n_m,
                                                     type=pa.float64()),
        'sum_toptrader_long_short_ratio': pa.array(top_arr,
                                                    type=pa.float64()),
        'count_long_short_ratio': pa.array(glob_arr, type=pa.float64()),
        'sum_taker_long_short_vol_ratio': pa.array([1.0] * n_m,
                                                   type=pa.float64()),
    }), metrics)

    # Spot 1h and coinbase 1h, valid hourly rows around the history.
    h_start = abs_ms(START_DAY - timedelta(days=10))
    h_end = abs_ms(END_DAY + timedelta(days=2))
    hourly = [(ts, 100.0) for ts in _hour_range(h_start, h_end)]
    spot1h = research / 'spot1h.parquet'
    _write_hourly_parquet(spot1h, hourly)
    premium = research / 'premium.parquet'
    _write_hourly_parquet(premium, hourly)
    # Coinbase external schema uses ts/low/high/open/close/volume.
    n_c = len(hourly)
    pq.write_table(pa.table({
        'ts': pa.array([r[0] for r in hourly], type=pa.int64()),
        'low': pa.array([99.5] * n_c, type=pa.float64()),
        'high': pa.array([100.5] * n_c, type=pa.float64()),
        'open': pa.array([100.0] * n_c, type=pa.float64()),
        'close': pa.array([100.0] * n_c, type=pa.float64()),
        'volume': pa.array([10.0] * n_c, type=pa.float64()),
    }), ext / 'coinbase_btcusd_1h.parquet')
    _write_empty_external(ext / 'deribit_dvol_1h.parquet', {
        'ts': pa.array([], type=pa.int64()),
        'open': pa.array([], type=pa.float64()),
        'high': pa.array([], type=pa.float64()),
        'low': pa.array([], type=pa.float64()),
        'close': pa.array([], type=pa.float64()),
    })
    _write_empty_external(ext / 'cm_btcusd_1h.parquet', {
        'ts': pa.array([], type=pa.int64()),
        'open': pa.array([], type=pa.float64()),
        'high': pa.array([], type=pa.float64()),
        'low': pa.array([], type=pa.float64()),
        'close': pa.array([], type=pa.float64()),
        'volume': pa.array([], type=pa.float64()),
        'symbol': pa.array([], type=pa.string()),
    })
    _write_empty_external(ext / 'stablecoin_supply_1d.parquet', {
        'ts': pa.array([], type=pa.int64()),
        'usd_pegged': pa.array([], type=pa.float64()),
    })
    _write_empty_external(ext / 'qqq_1d.parquet', {
        'ts': pa.array([], type=pa.int64()),
        'close': pa.array([], type=pa.float64()),
        'adjclose': pa.array([], type=pa.float64()),
    })
    return {
        'root': root,
        'data_dir': data,
        'extra_klines_dir': extra,
        'metrics_file': metrics,
        'funding_file': funding,
        'premium_file': premium,
        'spot_1h_file': spot1h,
        'spot_prehistory_dir': spot_pre,
        'external_dir': ext,
    }


@pytest.fixture(scope='module')
def fixture_paths(tmp_path_factory):
    root = tmp_path_factory.mktemp('combo_live_fixture')
    raw = _build_stored_fixture(root)
    from backend_nautilus.analysis.combo_live import StoredPaths
    return StoredPaths(
        data_dir=raw['data_dir'],
        extra_klines_dir=raw['extra_klines_dir'],
        metrics_file=raw['metrics_file'],
        funding_file=raw['funding_file'],
        premium_file=raw['premium_file'],
        spot_1h_file=raw['spot_1h_file'],
        spot_prehistory_dir=raw['spot_prehistory_dir'],
        external_dir=raw['external_dir'],
    )


def _make_clock(day: date, hour: int, minute: int = 0,
                second: int = 0) -> FakeClock:
    dt = datetime(day.year, day.month, day.day, hour, minute, second,
                  tzinfo=timezone.utc)
    return FakeClock(int(dt.timestamp() * 1000))


def _read_records(state_dir: Path) -> list[dict]:
    path = state_dir / 'records.jsonl'
    if not path.is_file():
        return []
    return [json.loads(line) for line in
            path.read_text(encoding='utf-8').splitlines() if line]


# ------------------------------------------------------------------ tests


def test_chain_verify_tamper_torn_and_single_instance_lock(tmp_path):
    from backend_nautilus.analysis.combo_live import (
        LockError, StateLock, append_record, verify_command,
    )
    state = tmp_path / 'state'
    state.mkdir()
    rec1 = append_record(state / 'records.jsonl', {
        'record_type': 'decision', 'component': 'C1', 'T_abs': 100,
        'recorded_at_ms': 1000, 'late': False, 'side': 0,
    })
    rec2 = append_record(state / 'records.jsonl', {
        'record_type': 'error', 'recorded_at_ms': 2000, 'message': 'x',
    })
    assert rec2['seq'] == 2 and rec2['prev_hash'] == rec1['hash']
    assert verify_command(state) == 0

    # Tamper a field -> hash mismatch detected.
    path = state / 'records.jsonl'
    original = path.read_bytes()
    lines = original.splitlines(keepends=True)
    bad = json.loads(lines[0])
    bad['side'] = 1
    lines[0] = (json.dumps(bad, sort_keys=True, separators=(',', ':')) +
                '\n').encode('utf-8')
    path.write_bytes(b''.join(lines))
    assert verify_command(state) != 0
    path.write_bytes(original)

    # Torn last line -> detected and reported, never silently repaired.
    torn_bytes = original[:-10]
    path.write_bytes(torn_bytes)
    assert verify_command(state) != 0
    assert path.read_bytes() == torn_bytes
    with pytest.raises(Exception):
        append_record(path, {'record_type': 'error'})

    # Single-instance lock.
    with StateLock(state):
        with pytest.raises(LockError):
            with StateLock(state):
                pass
    with StateLock(state):
        pass


def test_funding_boundaries_and_netting_ledger():
    from backend_nautilus.analysis.combo_live import (
        build_portfolio_ledger, compute_funding_settlements,
    )
    day0 = date(2021, 7, 20)
    entry = abs_min(day0, 0, 5)       # 00:05
    exit_12 = entry + 720             # 12:05
    exit_24 = entry + 1440            # next day 00:05
    rate_ms = lambda d, h: utc_ms(d, h)
    rates = {
        rate_ms(day0, 0): 0.0001,     # equals/just before entry: excluded
        rate_ms(day0, 8): 0.0002,
        rate_ms(day0, 16): 0.0003,
        rate_ms(day0 + timedelta(days=1), 0): 0.0004,
    }
    out = compute_funding_settlements(1, entry, exit_12, rates)
    assert out['funding_known'] is True
    # Entry 00:05 < 08:00 <= exit 12:05; 16:00 is after exit.
    assert [s['ts_abs'] for s in out['funding_settlements']] == [
        abs_min(day0, 8)]
    assert out['funding_rate_sum'] == pytest.approx(0.0002)
    # Long pays positive: +side*rate_sum*10000.
    assert out['funding_bps'] == pytest.approx(2.0)
    # 24h hold: 08, 16, next 00 and exit 00:05 includes next 00.
    out24 = compute_funding_settlements(1, entry, exit_24, rates)
    assert [s['ts_abs'] for s in out24['funding_settlements']] == [
        abs_min(day0, 8), abs_min(day0, 16),
        abs_min(day0 + timedelta(days=1), 0)]
    assert out24['funding_bps'] == pytest.approx(9.0)
    # Short receives when rate positive.
    short = compute_funding_settlements(-1, entry, exit_12, rates)
    assert short['funding_bps'] == pytest.approx(-2.0)
    # Any missing settlement makes funding unknown (fail closed, no guess).
    missing = dict(rates)
    del missing[rate_ms(day0, 8)]
    miss = compute_funding_settlements(1, entry, exit_12, missing)
    assert miss['funding_known'] is False
    assert miss['funding_bps'] is None
    assert miss['missing_ts_ms'] == [rate_ms(day0, 8)]
    # exit exactly at settlement includes it (entry < ts <= exit).
    exact_exit = abs_min(day0, 8)
    exact = compute_funding_settlements(1, entry, exact_exit, rates)
    assert [s['ts_abs'] for s in exact['funding_settlements']] == [
        abs_min(day0, 8)]
    assert exact['funding_rate_sum'] == pytest.approx(0.0002)
    # exit at entry time excludes settlement equal entry.
    zero = compute_funding_settlements(1, entry, entry, rates)
    assert zero['funding_known'] is True and zero['funding_rate_sum'] == 0.0

    # Netting: equal/opposite component trades cancel cost and exposure/funding.
    T1 = abs_min(day0, 0)
    T2 = abs_min(day0, 0)
    entry_a = abs_min(day0, 0, 5)
    exit_a = abs_min(day0, 12, 5)
    def rec(comp, side):
        return [
            {'record_type': 'decision', 'component': comp, 'T_abs': T1,
             'late': False, 'admitted': True, 'side': side},
            {'record_type': 'entry', 'component': comp, 'T_abs': T1,
             'entry_abs': entry_a, 'entry_price': 100.0, 'side': side},
            {'record_type': 'exit', 'component': comp, 'T_abs': T1,
             'entry_abs': entry_a, 'exit_abs': exit_a,
             'entry_price': 100.0, 'exit_price': 110.0, 'side': side,
             'status': 'scored', 'funding_known': True,
             'funding_settlements': [
                 {'ts_abs': abs_min(day0, 8),
                  'ts_ms': rate_ms(day0, 8), 'rate': 0.0002}]},
        ]
    records = rec('C3', 1) + rec('C4', -1)
    marks = {day0.toordinal(): 100.0,
             (day0 + timedelta(days=1)).toordinal(): 100.0}
    ledger = build_portfolio_ledger(records, marks,
                                    first_day=day0, last_day=day0)
    assert len(ledger['trades']) == 2
    assert all(e['delta'] == 0.0 for e in ledger['events'])
    assert all(e['cost_bps'] == pytest.approx(0.0)
               for e in ledger['events'])
    assert all(e['netting_saved_bps'] == pytest.approx(3.25)
               for e in ledger['events'])  # 6.5 * (0.25 + 0.25)
    row = ledger['daily_rows'][0]
    assert row['cost_bps'] == pytest.approx(0.0)
    assert row['funding_bps'] == pytest.approx(0.0)
    assert row['gross_bps'] == pytest.approx(0.0)
    assert row['net_bps'] == pytest.approx(0.0)


def test_init_run_on_time_late_missed_admission_entries_exits_idempotent(
        fixture_paths, tmp_path):
    from backend_nautilus.analysis.combo_live import (
        LiveConfig, init_command, run_command, status_command,
        verify_command,
    )
    state = tmp_path / 'state'
    # Start at END_DAY 00:01: C1 breakout decided at END_DAY 00:00 is on-time.
    clock = _make_clock(END_DAY, 0, 1)
    transport = FakeTransport(clock)
    cfg = LiveConfig(history_days=200, raw_days=40)
    # No writes outside state dir, and no .env access.
    sentinel = tmp_path / '.env'
    sentinel.write_text('SECRET_SHOULD_NOT_BE_READ=1\n', encoding='utf-8')
    snapshot = {
        str(p): (p.stat().st_mtime_ns, p.stat().st_size)
        for p in tmp_path.rglob('*') if p.is_file()
    }
    env_reads: list[str] = []
    orig_open = builtins.open
    orig_path_open = Path.open
    orig_os_open = os.open
    def guarded_open(file, *a, **kw):
        if Path(str(file)).name == '.env':
            env_reads.append(str(file))
            raise AssertionError('.env must not be read')
        return orig_open(file, *a, **kw)
    def guarded_path_open(self, *a, **kw):
        if self.name == '.env':
            env_reads.append(str(self))
            raise AssertionError('.env must not be read')
        return orig_path_open(self, *a, **kw)
    def guarded_os_open(path, *a, **kw):
        if Path(str(path)).name == '.env':
            env_reads.append(str(path))
            raise AssertionError('.env must not be read')
        return orig_os_open(path, *a, **kw)
    assert init_command(fixture_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0
    builtins.open = guarded_open
    Path.open = guarded_path_open
    os.open = guarded_os_open
    try:
        assert run_command(state, config=cfg, clock=clock,
                           transport=transport) == 0
        # Repeat same T -> idempotent decisions.
        before = _read_records(state)
        decision_count = sum(1 for r in before
                             if r['record_type'] == 'decision')
        assert run_command(state, config=cfg, clock=clock,
                           transport=transport) == 0
        after = _read_records(state)
        assert sum(1 for r in after if r['record_type'] == 'decision') == (
            decision_count)
    finally:
        builtins.open = orig_open
        Path.open = orig_path_open
        os.open = orig_os_open
    assert env_reads == []
    # Only files inside state dir were created/modified.
    for p in tmp_path.rglob('*'):
        if not p.is_file() or p == sentinel:
            continue
        key = str(p)
        if p.is_relative_to(state):
            continue
        assert key in snapshot, f'write outside state dir: {p}'
        assert (p.stat().st_mtime_ns, p.stat().st_size) == snapshot[key]

    records = _read_records(state)
    dec = {(r['component'], r['T_abs']): r for r in records
           if r['record_type'] == 'decision'}
    T0 = abs_min(END_DAY, 0)
    # One decision record per component at T0, on-time, C1 long admitted.
    for comp in ('C1', 'C2', 'C3', 'C4'):
        r = dec[(comp, T0)]
        assert r['late'] is False
        assert isinstance(r['git_sha'], (str, type(None)))
        assert len(r['signal_code_hash']) == 64
        assert 'feature' in r and 'thresholds' in r
        assert r['validity_reason']
        assert isinstance(r['admitted'], bool)
        assert isinstance(r['input_timestamps_used'], dict)
        for vals in r['input_timestamps_used'].values():
            items = vals if isinstance(vals, list) else [vals]
            for v in items:
                if isinstance(v, (int, float)):
                    assert int(v) <= abs_ms(END_DAY)
    assert dec[('C1', T0)]['side'] == 1
    assert dec[('C1', T0)]['admitted'] is True
    assert dec[('C2', T0)]['side'] == 0
    assert dec[('C3', T0)]['side'] == 0
    assert dec[('C4', T0)]['side'] == 0

    # C1 12h outcome: advance past entry 00:05 and exit 12:05.
    clock.now = utc_ms(END_DAY, 12, 6)
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    records = _read_records(state)
    entries = {(r['component'], r['T_abs']): r for r in records
               if r['record_type'] == 'entry'}
    exits = {(r['component'], r['T_abs']): r for r in records
             if r['record_type'] == 'exit'}
    c1_entry = entries[('C1', T0)]
    assert c1_entry['entry_abs'] == T0 + 5
    _, _, _, expected_entry_price, _, _ = _kline_ohlcv(
        abs_ms(END_DAY, 0, 5))
    assert c1_entry['entry_price'] == pytest.approx(expected_entry_price)
    c1_exit = exits[('C1', T0)]
    assert c1_exit['entry_abs'] == T0 + 5
    assert c1_exit['exit_abs'] == T0 + 5 + 720
    assert c1_exit['status'] == 'scored'
    assert c1_exit['funding_known'] is True
    assert [s['ts_abs'] for s in c1_exit['funding_settlements']] == [
        abs_min(END_DAY, 8)]

    # Advance to 20:01: missed 16:00 decision backfilled late; current 20:00
    # on-time C3 is admitted even though missed 16:00 was also long.
    clock.now = utc_ms(END_DAY, 20, 1)
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    records = _read_records(state)
    dec = {(r['component'], r['T_abs']): r for r in records
           if r['record_type'] == 'decision'}
    T16 = abs_min(END_DAY, 16)
    T20 = abs_min(END_DAY, 20)
    assert dec[('C3', T16)]['side'] == 1
    assert dec[('C3', T16)]['late'] is True
    assert dec[('C3', T16)]['admitted'] is False
    assert dec[('C3', T20)]['side'] == 1
    assert dec[('C3', T20)]['late'] is False
    assert dec[('C3', T20)]['admitted'] is True

    # C3 24h exit at next day 20:05, with 3 funding settlements between.
    clock.now = utc_ms(END_DAY + timedelta(days=1), 20, 6)
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    records = _read_records(state)
    exits = {(r['component'], r['T_abs']): r for r in records
             if r['record_type'] == 'exit'}
    entries = {(r['component'], r['T_abs']): r for r in records
               if r['record_type'] == 'entry'}
    c3_entry = entries[('C3', T20)]
    assert c3_entry['entry_abs'] == T20 + 5
    c3_exit = exits[('C3', T20)]
    assert c3_exit['entry_abs'] == T20 + 5
    assert c3_exit['exit_abs'] == T20 + 5 + 1440
    assert c3_exit['funding_known'] is True
    assert [s['ts_abs'] for s in c3_exit['funding_settlements']] == [
        abs_min(END_DAY + timedelta(days=1), 0),
        abs_min(END_DAY + timedelta(days=1), 8),
        abs_min(END_DAY + timedelta(days=1), 16),
    ]
    assert verify_command(state) == 0

    # Status is a read-only human summary with required fields.
    before_bytes = (state / 'records.jsonl').read_bytes()
    assert status_command(state, clock=clock) == 0
    assert (state / 'records.jsonl').read_bytes() == before_bytes


def test_retries_deadline_partial_failure_schema_drift_and_clock_skew(
        fixture_paths, tmp_path, capsys):
    from backend_nautilus.analysis.combo_live import (
        LiveConfig, init_command, run_command, verify_command,
    )
    cfg = LiveConfig(history_days=200, raw_days=40, max_attempts=3,
                     backoff_s=0.01)
    state = tmp_path / 'state_retry'
    clock = _make_clock(END_DAY, 12, 1)
    transport = FakeTransport(clock)
    assert init_command(fixture_paths, state, config=cfg, clock=clock,
                        transport=transport) == 0

    # At next run 20:01, metrics times out twice then succeeds before T+4.
    # Funding REST stamps carry a 3 ms offset and must snap to the grid.
    clock.now = utc_ms(END_DAY, 20, 1)
    transport.funding_stamp_offset_ms = 3
    transport.fail_next(TOP_URL, 2)
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    telapsed = clock.now - utc_ms(END_DAY, 20, 1)
    assert telapsed < 4 * MS_MIN
    records = _read_records(state)
    dec20 = {(r['component'], r['T_abs']): r for r in records
             if r['record_type'] == 'decision'}
    T20 = abs_min(END_DAY, 20)
    assert dec20[('C3', T20)]['side'] == 1
    assert dec20[('C3', T20)]['late'] is False

    # Next slot 00:01 next day: metrics always fails -> only C3 invalid,
    # other scheduled components unaffected; deadline caps retries before T+4.
    clock.now = utc_ms(END_DAY + timedelta(days=1), 0, 1)
    transport.fail_always.add(TOP_URL)
    transport.timeout_advance_ratio = 1.0
    t_start = clock.now
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    assert clock.now <= utc_ms(END_DAY + timedelta(days=1), 0, 4) + 2000
    assert clock.now - t_start < 4 * MS_MIN
    records = _read_records(state)
    Tnext = abs_min(END_DAY + timedelta(days=1), 0)
    dec = {(r['component'], r['T_abs']): r for r in records
           if r['record_type'] == 'decision'}
    assert dec[('C3', Tnext)]['valid'] is False
    assert dec[('C3', Tnext)]['side'] == 0
    assert dec[('C3', Tnext)]['validity_reason'].startswith(
        'input_unavailable:metrics')
    # C2 funding feature uses the snapped 16:00 settlement (3 ms offset).
    assert dec[('C2', Tnext)]['valid'] is True
    assert dec[('C2', Tnext)]['feature'] is not None
    assert all(int(ts) % (8 * MS_HOUR) == 0 for ts in
               dec[('C2', Tnext)]['input_timestamps_used']['funding_stamps_ms'])
    assert not dec[('C2', Tnext)]['validity_reason'].startswith(
        'input_unavailable:metrics')
    assert dec[('C4', Tnext)]['validity_reason'] != (
        'input_unavailable:metrics')

    # Schema drift on funding invalidates only C2.
    transport.fail_always.discard(TOP_URL)
    transport.bad_schema.add(FUNDING_URL)
    clock.now = utc_ms(END_DAY + timedelta(days=1), 8, 1)
    assert run_command(state, config=cfg, clock=clock,
                       transport=transport) == 0
    records = _read_records(state)
    T8 = abs_min(END_DAY + timedelta(days=1), 8)
    dec = {(r['component'], r['T_abs']): r for r in records
           if r['record_type'] == 'decision'}
    assert dec[('C2', T8)]['valid'] is False
    assert dec[('C2', T8)]['validity_reason'].startswith(
        'input_invalid:funding')
    assert dec[('C3', T8)]['validity_reason'] != 'input_invalid:funding'

    # Clock skew > 30s refuses and appends one error record, no new decisions.
    transport.bad_schema.clear()
    transport.server_offset_ms = 31_000
    clock.now = utc_ms(END_DAY + timedelta(days=1), 12, 1)
    before = _read_records(state)
    rc = run_command(state, config=cfg, clock=clock, transport=transport)
    assert rc != 0
    after = _read_records(state)
    new = after[len(before):]
    assert len(new) == 1 and new[0]['record_type'] == 'error'
    assert 'clock' in new[0].get('error_type', '').lower() or (
        'clock' in new[0].get('message', '').lower())
    assert verify_command(state) == 0


def test_c1_gap_and_duplicate_history_dedup():
    from collections import deque
    from backend_nautilus.analysis.combo_live.engine import (
        evaluate_component_live,
    )
    from backend_nautilus.analysis.combo_live.sources import LiveData
    from backend_nautilus.analysis.combo_live.timeutil import abs_min, abs_minutes_to_ms
    day = date(2021, 7, 20)
    T = abs_min(day, 0)
    # 20 prior days with one gap inside the required window -> C1 invalid.
    bars = {}
    for back in range(1, 22):
        bars[(day - timedelta(days=back)).toordinal()] = (
            100.0, 101.0, 99.0, 100.0)
    del bars[(day - timedelta(days=10)).toordinal()]
    empty_ts = np.array([], dtype=np.int64)
    data = LiveData(
        funding_rates={}, metrics_ts=empty_ts,
        metrics_cols={
            'sum_toptrader_long_short_ratio': np.array([]),
            'count_long_short_ratio': np.array([]),
        }, coinbase_rows={}, spot_rows={}, daily_bars=bars,
        daily_marks={}, recent_opens={})
    decision, _ = evaluate_component_live('C1', T, {}, data, None)
    assert decision.side == 0 and decision.valid is False
    # Fill the gap -> 21 consecutive days ending at T -> valid decision.
    bars[(day - timedelta(days=10)).toordinal()] = (
        100.0, 101.0, 99.0, 100.0)
    data2 = LiveData(
        funding_rates={}, metrics_ts=empty_ts,
        metrics_cols={
            'sum_toptrader_long_short_ratio': np.array([]),
            'count_long_short_ratio': np.array([]),
        }, coinbase_rows={}, spot_rows={}, daily_bars=bars,
        daily_marks={}, recent_opens={})
    ok, _ = evaluate_component_live('C1', T, {}, data2, None)
    assert ok.valid is True and ok.reason == 'no_signal'

    # Duplicate history rows must not count toward the 80% sample floor.
    T2 = abs_min(day, 8)
    rates = {
        abs_minutes_to_ms(abs_min(day - timedelta(days=1), 8)): 0.0001,
        abs_minutes_to_ms(abs_min(day - timedelta(days=1), 16)): 0.0001,
        abs_minutes_to_ms(abs_min(day, 0)): 0.0001,
    }
    dup_history = deque([(T2 - 60, 0.0002)] * 500)
    data3 = LiveData(
        funding_rates=rates, metrics_ts=empty_ts,
        metrics_cols={
            'sum_toptrader_long_short_ratio': np.array([]),
            'count_long_short_ratio': np.array([]),
        }, coinbase_rows={}, spot_rows={}, daily_bars={},
        daily_marks={}, recent_opens={})
    dec, _ = evaluate_component_live(
        'C2', T2, {'C2': dup_history}, data3, None)
    assert dec.valid is False and dec.side == 0
    assert dec.reason == 'threshold_unavailable'


def test_same_side_rollover_zero_netted_cost_and_full_round_trip_field():
    from backend_nautilus.analysis.combo_live import build_portfolio_ledger
    day0 = date(2021, 7, 20)
    day1 = day0 + timedelta(days=1)
    day2 = day0 + timedelta(days=2)
    T0 = abs_min(day0, 0)
    T1 = abs_min(day1, 0)
    entry0 = abs_min(day0, 0, 5)
    rollover = abs_min(day1, 0, 5)
    exit1 = abs_min(day2, 0, 5)
    def trade(comp, T, entry, exit_, side, entry_price, exit_price):
        return [
            {'record_type': 'decision', 'component': comp, 'T_abs': T,
             'late': False, 'admitted': True, 'side': side},
            {'record_type': 'entry', 'component': comp, 'T_abs': T,
             'entry_abs': entry, 'entry_price': entry_price, 'side': side},
            {'record_type': 'exit', 'component': comp, 'T_abs': T,
             'entry_abs': entry, 'exit_abs': exit_,
             'entry_price': entry_price, 'exit_price': exit_price,
             'side': side, 'status': 'scored', 'funding_known': True,
             'funding_settlements': [
                 dict(s, rate=0.0001) for s in [
                     {'ts_abs': abs_min(day0, 8)}, {'ts_abs': abs_min(day0, 16)},
                     {'ts_abs': abs_min(day1, 0)}, {'ts_abs': abs_min(day1, 8)},
                     {'ts_abs': abs_min(day1, 16)},
                     {'ts_abs': abs_min(day2, 0)},
                 ] if entry < s['ts_abs'] <= exit_
             ]},
        ]
    records = (trade('C2', T0, entry0, rollover, 1, 100.0, 101.0)
               + trade('C2', T1, rollover, exit1, 1, 101.0, 102.0))
    marks = {day0.toordinal(): 100.0, day1.toordinal(): 101.0,
             day2.toordinal(): 102.0, day2.toordinal(): 102.0}
    ledger = build_portfolio_ledger(records, marks, first_day=day0,
                                    last_day=day2)
    # At the rollover timestamp exit == next same-side entry: delta 0,
    # no netted cost, but full round-trip accounting records both legs.
    roll = [e for e in ledger['events']
            if e['timestamp_abs'] == rollover][0]
    assert roll['delta'] == 0.0
    assert roll['cost_bps'] == 0.0
    assert roll['exposure_before'] == pytest.approx(0.25)
    assert roll['exposure_after'] == pytest.approx(0.25)
    assert roll['raw_abs_delta'] == pytest.approx(0.5)
    assert roll['cost_with_full_round_trips'] == pytest.approx(3.25)
    day1_row = [r for r in ledger['daily_rows']
                if r['date'] == day1.isoformat()][0]
    assert day1_row['cost_bps'] == pytest.approx(0.0)
    assert day1_row['cost_with_full_round_trips'] == pytest.approx(3.25)
    # Two component trades * 13 bps * 1/4 weight = 6.5 bps full round-trip.
    assert ledger['cost_with_full_round_trips_bps'] == pytest.approx(6.5)
    assert sum(r['cost_with_full_round_trips']
               for r in ledger['daily_rows']) == pytest.approx(6.5)


def test_evaluate_refusal_descriptive_and_bootstrap(tmp_path, capsys):
    from backend_nautilus.analysis.combo_live import (
        append_record, block_bootstrap_p, evaluate_command,
    )
    state = tmp_path / 'eval_state'
    state.mkdir()
    # One on-time decision 10 days ago, no trades -> refuses before thresholds.
    now = datetime(2021, 8, 1, tzinfo=timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    T_old = abs_min((now - timedelta(days=10)).date(), 0)
    append_record(state / 'records.jsonl', {
        'record_type': 'decision', 'component': 'C1', 'T_abs': T_old,
        'recorded_at_ms': int((now - timedelta(days=10)).timestamp() * 1000),
        'late': False, 'admitted': False, 'side': 0,
        'valid': True, 'validity_reason': 'no_signal',
    })
    clock = FakeClock(now_ms)
    assert evaluate_command(state, clock=clock) != 0
    capsys.readouterr()
    assert evaluate_command(state, clock=clock, descriptive=True) == 0
    out = capsys.readouterr().out
    assert 'not usable for decisions' in out.lower()
    assert 'descriptive' in out.lower()
    # Bootstrap deterministic and sensible.
    p_pos = block_bootstrap_p([2.0] * 180, block_days=7, draws=200, seed=7)
    p_neg = block_bootstrap_p([-2.0] * 180, block_days=7, draws=200, seed=7)
    assert p_pos == pytest.approx(1.0 / 201.0)
    assert p_neg == pytest.approx(1.0)
    assert block_bootstrap_p([1.0] * 180, draws=200, seed=7) == (
        block_bootstrap_p([1.0] * 180, draws=200, seed=7))
    assert block_bootstrap_p([], draws=200, seed=7) is None


def test_parity_command_synthetic(fixture_paths, tmp_path, capsys):
    from backend_nautilus.analysis.combo_live import parity_command
    from backend_nautilus.analysis.combo_live.cli import cli_main
    paths = fixture_paths
    rc = parity_command(paths, END_DAY, END_DAY)
    assert rc == 0
    out = capsys.readouterr().out
    assert 'matches:' in out and 'mismatches:' in out
    matches = int([line for line in out.splitlines()
                   if line.startswith('matches:')][0].split(':', 1)[1])
    mismatches = int([line for line in out.splitlines()
                      if line.startswith('mismatches:')][0].split(':', 1)[1])
    assert matches > 0
    assert mismatches == 0
    # CLI smoke: status/verify are read-only and don't need network.
    state = tmp_path / 'cli_state'
    state.mkdir()
    assert cli_main(['--state-dir', str(state), 'verify']) in (0, 2)
