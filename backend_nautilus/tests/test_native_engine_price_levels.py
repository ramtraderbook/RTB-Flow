"""Price-level native writes must follow the Python oracle in order."""
from datetime import datetime, timezone
import pickle

from backend_nautilus.indicators.general.price_levels import PriceLevelTracker
from backend_nautilus.native.engine_native import IndicatorEngine
from backend_nautilus.indicators.native_engine_actor import _price_levels_seed, _price_levels_trade


def ms(text):
    return int(datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp() * 1000)


def test_trade_dispatch_phases_and_zero_partial_mutation():
    import pytest
    from backend_nautilus.indicators.errors import MissingSimTimeError

    class CountingEngine:
        def __init__(self):
            self.engine = IndicatorEngine()
            self.calls = []

        def __getattr__(self, name):
            method = getattr(self.engine, name)
            def call(*args):
                self.calls.append(name)
                return method(*args)
            return call

    native = CountingEngine()
    oracle = PriceLevelTracker()
    keys = native.engine.key_table()
    start = ms("2026-04-01")
    for stamp, price, count in [(start, 100.0, 2), (start + 250, 101.0, 1),
                                (start + 86_400_000, 99.0, 2)]:
        native.calls.clear()
        expected = list(oracle.update(price, float(stamp)).items())
        expected += list(oracle.get_breakout_indicators(float(stamp)).items())
        actual = _price_levels_trade(native, stamp * 1_000_000, price)
        assert [(keys[k], v) for k, v in actual] == expected
        assert len(native.calls) == count
    before = pickle.loads(native.engine.__getstate__())[2]
    with pytest.raises(MissingSimTimeError) as error:
        _price_levels_trade(native, 0, 123.0)
    with pytest.raises(MissingSimTimeError) as expected_error:
        oracle.update(123.0, 0.0)
    assert str(error.value) == str(expected_error.value)
    after = pickle.loads(native.engine.__getstate__())[2]
    assert after[:-1] == before[:-1]
    assert after[-1] == 123.0


def test_nan_price_taps_match_reference():
    stamp = 1785542400000
    daily = [{"timestamp": stamp - 86400000, "high": 100.0, "low": 90.0}]
    oracle = PriceLevelTracker()
    oracle.seed_from_daily_klines(daily)
    oracle.update(float("nan"), float(stamp))
    expected = oracle.get_breakout_indicators(float(stamp))
    engine = IndicatorEngine()
    _price_levels_seed(engine, daily)
    actual = {engine.key_table()[k]: v for k, v in _price_levels_trade(engine, stamp * 1_000_000, float("nan"))}
    for key in ("price_high_daily_tap", "price_low_daily_tap"):
        assert expected[key] is True
        assert actual[key] == expected[key]


def test_two_native_hosts_have_distinct_ids():
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    from backend_nautilus.registry.adapter import RegistryAdapter
    first = NativeEngineActor(registry=RegistryAdapter(), slot="ohlcv")
    second = NativeEngineActor(registry=RegistryAdapter(), slot="price_levels")
    assert str(first.id) == "NativeEngine-OHLCVActor"
    assert str(second.id) == "NativeEngine-PriceLevelsActor"


def test_checkpoint_rejects_restoring_a_different_native_slot():
    import pytest
    from backend_nautilus.backtest.state_checkpoint import CheckpointRefused, actor_names, capture_state, restore_state
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    from backend_nautilus.registry.adapter import RegistryAdapter

    registry = RegistryAdapter()
    snapper = type("Snapper", (), {})()
    source = NativeEngineActor(registry=registry, slot="price_levels")
    state = capture_state([source], registry, snapper)
    target = NativeEngineActor(registry=registry, slot="aggressive")
    with pytest.raises(CheckpointRefused):
        restore_state(state, [target], registry, snapper, expected_actor_names=actor_names([source]))


def test_shared_native_slots_and_selection(monkeypatch, tmp_path):
    from backend_nautilus.backtest.engine_runner import _make_ohlcv_actor, _make_price_levels_actor, _canonical_actor_name
    from backend_nautilus.registry.adapter import RegistryAdapter
    monkeypatch.setenv("RTB_NATIVE_ENGINE", "ohlcv,price_levels")
    registry = RegistryAdapter()
    ohlcv = _make_ohlcv_actor(registry, tmp_path)
    levels = _make_price_levels_actor(registry, tmp_path, 0, engine=ohlcv._engine)
    assert ohlcv._engine is levels._engine
    assert _canonical_actor_name(ohlcv) == "OHLCVActor"
    assert _canonical_actor_name(levels) == "PriceLevelsActor"
    restored = pickle.loads(pickle.dumps([ohlcv._engine, levels._engine]))
    assert restored[0] is restored[1]
    assert restored[0].key_table() == ohlcv._keys


def test_selection_cache_identity_is_order_independent(monkeypatch):
    from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus
    monkeypatch.setenv("RTB_NATIVE_ENGINE", "ohlcv,price_levels")
    combined = _compute_hash_for_backend_nautilus()
    monkeypatch.setenv("RTB_NATIVE_ENGINE", "price_levels,ohlcv")
    assert _compute_hash_for_backend_nautilus() == combined
    monkeypatch.setenv("RTB_NATIVE_ENGINE", "ohlcv")
    assert _compute_hash_for_backend_nautilus() != combined
    monkeypatch.setenv("RTB_NATIVE_ENGINE", "price_levels")
    assert _compute_hash_for_backend_nautilus() != combined


def test_price_level_trade_bar_seed_rollover_and_checkpoint():
    oracle = PriceLevelTracker()
    native = IndicatorEngine()
    keys = native.key_table()
    klines = [{"timestamp": ms("2026-03-30"), "high": 110.0, "low": 90.0},
              {"timestamp": ms("2026-03-31"), "high": 111.0, "low": 89.0}]
    oracle.seed_from_daily_klines(klines)
    _price_levels_seed(native, klines)
    last = -250
    for n, (stamp, price) in enumerate([
        (ms("2026-04-01"), 100.0), (ms("2026-04-01") + 249, 112.0),
        (ms("2026-04-01") + 250, 111.0), (ms("2026-04-01") + 86_399_999, 100.0),
        (ms("2026-04-02"), 88.0), (ms("2026-04-05") + 86_399_999, 99.0),
        (ms("2026-04-06"), 100.0), (ms("2026-05-01"), 101.0),
        (ms("2026-07-01"), 95.0), (ms("2027-01-01"), 96.0),
    ]):
        expected = list(oracle.update(price, float(stamp)).items())
        if stamp - last >= 250:
            last = stamp
            expected += list(oracle.get_breakout_indicators(float(stamp)).items())
        assert [(keys[k], v) for k, v in _price_levels_trade(native, stamp * 1_000_000, price)] == expected
        if n == 1:
            stamp += 1
            first = oracle.on_bar_close("5m", 113.0, 113.0, 112.0, float(stamp))
            all_values = oracle.get_breakout_indicators(float(stamp))
            expected_bar = list(first.items()) + list(all_values.items())
            writes, snapshot = native.price_levels_on_bar("5m", stamp * 1_000_000, 113.0, 113.0, 112.0)
            assert [(keys[k], v) for k, v in writes] == expected_bar
            assert snapshot == {**first, **all_values}
            last = stamp
            native = pickle.loads(pickle.dumps(native))


def test_seeded_random_stream_matches_ordered_python_writes():
    import random
    randomizer = random.Random(23)
    oracle = PriceLevelTracker()
    native = IndicatorEngine()
    keys = native.key_table()
    start = ms("2025-12-01")
    klines = [{"timestamp": start + day * 86_400_000, "high": 110.0 + day % 7,
               "low": 90.0 - day % 5} for day in range(32)]
    oracle.seed_from_daily_klines(klines)
    _price_levels_seed(native, klines)
    last = -250
    stamp = start + 32 * 86_400_000
    for i in range(500):
        stamp += randomizer.choice([1, 249, 250, 300_000, 86_400_000])
        price = 90.0 + randomizer.randrange(3000) / 100.0
        expected = list(oracle.update(price, float(stamp)).items())
        if stamp - last >= 250:
            expected += list(oracle.get_breakout_indicators(float(stamp)).items())
            last = stamp
        actual = _price_levels_trade(native, stamp * 1_000_000, price)
        assert [(keys[k], v) for k, v in actual] == expected
        if i % 23 == 0:
            tf = ("5m", "15m", "1h")[i % 3]
            confirmed = oracle.on_bar_close(tf, price, price, price, float(stamp))
            indicators = oracle.get_breakout_indicators(float(stamp))
            writes, snapshot = native.price_levels_on_bar(tf, stamp * 1_000_000, price, price, price)
            assert [(keys[k], v) for k, v in writes] == list(confirmed.items()) + list(indicators.items())
            assert snapshot == {**confirmed, **indicators}
            last = stamp
        if i == 250:
            native = pickle.loads(pickle.dumps(native))


def test_breakouts_tap_cooldown_and_empty_seed_preserve_state():
    oracle = PriceLevelTracker()
    native = IndicatorEngine()
    keys = native.key_table()
    last = -250
    start = ms("2026-03-01")
    actions = [("tick", start, 100.0), ("tick", start + 86_400_000, 110.0),
               ("tick", start + 172_800_000, 110.0),
               ("tick", start + 172_800_250, 111.0),
               ("bar", start + 172_800_300, 112.0),
               ("tick", start + 172_800_550, 109.0),
               ("bar", start + 172_800_600, 109.0),
               ("bar", start + 172_800_700, 109.0),
               ("tick", start + 173_101_000, 110.0)]
    for i, (kind, stamp, price) in enumerate(actions):
        if i == 3:
            oracle.seed_from_daily_klines([])
            _price_levels_seed(native, [])
        if kind == "tick":
            expected = list(oracle.update(price, float(stamp)).items())
            if stamp - last >= 250:
                expected += list(oracle.get_breakout_indicators(float(stamp)).items())
                last = stamp
            actual = _price_levels_trade(native, stamp * 1_000_000, price)
        else:
            confirmed = oracle.on_bar_close("5m", price, price, price, float(stamp))
            all_values = oracle.get_breakout_indicators(float(stamp))
            expected = list(confirmed.items()) + list(all_values.items())
            actual, snapshot = native.price_levels_on_bar("5m", stamp * 1_000_000, price, price, price)
            assert snapshot == {**confirmed, **all_values}
            last = stamp
        assert [(keys[k], v) for k, v in actual] == expected
