"""Offline checks for node-mode retirement and legacy rollback."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, AsyncMock

from backend import main
from backend.utils.indicator_scheduler import IndicatorScheduler


def test_signal_startup_and_scheduler():
    state = main.AppState()
    assert state.signal_engine is None
    scheduler = IndicatorScheduler(signal_engine=MagicMock(), indicator_source='node')
    scheduler._run_async_on_main_loop = MagicMock()
    scheduler._compute_cycle_sync()
    scheduler._run_async_on_main_loop.assert_not_called()


def test_initial_snapshot_signal_status():
    source = 'node'
    state = main.AppState()
    state.signal_engine = SimpleNamespace(get_status=lambda: {'enabled': True})
    state.indicator_scheduler = IndicatorScheduler(indicator_source=source)
    from backend.api.ws_server import ConnectionManager
    manager = ConnectionManager()
    manager.set_state_provider(state)
    socket = SimpleNamespace(send_text=AsyncMock())
    asyncio.run(manager._send_initial_snapshot(socket))
    snapshot = json.loads(socket.send_text.await_args_list[0].args[0])['data']
    assert 'signal_engine' not in snapshot
