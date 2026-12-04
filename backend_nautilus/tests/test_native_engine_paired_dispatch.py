"""Test-owned closed composition; not a production dispatch path."""
import pytest

from results.rust_engine.test_paired_receiver_experiment import run_pair
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
from backend_nautilus.registry.adapter import RegistryAdapter


@pytest.fixture(scope='session', autouse=True)
def _nautilus_logging_guard():
    # The preceding standalone experiment has already initialized logging.
    # If run alone, BacktestEngine initializes it normally.
    yield


@pytest.mark.parametrize('scenario', ['normal', 'nested', 'error'])
def test_closed_builder_differential(tmp_path, monkeypatch, scenario):
    baseline = run_pair(tmp_path, monkeypatch, False, scenario)
    paired = run_pair(tmp_path, monkeypatch, 'closed', scenario)
    assert baseline[1:] == paired[1:]
    assert paired[0] == [('pair', 'outer')] + ([('pair', 'inner')] if scenario == 'nested' else [])
    assert paired[4]


def test_closed_checkpoint_continuity(tmp_path, monkeypatch):
    baseline = run_pair(tmp_path, monkeypatch, False, 'normal', checkpoint=True)
    paired = run_pair(tmp_path, monkeypatch, 'closed', 'normal', checkpoint=True)
    assert baseline[1:] == paired[1:]
    assert paired[4]


@pytest.mark.parametrize('selector, expected', [('', []), ('extras', ['extras']),
                                              ('velocity', ['velocity'])])
def test_default_and_mixed_builder_remain_ungrouped(tmp_path, monkeypatch, selector, expected):
    monkeypatch.setenv('RTB_NATIVE_ENGINE', selector)
    instrument = make_instrument()
    actors, _ = build_raw_actors_and_strategy(
        RegistryAdapter(), tmp_path, instrument.id, 1785542400000, str(tmp_path),
        BacktestConfig(strategy_file=''))
    native = [a._native_slot for a in actors if isinstance(a, NativeEngineActor)
              and a._native_slot in ('extras', 'velocity')]
    assert native == expected
    names = [a.__class__.__name__ for a in actors]
    if 'extras' not in expected:
        assert 'AggTradeOrderFlowExtrasActor' in names
    if 'velocity' not in expected:
        assert 'TradeVelocityActor' in names
