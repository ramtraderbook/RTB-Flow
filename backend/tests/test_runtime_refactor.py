"""Regresiones para el runtime refactor de ingest y UI."""

from __future__ import annotations

import asyncio
import threading
import time

from backend.main import AppState


def test_trade_events_are_processed_fifo() -> None:
    """El worker crítico debe preservar el orden FIFO de aggTrades."""

    async def run() -> None:
        state = AppState()
        processed: list[int] = []

        class _FakeDOM:
            def update_price(self, price: float) -> None:
                return None

            def process_trade(self, trade: dict) -> None:
                return None

            def apply_depth_update(self, depth: dict) -> None:
                return None

            def get_book_snapshot(self) -> dict:
                return {}

        class _FakeAggregator:
            async def process_trade(self, trade: dict) -> None:
                processed.append(trade["seq"])
                if trade["seq"] == 1:
                    await asyncio.sleep(0.05)

        class _FakeIndicators:
            async def process_trade(self, trade: dict) -> None:
                return None

            async def process_mark_price(self, data: dict) -> None:
                return None

            async def process_liquidation(self, data: dict) -> None:
                return None

        class _FakeAggressiveTracker:
            def add(self, trade: dict) -> None:
                return None

        state.dom_processor = _FakeDOM()  # type: ignore[assignment]
        state.aggregator = _FakeAggregator()  # type: ignore[assignment]
        state.indicator_registry = _FakeIndicators()  # type: ignore[assignment]
        state.aggressive_tracker = _FakeAggressiveTracker()  # type: ignore[assignment]

        worker = asyncio.create_task(state._critical_event_worker())
        try:
            state.enqueue_critical_event("trade", {"price": 100.0, "quantity": 1.0, "timestamp": 1, "seq": 1, "is_buyer_maker": False})
            state.enqueue_critical_event("trade", {"price": 101.0, "quantity": 1.0, "timestamp": 2, "seq": 2, "is_buyer_maker": False})
            state.enqueue_critical_event("trade", {"price": 102.0, "quantity": 1.0, "timestamp": 3, "seq": 3, "is_buyer_maker": False})

            await asyncio.wait_for(_wait_for_count(processed, 3), timeout=1.0)
            assert processed == [1, 2, 3]
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    asyncio.run(run())


def test_slow_ui_broadcast_does_not_block_critical_ingest() -> None:
    """Una UI lenta no debe frenar el procesamiento crítico de trades."""

    async def run() -> None:
        state = AppState()
        trade_processed = asyncio.Event()
        snapshot_started = threading.Event()

        class _FakeDOM:
            def update_price(self, price: float) -> None:
                return None

            def process_trade(self, trade: dict) -> None:
                return None

            def apply_depth_update(self, depth: dict) -> None:
                return None

            def get_book_snapshot(self) -> dict:
                return {"seq": 1}

            def build_snapshot(self) -> dict:
                snapshot_started.set()
                time.sleep(0.15)
                return {"seq": 99}

        class _FakeAggregator:
            async def process_trade(self, trade: dict) -> None:
                trade_processed.set()

        class _FakeIndicators:
            async def process_trade(self, trade: dict) -> None:
                return None

            async def process_mark_price(self, data: dict) -> None:
                return None

            async def process_liquidation(self, data: dict) -> None:
                return None

        class _FakeAggressiveTracker:
            def add(self, trade: dict) -> None:
                return None

        class _FakeWSManager:
            client_count = 1

            def send_dom_update(self, data: dict) -> None:
                return None

            def send_trade(self, data: dict) -> None:
                return None

        state.dom_processor = _FakeDOM()  # type: ignore[assignment]
        state.aggregator = _FakeAggregator()  # type: ignore[assignment]
        state.indicator_registry = _FakeIndicators()  # type: ignore[assignment]
        state.aggressive_tracker = _FakeAggressiveTracker()  # type: ignore[assignment]
        state.ws_manager_server = _FakeWSManager()  # type: ignore[assignment]

        critical_worker = asyncio.create_task(state._critical_event_worker())
        critical_ui_worker = asyncio.create_task(state._critical_ui_worker())
        discardable_ui_worker = asyncio.create_task(state._discardable_ui_worker())
        try:
            state.enqueue_ui_update("dom_update")
            await asyncio.to_thread(snapshot_started.wait)

            state.enqueue_critical_event("trade", {"price": 100.0, "quantity": 1.0, "timestamp": 1, "seq": 7, "is_buyer_maker": False})
            await asyncio.wait_for(trade_processed.wait(), timeout=0.5)

            assert trade_processed.is_set()
        finally:
            critical_worker.cancel()
            critical_ui_worker.cancel()
            discardable_ui_worker.cancel()
            await asyncio.gather(critical_worker, critical_ui_worker, discardable_ui_worker, return_exceptions=True)

    asyncio.run(run())


def test_critical_ui_events_survive_discardable_ui_backpressure() -> None:
    """Las señales críticas no deben ser desplazadas por tráfico DOM/trade."""

    async def run() -> None:
        state = AppState()
        snapshot_started = threading.Event()
        sent: list[str] = []

        class _FakeDOM:
            def update_price(self, price: float) -> None:
                return None

            def process_trade(self, trade: dict) -> None:
                return None

            def apply_depth_update(self, depth: dict) -> None:
                return None

            def get_book_snapshot(self) -> dict:
                return {"seq": 1}

            def build_snapshot(self) -> dict:
                snapshot_started.set()
                time.sleep(0.15)
                return {"seq": 99}

        class _FakeWSManager:
            client_count = 1

            def send_dom_update(self, data: dict) -> None:
                sent.append(f"dom:{data['seq']}")

            def send_trade(self, data: dict) -> None:
                sent.append(f"trade:{data['seq']}")

            def send_signal(self, data: dict) -> None:
                sent.append(f"signal:{data['id']}")

        state.dom_processor = _FakeDOM()  # type: ignore[assignment]
        state.ws_manager_server = _FakeWSManager()  # type: ignore[assignment]

        critical_ui_worker = asyncio.create_task(state._critical_ui_worker())
        discardable_ui_worker = asyncio.create_task(state._discardable_ui_worker())
        try:
            state.enqueue_ui_update("dom_update")
            await asyncio.to_thread(snapshot_started.wait)

            state.enqueue_ui_update("signal", {"id": "keep-me"})
            state.enqueue_ui_update("trade", {"seq": 7})

            await asyncio.wait_for(_wait_for_message(sent, "signal:keep-me"), timeout=1.0)
            await asyncio.wait_for(_wait_for_message(sent, "trade:7"), timeout=1.0)

            assert "signal:keep-me" in sent
            assert any(item.startswith("trade:") for item in sent)
        finally:
            critical_ui_worker.cancel()
            discardable_ui_worker.cancel()
            await asyncio.gather(critical_ui_worker, discardable_ui_worker, return_exceptions=True)

    asyncio.run(run())


async def _wait_for_count(items: list[int], expected: int) -> None:
    while len(items) < expected:
        await asyncio.sleep(0.01)


async def _wait_for_message(items: list[str], target: str) -> None:
    while target not in items:
        await asyncio.sleep(0.01)
