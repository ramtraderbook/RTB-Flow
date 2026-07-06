"""Absorption forensic-audit hardening tests.

- #3  AbsorptionActor publishes intrabar `absorption_*_live_{tf}` keys (throttled,
      sim-time) so they aren't None in canonical Nautilus (silent-dead surface).
- #6  detect_cluster strength includes bars whose percentile is exactly 0.0
      (defensive: filter by `is not None`, not truthiness).
"""
from __future__ import annotations

from nautilus_trader.common.component import MessageBus, TestClock
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TradeId, TraderId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.orderflow.absorption import AbsorptionDetector
from backend_nautilus.indicators.orderflow.absorption_actor import (
    ABSORPTION_LIVE_PUBLISH_THROTTLE_MS,
    AbsorptionActor,
    _ALL_TFS,
    _make_bar_type_agg,
)
from backend_nautilus.registry.adapter import RegistryAdapter

INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")


def _make_actor() -> tuple[AbsorptionActor, RegistryAdapter]:
    clock = TestClock()
    msgbus = MessageBus(trader_id=TraderId("ABS-AUDIT-001"), clock=clock)
    registry = RegistryAdapter()
    actor = AbsorptionActor(registry=registry)
    actor.register_base(
        portfolio=TestComponentStubs.portfolio(),
        msgbus=msgbus,
        cache=TestComponentStubs.cache(),
        clock=clock,
    )
    for tf in _ALL_TFS:
        actor._bar_types[tf] = _make_bar_type_agg(actor._instrument_id, tf)
    return actor, registry


def _tick(ts_ms: int, *, price: float, size: float, sell_aggressive: bool, tid: int) -> TradeTick:
    return TradeTick(
        instrument_id=INSTRUMENT_ID,
        price=Price.from_str(str(price)),
        size=Quantity.from_str(str(round(size, 8))),
        aggressor_side=AggressorSide.SELLER if sell_aggressive else AggressorSide.BUYER,
        trade_id=TradeId(str(tid)),
        ts_event=ts_ms * 1_000_000,
        ts_init=ts_ms * 1_000_000,
    )


def _seed_five_bars(actor: AbsorptionActor, tf: str = "5m") -> None:
    # Small, low-delta history so a later heavy intrabar delta ranks at P100.
    klines = [
        {"volume": 10.0, "taker_buy_base_vol": v, "open": 68000.0, "close": 68010.0}
        for v in (5.0, 5.2, 4.8, 5.1, 4.9, 5.05)
    ]
    actor._calc.seed_from_klines(tf, klines)


# ---------------------------------------------------------------------------
# #3 — intrabar live publication
# ---------------------------------------------------------------------------

def test_absorption_live_absent_before_data() -> None:
    actor, registry = _make_actor()
    _seed_five_bars(actor)
    # No trades yet → active buffer empty → get_current_absorption returns {}.
    assert registry.get("absorption_buy_live_5m") is None
    assert registry.get("absorption_sell_live_5m") is None


def test_absorption_live_needs_at_least_five_history_bars() -> None:
    # get_current_absorption guards on `len(hist) < 5`. With exactly 4 seeded bars
    # the live keys stay absent even under heavy intrabar flow; with 5 they publish.
    actor4, reg4 = _make_actor()
    klines4 = [
        {"volume": 10.0, "taker_buy_base_vol": v, "open": 68000.0, "close": 68010.0}
        for v in (5.0, 5.2, 4.8, 5.1)
    ]
    actor4._calc.seed_from_klines("5m", klines4)
    assert len(actor4._calc._history["5m"]) == 4
    for i in range(20):
        actor4.on_trade_tick(_tick(100 + i * 100, price=68005.0, size=2.0, sell_aggressive=True, tid=i))
    assert reg4.get("absorption_buy_live_5m") is None  # 4 bars → still guarded

    actor5, reg5 = _make_actor()
    klines5 = klines4 + [{"volume": 10.0, "taker_buy_base_vol": 4.9, "open": 68000.0, "close": 68010.0}]
    actor5._calc.seed_from_klines("5m", klines5)
    assert len(actor5._calc._history["5m"]) == 5
    for i in range(20):
        actor5.on_trade_tick(_tick(100 + i * 100, price=68005.0, size=2.0, sell_aggressive=True, tid=i))
    assert reg5.get("absorption_buy_live_5m") is not None  # 5 bars → publishes


def test_absorption_live_keys_are_trade_only_gated() -> None:
    # The new intrabar live keys must be flagged trade-only in vectorized/Cribado
    # (blocked, fail-loud) and unlocked in trade-aware Replay — same as the cluster
    # keys. Prevents a future strategy from silently reading None under Cribado.
    from backend_nautilus.backtest.indicator_availability import (
        check_indicators_available,
        is_trade_only,
    )

    assert is_trade_only("orderflow", "absorption_buy_live_5m") is True
    assert is_trade_only("orderflow", "absorption_sell_live_1h") is True

    refs = {"orderflow": {"absorption_buy_live_5m"}}
    assert check_indicators_available(refs, trade_aware=False)   # blocked (non-empty)
    assert check_indicators_available(refs, trade_aware=True) == []  # unlocked


def test_absorption_buy_live_published_intrabar() -> None:
    actor, registry = _make_actor()
    _seed_five_bars(actor)

    # Heavy SELL-aggressive flow at a FLAT price → strong negative delta, price
    # unchanged → buy-absorption (passive buyers absorbing sellers). Span > the
    # throttle so a republish reflects the full accumulated delta.
    for i in range(40):
        actor.on_trade_tick(
            _tick(100 + i * 100, price=68005.0, size=2.0, sell_aggressive=True, tid=i)
        )

    assert registry.get("absorption_buy_live_5m") is True
    assert registry.get("absorption_sell_live_5m") is False
    # Closed key must NOT be produced by the intrabar path.
    assert registry.get("absorption_buy_5m") is None


def test_absorption_live_throttled_by_sim_time() -> None:
    actor, registry = _make_actor()
    _seed_five_bars(actor)

    # First tick publishes (seed makes the throttle elapsed).
    actor.on_trade_tick(_tick(1_000, price=68005.0, size=2.0, sell_aggressive=True, tid=0))
    first_ts = actor._last_live_publish_ts_ms
    assert first_ts == 1_000

    # Within throttle window: suppressed (publish timestamp unchanged).
    actor.on_trade_tick(_tick(1_500, price=68005.0, size=2.0, sell_aggressive=True, tid=1))
    assert actor._last_live_publish_ts_ms == first_ts

    # At the throttle boundary: republishes.
    actor.on_trade_tick(
        _tick(1_000 + ABSORPTION_LIVE_PUBLISH_THROTTLE_MS, price=68005.0, size=2.0, sell_aggressive=True, tid=2)
    )
    assert actor._last_live_publish_ts_ms == 1_000 + ABSORPTION_LIVE_PUBLISH_THROTTLE_MS


# ---------------------------------------------------------------------------
# #6 — cluster strength includes a genuine 0.0-percentile bar
# ---------------------------------------------------------------------------

def test_cluster_strength_includes_zero_percentile_bar() -> None:
    calc = AbsorptionDetector()
    tf = "5m"
    # Two consecutive buy-absorption bars; the older one ranks at P0.0 (a real
    # value, not missing). Both must count toward the strength mean.
    calc._history[tf].append(
        {"absorption_buy": True, "absorption_sell": False, "percentile": 0.0, "delta": -10}
    )
    calc._history[tf].append(
        {"absorption_buy": True, "absorption_sell": False, "percentile": 80.0, "delta": -10}
    )

    cluster = calc.detect_cluster(tf)
    assert cluster["buy_streak"] == 2
    # mean(0.0, 80.0) = 40.0. The old truthiness filter dropped the P0 bar → 80.0.
    assert cluster["buy_strength"] == 40.0
