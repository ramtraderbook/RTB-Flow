from __future__ import annotations

import random

import pytest

from nautilus_trader.common.component import MessageBus, TestClock
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TraderId, TradeId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.orderflow.aggtrade_extras import (
    AggTradeOrderFlowExtrasCalculator,
    VPIN_BUCKET_VOLUME,
    VPIN_PERCENTILE_WARMUP_BUCKETS,
    VPIN_ROLLING_WINDOW,
)
from backend_nautilus.indicators.orderflow.aggtrade_extras_actor import (
    AggTradeOrderFlowExtrasActor,
)
from backend_nautilus.registry.adapter import RegistryAdapter

INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")


def _trade(quantity: float, *, buyer_aggressive: bool = True, price: float = 84_000.0) -> dict:
    return {
        "price": price,
        "quantity": quantity,
        "is_buyer_maker": not buyer_aggressive,
    }


def _make_actor() -> tuple[AggTradeOrderFlowExtrasActor, RegistryAdapter]:
    clock = TestClock()
    msgbus = MessageBus(trader_id=TraderId("AGG-EXTRAS-001"), clock=clock)
    registry = RegistryAdapter()
    actor = AggTradeOrderFlowExtrasActor(registry=registry)
    actor.register_base(
        portfolio=TestComponentStubs.portfolio(),
        msgbus=msgbus,
        cache=TestComponentStubs.cache(),
        clock=clock,
    )
    return actor, registry


def _tick(
    quantity: float,
    *,
    buyer_aggressive: bool = True,
    price: float = 84_000.0,
    ts_ns: int = 1_000_000_000,
) -> TradeTick:
    return TradeTick(
        instrument_id=INSTRUMENT_ID,
        price=Price.from_str(str(price)),
        size=Quantity.from_str(str(quantity)),
        aggressor_side=AggressorSide.BUYER if buyer_aggressive else AggressorSide.SELLER,
        trade_id=TradeId(str(ts_ns)),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _add_bucket(
    calc: AggTradeOrderFlowExtrasCalculator,
    *,
    buy_volume: float,
    sell_volume: float,
) -> None:
    if buy_volume:
        calc.add_trade(_trade(buy_volume, buyer_aggressive=True))
    if sell_volume:
        calc.add_trade(_trade(sell_volume, buyer_aggressive=False))


def test_vpin_bucket_closes_on_exact_volume_boundary() -> None:
    calc = AggTradeOrderFlowExtrasCalculator()

    calc.add_trade(_trade(VPIN_BUCKET_VOLUME, buyer_aggressive=True))

    snap = calc.get_vpin_snapshot()
    assert snap["vpin_bucket_count"] == 1
    assert snap["vpin_current_bucket_fill"] == 0.0
    assert snap["vpin_imbalance"] == 1.0
    assert snap["vpin_value"] is None


def test_vpin_splits_trade_across_bucket_boundary() -> None:
    calc = AggTradeOrderFlowExtrasCalculator()

    calc.add_trade(_trade(45.0, buyer_aggressive=True))
    calc.add_trade(_trade(10.0, buyer_aggressive=False))

    snap = calc.get_vpin_snapshot()
    assert snap["vpin_bucket_count"] == 1
    assert snap["vpin_current_bucket_fill"] == pytest.approx(5.0 / VPIN_BUCKET_VOLUME)
    assert snap["vpin_imbalance"] == pytest.approx(40.0 / VPIN_BUCKET_VOLUME)
    assert calc.current_bucket_buy_volume == 0.0
    assert calc.current_bucket_sell_volume == pytest.approx(5.0)


def test_vpin_bucket_carries_over_independently_of_bar_boundaries() -> None:
    calc = AggTradeOrderFlowExtrasCalculator()

    calc.add_trade(_trade(30.0, buyer_aggressive=True))
    before = calc.get_vpin_snapshot()
    calc.close_period("5m")
    after = calc.get_vpin_snapshot()

    assert before == after
    assert calc.get_vpin_snapshot()["vpin_bucket_count"] == 0
    assert calc.get_vpin_snapshot()["vpin_current_bucket_fill"] == pytest.approx(0.6)


def test_vpin_value_is_none_until_rolling_window_is_complete() -> None:
    calc = AggTradeOrderFlowExtrasCalculator()

    for _ in range(VPIN_ROLLING_WINDOW - 1):
        _add_bucket(calc, buy_volume=25.0, sell_volume=25.0)

    snap = calc.get_vpin_snapshot()
    assert snap["vpin_bucket_count"] == VPIN_ROLLING_WINDOW - 1
    assert snap["vpin_value"] is None


def test_vpin_value_publishes_at_exact_rolling_window_boundary() -> None:
    calc = AggTradeOrderFlowExtrasCalculator()

    for _ in range(VPIN_ROLLING_WINDOW):
        _add_bucket(calc, buy_volume=25.0, sell_volume=25.0)

    snap = calc.get_vpin_snapshot()
    assert snap["vpin_bucket_count"] == VPIN_ROLLING_WINDOW
    assert snap["vpin_value"] == 0.0
    assert snap["vpin_percentile"] is None


def test_vpin_percentile_is_none_until_extended_warmup() -> None:
    calc = AggTradeOrderFlowExtrasCalculator()

    for _ in range(VPIN_PERCENTILE_WARMUP_BUCKETS - 1):
        _add_bucket(calc, buy_volume=25.0, sell_volume=25.0)

    snap = calc.get_vpin_snapshot()
    assert snap["vpin_value"] == 0.0
    assert snap["vpin_percentile"] is None


def test_vpin_percentile_publishes_after_extended_warmup() -> None:
    calc = AggTradeOrderFlowExtrasCalculator()

    for _ in range(VPIN_PERCENTILE_WARMUP_BUCKETS - 1):
        _add_bucket(calc, buy_volume=25.0, sell_volume=25.0)
    _add_bucket(calc, buy_volume=VPIN_BUCKET_VOLUME, sell_volume=0.0)

    snap = calc.get_vpin_snapshot()
    assert snap["vpin_bucket_count"] == VPIN_PERCENTILE_WARMUP_BUCKETS
    assert snap["vpin_value"] == pytest.approx(1.0 / VPIN_ROLLING_WINDOW)
    assert snap["vpin_percentile"] is not None
    assert snap["vpin_percentile"] > 95.0


def test_vpin_percentile_excludes_current_value_from_its_own_ranking() -> None:
    """D2(a) fix lock-in: the just-closed vpin_value must rank against the
    PRIOR history only (self-exclusion), same convention as cvd.py's
    get_cvd_percentile (`hist[:-1]`). Appending-then-ranking (the old bug)
    would add the current value to its own denominator.

    At this exact fixture (99 balanced buckets, all vpin_value=0.0, followed
    by one fully one-sided bucket) the prior history has exactly 50 entries
    (buckets 50..99, all 0.0 — VPIN only starts publishing once
    bucket_count >= VPIN_ROLLING_WINDOW). Ranking the new value (> 0) against
    those 50 prior zeros gives count_below=50 -> percentile == 50/50*100 ==
    100.0 exactly. Self-inclusion would instead rank against 51 entries
    (50 zeros + itself) -> 50/51*100 ~= 98.03, which is NOT 100.0 — this
    assertion would fail under the old (buggy) ordering.
    """
    calc = AggTradeOrderFlowExtrasCalculator()

    for _ in range(VPIN_PERCENTILE_WARMUP_BUCKETS - 1):
        _add_bucket(calc, buy_volume=25.0, sell_volume=25.0)
    _add_bucket(calc, buy_volume=VPIN_BUCKET_VOLUME, sell_volume=0.0)

    snap = calc.get_vpin_snapshot()
    assert snap["vpin_percentile"] == pytest.approx(100.0)


def test_vpin_can_close_multiple_buckets_from_one_large_trade() -> None:
    calc = AggTradeOrderFlowExtrasCalculator()

    calc.add_trade(_trade(VPIN_BUCKET_VOLUME * 2.5, buyer_aggressive=True))

    snap = calc.get_vpin_snapshot()
    assert snap["vpin_bucket_count"] == 2
    assert snap["vpin_current_bucket_fill"] == 0.5
    assert calc.current_bucket_buy_volume == pytest.approx(VPIN_BUCKET_VOLUME * 0.5)
    assert calc.current_bucket_sell_volume == 0.0


def test_vpin_toxicity_gate_is_none_until_extended_warmup() -> None:
    calc = AggTradeOrderFlowExtrasCalculator()

    for _ in range(VPIN_PERCENTILE_WARMUP_BUCKETS - 1):
        _add_bucket(calc, buy_volume=25.0, sell_volume=25.0)

    snap = calc.get_vpin_snapshot()
    assert snap["vpin_toxicity_active"] is None
    assert snap["vpin_toxicity_level"] is None


def test_vpin_toxicity_gate_is_active_at_high_level() -> None:
    calc = AggTradeOrderFlowExtrasCalculator()

    for _ in range(VPIN_PERCENTILE_WARMUP_BUCKETS - 1):
        _add_bucket(calc, buy_volume=25.0, sell_volume=25.0)
    _add_bucket(calc, buy_volume=VPIN_BUCKET_VOLUME, sell_volume=0.0)

    snap = calc.get_vpin_snapshot()
    assert snap["vpin_percentile"] > 95.0
    assert snap["vpin_toxicity_active"] is True
    # D2(a) fix (self-exclusion, consistent with cvd.get_cvd_percentile's
    # hist[:-1]): ranking the just-closed value against the PRIOR history
    # only (instead of a history that already contains itself) pushes this
    # exact fixture from percentile ~98.03 (HIGH) to 100.0 (EXTREME) — one
    # fewer slot in the denominator at the same rank. Both toxicity_active
    # and the >95.0 percentile assertion above still hold; only the discrete
    # HIGH/EXTREME threshold boundary flips for this specific bucket count.
    assert snap["vpin_toxicity_level"] == "EXTREME"


def test_vpin_toxicity_gate_reaches_extreme_level() -> None:
    calc = AggTradeOrderFlowExtrasCalculator()

    for _ in range(VPIN_PERCENTILE_WARMUP_BUCKETS + VPIN_ROLLING_WINDOW - 1):
        _add_bucket(calc, buy_volume=25.0, sell_volume=25.0)
    _add_bucket(calc, buy_volume=VPIN_BUCKET_VOLUME, sell_volume=0.0)

    snap = calc.get_vpin_snapshot()
    assert snap["vpin_percentile"] >= 99.0
    assert snap["vpin_toxicity_active"] is True
    assert snap["vpin_toxicity_level"] == "EXTREME"


def test_vpin_toxicity_gate_deactivates_after_balanced_flow() -> None:
    calc = AggTradeOrderFlowExtrasCalculator()

    for _ in range(VPIN_PERCENTILE_WARMUP_BUCKETS + VPIN_ROLLING_WINDOW - 1):
        _add_bucket(calc, buy_volume=25.0, sell_volume=25.0)
    _add_bucket(calc, buy_volume=VPIN_BUCKET_VOLUME, sell_volume=0.0)
    assert calc.get_vpin_snapshot()["vpin_toxicity_active"] is True

    for _ in range(VPIN_ROLLING_WINDOW):
        _add_bucket(calc, buy_volume=25.0, sell_volume=25.0)

    snap = calc.get_vpin_snapshot()
    assert snap["vpin_toxicity_active"] is False
    assert snap["vpin_toxicity_level"] in {"LOW", "NORMAL"}


def test_vpin_replay_is_deterministic() -> None:
    rng = random.Random(1337)
    trades = [
        _trade(
            round(rng.uniform(0.01, 3.0), 8),
            buyer_aggressive=rng.choice([True, False]),
            price=round(84_000 + rng.uniform(-500, 500), 1),
        )
        for _ in range(10_000)
    ]

    calc_a = AggTradeOrderFlowExtrasCalculator()
    calc_b = AggTradeOrderFlowExtrasCalculator()
    for trade in trades:
        calc_a.add_trade(trade)
        calc_b.add_trade(dict(trade))

    assert calc_a.get_vpin_snapshot() == calc_b.get_vpin_snapshot()


def test_actor_publishes_vpin_keys_when_bucket_closes() -> None:
    actor, registry = _make_actor()

    actor.on_trade_tick(_tick(VPIN_BUCKET_VOLUME, buyer_aggressive=True))

    assert registry.get("vpin_bucket_count") == 1
    assert registry.get("vpin_current_bucket_fill") == 0.0
    assert registry.get("vpin_imbalance") == 1.0
    assert registry.get("vpin_value") is None


def test_actor_does_not_publish_vpin_keys_before_bucket_closes() -> None:
    actor, registry = _make_actor()

    actor.on_trade_tick(_tick(VPIN_BUCKET_VOLUME / 2, buyer_aggressive=True))

    assert registry.get("vpin_bucket_count") is None
    assert registry.get("vpin_current_bucket_fill") is None
