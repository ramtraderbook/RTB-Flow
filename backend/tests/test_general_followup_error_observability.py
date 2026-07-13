"""FU-3: la excepción de un follow-up fire-and-forget (dispatch vía
asyncio.run_coroutine_threadsafe) debe quedar visible en el log, no
silenciada hasta el warning genérico "exception was never retrieved" del
GC. Cubre el done-callback `_log_future_exception` en isolation y su wiring
en `on_period_close_sync` (cierre diario) sin bloquear al caller."""

import asyncio
import threading
import time
from unittest.mock import MagicMock

from backend.indicators.general.module import GeneralModule


def _build_module() -> GeneralModule:
    module = GeneralModule(MagicMock())
    module._backtest_mode = True
    module._fast_required_indicators = None
    return module


def _period_data_1d() -> dict:
    return {
        "open": 100.0,
        "high": 105.0,
        "low": 95.0,
        "close": 100.0,
        "volume": 100.0,
        "buy_volume": 60.0,
        "sell_volume": 40.0,
        "vwap": 95.0,
        "timestamp": 1_700_000_000_000,
    }


def test_log_future_exception_logs_raised_error() -> None:
    """Future con excepción -> el done-callback loggea ERROR nombrando el
    follow-up y la excepción."""
    module = _build_module()
    module.logger = MagicMock()

    future: asyncio.Future = asyncio.new_event_loop().create_future()
    boom = ValueError("sim-time missing")
    future.set_exception(boom)

    module._log_future_exception(future, "daily-close-followups")

    module.logger.error.assert_called_once()
    args, kwargs = module.logger.error.call_args
    assert "daily-close-followups" in args
    assert boom in args
    assert kwargs.get("exc_info") is boom


def test_log_future_exception_silent_on_success() -> None:
    """Future sin excepción -> no debe loggear nada."""
    module = _build_module()
    module.logger = MagicMock()

    future: asyncio.Future = asyncio.new_event_loop().create_future()
    future.set_result(None)

    module._log_future_exception(future, "vp-persist")

    module.logger.error.assert_not_called()


def test_log_future_exception_swallows_cancelled_future() -> None:
    """Future cancelado no debe romper el callback ni loggear como error."""
    module = _build_module()
    module.logger = MagicMock()

    future: asyncio.Future = asyncio.new_event_loop().create_future()
    future.cancel()

    module._log_future_exception(future, "daily-close-followups")

    module.logger.error.assert_not_called()


def test_daily_close_followup_error_is_logged_and_caller_not_blocked() -> None:
    """Integración: on_period_close_sync("1D", ...) dispara el follow-up
    async vía run_coroutine_threadsafe en un loop real corriendo en otro
    thread. Si el follow-up raisea, el done-callback debe loggear el error
    Y el caller (on_period_close_sync) debe retornar sin esperar/bloquear."""
    module = _build_module()
    module.logger = MagicMock()

    boom = RuntimeError("MissingSimTimeError: no sim-time seeded")

    async def _raising_followup(data: dict, period_start: float) -> None:
        await asyncio.sleep(0)
        raise boom

    module._run_daily_close_followups = _raising_followup  # type: ignore[method-assign]

    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    module._runtime_loop = loop

    try:
        t0 = time.monotonic()
        module.on_period_close_sync("1D", _period_data_1d(), 1_700_000_000.0)
        elapsed = time.monotonic() - t0
        # No debe bloquear esperando la corrutina fire-and-forget.
        assert elapsed < 1.0

        deadline = time.monotonic() + 5.0
        while module.logger.error.call_count == 0 and time.monotonic() < deadline:
            time.sleep(0.02)

        module.logger.error.assert_called_once()
        args, kwargs = module.logger.error.call_args
        assert "daily-close-followups" in args
        assert boom in args
        assert kwargs.get("exc_info") is boom
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=2.0)
        loop.close()


def test_daily_close_followup_no_error_logged_on_success() -> None:
    """Follow-up exitoso -> ningún ERROR loggeado por el done-callback."""
    module = _build_module()
    module.logger = MagicMock()

    completed = threading.Event()

    async def _ok_followup(data: dict, period_start: float) -> None:
        await asyncio.sleep(0)
        completed.set()

    module._run_daily_close_followups = _ok_followup  # type: ignore[method-assign]

    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    module._runtime_loop = loop

    try:
        module.on_period_close_sync("1D", _period_data_1d(), 1_700_000_000.0)
        assert completed.wait(timeout=5.0)
        # Dar chance al done-callback (corre en el thread del loop justo
        # después de que la corrutina completa).
        time.sleep(0.1)
        module.logger.error.assert_not_called()
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=2.0)
        loop.close()
