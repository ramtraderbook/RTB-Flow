"""Regresiones de throughput para el hot path de trade processing."""

from __future__ import annotations

import asyncio
import time as pytime
from unittest.mock import Mock

import pytest

import backend.indicators.orderflow.module as orderflow_module
from backend.indicators.orderflow.module import OrderFlowModule


class _DummyRegistry:
    def get(self, module: str, indicator: str):  # noqa: D401 - helper de test
        return None


def test_orderflow_trade_publication_is_throttled_but_delta_stays_current(monkeypatch) -> None:
    """El hot path debe conservar el delta mientras reduce la publicación pesada."""

    async def run() -> None:
        module = OrderFlowModule(_DummyRegistry())
        publish_spy = Mock()
        monkeypatch.setattr(module, "_update_realtime_indicators", publish_spy)
        monkeypatch.setattr(pytime, "monotonic", lambda: 100.0)
        module._last_trade_publish_monotonic = 100.0

        trade = {
            "price": 100.0,
            "quantity": 0.25,
            "is_buyer_maker": False,
            "timestamp": 1_000,
        }

        await module.process_trade(trade)

        assert publish_spy.call_count == 0
        assert module.delta.get_current("5m")["delta"] == pytest.approx(0.25)
        assert module.get_value("delta_current_5m") == pytest.approx(0.25)
        assert module.cvd._cvd["5m"] == pytest.approx(0.25)

    asyncio.run(run())
