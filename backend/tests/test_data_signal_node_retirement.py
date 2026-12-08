"""Offline checks for node-mode retirement and legacy rollback."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, AsyncMock

import pytest

from backend import main
from backend.utils.indicator_scheduler import IndicatorScheduler


@pytest.mark.parametrize('source', ['node', 'legacy', 'shadow'])
def test_signal_startup_and_scheduler(source, monkeypatch):
    engine = MagicMock()
    engine.restore_position_from_db = AsyncMock(return_value=False)
    factory = MagicMock(return_value=engine)
    monkeypatch.setattr(main, 'SignalEngine', factory)
    state = main.AppState()
    state.indicator_registry = object()
    general, depth = MagicMock(), MagicMock()
    asyncio.run(main._initialize_signal_engine(state, source, general, depth))
    scheduler = IndicatorScheduler(signal_engine=engine, indicator_source=source)
    scheduler._run_async_on_main_loop = MagicMock()
    scheduler._compute_cycle_sync()
    if source == 'node':
        factory.assert_not_called()
        assert state.signal_engine is None
        general.set_signal_engine.assert_not_called()
        depth.set_signal_engine.assert_not_called()
        scheduler._run_async_on_main_loop.assert_not_called()
    else:
        factory.assert_called_once()
        engine.load_strategies_from_dir.assert_called_once()
        engine.restore_position_from_db.assert_awaited_once()
        general.set_signal_engine.assert_called_once_with(engine)
        depth.set_signal_engine.assert_called_once_with(engine)
        assert scheduler._run_async_on_main_loop.call_count == 1


@pytest.mark.parametrize('source', ['node', 'legacy'])
def test_initial_snapshot_signal_status(source):
    state = main.AppState()
    state.signal_engine = SimpleNamespace(get_status=lambda: {'enabled': True})
    state.indicator_scheduler = IndicatorScheduler(indicator_source=source)
    from backend.api.ws_server import ConnectionManager
    manager = ConnectionManager()
    manager.set_state_provider(state)
    socket = SimpleNamespace(send_text=AsyncMock())
    asyncio.run(manager._send_initial_snapshot(socket))
    snapshot = json.loads(socket.send_text.await_args_list[0].args[0])['data']
    if source == 'node':
        assert 'signal_engine' not in snapshot
    else:
        assert snapshot['signal_engine'] == {'enabled': True}
