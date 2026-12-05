"""Offline live-wrapper assembly only; no node, launch, callbacks or market data.

Empty temporary strategy/data directories and disabled imbalance warmup avoid
operational inputs. The loader wrapper counts real native engines, not a fake
engine. Socket and dotenv guards fail fast; this does not prove native transport
behavior, publication, execution, or a per-trade native call count.
"""
import socket
from types import SimpleNamespace

import nautilus_trader

from nautilus_trader.model.identifiers import InstrumentId
from backend_nautilus.backtest.actor_planner import FULL_ACTOR_ORDER, SUPPORTED_NATIVE_SLOTS
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import _canonical_actor_name
from backend_nautilus.indicators import native_engine_actor as host
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
import scripts.run_live_nautilus as live


def test_offline_live_wrapper_off_on(monkeypatch, tmp_path):
    assert nautilus_trader.__version__ == '1.231.0'
    def forbidden(*args, **kwargs):
        raise AssertionError('offline assembly attempted network or dotenv access')
    monkeypatch.setattr(socket, 'socket', forbidden)
    monkeypatch.setattr(socket, 'create_connection', forbidden)
    monkeypatch.setattr(live, '_load_dotenv', forbidden)
    strategies = tmp_path / 'strategies'
    strategies.mkdir()
    registry = RegistryAdapter()
    instrument_id = InstrumentId.from_str('BTCUSDT-PERP.BINANCE')
    config = BacktestConfig(strategy_file='', data_dir=str(tmp_path),
                            output_dir=str(tmp_path), imbalance_warmup_enabled=False)
    created = []
    original_load = host.load_native
    def counted_load(*args, **kwargs):
        module = original_load(*args, **kwargs)
        def construct():
            engine = module.IndicatorEngine()
            created.append(engine)
            return engine
        return SimpleNamespace(IndicatorEngine=construct)
    monkeypatch.setattr(host, 'load_native', counted_load)

    def assemble():
        return live._build_actors_and_strategy(
            registry=registry, data_dir=tmp_path, instrument_id=instrument_id,
            now_ms=1785542400000, strategies_dir=str(strategies), sim_config=config)

    monkeypatch.delenv('RTB_NATIVE_ENGINE', raising=False)
    off, off_strategy = assemble()
    assert [type(a).__name__ for a in off] == list(FULL_ACTOR_ORDER)
    assert [_canonical_actor_name(a) for a in off] == list(FULL_ACTOR_ORDER)
    assert not any(isinstance(a, host.NativeEngineActor) for a in off)
    assert created == []
    assert isinstance(off_strategy, YAMLSignalStrategy)
    assert off_strategy._config.registry is registry
    assert off_strategy._config.live_mode is True
    assert off_strategy._config.execution_mode == 'nautilus_trade_fill'

    monkeypatch.setenv('RTB_NATIVE_ENGINE', ','.join(sorted(SUPPORTED_NATIVE_SLOTS)))
    on, on_strategy = assemble()
    assert [_canonical_actor_name(a) for a in on] == list(FULL_ACTOR_ORDER)
    assert len(on) == len(SUPPORTED_NATIVE_SLOTS) == len(FULL_ACTOR_ORDER)
    assert all(type(a) is host.NativeEngineActor for a in on)
    assert {a._native_slot for a in on} == SUPPORTED_NATIVE_SLOTS
    assert len(created) == 1
    assert all(a._engine is created[0] for a in on)
    assert isinstance(on_strategy, YAMLSignalStrategy)
    assert on_strategy._config.registry is registry
    assert on_strategy._config.live_mode is True
    assert on_strategy._config.execution_mode == 'nautilus_trade_fill'
