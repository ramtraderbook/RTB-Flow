"""Tests para backend.backtest.indicator_availability.

Cubre is_trade_only() y check_indicators_available():
  - Indicadores claramente trade-only (vah_1D_position, liq_cascade_active, sweep_detected)
  - Indicadores que SÍ funcionan en backtest (delta_5m, footprint_vah_4h, naked_vpoc_count_4h)
  - Falsos positivos conocidos que el gate NUNCA debe marcar
  - Lista vacía cuando todo OK
  - Lista ordenada con múltiples ofensores
"""
from __future__ import annotations

import pytest

from backend.backtest.indicator_availability import (
    check_indicators_available,
    is_trade_only,
)


# ─── is_trade_only — casos individuales ───────────────────────────────────────


class TestIsTradeOnlyGeneral:
    """Familia general: Volume Profile, Naked VPOCs y VWAP multiperiod."""

    def test_vah_1D_position_es_trade_only(self) -> None:
        assert is_trade_only("general", "vah_1D_position") is True

    def test_vah_1D_es_trade_only(self) -> None:
        assert is_trade_only("general", "vah_1D") is True

    def test_val_1D_es_trade_only(self) -> None:
        assert is_trade_only("general", "val_1D") is True

    def test_vpoc_4h_es_trade_only(self) -> None:
        assert is_trade_only("general", "vpoc_4h") is True

    def test_vpoc_4h_tap_es_trade_only(self) -> None:
        assert is_trade_only("general", "vpoc_4h_tap") is True

    def test_vah_4h_position_es_trade_only(self) -> None:
        assert is_trade_only("general", "vah_4h_position") is True

    def test_vpoc_1W_es_trade_only(self) -> None:
        assert is_trade_only("general", "vpoc_1W") is True

    def test_naked_vpocs_daily_es_trade_only(self) -> None:
        assert is_trade_only("general", "naked_vpocs_daily") is True

    def test_naked_vpocs_weekly_es_trade_only(self) -> None:
        assert is_trade_only("general", "naked_vpocs_weekly") is True

    def test_naked_vpoc_daily_tap_es_trade_only(self) -> None:
        assert is_trade_only("general", "naked_vpoc_daily_tap") is True

    def test_naked_vpoc_weekly_tap_es_trade_only(self) -> None:
        assert is_trade_only("general", "naked_vpoc_weekly_tap") is True

    def test_naked_vpoc_nearest_es_trade_only(self) -> None:
        assert is_trade_only("general", "naked_vpoc_nearest") is True

    def test_vwap_weekly_es_trade_only(self) -> None:
        assert is_trade_only("general", "vwap_weekly") is True

    def test_vwap_monthly_es_trade_only(self) -> None:
        assert is_trade_only("general", "vwap_monthly") is True

    def test_vwap_weekly_position_es_trade_only(self) -> None:
        # derivado de vwap_weekly → también trade-only
        assert is_trade_only("general", "vwap_weekly_position") is True

    def test_vwap_monthly_position_es_trade_only(self) -> None:
        assert is_trade_only("general", "vwap_monthly_position") is True


class TestIsTradeOnlyOrderFlow:
    """Familia orderflow: sweep, burst, absorption clusters, liquidaciones."""

    def test_sweep_detected_es_trade_only(self) -> None:
        assert is_trade_only("orderflow", "sweep_detected") is True

    def test_aggressive_burst_detected_es_trade_only(self) -> None:
        assert is_trade_only("orderflow", "aggressive_burst_detected") is True

    def test_absorption_buy_cluster_5m_es_trade_only(self) -> None:
        assert is_trade_only("orderflow", "absorption_buy_cluster_5m") is True

    def test_absorption_sell_cluster_4h_es_trade_only(self) -> None:
        assert is_trade_only("orderflow", "absorption_sell_cluster_4h") is True

    def test_liq_cascade_active_es_trade_only(self) -> None:
        assert is_trade_only("orderflow", "liq_cascade_active") is True

    def test_liq_long_volume_5m_es_trade_only(self) -> None:
        assert is_trade_only("orderflow", "liq_long_volume_5m") is True

    def test_liq_signal_1h_es_trade_only(self) -> None:
        assert is_trade_only("orderflow", "liq_signal_1h") is True

    def test_liq_cascade_direction_es_trade_only(self) -> None:
        assert is_trade_only("orderflow", "liq_cascade_direction") is True


class TestNoEsTradeOnly:
    """Indicadores que SÍ funcionan en backtest — gate NUNCA debe marcarlos."""

    def test_delta_5m_no_es_trade_only(self) -> None:
        assert is_trade_only("orderflow", "delta_5m") is False

    def test_cvd_15m_no_es_trade_only(self) -> None:
        assert is_trade_only("orderflow", "cvd_15m") is False

    def test_imbalance_1h_no_es_trade_only(self) -> None:
        assert is_trade_only("orderflow", "imbalance_1h") is False

    def test_absorption_active_4h_no_es_trade_only(self) -> None:
        # absorption_active_* SÍ funciona vía period_close
        assert is_trade_only("orderflow", "absorption_active_4h") is False

    def test_absorption_ratio_5m_no_es_trade_only(self) -> None:
        assert is_trade_only("orderflow", "absorption_ratio_5m") is False

    def test_trapped_longs_active_4h_no_es_trade_only(self) -> None:
        assert is_trade_only("orderflow", "trapped_longs_active_4h") is False

    def test_trapped_shorts_active_1h_no_es_trade_only(self) -> None:
        assert is_trade_only("orderflow", "trapped_shorts_active_1h") is False

    # Falsos positivos conocidos — footprint comparte "vah"/"vpoc"/"val" pero funciona
    def test_footprint_vah_4h_no_es_trade_only(self) -> None:
        assert is_trade_only("orderflow", "footprint_vah_4h") is False

    def test_footprint_vpoc_5m_no_es_trade_only(self) -> None:
        assert is_trade_only("orderflow", "footprint_vpoc_5m") is False

    def test_footprint_val_1h_no_es_trade_only(self) -> None:
        assert is_trade_only("orderflow", "footprint_val_1h") is False

    # naked_vpoc_count y nearest_above/below sí funcionan
    def test_naked_vpoc_count_4h_no_es_trade_only(self) -> None:
        assert is_trade_only("general", "naked_vpoc_count_4h") is False

    def test_naked_vpoc_count_1D_no_es_trade_only(self) -> None:
        assert is_trade_only("general", "naked_vpoc_count_1D") is False

    def test_naked_vpoc_nearest_above_4h_no_es_trade_only(self) -> None:
        assert is_trade_only("general", "naked_vpoc_nearest_above_4h") is False

    def test_naked_vpoc_nearest_below_1D_no_es_trade_only(self) -> None:
        assert is_trade_only("general", "naked_vpoc_nearest_below_1D") is False

    # vwap session y TF cortos sí funcionan
    def test_vwap_session_no_es_trade_only(self) -> None:
        assert is_trade_only("general", "vwap_session") is False

    def test_vwap_5m_no_es_trade_only(self) -> None:
        assert is_trade_only("general", "vwap_5m") is False

    def test_vwap_1h_no_es_trade_only(self) -> None:
        assert is_trade_only("general", "vwap_1h") is False

    def test_vwap_4h_no_es_trade_only(self) -> None:
        assert is_trade_only("general", "vwap_4h") is False

    def test_vwap_1D_no_es_trade_only(self) -> None:
        assert is_trade_only("general", "vwap_1D") is False

    def test_vwap_session_position_no_es_trade_only(self) -> None:
        assert is_trade_only("general", "vwap_session_position") is False

    # Indicadores OHLCV y de volumen
    def test_ohlcv_close_no_es_trade_only(self) -> None:
        assert is_trade_only("general", "ohlcv_close") is False

    def test_volume_5m_percentile_no_es_trade_only(self) -> None:
        assert is_trade_only("general", "volume_5m_percentile") is False

    # Módulo depth — el gate solo cubre general y orderflow
    def test_depth_indicador_no_es_trade_only(self) -> None:
        assert is_trade_only("depth", "dom_imbalance") is False

    # Módulo desconocido
    def test_modulo_desconocido_no_es_trade_only(self) -> None:
        assert is_trade_only("custom_module", "foo_bar") is False


# ─── check_indicators_available ───────────────────────────────────────────────


class TestCheckIndicatorsAvailable:
    """check_indicators_available() recibe el dict de get_referenced_indicators_by_module()."""

    def test_lista_vacia_cuando_todo_ok(self) -> None:
        refs = {
            "general": {"ohlcv_close", "vwap_session", "vwap_4h"},
            "orderflow": {"delta_5m", "cvd_15m", "absorption_active_4h"},
        }
        result = check_indicators_available(refs)
        assert result == []

    def test_vah_1D_position_es_detectado(self) -> None:
        refs = {"general": {"vah_1D_position", "ohlcv_close"}}
        result = check_indicators_available(refs)
        assert result == ["general.vah_1D_position"]

    def test_sweep_detected_es_detectado(self) -> None:
        refs = {"orderflow": {"sweep_detected", "delta_5m"}}
        result = check_indicators_available(refs)
        assert result == ["orderflow.sweep_detected"]

    def test_liq_cascade_active_es_detectado(self) -> None:
        refs = {"orderflow": {"liq_cascade_active"}}
        result = check_indicators_available(refs)
        assert result == ["orderflow.liq_cascade_active"]

    def test_lista_ordenada_con_multiples_ofensores(self) -> None:
        refs = {
            "general": {"vah_1D_position", "vpoc_4h_tap", "vwap_session"},
            "orderflow": {"sweep_detected", "delta_5m", "liq_signal_1h"},
        }
        result = check_indicators_available(refs)
        # Debe estar ordenado lexicográficamente
        assert result == sorted(result)
        assert "general.vah_1D_position" in result
        assert "general.vpoc_4h_tap" in result
        assert "orderflow.sweep_detected" in result
        assert "orderflow.liq_signal_1h" in result
        # No debe incluir los válidos
        assert "general.vwap_session" not in result
        assert "orderflow.delta_5m" not in result

    def test_footprint_vah_no_es_falso_positivo(self) -> None:
        """footprint_vah_* comparte 'vah' pero NO es trade-only."""
        refs = {"orderflow": {"footprint_vah_4h", "footprint_vpoc_5m"}}
        result = check_indicators_available(refs)
        assert result == []

    def test_naked_vpoc_count_no_es_falso_positivo(self) -> None:
        """naked_vpoc_count_* comparte prefijo pero SÍ funciona en backtest."""
        refs = {"general": {"naked_vpoc_count_4h", "naked_vpoc_nearest_above_1D"}}
        result = check_indicators_available(refs)
        assert result == []

    def test_absorption_active_no_es_falso_positivo(self) -> None:
        """absorption_active_* comparte 'absorption' pero SÍ funciona vía period_close."""
        refs = {"orderflow": {"absorption_active_4h", "absorption_ratio_5m"}}
        result = check_indicators_available(refs)
        assert result == []

    def test_refs_vacio_retorna_lista_vacia(self) -> None:
        assert check_indicators_available({}) == []

    def test_module_sin_ofensores_no_interfiere(self) -> None:
        refs = {
            "general": {"ohlcv_close"},
            "orderflow": {"delta_5m"},
            "depth": {"dom_imbalance"},
        }
        assert check_indicators_available(refs) == []
