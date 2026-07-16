"""WU15 (cribado-r2-sibling-paths, D1) — one-shot INFO on missing reference
table.

``FundingActor``, ``NetPositionsActor``, and ``LiquidationActor`` each
degrade to an absent-data contract (all published keys ``None``) when no
reference table is found. Before this WU, that degradation was silent — an
operator staring at an all-``None`` indicator family had no signal WHY.
``on_start()`` runs exactly once per build/session, so a ``logger.info``
call placed there is inherently one-shot (never per-bar spam) — these tests
lock that guarantee with ``caplog``, driving several bars/ticks AFTER
``on_start()`` to prove the log does not repeat.
"""
from __future__ import annotations

import logging

from nautilus_trader.common.component import MessageBus, TestClock
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TradeId, TraderId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.general.funding_actor import FundingActor
from backend_nautilus.indicators.general.net_positions_actor import NetPositionsActor
from backend_nautilus.indicators.orderflow.liquidations_actor import LiquidationActor
from backend_nautilus.registry.adapter import RegistryAdapter

INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")


def _register(actor, trader_id: str):
    """Wire an Actor with a minimal Nautilus test harness — no full
    BacktestEngine needed (mirrors test_oi_tracker_parity.py's _make_actor)."""
    clock = TestClock()
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    return clock


def _make_tick(ts_ns: int, trade_id: int = 1) -> TradeTick:
    return TradeTick(
        instrument_id=INSTRUMENT_ID,
        price=Price.from_str("90000.0"),
        size=Quantity.from_str("0.01"),
        aggressor_side=AggressorSide.BUYER,
        trade_id=TradeId(str(trade_id)),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def test_funding_actor_logs_absent_table_exactly_once(caplog):
    registry = RegistryAdapter()
    actor = FundingActor(registry=registry)
    _register(actor, "D1-FUNDING-TEST")

    with caplog.at_level(logging.INFO, logger="backend_nautilus.indicators.general.funding_actor"):
        actor.on_start()
        # Drive several ticks AFTER on_start() — the log must NOT repeat
        # per-tick (on_start() is the only call site, called exactly once).
        for i in range(5):
            actor.on_trade_tick(_make_tick(ts_ns=1_000_000_000 + i * 1_000_000_000, trade_id=i))

    info_records = [r for r in caplog.records if r.levelno == logging.INFO and "funding reference table" in r.message]
    assert len(info_records) == 1, (
        f"Expected exactly ONE absent-table INFO log (one-shot, from "
        f"on_start()), got {len(info_records)}: {[r.message for r in info_records]}"
    )


def test_net_positions_actor_logs_absent_table_exactly_once(caplog):
    registry = RegistryAdapter()
    actor = NetPositionsActor(registry=registry)
    _register(actor, "D1-NETPOS-TEST")

    with caplog.at_level(logging.INFO, logger="backend_nautilus.indicators.general.net_positions_actor"):
        actor.on_start()
        for i in range(5):
            actor.on_trade_tick(_make_tick(ts_ns=1_000_000_000 + i * 1_000_000_000, trade_id=i))

    info_records = [r for r in caplog.records if r.levelno == logging.INFO and "net long/short reference table" in r.message]
    assert len(info_records) == 1, (
        f"Expected exactly ONE absent-table INFO log (one-shot, from "
        f"on_start()), got {len(info_records)}: {[r.message for r in info_records]}"
    )


def test_liquidation_actor_logs_absent_table_exactly_once(caplog, tmp_path):
    registry = RegistryAdapter()
    # tmp_path has no btcusdt/liquidations/ dir -> absent-data contract.
    actor = LiquidationActor(registry=registry, data_dir=tmp_path)
    _register(actor, "D1-LIQ-TEST")

    with caplog.at_level(logging.INFO, logger="backend_nautilus.indicators.orderflow.liquidations_actor"):
        actor.on_start()
        for i in range(5):
            actor.on_trade_tick(_make_tick(ts_ns=1_000_000_000 + i * 1_000_000_000, trade_id=i))

    info_records = [r for r in caplog.records if r.levelno == logging.INFO and "liquidation reference data" in r.message]
    assert len(info_records) == 1, (
        f"Expected exactly ONE absent-table INFO log (one-shot, from "
        f"on_start()), got {len(info_records)}: {[r.message for r in info_records]}"
    )


def test_funding_actor_with_data_does_not_log_absent_table(caplog):
    """Sanity: an actor that HAS data (seed_mark_events called before
    on_start's absent-data branch would fire) must never emit the
    absent-table INFO — no false positive on the alive path."""
    registry = RegistryAdapter()
    actor = FundingActor(registry=registry)
    _register(actor, "D1-FUNDING-ALIVE-TEST")
    actor.seed_mark_events([
        {"timestamp": 1_700_000_000_000, "funding_rate": 0.0001, "next_funding_time": 1_700_028_800_000},
    ])

    with caplog.at_level(logging.INFO, logger="backend_nautilus.indicators.general.funding_actor"):
        actor.on_start()

    info_records = [r for r in caplog.records if "funding reference table" in r.message]
    assert info_records == []
