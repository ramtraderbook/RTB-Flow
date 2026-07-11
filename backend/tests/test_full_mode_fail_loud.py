"""Test de fail-loud del modo 'full' del backtester legacy.

Contexto de fidelidad: el modo 'full' instancia DepthModule (Módulo 3.2
legacy), que corre en wall-clock (time.monotonic()/time.time() sin guard
_backtest_mode en ~13 detectores) — produce una salida NO determinística
e INFIEL al contrato de fidelidad del proyecto. El owner decidió: RETIRAR
el modo 'full' con fail-loud en el único choke point que los TRES call-sites
que instancian módulos para modo 'full' atraviesan:
BacktestReplay._setup_modules_full() — invocado desde:
  1. backend/backtest/replay.py:131 (BacktestReplay.run())
  2. backend/generator/worker.py:237
  3. backend/execution/backtest_executor.py:271 (_run_with_pm_injection)

Este test es mínimo y no requiere datos reales: llama directamente al
choke point y verifica que levanta RuntimeError con un mensaje accionable.
"""
from __future__ import annotations

import pytest

from backend.backtest.replay import BacktestReplay


class TestFullModeFailLoud:
    """BacktestReplay._setup_modules_full() debe abortar SIEMPRE (fail-loud)."""

    @pytest.mark.asyncio
    async def test_setup_modules_full_levanta_runtime_error(self) -> None:
        replay = BacktestReplay()

        with pytest.raises(RuntimeError) as excinfo:
            await replay._setup_modules_full()

        msg = str(excinfo.value)
        assert "full" in msg
        assert "Nautilus" in msg
        assert "determin" in msg.lower() or "fidelidad" in msg.lower()

    @pytest.mark.asyncio
    async def test_mensaje_menciona_run_backtest_nautilus(self) -> None:
        """El mensaje debe guiar al camino canónico (Cribado/Replay Nautilus)."""
        replay = BacktestReplay()

        with pytest.raises(RuntimeError) as excinfo:
            await replay._setup_modules_full()

        assert "run_backtest_nautilus.py" in str(excinfo.value)
