import importlib
from types import SimpleNamespace

import pytest
from nautilus_trader.model.data import Bar, BarType, TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TradeId
from nautilus_trader.model.objects import Price, Quantity

from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
from backend_nautilus.indicators.orderflow.aggtrade_extras_actor import (
    AggTradeOrderFlowExtrasActor,
)
from backend_nautilus.registry.adapter import RegistryAdapter


@pytest.mark.parametrize("start", [2**63 + 300_000, -(2**63) - 300_000])
def test_absorption_seed_large_integer_parity(start):
    from backend_nautilus.indicators.orderflow.absorption_actor import AbsorptionActor
    from backend_nautilus.native.engine_native import IndicatorEngine

    row = {"open_time_ms": start - 300_000, "volume": 2.0,
           "taker_buy_base_vol": 1.5, "open": 100.0, "close": 101.0}
    actor = AbsorptionActor(RegistryAdapter())
    engine = IndicatorEngine()
    expected = _outcome(lambda: actor.seed_history("5m", [row], start))
    actual = _outcome(lambda: engine.absorption_seed("5m", [row], start))
    assert actual == expected
    assert engine.absorption_state()["5m"] == actor._calc.get_all_indicators("5m")


@pytest.mark.parametrize("row_time,start", [(2**80, 0), (-(2**80), 0)])
def test_absorption_seed_row_integer_parity(row_time, start):
    from backend_nautilus.indicators.orderflow.absorption_actor import AbsorptionActor
    from backend_nautilus.native.engine_native import IndicatorEngine

    row = {"open_time_ms": row_time, "volume": 2.0,
           "taker_buy_base_vol": 1.5, "open": 100.0, "close": 101.0}
    actor, engine = AbsorptionActor(RegistryAdapter()), IndicatorEngine()
    expected = _outcome(lambda: actor.seed_history("5m", [row], start))
    actual = _outcome(lambda: engine.absorption_seed("5m", [row], start))
    assert actual == expected
    assert engine.absorption_state()["5m"] == actor._calc.get_all_indicators("5m")


@pytest.mark.parametrize("timestamp,start", [(2**80, 2**80 + 1), (-(2**80), -(2**80) + 1), (2**80, 0)])
def test_imbalance_seed_large_integer_parity(timestamp, start):
    from backend_nautilus.indicators.orderflow.imbalance_actor import ImbalanceActor
    from backend_nautilus.native.engine_native import IndicatorEngine

    row = {"timestamp": timestamp, "price": 100.0, "quantity": 1.0, "is_buyer_maker": False}
    actor, engine = ImbalanceActor(RegistryAdapter()), IndicatorEngine()
    expected = _outcome(lambda: actor.seed_from_aggtrades([row], replay_start_ms=start, timeframes=["5m"]))
    actual = _outcome(lambda: engine.imbalance_seed([row], start, ["5m"]))
    assert actual == expected
    assert engine.imbalance_state()["5m"] == actor._calc.get_all_indicators("5m")


@pytest.mark.parametrize("start", [2**63 + 1, -(2**63) - 1])
def test_vwap_multiperiod_host_seed_integer_parity(monkeypatch, tmp_path, start):
    import backend_nautilus.indicators.general.vwap_multiperiod_actor as source
    import backend_nautilus.indicators.native_engine_actor as host

    for module in (source, host):
        monkeypatch.setattr(module, "aggregate_klines_1h", lambda *_: [])
        monkeypatch.setattr(module, "aggregate_klines_1d", lambda *_: [])
    actor = source.VwapMultiperiodActor(RegistryAdapter(), data_dir=tmp_path, replay_start_ms=start)
    native = NativeEngineActor(RegistryAdapter(), data_dir=tmp_path, replay_start_ms=start, slot="vwap_multiperiod")
    assert _outcome(native._seed) == _outcome(actor._seed)


@pytest.mark.parametrize("start", [2**63 + 1, -(2**63) - 1])
def test_footprint_host_seed_integer_parity(monkeypatch, tmp_path, start):
    from backend_nautilus.indicators.orderflow.footprint_actor import FootprintActor
    monkeypatch.setattr(FootprintActor, "_seed_live_bars", lambda self: None)
    actor = FootprintActor(RegistryAdapter(), data_dir=tmp_path, replay_start_ms=start)
    native = NativeEngineActor(RegistryAdapter(), data_dir=tmp_path, replay_start_ms=start, slot="footprint")
    def seed_actor():
        if start > 0:
            actor._open_all_periods(start)
            actor._seed_live_bars()
    assert _outcome(native._seed_footprint) == _outcome(seed_actor)


@pytest.mark.parametrize("start", [2**63 + 1, -(2**63) - 1])
def test_sweep_host_start_integer_parity(tmp_path, start):
    from backend_nautilus.indicators.orderflow.sweep_actor import SweepActor
    actor = SweepActor(RegistryAdapter(), data_dir=tmp_path)
    native = NativeEngineActor(RegistryAdapter(), data_dir=tmp_path, replay_start_ms=start, slot="sweep")
    assert _outcome(native.on_start) == _outcome(actor.on_start)


def test_footprint_native_rejects_seed_beyond_i128():
    from backend_nautilus.native.engine_native import IndicatorEngine
    with pytest.raises(ValueError, match="^footprint seed timestamp exceeds i128$"):
        IndicatorEngine().footprint_seed(2**127)


@pytest.mark.parametrize("start", [2**127 - 1, 2**127])
def test_footprint_host_rejects_seed_beyond_i128(tmp_path, start):
    native = NativeEngineActor(RegistryAdapter(), data_dir=tmp_path,
                               replay_start_ms=start, slot="footprint")
    with pytest.raises(ValueError, match="^footprint seed timestamp exceeds i128$"):
        native._seed_footprint()


@pytest.mark.parametrize("slot", ["cvd", "delta"])
@pytest.mark.parametrize("event", [0, 2**64 - 1])
@pytest.mark.parametrize("bar_spec", ["5-MINUTE", "15-MINUTE", "1-HOUR", "4-HOUR", "1-DAY"])
def test_calendar_all_timeframe_boundaries(tmp_path, slot, event, bar_spec):
    module, name = SLOTS[slot]
    cls = getattr(importlib.import_module("backend_nautilus.indicators." + module), name)
    py_registry, native_registry = RegistryAdapter(), RegistryAdapter()
    actor = cls(py_registry, data_dir=tmp_path)
    native = NativeEngineActor(native_registry, data_dir=tmp_path, slot=slot)
    actor.publish_data = lambda *_: None
    native.publish_data = lambda *_: None
    bar_type = BarType.from_str(f"BTCUSDT-PERP.BINANCE-{bar_spec}-LAST-EXTERNAL")
    bar = Bar(bar_type, Price.from_str("100.00"), Price.from_str("101.00"),
              Price.from_str("99.00"), Price.from_str("100.00"),
              Quantity.from_str("0.004"), event, event)
    expected = _outcome(lambda: actor.on_bar(bar))
    assert _outcome(lambda: native.on_bar(bar)) == expected
    if expected is None:
        assert py_registry._store
    assert native_registry._store == py_registry._store


@pytest.mark.parametrize("slot", ["cvd", "delta"])
@pytest.mark.parametrize("event", [0, 1, 299_999_999_999])
def test_calendar_early_bar_window_start_parity(tmp_path, slot, event):
    module, name = SLOTS[slot]
    cls = getattr(importlib.import_module("backend_nautilus.indicators." + module), name)
    py_registry, native_registry = RegistryAdapter(), RegistryAdapter()
    actor = cls(py_registry, data_dir=tmp_path)
    native = NativeEngineActor(native_registry, data_dir=tmp_path, slot=slot)
    actor.publish_data = lambda *_: None
    native.publish_data = lambda *_: None
    bar_type = BarType.from_str("BTCUSDT-PERP.BINANCE-5-MINUTE-LAST-EXTERNAL")
    bar = Bar(bar_type, Price.from_str("100.00"), Price.from_str("101.00"),
              Price.from_str("99.00"), Price.from_str("100.00"),
              Quantity.from_str("0.004"), event, event)
    assert _outcome(lambda: native.on_bar(bar)) == _outcome(lambda: actor.on_bar(bar))
    assert native_registry._store == py_registry._store


def test_extras_accepts_uint64_init_when_event_fits_i64(tmp_path):
    tick = TradeTick(
        InstrumentId.from_str("BTCUSDT-PERP.BINANCE"),
        Price.from_str("95000.00"),
        Quantity.from_str("0.004"),
        AggressorSide.BUYER,
        TradeId("1"),
        2**63 - 1,
        2**63 + 6,
    )
    python_registry, native_registry = RegistryAdapter(), RegistryAdapter()
    AggTradeOrderFlowExtrasActor(python_registry).on_trade_tick(tick)
    NativeEngineActor(
        native_registry, data_dir=tmp_path, slot="extras"
    ).on_trade_tick(tick)
    assert native_registry._store == python_registry._store


SLOTS = {
    "ohlcv": ("general.ohlcv_actor", "OHLCVActor"),
    "price_levels": ("general.price_levels_actor", "PriceLevelsActor"),
    "aggressive": ("orderflow.aggressive_actor", "AggressiveOrderTrackerActor"),
    "vwap_multiperiod": ("general.vwap_multiperiod_actor", "VwapMultiperiodActor"),
    "volume_profile": ("general.volume_profile_actor", "VolumeProfileActor"),
    "bar_stats": ("general.bar_stats_actor", "BarStatsActor"),
    "footprint": ("orderflow.footprint_actor", "FootprintActor"),
    "sweep": ("orderflow.sweep_actor", "SweepActor"),
    "cvd": ("orderflow.cvd_actor", "CVDActor"),
    "delta": ("orderflow.delta_actor", "DeltaActor"),
    "changepoint": ("orderflow.changepoint_actor", "ChangepointActor"),
    "oi_signals": ("orderflow.oi_signals_actor", "OISignalsActor"),
    "imbalance": ("orderflow.imbalance_actor", "ImbalanceActor"),
    "absorption": ("orderflow.absorption_actor", "AbsorptionActor"),
    "extras": ("orderflow.aggtrade_extras_actor", "AggTradeOrderFlowExtrasActor"),
    "velocity": ("orderflow.trade_velocity_actor", "TradeVelocityActor"),
    "flow_ema": ("orderflow.flow_ema_actor", "FlowEmaActor"),
    "level_rejection": ("orderflow.level_rejection_actor", "LevelRejectionActor"),
    "trapped": ("orderflow.trapped_actor", "TrappedActor"),
    "flow_confluence": ("orderflow.flow_confluence_actor", "FlowConfluenceActor"),
    "vwap": ("general.vwap_actor", "VWAPActor"),
    "general_accumulators": ("general.general_accumulators_actor", "GeneralAccumulatorsActor"),
    "oi_tracker": ("general.oi_tracker_actor", "OITrackerActor"),
    "funding": ("general.funding_actor", "FundingActor"),
    "net_positions": ("general.net_positions_actor", "NetPositionsActor"),
    "liquidation": ("orderflow.liquidations_actor", "LiquidationActor"),
    "technical": ("technical.technical_actor", "TechnicalIndicatorsActor"),
}


def _outcome(call):
    try:
        call()
        return None
    except Exception as exc:
        return type(exc), str(exc)


@pytest.mark.parametrize("slot", sorted(SLOTS))
@pytest.mark.parametrize("event,init", [(0, 0), (2**63 - 1, 2**63 - 1),
                                       (2**63, 2**63), (2**64 - 1, 2**64 - 1),
                                       (2**63 - 1, 2**63 + 6)])
@pytest.mark.parametrize("kind", ["trade", "bar"])
def test_all_slots_uint64_parity(tmp_path, slot, event, init, kind):
    from backend_nautilus.backtest.actor_planner import SUPPORTED_NATIVE_SLOTS

    assert set(SLOTS) == SUPPORTED_NATIVE_SLOTS
    module, name = SLOTS[slot]
    cls = getattr(importlib.import_module("backend_nautilus.indicators." + module), name)
    instrument = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    py_registry, native_registry = RegistryAdapter(), RegistryAdapter()
    if slot == "flow_ema":
        py_actor = cls(py_registry, instrument)
    elif slot in ("velocity", "flow_confluence", "changepoint", "technical"):
        py_actor = cls(py_registry)
    else:
        py_actor = cls(py_registry, data_dir=tmp_path)
    native = NativeEngineActor(native_registry, data_dir=tmp_path, slot=slot)
    py_actor.publish_data = lambda *_: None
    native.publish_data = lambda *_: None
    if kind == "trade":
        item = TradeTick(instrument, Price.from_str("95000.00"), Quantity.from_str("0.004"),
                         AggressorSide.BUYER, TradeId("1"), event, init)
        method = "on_trade_tick"
    else:
        bar_type = BarType.from_str("BTCUSDT-PERP.BINANCE-5-MINUTE-LAST-EXTERNAL")
        item = Bar(bar_type, Price.from_str("95000.00"), Price.from_str("95001.00"),
                   Price.from_str("94999.00"), Price.from_str("95000.00"),
                   Quantity.from_str("0.004"), event, init)
        method = "on_bar"
    expected = _outcome(lambda: getattr(py_actor, method)(item))
    actual = _outcome(lambda: getattr(native, method)(item))
    assert actual == expected
    assert native_registry._store == py_registry._store


def test_imbalance_large_millisecond_timestamp_does_not_wrap():
    from backend_nautilus.indicators.orderflow.imbalance_actor import ImbalanceActor
    from backend_nautilus.native.engine_native import IndicatorEngine

    registry = RegistryAdapter()
    actor = ImbalanceActor(registry)
    ts_ms = 2**63
    native = IndicatorEngine()
    actual = {}
    for i in range(5):
        price = 95000.0 + 10 * i
        tick = SimpleNamespace(ts_event=(ts_ms + i * 1000) * 1_000_000, price=price,
                               size=0.004, aggressor_side=AggressorSide.BUYER, trade_id=str(i))
        actor.on_trade_tick(tick)
        actual.update(native.imbalance_on_trade(ts_ms + i * 1000, price, 0.004, False))
    assert registry._store
    assert actual == registry._store


@pytest.mark.parametrize("slot", ["cvd", "delta"])
def test_calendar_large_millisecond_timestamp_matches_python(slot):
    from backend_nautilus.native.engine_native import IndicatorEngine

    module, name = SLOTS[slot]
    cls = getattr(importlib.import_module("backend_nautilus.indicators." + module), name)
    actor = cls(RegistryAdapter())
    tick = SimpleNamespace(ts_event=2**63 * 1_000_000, price=95000.0, size=0.004,
                           aggressor_side=AggressorSide.BUYER, trade_id="1")
    native = IndicatorEngine()
    expected = _outcome(lambda: actor.on_trade_tick(tick))
    actual = _outcome(lambda: getattr(native, slot + "_on_trade")(2**63, 95000.0, 0.004, False))
    assert actual == expected


def test_vwap_large_millisecond_timestamp_matches_python():
    from backend_nautilus.indicators.general.vwap_actor import VWAPActor
    from backend_nautilus.native.engine_native import IndicatorEngine

    registry = RegistryAdapter()
    actor = VWAPActor(registry)
    ts_ms = 2**63
    tick = SimpleNamespace(ts_event=ts_ms * 1_000_000, price=95000.0, size=0.004,
                           aggressor_side=AggressorSide.BUYER)
    native = IndicatorEngine()
    expected = _outcome(lambda: actor.on_trade_tick(tick))
    actual = _outcome(lambda: native.vwap_on_trade(ts_ms, 95000.0, 0.004, False))
    assert actual == expected


@pytest.mark.parametrize("slot", sorted(SLOTS))
def test_all_slots_uint64_sequence(tmp_path, slot):
    module, name = SLOTS[slot]
    cls = getattr(importlib.import_module("backend_nautilus.indicators." + module), name)
    instrument = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    py_registry, native_registry = RegistryAdapter(), RegistryAdapter()
    if slot == "flow_ema":
        py_actor = cls(py_registry, instrument)
    elif slot in ("velocity", "flow_confluence", "changepoint", "technical"):
        py_actor = cls(py_registry)
    else:
        py_actor = cls(py_registry, data_dir=tmp_path)
    native = NativeEngineActor(native_registry, data_dir=tmp_path, slot=slot)
    py_actor.publish_data = lambda *_: None
    native.publish_data = lambda *_: None
    period = 300_000_000_000
    boundary = ((2**63 // period) + 1) * period
    events = [boundary - 2_000_000_000, boundary - 1_000_000_000,
              boundary, boundary + 1_000_000_000, boundary + period]
    bar_type = BarType.from_str("BTCUSDT-PERP.BINANCE-5-MINUTE-LAST-EXTERNAL")
    for i, event in enumerate(events):
        tick = TradeTick(instrument, Price.from_str("95000.00"), Quantity.from_str("0.004"),
                         AggressorSide.BUYER, TradeId(str(i + 1)), event, event + 6)
        for method, item in [("on_trade_tick", tick)]:
            expected = _outcome(lambda: getattr(py_actor, method)(item))
            actual = _outcome(lambda: getattr(native, method)(item))
            assert actual == expected
            assert native_registry._store == py_registry._store
        if i in (2, 4):
            bar = Bar(bar_type, Price.from_str("95000.00"), Price.from_str("95001.00"),
                      Price.from_str("94999.00"), Price.from_str("95000.00"),
                      Quantity.from_str("0.004"), event, event + 6)
            expected = _outcome(lambda: py_actor.on_bar(bar))
            actual = _outcome(lambda: native.on_bar(bar))
            assert actual == expected
            assert native_registry._store == py_registry._store
