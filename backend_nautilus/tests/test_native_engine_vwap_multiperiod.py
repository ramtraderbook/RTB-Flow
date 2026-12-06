"""Ordered multiperiod VWAP parity at UTC boundaries and checkpoint."""
from datetime import datetime, timezone
import pickle

from backend_nautilus.indicators.general.vwap_multiperiod import MultiPeriodVWAPCalculator
from backend_nautilus.native.engine_native import IndicatorEngine


def ns(value):
    return int(datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp() * 1_000_000_000)


def test_fresh_vwap_requires_sim_time_and_publishes_at_one_ms():
    import pytest
    from backend_nautilus.indicators.errors import MissingSimTimeError

    for timestamp in (0, 999_999):
        engine = IndicatorEngine()
        engine.seed_vwap_multiperiod(1, [], [])
        with pytest.raises(MissingSimTimeError):
            engine.vwap_multiperiod_on_trade(timestamp, 100.0, 1.0)
    engine = IndicatorEngine()
    engine.seed_vwap_multiperiod(1, [], [])
    assert len(engine.vwap_multiperiod_on_trade(1_000_000, 100.0, 1.0)) == 60


def test_vwap_zero_timestamp_after_trade_matches_actor(monkeypatch, tmp_path):
    import pytest
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.identifiers import InstrumentId, TradeId
    from nautilus_trader.model.objects import Price, Quantity
    from backend_nautilus.indicators.errors import MissingSimTimeError
    import backend_nautilus.indicators.general.vwap_multiperiod_actor as module
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    monkeypatch.setattr(module, "aggregate_klines_1h", lambda *a, **k: [])
    monkeypatch.setattr(module, "aggregate_klines_1d", lambda *a, **k: [])
    class Registry:
        def __init__(self): self.writes = []
        def set(self, key, value): self.writes.append((key, value))
    def tick(stamp, price):
        return TradeTick(instrument_id=InstrumentId.from_str("BTCUSDT-PERP.BINANCE"),
                         price=Price.from_str(str(price)), size=Quantity.from_str("1.0"),
                         aggressor_side=AggressorSide.BUYER, trade_id=TradeId("1"),
                         ts_event=stamp, ts_init=stamp)
    for stamp in (0, 999_999):
        left, right = Registry(), Registry()
        oracle = module.VwapMultiperiodActor(left, data_dir=tmp_path, replay_start_ms=1)
        native = NativeEngineActor(right, data_dir=tmp_path, replay_start_ms=1, slot="vwap_multiperiod")
        oracle._seed()
        native._engine.seed_vwap_multiperiod(1, [], [])
        for actor in (oracle, native):
            with pytest.raises(MissingSimTimeError):
                actor.on_trade_tick(tick(stamp, 100))
        assert left.writes == right.writes == []
        for event in (tick(1_000_000_000, 100), tick(stamp, 102), tick(1_250_000_000, 101)):
            left.writes.clear(); right.writes.clear()
            oracle.on_trade_tick(event)
            native.on_trade_tick(event)
            assert left.writes == right.writes


def test_vwap_reseed_preserves_publication_throttle(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from nautilus_trader.model.enums import AggressorSide
    import backend_nautilus.indicators.general.vwap_multiperiod_actor as module

    monkeypatch.setattr(module, "aggregate_klines_1h", lambda *a, **k: [])
    monkeypatch.setattr(module, "aggregate_klines_1d", lambda *a, **k: [])
    class Registry:
        def __init__(self): self.writes = []
        def set(self, key, value): self.writes.append((key, value))
    registry = Registry()
    oracle = module.VwapMultiperiodActor(registry, data_dir=tmp_path, replay_start_ms=1)
    engine = IndicatorEngine()
    oracle._seed()
    engine.seed_vwap_multiperiod(1, [], [])
    for ms in (1, 2, 251):
        if ms == 2:
            oracle._seed()
            engine.seed_vwap_multiperiod(1, [], [])
        registry.writes.clear()
        oracle.on_trade_tick(SimpleNamespace(ts_event=ms * 1_000_000, price=100.0, size=1.0, aggressor_side=AggressorSide.BUYER))
        writes = engine.vwap_multiperiod_on_trade(ms * 1_000_000, 100.0, 1.0)
        assert [(engine.key_table()[key], value) for key, value in writes] == registry.writes
        assert len(writes) == (0 if ms == 2 else 60)


def test_vwap_nan_stretch_matches_reference():
    from backend_nautilus.indicators.general.vwap_multiperiod import _stretch
    anchor = ns("2026-03-30T12:00:00") // 1_000_000
    daily = [{"timestamp": anchor - 86400000 * i, "high": p, "low": p, "close": p, "volume": 1.0} for i, p in ((1, 90.0), (2, 110.0))]
    engine = IndicatorEngine()
    engine.seed_vwap_multiperiod(anchor, [], daily)
    values = {engine.key_table()[k]: v for k, v in engine.vwap_multiperiod_on_trade(anchor * 1_000_000, float("nan"), 1.0)}
    assert values["vwap_semiannual_stretch"] == _stretch(float("nan"), 100.0, 10.0)


def test_vwap_daily_statistics_recomputed_only_at_daily_close(monkeypatch):
    import builtins

    anchor = ns("2026-12-30T12:00:00") // 1_000_000
    original_pow = builtins.pow
    calls = []
    def count_pow(base, exponent):
        calls.append((base, exponent))
        return original_pow(base, exponent)
    monkeypatch.setattr(builtins, "pow", count_pow)
    for days in (2, 180, 364):
        daily = [{"timestamp": anchor - 86400000 * i, "high": 90.0 + i % 2 * 20, "low": 90.0 + i % 2 * 20, "close": 90.0 + i % 2 * 20, "volume": 1.0} for i in range(1, days + 1)]
        engine = IndicatorEngine()
        engine.seed_vwap_multiperiod(anchor, [], daily)
        calls.clear()
        for i in range(100):
            engine.vwap_multiperiod_on_trade((anchor + i * 250) * 1_000_000, 100.0, 0.0)
        assert calls == []
        for day in (1, 2):
            calls.clear()
            engine.vwap_multiperiod_on_bar((anchor + day * 86400000) * 1_000_000, 101.0, 99.0, 100.0, 1.0)
            assert len(calls) == 2



def test_vwap_actor_selection_and_cache_identity(monkeypatch, tmp_path):
    from backend_nautilus.backtest.engine_runner import _make_vwap_multiperiod_actor, _canonical_actor_name
    from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus
    from backend_nautilus.registry.adapter import RegistryAdapter

    monkeypatch.delenv("RTB_NATIVE_ENGINE", raising=False)
    off = _make_vwap_multiperiod_actor(RegistryAdapter(), tmp_path, 0)
    off_hash = _compute_hash_for_backend_nautilus()
    assert type(off).__name__ == "VwapMultiperiodActor"
    monkeypatch.setenv("RTB_NATIVE_ENGINE", "vwap_multiperiod")
    native = _make_vwap_multiperiod_actor(RegistryAdapter(), tmp_path, 0)
    assert type(native).__name__ == "NativeEngineActor"
    assert _canonical_actor_name(native) == "VwapMultiperiodActor"
    assert _compute_hash_for_backend_nautilus() != off_hash


def test_native_pow_matches_python_randomized():
    import random

    rng = random.Random(20261202)
    engine = IndicatorEngine()
    for _ in range(100_000):
        value = rng.uniform(0.001, 200_000.0)
        for exponent in (0.5, 2.0):
            assert engine.vwap_multiperiod_python_pow(value, exponent).hex() == (value ** exponent).hex()


def test_native_weighted_variance_steps_match_python():
    engine = IndicatorEngine()
    mu = m2 = weight = 0.0
    for price, qty in [(100.005, 0.1), (100.015, 0.2), (99.999, 0.05), (100000.0, 0.0)]:
        expected = MultiPeriodVWAPCalculator._west_step(mu, m2, weight, price, qty)
        actual = engine.vwap_multiperiod_west_step(mu, m2, weight, price, qty)
        assert tuple(x.hex() for x in actual) == tuple(x.hex() for x in expected)
        mu, m2 = expected
        weight += qty


def test_seeded_hourly_and_daily_inputs_match_actor(monkeypatch, tmp_path):
    import backend_nautilus.indicators.general.vwap_multiperiod_actor as actor_module
    from backend_nautilus.registry.adapter import RegistryAdapter

    anchor = ns("2026-03-30T12:00:00") // 1_000_000
    hourly = [
        {"timestamp": anchor - 7_200_000, "high": 110.0, "low": 98.0, "close": 100.0, "volume": 3.0},
        {"timestamp": anchor - 3_600_000, "high": 105.0, "low": 95.0, "close": 102.0, "volume": 2.0},
    ]
    daily = [
        {"timestamp": ns("2026-03-28T00:00:00") // 1_000_000, "high": 115.0, "low": 90.0, "close": 101.0, "volume": 20.0},
        {"timestamp": ns("2026-03-29T00:00:00") // 1_000_000, "high": 112.0, "low": 92.0, "close": 104.0, "volume": 15.0},
    ]
    monkeypatch.setattr(actor_module, "aggregate_klines_1h", lambda *a, **k: hourly)
    monkeypatch.setattr(actor_module, "aggregate_klines_1d", lambda *a, **k: daily)
    actor = actor_module.VwapMultiperiodActor(registry=RegistryAdapter(), data_dir=tmp_path, replay_start_ms=anchor)
    actor._seed()
    engine = IndicatorEngine()
    engine.seed_vwap_multiperiod(anchor, hourly, daily)
    actor._calc.update_with_trade(103.0, 0.25, anchor)
    expected = list(actor._calc.get_indicators().items())
    keys = engine.key_table()
    assert [(keys[k], v) for k, v in engine.vwap_multiperiod_on_trade(anchor * 1_000_000, 103.0, 0.25)] == expected


def test_daily_band_tap_uses_unrounded_level():
    from collections import deque

    # Find a two-kline distribution where binary rounding changes the
    # inclusive $5 tap decision at the upper one-SD band.
    case = None
    for n in range(1, 1000):
        a, b = 100.0, 100.0 + n / 100.0
        vwap, sd = MultiPeriodVWAPCalculator._calc_deque_with_sd(deque([
            {"tp": a, "volume": 1.0}, {"tp": b, "volume": 1.0},
        ]))
        if not sd:
            continue
        raw = vwap + sd
        published = round(raw, 2)
        for price in (raw + 5.0, published + 5.0):
            if (abs(price - raw) <= 5.0) != (abs(price - published) <= 5.0):
                case = (a, b, price)
                break
        if case:
            break
    assert case is not None
    a, b, price = case
    anchor = ns("2026-03-30T12:00:00")
    daily = [{"timestamp": ns(f"2026-03-{day}T00:00:00") // 1_000_000,
              "high": value, "low": value, "close": value, "volume": 1.0}
             for day, value in [(28, a), (29, b)]]
    engine = IndicatorEngine()
    engine.seed_vwap_multiperiod(anchor // 1_000_000, [], daily)
    oracle = MultiPeriodVWAPCalculator()
    oracle._klines_semiannual.extend({"tp": k["close"], "volume": 1.0, "tp_sq_v": k["close"] ** 2} for k in daily)
    oracle._klines_annual.extend(oracle._klines_semiannual)
    oracle._semiannual_period = (2026, 1)
    oracle._annual_period = 2026
    oracle.vwap_semiannual, oracle._sd_semiannual = oracle._calc_deque_with_sd(oracle._klines_semiannual)
    oracle.vwap_annual, oracle._sd_annual = oracle._calc_deque_with_sd(oracle._klines_annual)
    oracle.update_with_trade(price, 0.1, anchor // 1_000_000)
    engine.vwap_multiperiod_on_trade(anchor, price, 0.1)
    stamp = ns("2026-03-31T00:00:00")
    oracle.on_daily_close({"high": a, "low": a, "close": a, "volume": 0.0}, stamp // 1_000_000)
    writes = engine.vwap_multiperiod_on_bar(stamp, a, a, a, 0.0)
    actual = dict((engine.key_table()[key], value) for key, value in writes)
    assert actual["vwap_semiannual_1sd_upper_tap"] == oracle.get_indicators()["vwap_semiannual_1sd_upper_tap"]
    assert actual["vwap_annual_1sd_upper_tap"] == oracle.get_indicators()["vwap_annual_1sd_upper_tap"]


def test_vwap_multiperiod_checkpoint_continues_ordered_writes():
    engine = IndicatorEngine()
    stamp = ns("2026-03-30T12:00:00")
    engine.seed_vwap_multiperiod(stamp // 1_000_000, [], [])
    engine.vwap_multiperiod_on_trade(stamp, 100.0, 0.3)
    state = engine.__getstate__()
    assert isinstance(state, bytes)
    restored = IndicatorEngine()
    restored.__setstate__(state)
    assert restored.vwap_multiperiod_on_trade(stamp + 250_000_000, 102.0, 0.2) == engine.vwap_multiperiod_on_trade(stamp + 250_000_000, 102.0, 0.2)


def test_vwap_multiperiod_boundaries_daily_bars_and_checkpoint():
    engine = IndicatorEngine()
    oracle = MultiPeriodVWAPCalculator()
    keys = engine.key_table()
    anchor = ns("2026-03-30T00:00:00")
    dt = datetime.fromtimestamp(anchor / 1e9, tz=timezone.utc)
    oracle._reset_weekly(dt)
    oracle._reset_monthly(dt)
    engine.seed_vwap_multiperiod(anchor // 1_000_000, [], [])
    last = -250
    events = [
        ("tick", ns("2026-03-30T23:59:59") + 999_000_000, 100.0, 0.1),
        ("tick", ns("2026-03-31T00:00:00"), 101.0, 0.2),
        ("bar", ns("2026-04-01T00:00:00"), 103.0, 0.3),
        ("tick", ns("2026-04-01T00:00:00") + 249_000_000, 102.0, 0.1),
        ("tick", ns("2026-04-01T00:00:00") + 250_000_000, 102.5, 0.2),
        ("tick", ns("2026-04-06T00:00:00"), 100.0, 0.3),
        ("bar", ns("2026-07-01T00:00:00"), 104.0, 0.4),
        ("bar", ns("2027-01-01T00:00:00"), 105.0, 0.5),
    ]
    for i, (kind, stamp, price, qty) in enumerate(events):
        ms = stamp // 1_000_000
        if kind == "tick":
            oracle.update_with_trade(price, qty, ms)
            expected = []
            if ms - last >= 250:
                expected = list(oracle.get_indicators().items())
                last = ms
            writes = engine.vwap_multiperiod_on_trade(stamp, price, qty)
        else:
            oracle.on_daily_close({"high": price + 1, "low": price - 1, "close": price, "volume": qty}, ms)
            expected = list(oracle.get_indicators().items())
            writes = engine.vwap_multiperiod_on_bar(stamp, price + 1, price - 1, price, qty)
            last = ms
        assert [(keys[k], v) for k, v in writes] == expected
        if i == 3:
            engine = pickle.loads(pickle.dumps(engine))


def test_regression_vwap_pow_rounding_boundary():
    anchor = 1785542400000
    oracle = MultiPeriodVWAPCalculator()
    dt = datetime.fromtimestamp(anchor / 1000, tz=timezone.utc)
    oracle._reset_weekly(dt)
    oracle._reset_monthly(dt)
    engine = IndicatorEngine()
    engine.seed_vwap_multiperiod(anchor, [], [])
    for i, (price, qty) in enumerate([(99236.5, 0.001), (100763.5, 0.001), (100000.0, 0.798)]):
        ms = anchor + i * 1000
        oracle.update_with_trade(price, qty, ms)
        writes = engine.vwap_multiperiod_on_trade(ms * 1_000_000, price, qty)
    actual = {engine.key_table()[key]: value for key, value in writes}
    expected = oracle.get_indicators()
    for period in ("weekly", "monthly"):
        for band in ("1sd_upper", "1sd_lower", "2sd_upper", "2sd_lower"):
            key = f"vwap_{period}_{band}"
            assert actual[key] == expected[key], key


def test_regression_reseed_retains_daily_bars(monkeypatch, tmp_path):
    import backend_nautilus.indicators.general.vwap_multiperiod_actor as actor_module
    from backend_nautilus.registry.adapter import RegistryAdapter

    anchor = ns("2026-03-30T12:00:00") // 1_000_000
    daily = [{"timestamp": anchor - 86400000, "high": 90000.0, "low": 90000.0, "close": 90000.0, "volume": 1.0}]
    monkeypatch.setattr(actor_module, "aggregate_klines_1h", lambda *a, **k: [])
    monkeypatch.setattr(actor_module, "aggregate_klines_1d", lambda *a, **k: daily)
    actor = actor_module.VwapMultiperiodActor(registry=RegistryAdapter(), data_dir=tmp_path, replay_start_ms=anchor)
    engine = IndicatorEngine()
    actor._seed()
    engine.seed_vwap_multiperiod(anchor, [], daily)
    stamp = ns("2026-03-31T00:00:00")
    actor._calc.on_daily_close({"high": 93000.0, "low": 93000.0, "close": 93000.0, "volume": 1.0}, stamp // 1_000_000)
    engine.vwap_multiperiod_on_bar(stamp, 93000.0, 93000.0, 93000.0, 1.0)
    actor._seed()
    engine.seed_vwap_multiperiod(anchor, [], daily)
    actor._calc.update_with_trade(100000.0, 1.0, stamp // 1_000_000 + 1000)
    writes = engine.vwap_multiperiod_on_trade(stamp + 1_000_000_000, 100000.0, 1.0)
    actual = {engine.key_table()[key]: value for key, value in writes}
    assert actual["vwap_annual"] == actor._calc.get_indicators()["vwap_annual"]


def test_warmed_vwap_uses_prior_sim_time_for_zero_timestamp(tmp_path):
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.identifiers import InstrumentId, TradeId
    from nautilus_trader.model.objects import Price, Quantity
    from backend_nautilus.indicators.general.vwap_multiperiod_actor import VwapMultiperiodActor
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    class Recorder:
        def __init__(self):
            self.writes = []

        def set(self, key, value):
            self.writes.append((key, value))

    python, rust = Recorder(), Recorder()
    params = dict(data_dir=tmp_path, replay_start_ms=1)
    reference = VwapMultiperiodActor(python, **params)
    candidate = NativeEngineActor(rust, slot="vwap_multiperiod", **params)
    reference._seed()
    candidate._seed()
    for i, (t, p) in enumerate(((1_000_000, "100000.0"), (0, "102000.0"), (251_000_000, "100000.0")), 1):
        tick = TradeTick(
            InstrumentId.from_str("BTCUSDT-PERP.BINANCE"), Price.from_str(p),
            Quantity.from_str("0.010"), AggressorSide.BUYER, TradeId(str(i)), t, 251_000_000,
        )
        reference.on_trade_tick(tick)
        candidate.on_trade_tick(tick)
        assert rust.writes == python.writes
    assert len(python.writes) == 120
    assert dict(python.writes)["vwap_weekly"] == 100666.67
