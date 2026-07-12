"""H9.3 — forceOrder (liquidaciones) debe tocar el FreshnessTracker.

Antes de esto, `_on_liquidation` en `backend/main.py` grababa el evento en el
LiquidationRecorder y lo encolaba para la UI, pero NUNCA llamaba
`touch_source("forceOrder", ...)` — era el único stream crítico sin
vigilancia de staleness (ver `backend/signals/freshness.py` para el resto
de la cobertura: aggTrade, depth, markPrice, open_interest, top_traders,
ob_depth, bar_close_*).
"""
from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import backend.main as main_module


def test_on_liquidation_touches_force_order_freshness(monkeypatch) -> None:
    fake_state = MagicMock()
    fake_state.liquidation_recorder = None
    fake_state.signal_engine = MagicMock()
    fake_state.enqueue_critical_event = MagicMock()

    monkeypatch.setattr(main_module, "state", fake_state)

    liq = {
        "timestamp": 1_700_000_000_000,
        "price": 65000.0,
        "quantity": 0.5,
        "side": "SELL",
        "order_type": "LIMIT",
    }

    asyncio.run(main_module._on_liquidation(liq))

    fake_state.signal_engine.touch_source.assert_called_once_with(
        "forceOrder", liq["timestamp"]
    )
    fake_state.enqueue_critical_event.assert_called_once_with("liquidation", liq)


def test_on_liquidation_does_not_touch_freshness_without_signal_engine(monkeypatch) -> None:
    """Sin signal_engine inicializado (arranque temprano), no debe explotar."""
    fake_state = MagicMock()
    fake_state.liquidation_recorder = None
    fake_state.signal_engine = None
    fake_state.enqueue_critical_event = MagicMock()

    monkeypatch.setattr(main_module, "state", fake_state)

    liq = {"timestamp": 1_700_000_000_000, "price": 1.0, "quantity": 1.0,
           "side": "BUY", "order_type": "LIMIT"}

    asyncio.run(main_module._on_liquidation(liq))  # no debe lanzar

    fake_state.enqueue_critical_event.assert_called_once_with("liquidation", liq)
