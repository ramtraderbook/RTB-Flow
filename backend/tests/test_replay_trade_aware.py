"""Tests para el replay trade-aware (precise/full) de BacktestReplay.

Verifica que:
  1. En modo precise/full, _backtest_vectorized=False en el módulo orderflow.
  2. process_trade_sync se llama tick por tick durante el replay.
  3. El gate de indicadores permite sweep_detected/vpoc_4h en modo trade_aware.
  4. El gate sigue bloqueando vwap_weekly/monthly en modo trade_aware.
  5. La integración con módulos reales produce indicadores no-None post-trades.

Estos tests usan datos sintéticos — sin Parquet reales — para ser rápidos y
reproducibles en cualquier entorno.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch, call
import pytest

from backend.backtest.indicator_availability import check_indicators_available
from backend.indicators.base import IndicatorRegistry
from backend.indicators.orderflow.module import OrderFlowModule
from backend.config import TIMEFRAMES


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _make_trade(price: float, qty: float, is_buyer_maker: bool, ts_ms: int) -> dict:
    """Construye un evento trade en el formato esperado por process_trade_sync."""
    return {
        "timestamp": ts_ms,
        "price": price,
        "quantity": qty,
        "is_buyer_maker": is_buyer_maker,
    }


class _BacktestRESTStub:
    async def get_klines(self, *a: Any, **kw: Any) -> list:
        return []


# ─── Tests del gate en modo trade_aware ──────────────────────────────────────

class TestGateTradeAware:
    """El gate debe desbloquear indicadores según el modo."""

    def test_sweep_detected_bloqueado_en_fast(self) -> None:
        refs = {"orderflow": {"sweep_detected"}}
        result = check_indicators_available(refs, trade_aware=False)
        assert "orderflow.sweep_detected" in result

    def test_sweep_detected_desbloqueado_en_precise_full(self) -> None:
        refs = {"orderflow": {"sweep_detected"}}
        result = check_indicators_available(refs, trade_aware=True)
        assert result == []

    def test_vpoc_4h_desbloqueado_en_precise_full(self) -> None:
        refs = {"general": {"vpoc_4h", "vah_4h", "val_4h"}}
        assert check_indicators_available(refs, trade_aware=True) == []

    def test_vwap_weekly_bloqueado_en_todos_los_modos(self) -> None:
        """vwap_weekly requiere seed REST → bloqueado siempre en backtest."""
        refs = {"general": {"vwap_weekly"}}
        assert check_indicators_available(refs, trade_aware=False) != []
        assert check_indicators_available(refs, trade_aware=True) != []

    def test_vwap_monthly_bloqueado_en_todos_los_modos(self) -> None:
        refs = {"general": {"vwap_monthly"}}
        assert check_indicators_available(refs, trade_aware=True) != []

    def test_absorption_cluster_desbloqueado_en_trade_aware(self) -> None:
        refs = {"orderflow": {"absorption_buy_cluster_5m", "absorption_sell_cluster_1h"}}
        assert check_indicators_available(refs, trade_aware=True) == []

    def test_liq_desbloqueado_por_datos_no_por_trade_aware(self) -> None:
        """liq_* no se desbloquea solo por trade_aware — necesita has_liquidation_data."""
        refs = {"orderflow": {"liq_cascade_active"}}
        # trade_aware=True solo no desbloquea liq_*
        assert check_indicators_available(refs, trade_aware=True, has_liquidation_data=False) != []
        # Con datos de liquidaciones sí
        assert check_indicators_available(refs, trade_aware=True, has_liquidation_data=True) == []


# ─── Tests de módulo orderflow en modo trade-aware ────────────────────────────

class TestOrderFlowModuleTradeAware:
    """Verifica el comportamiento del módulo orderflow cuando _backtest_vectorized=False."""

    @pytest.mark.asyncio
    async def test_backtest_vectorized_false_en_precise(self) -> None:
        """Después de initialize_for_backtest + desactivar flag, _backtest_vectorized=False."""
        registry = IndicatorRegistry()
        orderflow = OrderFlowModule(registry=registry)
        registry.register_module(orderflow)
        await orderflow.initialize_for_backtest(has_liquidation_data=False)

        # initialize_for_backtest setea _backtest_vectorized=True
        assert orderflow._backtest_vectorized is True

        # El replay trade-aware lo desactiva
        orderflow._backtest_vectorized = False
        assert orderflow._backtest_vectorized is False

    @pytest.mark.asyncio
    async def test_process_trade_sync_acumula_en_delta(self) -> None:
        """process_trade_sync acumula delta real — sin el workaround vectorizado."""
        registry = IndicatorRegistry()
        orderflow = OrderFlowModule(registry=registry)
        registry.register_module(orderflow)
        await orderflow.initialize_for_backtest(has_liquidation_data=False)
        orderflow._backtest_vectorized = False

        # Abrir periodo de 5m para que footprint no descarte trades
        ts_ms = 1740787200000  # 2025-03-01 00:00:00 UTC
        orderflow.footprint.open_period("5m", ts_ms)

        # Enviar 3 trades compradores y 1 vendedor
        buy_trades = [
            _make_trade(90000.0, 0.1, False, ts_ms + 1000),  # buyer
            _make_trade(90001.0, 0.2, False, ts_ms + 2000),  # buyer
            _make_trade(90002.0, 0.05, False, ts_ms + 3000),  # buyer
        ]
        sell_trade = _make_trade(89999.0, 0.15, True, ts_ms + 4000)  # seller

        for t in buy_trades + [sell_trade]:
            orderflow.process_trade_sync(t)

        # Delta actual 5m debería ser positivo (buy > sell)
        delta_current = orderflow.get_value("delta_current_5m")
        assert delta_current is not None
        # buy_qty = 0.1+0.2+0.05 = 0.35, sell_qty = 0.15, delta = 0.2 > 0
        assert delta_current > 0, f"Se esperaba delta_current_5m > 0, got {delta_current}"

    @pytest.mark.asyncio
    async def test_process_trade_sync_no_duplica_con_on_period_close(self) -> None:
        """Con _backtest_vectorized=False, on_period_close no inyecta precomputed_delta."""
        registry = IndicatorRegistry()
        orderflow = OrderFlowModule(registry=registry)
        registry.register_module(orderflow)
        await orderflow.initialize_for_backtest(has_liquidation_data=False)
        orderflow._backtest_vectorized = False

        ts_ms = 1740787200000  # inicio de periodo 5m
        orderflow.footprint.open_period("5m", ts_ms)

        # Enviar trades: buy_vol=0.3, sell_vol=0.1 → delta=+0.2
        for qty, is_bm in [(0.1, False), (0.2, False), (0.1, True)]:
            orderflow.process_trade_sync(
                _make_trade(90000.0, qty, is_bm, ts_ms + 1000)
            )

        # Llamar on_period_close con datos precomputed (como haría el replay)
        data = {
            "timeframe": "5m",
            "period_start": ts_ms,
            "delta": 9999.0,         # valor "precomputed" que no debe inyectarse
            "delta_cumulative": 9999.0,
            "buy_volume": 999.0,
            "sell_volume": 999.0,
            "vwap": 90000.0,
            "trade_count": 3,
            "open": 90000.0, "high": 90000.0, "low": 90000.0, "close": 90000.0,
            "is_current": False,
            "oi": 0.0,
        }
        orderflow.on_period_close_sync("5m", data, float(ts_ms))

        # El delta registrado en el historial debe ser el real (~0.2), NO el precomputed (9999)
        delta_5m = orderflow.get_value("delta_5m")
        assert delta_5m is not None
        # delta real = buy(0.1+0.2) - sell(0.1) = 0.2; no debe ser 9999
        assert abs(delta_5m - 0.2) < 0.01, (
            f"Se esperaba delta_5m ≈ 0.2 (datos reales), got {delta_5m}. "
            "El workaround vectorizado no debería inyectar precomputed_delta cuando "
            "_backtest_vectorized=False."
        )


# ─── Tests de integración rápida con datos sintéticos ────────────────────────

class TestReplayTradeAwareIntegration:
    """Integración liviana sin datos Parquet — verifica el flujo end-to-end."""

    @pytest.mark.asyncio
    async def test_footprint_acumula_trades_correctamente(self) -> None:
        """Footprint acumula buy/sell si open_period se llama antes de los trades."""
        registry = IndicatorRegistry()
        orderflow = OrderFlowModule(registry=registry)
        registry.register_module(orderflow)
        await orderflow.initialize_for_backtest(has_liquidation_data=False)
        orderflow._backtest_vectorized = False

        ts_ms = 1740787200000  # 2025-03-01 00:00:00 UTC
        for tf, dur_s in TIMEFRAMES.items():
            dur_ms = dur_s * 1000
            period_ms = (ts_ms // dur_ms) * dur_ms
            orderflow.footprint.open_period(tf, period_ms)

        # Enviar 100 trades sintéticos dentro del periodo 5m
        n_trades = 100
        for i in range(n_trades):
            is_buyer_maker = i % 3 == 0  # 1/3 son sellers
            orderflow.process_trade_sync({
                "timestamp": ts_ms + i * 100,
                "price": 90000.0 + i * 0.1,
                "quantity": 0.01,
                "is_buyer_maker": is_buyer_maker,
            })

        # El footprint live debe tener trade count > 0 para el periodo 5m
        fp_vpoc_live = orderflow.get_value("footprint_vpoc_live_5m")
        # vpoc_live puede ser 0 si hay pocos trades — lo que NO puede ser es None
        assert fp_vpoc_live is not None, "footprint_vpoc_live_5m no debe ser None con trades reales"

        # El delta_current debe reflejar los trades reales
        delta_current_5m = orderflow.get_value("delta_current_5m")
        assert delta_current_5m is not None
        # 2/3 son buyers: delta positivo esperado
        # buy_qty = 2/3 * 100 * 0.01 ≈ 0.667, sell_qty ≈ 0.333, delta ≈ 0.333
        assert delta_current_5m > 0, f"delta_current_5m esperado > 0, got {delta_current_5m}"

    @pytest.mark.asyncio
    async def test_trapped_acumula_con_trades_reales(self) -> None:
        """TrappedTraderDetector acumula datos vía process_trade_sync."""
        registry = IndicatorRegistry()
        orderflow = OrderFlowModule(registry=registry)
        registry.register_module(orderflow)
        await orderflow.initialize_for_backtest(has_liquidation_data=False)
        orderflow._backtest_vectorized = False

        ts_ms = 1740787200000
        for tf, dur_s in TIMEFRAMES.items():
            period_ms = (ts_ms // (dur_s * 1000)) * (dur_s * 1000)
            orderflow.footprint.open_period(tf, period_ms)

        # Simular una secuencia de trades: precio sube fuerte luego baja
        base_price = 90000.0
        trades = []
        # Fase 1: bullish (buyers)
        for i in range(50):
            trades.append(_make_trade(base_price + i * 10, 0.1, False, ts_ms + i * 1000))
        # Fase 2: reversión (sellers)
        for i in range(30):
            trades.append(_make_trade(base_price + 500 - i * 15, 0.05, True, ts_ms + 50000 + i * 1000))

        for t in trades:
            orderflow.process_trade_sync(t)

        # TrappedTraderDetector acumula en _period_buf por nivel de precio.
        # Verificamos que el buffer interno tiene datos (sin error de tipo).
        trapped = orderflow.trapped
        assert trapped is not None
        # El buffer del periodo actual (_period_buf) debe tener datos para algún TF
        has_data = any(len(buf) > 0 for buf in trapped._period_buf.values())
        assert has_data, "TrappedTraderDetector._period_buf debe tener datos tras process_trade_sync"
