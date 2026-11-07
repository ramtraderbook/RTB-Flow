"""Entrega real del motor nativo; input sintético, sin órdenes ni promoción."""
from copy import deepcopy
from decimal import Decimal

import pytest

from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.common.actor import Actor
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import DataType, TradeTick
from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
from nautilus_trader.model.identifiers import TradeId, TraderId, Venue
from nautilus_trader.model.objects import Money

from backend_nautilus.backtest.actor_planner import RAW_L2_ACTORS, plan_for_strategies
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.data_loader import DataLoader
from backend_nautilus.backtest.engine_runner import (
    build_raw_actors_and_strategy, feed_raw_l2_for_day_if_active,
)
from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.data.depth_data import RawL2Snapshot
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.test_actor_planner_layering import _cond, _strategy
from backend_nautilus.tests.test_pulling_actor import snapshot
from backend_nautilus.tests.test_raw_depth_registration import FAMILIES

BASE_MS = 1_785_542_400_000  # 2026-08-01 UTC; no wall clock.
KEYS = tuple(key for _, keys in FAMILIES for key in keys)


class RegistryProbe(Actor):
    """Observa publicación por el bus real, después de los actores productores."""

    def __init__(self, registry, instrument_id):
        super().__init__()
        self.registry = registry
        self.instrument_id = instrument_id
        self.observations = []

    def on_start(self):
        self.subscribe_data(DataType(RawL2Snapshot), instrument_id=self.instrument_id)

    def on_data(self, data):
        self.observations.append((data.ts_event, deepcopy({
            key: self.registry.get(key) for key in (*KEYS, 'layering_signal')
        })))

    def on_stop(self):
        self.unsubscribe_data(DataType(RawL2Snapshot), instrument_id=self.instrument_id)


def run_native(tmp_path, monkeypatch, chunk_size, boundary_flag='gap'):
    instrument = make_instrument()
    registry = RegistryAdapter()
    plan = plan_for_strategies([_strategy(
        *[_cond('depth', keys[0]) for _, keys in FAMILIES],
        _cond('depth', 'layering_signal'),
    )], include_context=False)
    actors, _ = build_raw_actors_and_strategy(
        registry, tmp_path, instrument.id, BASE_MS, str(tmp_path),
        BacktestConfig(strategy_file='', execution_mode='nautilus_trade_fill'),
        actor_plan=plan,
    )
    assert [type(a).__name__ for a in actors] == ['LayeringActor', *[a for a, _ in FAMILIES]]
    assert not plan.is_promotable
    engine = BacktestEngine(config=BacktestEngineConfig(
        trader_id=TraderId('RAW-DEPTH-DELIVERY-001'),
        logging=LoggingConfig(bypass_logging=True),
    ))
    probe = RegistryProbe(registry, instrument.id)
    try:
        engine.add_venue(venue=Venue('BINANCE'), oms_type=OmsType.NETTING,
                         account_type=AccountType.MARGIN, base_currency=USDT,
                         starting_balances=[Money(500, USDT)], default_leverage=Decimal('5'))
        engine.add_instrument(instrument)
        for actor in [*actors, probe]:
            engine.add_actor(actor)
        def book(ms, bid=100, ask=200, ask_qty=10, bid_qty=10, **flags):
            reseed = flags.pop('reseed', False)
            result = snapshot(BASE_MS + ms, bids=((bid, bid_qty),), asks=((ask, ask_qty),),
                              instrument=instrument.id, **flags)
            result.reseed = reseed
            return result
        samples = [
            book(1000), book(1100, ask_qty=7), book(1200, ask_qty=0.5),
            book(1300, **{boundary_flag: True}), book(1400), book(1500, ask_qty=1),
            book(1600, bid=200, ask=300), book(601600, bid=200, ask=300),
            book(602000, no_data=True), book(602100), book(602200),
            book(602300, bid_qty=10.1), book(602400, bid_qty=9.1),
            snapshot(BASE_MS + 602500, bids=((100, 9.1), (110, 1)),
                     asks=((200, 10),), instrument=instrument.id),
            book(602600, gap=True), book(602700), book(602800),
        ]
        execution = TradeTick(
            instrument.id, instrument.make_price(200), instrument.make_qty(3),
            AggressorSide.BUYER, TradeId('EXECUTION'),
            (BASE_MS + 1050) * 1_000_000, (BASE_MS + 1050) * 1_000_000,
        )
        executions = [execution, TradeTick(
            instrument.id, instrument.make_price(100), instrument.make_qty(0.5),
            AggressorSide.SELLER, TradeId('PASSIVE-EXECUTION'),
            (BASE_MS + 602250) * 1_000_000, (BASE_MS + 602250) * 1_000_000,
        )]
        previous_ns = 0
        for start in range(0, len(samples), chunk_size):
            chunk = samples[start:start + chunk_size]
            # Only acquisition is substituted; wrapping, routing, subscriptions,
            # callbacks, exchange clocks and the engine's streaming cycle are real.
            monkeypatch.setattr(DataLoader, 'iter_raw_l2', lambda *a, **k: iter(chunk))
            for trade in executions:
                if previous_ns < trade.ts_init <= chunk[-1].ts_init:
                    engine.add_data([trade], sort=False)
            assert feed_raw_l2_for_day_if_active(
                engine, bool(set(plan.actors) & RAW_L2_ACTORS), str(tmp_path),
                'btcusdt', '2026-08-01',
            ) == len(chunk)
            engine.sort_data()
            engine.run(streaming=True)
            engine.clear_data()
            previous_ns = chunk[-1].ts_init
        assert len(probe.observations) == len(samples)
        assert [ts for ts, _ in probe.observations] == [s.ts_event for s in samples]
        engine.end()
        assert {key: registry.get(key) for key in KEYS} == dict.fromkeys(KEYS)
        return probe.observations
    finally:
        engine.dispose()


@pytest.mark.parametrize('boundary_flag', ['gap', 'reseed'])
def test_native_delivery_execution_gap_reseed_and_chunk_determinism(tmp_path, monkeypatch, boundary_flag):
    baseline = run_native(tmp_path, monkeypatch, 100, boundary_flag)
    assert baseline == run_native(tmp_path, monkeypatch, 1, boundary_flag)
    assert baseline == run_native(tmp_path, monkeypatch, 3, boundary_flag)
    values = [row for _, row in baseline]
    for index in (0, 3, 4, 8, 9, 14, 15):
        assert {key: values[index][key] for key in KEYS} == dict.fromkeys(KEYS)
    assert values[1]['pulling_ask_volume_5m'] == 0
    assert values[2]['pulling_ask_volume_5m'] == 6.5
    assert values[2]['spoofing_detected'] is False  # executions do not become withdrawal
    assert values[5]['pulling_ask_volume_5m'] == 9
    assert values[5]['spoofing_detected'] is True
    assert values[5]['spoofing_count_5m'] == 1
    assert values[6]['flipping_detected'] is True
    assert values[6]['flipping_to_support_count'] == 1
    assert values[7]['ltht_count_bid'] == values[7]['ltht_count_ask'] == 1
    assert values[7]['channeling_active'] is True
    assert values[7]['channeling_low'] == 200
    assert values[7]['channeling_high'] == 300
    assert values[7]['channeling_range'] == 100
    assert values[10]['spoofing_count_5m'] == values[10]['flipping_count_30m'] == 0
    assert values[1]['pay_down_count_5m'] == 0  # execution must not become a pull
    assert values[11]['passive_absorption_active'] is True
    assert values[11]['passive_absorption_volume_bid'] == 0.5
    assert values[11]['passive_absorption_direction'] == 'BULLISH'
    assert values[13]['pay_up_detected'] is True
    assert values[13]['pay_up_count_5m'] == 1
    assert values[13]['pay_up_last'] == dict(pull_price=100, stack_price=110,
        qty=1, timestamp=(BASE_MS + 602500) / 1000)
    assert values[16]['passive_absorption_active'] is False
    assert values[16]['pay_up_count_5m'] == 0
    assert all(row['layering_signal'] is not None for row in values)
