"""Tests para el gate de indicadores trade-only en BacktestReplay.

Estrategia de test:
  1. Testear la función check_indicators_available en aislamiento con casos
     realistas (esto ya lo cubre test_indicator_availability.py; aquí solo un smoke).
  2. Testear que BacktestReplay.run() lanza BacktestInvalidStrategyError cuando
     una estrategia usa vah_1D_position — mockeando los módulos pesados
     (DataLoader, setup de indicadores) para no necesitar datos reales.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch, PropertyMock
import pytest

from backend.backtest.indicator_availability import check_indicators_available
from backend.signals.models import BacktestInvalidStrategyError


# ─── Smoke test del gate (aislamiento puro) ──────────────────────────────────


class TestGateEnAislamiento:
    """Verificación rápida de que check_indicators_available rechaza ofensores."""

    def test_vah_1D_position_rechazado(self) -> None:
        refs = {"general": {"vah_1D_position"}}
        result = check_indicators_available(refs)
        assert result == ["general.vah_1D_position"]

    def test_estrategia_valida_pasa(self) -> None:
        refs = {
            "general": {"ohlcv_close", "vwap_session", "vwap_4h", "naked_vpoc_count_4h"},
            "orderflow": {"delta_5m", "cvd_15m", "absorption_active_4h", "trapped_longs_active_4h"},
        }
        assert check_indicators_available(refs) == []

    def test_multiples_ofensores_en_distintos_modulos(self) -> None:
        refs = {
            "general": {"vah_1D_position", "vpoc_4h"},
            "orderflow": {"sweep_detected", "liq_cascade_active"},
        }
        result = check_indicators_available(refs)
        assert len(result) == 4
        assert result == sorted(result)  # lista ordenada


# ─── Test de integración con BacktestReplay (mock pesado) ────────────────────


class TestBacktestReplayGate:
    """BacktestReplay.run() debe lanzar BacktestInvalidStrategyError para indicadores trade-only."""

    @pytest.mark.asyncio
    async def test_replay_aborta_con_vah_1D_position(self) -> None:
        """
        Simula que una estrategia cargada referencia vah_1D_position.
        El replay debe abortar con BacktestInvalidStrategyError antes de
        iniciar el replay de datos.
        """
        from backend.backtest.replay import BacktestReplay
        from backend.backtest.config import BacktestConfig

        config = BacktestConfig(
            strategy_file="dummy_strategy.yaml",
            date_from="2025-01-01",
            date_to="2025-01-02",
            mode="fast",
        )

        replay = BacktestReplay()

        # Mock DataLoader: simular que hay datos disponibles para pasar el check inicial
        mock_avail = {"available_count": 1, "complete": True, "total_count": 1, "missing_days": []}
        mock_loader = MagicMock()
        mock_loader.check_data_availability.return_value = mock_avail

        # Mock del setup de módulos para no necesitar indicadores reales
        mock_registry = MagicMock()
        mock_registry.get_module.return_value = None

        mock_general = MagicMock()
        mock_orderflow = MagicMock()

        # Mock del SignalEngine con estrategia que referencia vah_1D_position
        mock_signal_engine = MagicMock()
        mock_signal_engine.strategies = {}
        mock_signal_engine.get_referenced_indicators_by_module.return_value = {
            "general": {"vah_1D_position", "ohlcv_close"},
            "orderflow": {"delta_5m"},
        }

        with (
            patch("backend.backtest.replay.DataLoader", return_value=mock_loader),
            patch("backend.backtest.replay.IndicatorRegistry", return_value=mock_registry),
            patch.object(replay, "_setup_modules", return_value=(mock_registry, mock_general, mock_orderflow)),
            patch("backend.backtest.replay.SignalEngine", return_value=mock_signal_engine),
        ):
            with pytest.raises(BacktestInvalidStrategyError) as exc_info:
                await replay.run(config, strategies_dir="backend/signals/strategies")

        error_msg = str(exc_info.value)
        assert "vah_1D_position" in error_msg
        assert "trade-by-trade" in error_msg or "vectorizado" in error_msg

    @pytest.mark.asyncio
    async def test_replay_no_aborta_con_estrategia_valida(self) -> None:
        """
        Estrategia con solo indicadores computables en backtest — el gate pasa
        y el replay continúa (falla por otro motivo, no por el gate).
        """
        from backend.backtest.replay import BacktestReplay
        from backend.backtest.config import BacktestConfig

        config = BacktestConfig(
            strategy_file="dummy_strategy.yaml",
            date_from="2025-01-01",
            date_to="2025-01-02",
            mode="fast",
        )

        replay = BacktestReplay()

        mock_avail = {"available_count": 1, "complete": True, "total_count": 1, "missing_days": []}
        mock_loader = MagicMock()
        mock_loader.check_data_availability.return_value = mock_avail

        mock_registry = MagicMock()
        mock_registry.get_module.return_value = None

        mock_general = MagicMock()
        mock_orderflow = MagicMock()

        # Estrategia válida: solo indicadores computables
        mock_signal_engine = MagicMock()
        mock_signal_engine.strategies = {}
        mock_signal_engine.get_referenced_indicators_by_module.return_value = {
            "general": {"ohlcv_close", "vwap_session"},
            "orderflow": {"delta_5m", "cvd_15m"},
        }

        with (
            patch("backend.backtest.replay.DataLoader", return_value=mock_loader),
            patch("backend.backtest.replay.IndicatorRegistry", return_value=mock_registry),
            patch.object(replay, "_setup_modules", return_value=(mock_registry, mock_general, mock_orderflow)),
            patch("backend.backtest.replay.SignalEngine", return_value=mock_signal_engine),
        ):
            # El gate NO debe dispararse — el error vendrá de otra parte del replay
            # (ej: carga de datos real). Verificamos que NOT es BacktestInvalidStrategyError.
            try:
                await replay.run(config, strategies_dir="backend/signals/strategies")
            except BacktestInvalidStrategyError:
                pytest.fail("El gate no debería abortar con indicadores válidos")
            except Exception:
                # Cualquier otro error es aceptable (datos, loader, etc.)
                pass
