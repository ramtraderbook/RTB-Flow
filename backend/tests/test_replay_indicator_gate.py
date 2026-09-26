"""Tests para el gate de indicadores trade-only en check_indicators_available.

Estrategia de test:
  Cobertura aislada de ``check_indicators_available`` (backend.backtest.
  indicator_availability — código RETENIDO tras el retiro del motor legacy,
  LB-05). La clase de integración ``TestBacktestReplayGate`` sobre
  ``BacktestReplay.run()`` fue eliminada junto con el motor (el replay
  legacy ya no existe; el path canónico es el motor Nautilus).
"""
from __future__ import annotations

from backend.backtest.indicator_availability import check_indicators_available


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


# TestBacktestReplayGate (integración con BacktestReplay.run()) fue eliminada
# junto con el motor legacy (LB-05). La verificación equivalente del gate de
