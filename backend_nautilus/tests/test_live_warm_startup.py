"""Warm startup must not start an ungated live data path."""
import pytest
import pandas as pd

from backend_nautilus.tests.test_live_warm_checkpoint import days, semantic_difference
from backend_nautilus.tests.test_live_warm_state import SLOTS, RecordingStore


def _partial_trades(days):
    frame = pd.read_parquet(days / 'btcusdt/aggTrades/2026-03-11.parquet')
    partial = frame.iloc[:30].copy()
    partial['timestamp'] += 86400000
    partial['agg_trade_id'] = range(int(frame.agg_trade_id.iloc[-1]) + 1,
                                    int(frame.agg_trade_id.iloc[-1]) + 1 + len(partial))
    return partial


@pytest.mark.parametrize('lane', ['python', 'native'])
@pytest.mark.parametrize('tape_prefix,closed_tape', [(False, False), (True, False), (True, True)])
def test_catchup_matches_continuous_replay(days, tmp_path, monkeypatch, lane, tape_prefix, closed_tape):
    if lane == 'python':
        monkeypatch.setenv('RTB_INDICATOR_NODE_ENGINE', 'python')
    else:
        monkeypatch.delenv('RTB_INDICATOR_NODE_ENGINE', raising=False)
        monkeypatch.setenv('RTB_NATIVE_ENGINE', SLOTS)
    import backend_nautilus.live.warm_checkpoint as checkpoint
    from backend_nautilus.live.warm_startup import prepare_warm_state
    from backend_nautilus.backtest.cache_build_core import replay_one_day
    from backend_nautilus.data.catalog_helpers import BarCarry, bars_from_df, trade_ticks_from_df
    from datetime import date

    stores = []
    builds = []
    original_build = checkpoint._build
    def recording_build(*args):
        result = original_build(*args)
        store = RecordingStore()
        store.enabled = False
        result[2]._store = store
        stores.append(store)
        builds.append(result)
        return result
    monkeypatch.setattr(checkpoint, '_build', recording_build)
    out = tmp_path / 'state'
    checkpoint.bootstrap(days, out, '2026-03-10', warmup_days=1)
    partial = _partial_trades(days)
    prefix = 10 if tape_prefix else 0
    if tape_prefix:
        from backend_nautilus.live.tape_recorder import TapeRecorder
        tape = TapeRecorder(days / 'btcusdt/aggTrades_tape')
        if closed_tape:
            closed = pd.read_parquet(days / 'btcusdt/aggTrades/2026-03-11.parquet')
            for item in closed.to_dict('records'):
                tape.record(item)
        for item in partial.iloc[:prefix].to_dict('records'):
            tape.record(item)
        tape.stop()
    now = int(partial.timestamp.iloc[-1])
    def fetch(first):
        assert first == int(partial.agg_trade_id.iloc[prefix])
        stores[-1].writes.clear()
        stores[-1].enabled = True
        return partial.iloc[prefix:].to_dict('records')
    from pathlib import Path
    with monkeypatch.context() as patch:
        if closed_tape:
            original_restore = checkpoint.restore_warm_state
            def recording_restore(*args):
                original_restore(*args)
                stores[-1].writes.clear()
            patch.setattr(checkpoint, 'restore_warm_state', recording_restore)
            target = days / 'btcusdt/aggTrades/2026-03-11.parquet'
            exists = Path.exists
            patch.setattr(Path, 'exists', lambda self: False if self == target else exists(self))
        prepared = prepare_warm_state(out, days, now, fetch, max_lag_ms=0)
    actual = stores[-1]

    engine, actors, registry, instrument, snapper, strat = checkpoint._build(days, date(2026, 3, 10), date(2026, 3, 12))
    engine.add_strategy(strat)
    carry = BarCarry()
    try:
        previous = None
        for day in ('2026-03-10', '2026-03-11'):
            frame, _ = checkpoint._day(days, 'BTCUSDT', day, previous)
            if closed_tape and day == '2026-03-11':
                stores[-1].writes.clear()
                stores[-1].enabled = True
            result = replay_one_day(engine=engine, snapper=snapper, instrument=instrument, df=frame,
                trade_ticks_from_df=trade_ticks_from_df, bars_from_df=bars_from_df, bar_carry=carry,
                window_end_ms=int((pd.Timestamp(day, tz='UTC') + pd.Timedelta(days=1)).value // 1000000))
            assert result.ok, result.error
            previous = int(frame.agg_trade_id.iloc[-1])
        expected = stores[-1]
        expected.enabled = True
        if not closed_tape:
            expected.writes.clear()
        result = replay_one_day(engine=engine, snapper=snapper, instrument=instrument, df=partial,
            trade_ticks_from_df=trade_ticks_from_df, bars_from_df=bars_from_df, bar_carry=carry,
            window_end_ms=now + 1)
        assert result.ok, result.error
        assert actual.writes and expected.writes
        assert semantic_difference(actual.writes, expected.writes, 'writes') is None
        assert semantic_difference(dict(actual), dict(expected), 'registry') is None
        import io
        from backend_nautilus.backtest.state_checkpoint import _Unpickler, actor_names
        from backend_nautilus.live.warm_state import WarmStateContext, capture_warm_state
        identity = checkpoint._identity()
        context = WarmStateContext('BTCUSDT', actor_names(actors), tuple(identity['native_slots']),
            identity['native_binary_sha256'], identity['code_hash'], now, int(partial.agg_trade_id.iloc[-1]))
        expected_blob = capture_warm_state(actors, registry, context)
        actual_state = _Unpickler(io.BytesIO(prepared.blob), registry=builds[1][2], actors=builds[1][1], snapper=None).load()
        expected_state = _Unpickler(io.BytesIO(expected_blob), registry=registry, actors=actors, snapper=None).load()
        assert semantic_difference(actual_state, expected_state, 'state') is None
        assert semantic_difference(prepared.carry, {'last': carry.last, 'pending': carry.pending}, 'carry') is None
        assert prepared.context.last_trade_id == int(partial.agg_trade_id.iloc[-1])
        assert prepared.context.last_trade_ts_ms == now
        assert prepared.replayed_count == len(partial) + 101
    finally:
        engine.dispose()


@pytest.mark.parametrize('extended', [False, True])
def test_zero_rest_trades(days, tmp_path, monkeypatch, extended):
    monkeypatch.setenv('RTB_INDICATOR_NODE_ENGINE', 'python')
    from backend_nautilus.live.warm_checkpoint import bootstrap, load_latest, _identity
    from backend_nautilus.live.warm_startup import prepare_warm_state
    out = tmp_path / 'state'
    bootstrap(days, out, '2026-03-10', warmup_days=1)
    _, manifest = load_latest(out, _identity())
    now = int(pd.Timestamp('2026-03-12T00:00:01Z' if extended else '2026-03-11T00:00:01Z').timestamp() * 1000)
    def unexpected(_):
        pytest.fail('REST must not be called')
    prepared = prepare_warm_state(out, days, now, unexpected, max_lag_ms=32000)
    if extended:
        frame = pd.read_parquet(days / 'btcusdt/aggTrades/2026-03-11.parquet')
        assert prepared.context.last_trade_id == int(frame.agg_trade_id.iloc[-1])
        assert prepared.replayed_count == len(frame)
    else:
        assert prepared.context.last_trade_id == manifest['last_trade_id']
        assert prepared.replayed_count == 0
    assert prepared.blob


def test_rest_fetch_without_requests(monkeypatch):
    import io
    import sys
    import urllib.request
    from urllib.parse import urlparse, parse_qs
    from backend_nautilus.live.warm_startup import binance_rest_fetch

    monkeypatch.setitem(sys.modules, 'requests', None)
    calls = []
    def urlopen(request, timeout):
        calls.append((request, timeout))
        return io.BytesIO(b'[{"a":12,"p":"50000.5","q":"0.2","T":123,"m":true,"f":101,"l":103}]')
    monkeypatch.setattr(urllib.request, 'urlopen', urlopen)
    assert binance_rest_fetch(12, 'https://example.test/') == [
        dict(agg_trade_id=12, price=50000.5, quantity=.2, timestamp=123, is_buyer_maker=True,
             first_trade_id=101, last_trade_id=103)]
    request, timeout = calls[0]
    assert timeout == 30
    assert urlparse(request.full_url).path == '/fapi/v1/aggTrades'
    assert parse_qs(urlparse(request.full_url).query) == {'symbol': ['BTCUSDT'], 'fromId': ['12'], 'limit': ['1000']}
    assert request.get_header('User-agent')


def test_rest_fetch_propagates_http_errors(monkeypatch):
    import urllib.error
    import urllib.request
    from backend_nautilus.live.warm_startup import binance_rest_fetch
    def urlopen(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 429, 'rate limited', {}, None)
    monkeypatch.setattr(urllib.request, 'urlopen', urlopen)
    with pytest.raises(urllib.error.HTTPError) as error:
        binance_rest_fetch(12, 'https://example.test')
    assert error.value.code == 429


def test_utc_today_is_partial_rest_day(days, tmp_path, monkeypatch, caplog):
    from datetime import datetime, timezone
    from backend_nautilus.live import warm_checkpoint, warm_startup
    monkeypatch.setenv('RTB_INDICATOR_NODE_ENGINE', 'python')
    state = tmp_path / 'state'
    warm_checkpoint.bootstrap(days, state, '2026-03-11', warmup_days=1)
    _, manifest = warm_checkpoint.load_latest(state, warm_checkpoint._identity())
    now = int(datetime(2026, 3, 12, 22, 55, tzinfo=timezone.utc).timestamp() * 1000)
    class LocalOffsetDatetime(datetime):
        @classmethod
        def fromtimestamp(cls, timestamp, tz=None):
            assert tz is timezone.utc
            return datetime.fromtimestamp(timestamp, tz=tz)
    monkeypatch.setattr(warm_startup, 'datetime', LocalOffsetDatetime)
    calls = []
    def fetch(first):
        calls.append(first)
        return [dict(agg_trade_id=first, timestamp=now, price=50000., quantity=.01, is_buyer_maker=False)]
    result = warm_startup.prepare_warm_state(state, days, now, fetch, max_lag_ms=0)
    assert calls == [manifest['last_trade_id'] + 1]
    assert result.context.last_trade_id == calls[0]
    assert 'catching up entire checkpoint gap' not in caplog.text


def test_rest_pacing(days, tmp_path, monkeypatch):
    monkeypatch.setenv('RTB_INDICATOR_NODE_ENGINE', 'python')
    from backend_nautilus.live.warm_checkpoint import bootstrap
    import backend_nautilus.live.warm_startup as startup
    out = tmp_path / 'state'
    bootstrap(days, out, '2026-03-11', warmup_days=1)
    partial = _partial_trades(days)
    clock = [0.0]
    calls = []
    def sleep(seconds):
        clock[0] += seconds
    monkeypatch.setattr(startup.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(startup.time, 'sleep', sleep)
    def fetch(first):
        calls.append(clock[0])
        row = partial.iloc[len(calls) - 1]
        assert first == int(row.agg_trade_id)
        return [row.to_dict()]
    now = int(partial.timestamp.iloc[1])
    startup.prepare_warm_state(out, days, now, fetch, max_lag_ms=0)
    assert len(calls) == 2
    assert calls[1] - calls[0] >= 1.01


def test_prepare_rejects_missing_day(days, tmp_path, monkeypatch):
    monkeypatch.setenv('RTB_INDICATOR_NODE_ENGINE', 'python')
    from backend_nautilus.live.warm_checkpoint import bootstrap
    from backend_nautilus.live.warm_startup import prepare_warm_state
    out = tmp_path / 'state'
    bootstrap(days, out, '2026-03-10', warmup_days=1)
    now = int(pd.Timestamp('2026-03-13T00:00:00Z').timestamp() * 1000)
    with pytest.raises((FileNotFoundError, ValueError)):
        prepare_warm_state(out, days, now, lambda _: [])


def test_prepare_rejects_rest_gap(days, tmp_path, monkeypatch):
    monkeypatch.setenv('RTB_INDICATOR_NODE_ENGINE', 'python')
    from backend_nautilus.live.warm_checkpoint import bootstrap
    from backend_nautilus.live.warm_startup import prepare_warm_state
    out = tmp_path / 'state'
    bootstrap(days, out, '2026-03-10', warmup_days=1)
    now = int(pd.Timestamp('2026-03-11T00:00:10Z').timestamp() * 1000)
    def fetch(first):
        return [dict(agg_trade_id=first + 1, timestamp=now, price=1., quantity=1., is_buyer_maker=False)]
    with pytest.raises(ValueError, match='id'):
        prepare_warm_state(out, days, now, fetch)


@pytest.mark.parametrize('gap', [False, True])
def test_missing_day_and_today_use_tape_before_rest(days, tmp_path, monkeypatch, gap):
    from pathlib import Path
    from backend_nautilus.live import warm_checkpoint, warm_startup
    from backend_nautilus.live.tape_recorder import TapeRecorder
    monkeypatch.setenv('RTB_INDICATOR_NODE_ENGINE', 'python')
    state = tmp_path / 'state'
    warm_checkpoint.bootstrap(days, state, '2026-03-10', warmup_days=1)
    closed = pd.read_parquet(days / 'btcusdt/aggTrades/2026-03-11.parquet')
    today = _partial_trades(days)
    tape = TapeRecorder(days / 'btcusdt/aggTrades_tape', flush_rows=1000)
    for row in closed.to_dict('records'):
        tape.record(row)
    for row in today.iloc[:5 if gap else 10].to_dict('records'):
        tape.record(row)
    if gap:
        tape.record(today.iloc[6].to_dict())
    tape.stop()
    target = days / 'btcusdt/aggTrades/2026-03-11.parquet'
    exists = Path.exists
    monkeypatch.setattr(Path, 'exists', lambda self: False if self == target else exists(self))
    calls = []
    def fetch(first):
        calls.append(first)
        return today[today.agg_trade_id >= first].to_dict('records')
    now = int(today.timestamp.iloc[-1])
    result = warm_startup.prepare_warm_state(state, days, now, fetch, max_lag_ms=0)
    assert calls == [int(today.agg_trade_id.iloc[5 if gap else 10])]
    assert result.context.last_trade_id == int(today.agg_trade_id.iloc[-1])
    assert result.replayed_count == len(closed) + len(today)


def test_rest_bound_starts_after_long_tape_prefix(days, tmp_path, monkeypatch):
    from pathlib import Path
    from backend_nautilus.live import warm_checkpoint, warm_startup
    from backend_nautilus.live.tape_recorder import TapeRecorder
    monkeypatch.setenv('RTB_INDICATOR_NODE_ENGINE', 'python')
    state = tmp_path / 'state'
    warm_checkpoint.bootstrap(days, state, '2026-03-10', warmup_days=1)
    closed = pd.read_parquet(days / 'btcusdt/aggTrades/2026-03-11.parquet')
    tape = TapeRecorder(days / 'btcusdt/aggTrades_tape')
    for item in closed.to_dict('records'):
        tape.record(item)
    tape.stop()
    target = days / 'btcusdt/aggTrades/2026-03-11.parquet'
    exists = Path.exists
    monkeypatch.setattr(Path, 'exists', lambda self: False if self == target else exists(self))
    now = int(pd.Timestamp('2026-03-12T12:30:00Z').timestamp() * 1000)
    calls = []
    def fetch(first):
        calls.append(first)
        return [dict(agg_trade_id=first, timestamp=now, price=50000., quantity=.01, is_buyer_maker=False)]
    result = warm_startup.prepare_warm_state(state, days, now, fetch, max_lag_ms=0)
    assert calls == [int(closed.agg_trade_id.iloc[-1]) + 1]
    assert result.context.last_trade_id == calls[0]


def test_inconsistent_tape_timestamp_falls_back_to_rest(days, tmp_path, monkeypatch):
    from backend_nautilus.live import warm_checkpoint, warm_startup
    from backend_nautilus.live.tape_recorder import TapeRecorder
    monkeypatch.setenv('RTB_INDICATOR_NODE_ENGINE', 'python')
    state = tmp_path / 'state'
    warm_checkpoint.bootstrap(days, state, '2026-03-11', warmup_days=1)
    partial = _partial_trades(days)
    tape = TapeRecorder(days / 'btcusdt/aggTrades_tape')
    for item in partial.iloc[:5].to_dict('records'):
        tape.record(item)
    tape.stop()
    original = TapeRecorder.read_contiguous
    def corrupt(self, day, first):
        frame = original(self, day, first)
        if len(frame) >= 3:
            frame.loc[2, 'timestamp'] -= 86400000
        return frame
    monkeypatch.setattr(TapeRecorder, 'read_contiguous', corrupt)
    calls = []
    def fetch(first):
        calls.append(first)
        return partial[partial.agg_trade_id >= first].to_dict('records')
    prepared = warm_startup.prepare_warm_state(state, days, int(partial.timestamp.iloc[-1]), fetch, max_lag_ms=0)
    assert calls == [int(partial.agg_trade_id.iloc[2])]
    assert prepared.context.last_trade_id == int(partial.agg_trade_id.iloc[-1])


def test_warm_start_refuses_unprotected_boundary():
    from backend_nautilus.live.warm_startup import require_safe_live_boundary
    with pytest.raises(RuntimeError, match='live.*boundary'):
        require_safe_live_boundary()


def test_launcher_cold_and_warm_options():
    from scripts.run_indicator_node import make_parser
    parser = make_parser()
    args = parser.parse_args([])
    assert args.warm_state_dir == 'data/indicator_node_state'
    assert not args.cold_start
    assert parser.parse_args(['--cold-start']).cold_start


def test_launcher_passes_warm_and_cold_options(monkeypatch):
    import sys
    from scripts import run_indicator_node
    from backend_nautilus.live import indicator_node
    calls = []
    monkeypatch.setattr(indicator_node, 'run', lambda *args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setattr(sys, 'argv', ['run_indicator_node.py'])
    run_indicator_node.main()
    monkeypatch.setattr(sys, 'argv', ['run_indicator_node.py', '--cold-start'])
    run_indicator_node.main()
    assert calls == [(('BTCUSDT', 8002, 'INFO'), {'warm_state_dir': 'data/indicator_node_state', 'cold_start': False}),
                     (('BTCUSDT', 8002, 'INFO'), {'warm_state_dir': 'data/indicator_node_state', 'cold_start': True})]
