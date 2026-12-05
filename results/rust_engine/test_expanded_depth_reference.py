"""Synthetic depth-delivery reference, not a financial or nightly gate."""
from pathlib import Path

from backend_nautilus.backtest.actor_planner import PlannerMode, plan_for_strategies
from backend_nautilus.signals.strategy_loader import load_strategies


def test_unmodified_trapped_strategy_is_disabled():
    root = Path(__file__).resolve().parents[2]
    strategies = load_strategies(
        str(root / "backend" / "signals" / "strategies"),
        strategy_name="trapped_squeeze_long", strict=True,
    )
    strategy = strategies["trapped_squeeze_long"]
    assert strategy.enabled is False
    plan = plan_for_strategies(strategies.values(), mode="precise", include_context=True,
                               planner_mode=PlannerMode.WARN)
    assert "DepthSnapshotActor" in plan.actors


def test_expanded_composition_delivers_identical_depth(tmp_path, monkeypatch):
    import pickle
    from copy import deepcopy
    from decimal import Decimal

    from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.data import Bar, BarType, CustomData, DataType, TradeTick
    from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
    from nautilus_trader.model.identifiers import ClientId, TradeId, TraderId, Venue
    from nautilus_trader.model.objects import Money
    from backend_nautilus.backtest.actor_planner import FULL_ACTOR_ORDER
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy, _canonical_actor_name
    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.data.depth_data import BucketedDepthSnapshot
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.tests._venue_helpers import add_fidelity_venue

    monkeypatch.setenv('RTB_NATIVE_ENGINE', '')
    root = Path(__file__).resolve().parents[2]
    stage = root / 'backend/signals/strategies'
    loaded = load_strategies(str(stage), strategy_name='trapped_squeeze_long', strict=True)
    assert loaded['trapped_squeeze_long'].enabled is False
    plan = plan_for_strategies(loaded.values(), mode='precise', include_context=True, planner_mode=PlannerMode.WARN)
    expanded = deepcopy(plan)
    expanded.actors = list(FULL_ACTOR_ORDER) + ['DepthSnapshotActor']
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.0002)
    start = 1785542400000000000
    config = BacktestConfig(strategy_file=str(stage / 'trapped_squeeze_long.yaml'), strategy_name='trapped_squeeze_long', date_from='2026-08-01', date_to='2026-08-01', mode='precise')

    class Recorder(RegistryAdapter):
        def __init__(self):
            super().__init__()
            self.writes = []

        def set(self, key, value):
            super().set(key, value)
            if key.startswith('dom_'):
                self.writes.append((key, deepcopy(value)))

    def run(selected, quantities):
        registry = Recorder()
        actors, strategy = build_raw_actors_and_strategy(registry, tmp_path, instrument.id, start // 1000000, str(stage), config, actor_plan=selected)
        names = [_canonical_actor_name(actor) for actor in actors]
        engine = BacktestEngine(config=BacktestEngineConfig(trader_id=TraderId('DEPTH-REFERENCE-001'), logging=LoggingConfig(bypass_logging=True)))
        add_fidelity_venue(engine, venue=Venue('BINANCE'), oms_type=OmsType.NETTING, account_type=AccountType.MARGIN, base_currency=USDT, starting_balances=[Money(500, USDT)], default_leverage=Decimal('5'))
        engine.add_instrument(instrument)
        for actor in actors:
            engine.add_actor(actor)
        engine.add_strategy(strategy)
        try:
            ticks = [TradeTick(instrument.id, instrument.make_price(68000), instrument.make_qty(0.1), AggressorSide.BUYER, TradeId(str(i)), start + i * 1000000000, start + i * 1000000000) for i in range(1, 5)]
            engine.add_data(ticks)
            price = instrument.make_price(68000)
            bars = [Bar(BarType.from_str(f'{instrument.id}-{spec}-LAST-EXTERNAL'), price, price, price, price, instrument.make_qty(10), start + 5000000000, start + 5000000000) for spec in ('5-MINUTE', '15-MINUTE', '1-HOUR', '4-HOUR', '1-DAY')]
            engine.add_data(bars)
            depths = [CustomData(DataType(BucketedDepthSnapshot), BucketedDepthSnapshot(instrument_id=instrument.id, bid_prices=[67900.0], bid_qtys=[bid], ask_prices=[68100.0], ask_qtys=[ask], mark_price=68000.0, ts_event=start + i * 1000000000, ts_init=start + i * 1000000000)) for i, (bid, ask) in enumerate(quantities, 1)]
            engine.add_data(depths, client_id=ClientId('BINANCE'))
            engine.run()
            assert strategy._strategies['trapped_squeeze_long'].enabled is False
            return names, registry.writes
        finally:
            engine.dispose()

    quantities = [(4.0, 1.0), (1.0, 3.0), (2.0, 2.0)]
    dep_names, dep_writes = run(plan, quantities)
    expanded_names, expanded_writes = run(expanded, quantities)
    assert set(dep_names) < set(expanded_names)
    assert set(expanded_names) == set(FULL_ACTOR_ORDER) | {'DepthSnapshotActor'}
    values = [value for key, value in dep_writes if key == 'dom_imbalance_pct']
    assert len(values) == 3 and len(set(values)) > 1
    assert pickle.dumps(dep_writes, protocol=4) == pickle.dumps(expanded_writes, protocol=4)
    _, changed = run(plan, [(1.0, 4.0), *quantities[1:]])
    assert pickle.dumps(changed, protocol=4) != pickle.dumps(dep_writes, protocol=4)
