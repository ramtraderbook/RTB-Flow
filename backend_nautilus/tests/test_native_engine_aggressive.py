"""Ordered aggressive indicator writes and snapshot parity at event boundaries."""
import pickle

from backend_nautilus.indicators.orderflow.aggressive import AggressiveOrderTracker
from backend_nautilus.native.engine_native import IndicatorEngine


def test_aggressive_slot_shares_engine_and_retains_identity(monkeypatch, tmp_path):
    from backend_nautilus.backtest.engine_runner import _make_ohlcv_actor, _make_aggressive_actor, _canonical_actor_name
    from backend_nautilus.registry.adapter import RegistryAdapter
    monkeypatch.setenv("RTB_NATIVE_ENGINE", "ohlcv,price_levels,aggressive")
    registry = RegistryAdapter()
    first = _make_ohlcv_actor(registry, tmp_path)
    aggressive = _make_aggressive_actor(registry, tmp_path, engine=first._engine)
    assert aggressive._engine is first._engine
    assert _canonical_actor_name(aggressive) == "AggressiveOrderTrackerActor"
    assert str(aggressive.id) == "NativeEngine-AggressiveOrderTrackerActor"
    from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus
    combined = _compute_hash_for_backend_nautilus()
    monkeypatch.setenv("RTB_NATIVE_ENGINE", "aggressive,ohlcv,price_levels")
    assert _compute_hash_for_backend_nautilus() == combined
    monkeypatch.setenv("RTB_NATIVE_ENGINE", "ohlcv,price_levels")
    assert _compute_hash_for_backend_nautilus() != combined


def test_aggressive_throttle_windows_bars_and_checkpoint():
    oracle = AggressiveOrderTracker()
    native = IndicatorEngine()
    keys = native.key_table()
    last_publish = -250
    start = 1_767_225_600_000_000_000
    events = [
        ("tick", start, 100.0, 0.009, False),
        ("tick", start + 249_000_000, 101.0, 0.1, False),
        ("tick", start + 250_000_000, 102.0, 0.01, True),
        ("bar", start + 300_000_000_000, "5m", 0, False),
        ("tick", start + 300_249_000_000, 99.0, 0.2, True),
        ("tick", start + 300_250_000_000, 99.0, 0.2, True),
        ("bar", start + 900_000_000_000, "15m", 0, False),
        ("bar", start + 3_600_000_000_000, "1h", 0, False),
    ]
    for index, (kind, ts, price, qty, maker) in enumerate(events):
        ts_s = ts / 1e9
        ts_ms = ts // 1_000_000
        if kind == "tick":
            oracle.add_trade({"timestamp": ts_ms, "price": price, "quantity": qty, "is_buyer_maker": maker})
            expected = []
            if ts_ms - last_publish >= 250:
                expected = list(oracle.get_all_indicators(now_ts_s=ts_s).items())
                last_publish = ts_ms
            writes = native.aggressive_on_trade(ts, price, qty, maker)
        else:
            indicators = oracle.get_all_indicators(now_ts_s=ts_s)
            oracle.snapshot_rolling_window(price, now_ts_s=ts_s)
            expected = list(indicators.items())
            writes, snapshot = native.aggressive_on_bar(price, ts)
            assert snapshot == indicators
            last_publish = ts_ms
        assert [(keys[k], value) for k, value in writes] == expected
        if index == 4:
            native = pickle.loads(pickle.dumps(native))


def test_recent_order_identity_and_checkpoint_behavior():
    native = IndicatorEngine()
    keys = native.key_table()
    start = 1_767_225_600_000_000_000
    first = dict((keys[k], v) for k, v in native.aggressive_on_trade(start, 100.0, 0.1, False))
    second = dict((keys[k], v) for k, v in native.aggressive_on_trade(start + 250_000_000, 100.0, 0.001, False))
    assert first["aggressive_recent_list"] is not second["aggressive_recent_list"]
    assert first["aggressive_recent_list"][0] is second["aggressive_recent_list"][0]
    restored = pickle.loads(pickle.dumps(native))
    after = dict((keys[k], v) for k, v in restored.aggressive_on_trade(start + 500_000_000, 101.0, 0.1, True))
    assert len(after["aggressive_recent_list"]) == 2
    assert after["aggressive_recent_list"][0] == first["aggressive_recent_list"][0]


def test_aggressive_bucket_eviction_and_float_running_sum():
    oracle = AggressiveOrderTracker()
    native = IndicatorEngine()
    keys = native.key_table()
    start = 1_767_225_600_000_000_000
    for i in range(5005):
        qty = 0.1 + (i % 7) * 0.001
        oracle.add_trade({"timestamp": start // 1_000_000, "price": 101.0, "quantity": qty, "is_buyer_maker": False})
        native.aggressive_on_trade(start, 101.0, qty, False)
    ts = start + 250_000_000
    oracle.add_trade({"timestamp": ts // 1_000_000, "price": 102.0, "quantity": 0.001, "is_buyer_maker": False})
    assert [(keys[k], v) for k, v in native.aggressive_on_trade(ts, 102.0, 0.001, False)] == list(oracle.get_all_indicators(now_ts_s=ts / 1e9).items())


def test_aggressive_burst_percentiles_and_snapshot_self_exclusion():
    oracle = AggressiveOrderTracker()
    native = IndicatorEngine()
    keys = native.key_table()
    start = 1_767_225_600_000_000_000
    last = -250
    for bar in range(7):
        for trade in range(6):
            ts = start + bar * 300_000_000_000 + trade * 250_000_000
            qty = 0.1 if trade < 5 else 0.01
            maker = bar % 2 == 1
            oracle.add_trade({"timestamp": ts // 1_000_000, "price": 100.0 + trade,
                              "quantity": qty, "is_buyer_maker": maker})
            expected = []
            if ts // 1_000_000 - last >= 250:
                expected = list(oracle.get_all_indicators(now_ts_s=ts / 1e9).items())
                last = ts // 1_000_000
            assert [(keys[k], v) for k, v in native.aggressive_on_trade(ts, 100.0 + trade, qty, maker)] == expected
        ts = start + (bar + 1) * 300_000_000_000
        expected_snapshot = oracle.get_all_indicators(now_ts_s=ts / 1e9)
        oracle.snapshot_rolling_window("5m", now_ts_s=ts / 1e9)
        writes, snapshot = native.aggressive_on_bar("5m", ts)
        assert snapshot == expected_snapshot
        assert [(keys[k], v) for k, v in writes] == list(expected_snapshot.items())
        last = ts // 1_000_000
