"""Determinismo sim-time de PullingDetector / StackingDetector (fidelity).

Invariante CORE (CLAUDE.md): prohibido `time.time()`/wall-clock en valores
que publica el pipeline. `pulling_significant_last["timestamp"]` (y su gemelo
`stacking_significant_last`, más `refreshing_levels[].last_seen`) deben
derivar del timestamp del EVENTO de depth que dispara el cálculo
(`BookChange.timestamp`, ms época: wall-clock en live ≡ sim-clock en
backtest) — nunca del reloj de pared del proceso.

Estos tests reproducen la misma secuencia sintética de book changes DOS veces
y exigen igualdad bit-exact de los indicadores publicados INCLUYENDO el campo
`timestamp` — sin excluir ni normalizar nada (la exclusión que necesitaban
`test_scheduler_gil_and_book_snapshot.py` / `test_depth_gil_yield_hook.py`
era el smell de este bug).

Run:
    python -m pytest backend/tests/test_depth_pulling_stacking_determinism.py -v
"""
from __future__ import annotations

from backend.indicators.base import IndicatorRegistry
from backend.indicators.depth.book_tracker import BookChange
from backend.indicators.depth.module import DepthModule
from backend.indicators.depth.pulling import PullingDetector
from backend.indicators.depth.stacking import StackingDetector

# Base sim-time (ms época) de la secuencia sintética — mismo orden de
# magnitud que un evento real de Binance, pero FIJO.
BASE_TS_MS = 1_700_000_000_000


def _change(
    price: float,
    change_type: str,
    qty_delta: float,
    ts_ms: float,
    side: str = "bid",
) -> BookChange:
    return BookChange(
        price=price,
        side=side,
        qty_before=max(0.0, 1.0 - qty_delta),
        qty_after=max(0.0, 1.0),
        qty_delta=qty_delta,
        change_type=change_type,
        trade_volume=0.0,
        timestamp=ts_ms,
    )


def _pulling_sequence() -> list[list[BookChange]]:
    """Secuencia fija: incluye un PULLING significativo (>= 0.5 BTC)."""
    return [
        [_change(50_000.0, "PULLING", -0.2, BASE_TS_MS)],
        [_change(50_100.0, "PULLING", -0.7, BASE_TS_MS + 1_000, side="ask")],
        [_change(49_900.0, "REMOVED_LEVEL", -0.9, BASE_TS_MS + 2_000)],
        [],  # snapshot sin cambios: el reloj de eventos no debe retroceder
        [_change(50_050.0, "PULLING", -0.3, BASE_TS_MS + 3_500, side="ask")],
    ]


def _stacking_sequence() -> list[list[BookChange]]:
    """Secuencia fija: execution + 3 stackings al mismo precio dentro de la
    ventana de refreshing (60s) → confirma refreshing y publica last_seen."""
    price = 50_000.0
    seq: list[list[BookChange]] = [
        [_change(price, "EXECUTION", -0.8, BASE_TS_MS)],
    ]
    for k in range(3):
        ts = BASE_TS_MS + 1_000 + k * 2_000
        seq.append([
            _change(price, "EXECUTION", -0.4, ts - 500),
            _change(price, "STACKING", 0.9, ts),
        ])
    return seq


class TestPullingDeterminism:
    def test_two_runs_bit_exact_including_timestamp(self) -> None:
        """Dos corridas del MISMO código sobre los MISMOS datos deben publicar
        indicadores idénticos — incluido pulling_significant_last["timestamp"]."""
        results = []
        for _ in range(2):
            det = PullingDetector()
            det.set_price(50_000.0)
            for changes in _pulling_sequence():
                det.on_book_changes(changes, {}, {})
            results.append(det.get_indicators())

        assert results[0] == results[1]
        sig = results[0]["pulling_significant_last"]
        assert sig is not None

    def test_published_timestamp_is_event_time_not_wall_clock(self) -> None:
        """El timestamp publicado deriva del BookChange.timestamp (sim-time,
        ms → s época), no de time.time() del proceso."""
        det = PullingDetector()
        det.set_price(50_000.0)
        for changes in _pulling_sequence():
            det.on_book_changes(changes, {}, {})

        sig = det.get_indicators()["pulling_significant_last"]
        assert sig is not None
        # Último PULLING significativo: REMOVED_LEVEL de 0.9 en BASE_TS_MS+2000.
        assert sig["timestamp"] == (BASE_TS_MS + 2_000) / 1000.0

    def test_window_prune_uses_event_clock(self) -> None:
        """Un evento fuera de la ventana de 5m por SIM-TIME queda excluido de
        los agregados aunque wall-clock apenas haya avanzado."""
        det = PullingDetector()
        det.set_price(50_000.0)
        det.on_book_changes([_change(50_000.0, "PULLING", -0.4, BASE_TS_MS)], {}, {})
        # 10 minutos DESPUÉS en sim-time (instantáneo en wall-clock).
        det.on_book_changes(
            [_change(50_100.0, "PULLING", -0.2, BASE_TS_MS + 600_000, side="ask")], {}, {}
        )
        ind = det.get_indicators()
        # El evento bid de BASE_TS_MS quedó fuera de la ventana de 5m por
        # sim-time; solo sobrevive el ask nuevo.
        assert ind["pulling_bid_volume_5m"] == 0.0
        assert ind["pulling_ask_volume_5m"] == 0.2

    def test_get_recent_significant_uses_event_clock(self) -> None:
        det = PullingDetector()
        det.on_book_changes([_change(50_000.0, "PULLING", -0.9, BASE_TS_MS)], {}, {})
        assert len(det.get_recent_significant(window_seconds=10.0)) == 1
        # Avanzar el reloj de eventos 30s en sim-time → fuera de la ventana de 10s.
        det.on_book_changes(
            [_change(50_100.0, "PULLING", -0.1, BASE_TS_MS + 30_000)], {}, {}
        )
        assert det.get_recent_significant(window_seconds=10.0) == []


class TestStackingDeterminism:
    def test_two_runs_bit_exact_including_timestamps(self) -> None:
        """Igualdad bit-exact incluyendo stacking_significant_last["timestamp"]
        y refreshing_levels[].last_seen."""
        results = []
        for _ in range(2):
            det = StackingDetector()
            det.set_price(50_000.0)
            for changes in _stacking_sequence():
                det.on_book_changes(changes, {}, {})
            results.append(det.get_indicators())

        assert results[0] == results[1]
        assert results[0]["stacking_significant_last"] is not None
        assert results[0]["refreshing_active"] is True

    def test_published_timestamps_are_event_time_not_wall_clock(self) -> None:
        det = StackingDetector()
        det.set_price(50_000.0)
        for changes in _stacking_sequence():
            det.on_book_changes(changes, {}, {})

        ind = det.get_indicators()
        sig = ind["stacking_significant_last"]
        assert sig is not None
        # Último STACKING significativo: 0.9 BTC en BASE_TS_MS+5000.
        assert sig["timestamp"] == (BASE_TS_MS + 5_000) / 1000.0
        levels = ind["refreshing_levels"]
        assert levels, "la secuencia debe confirmar refreshing"
        assert levels[0]["last_seen"] == (BASE_TS_MS + 5_000) / 1000.0

    def test_get_recent_significant_uses_event_clock(self) -> None:
        det = StackingDetector()
        det.on_book_changes([_change(50_000.0, "STACKING", 0.9, BASE_TS_MS)], {}, {})
        assert len(det.get_recent_significant(window_seconds=10.0)) == 1
        det.on_book_changes(
            [_change(50_100.0, "STACKING", 0.1, BASE_TS_MS + 30_000)], {}, {}
        )
        assert det.get_recent_significant(window_seconds=10.0) == []


class TestModuleEndToEndDeterminism:
    """Cadena completa: depth dict → BookTracker → detectores → registry.

    Cubre también el hop upstream: BookChange.timestamp del SEGUNDO snapshot
    no debe caer al fallback wall-clock del BookTracker (init sin sellar
    last_snapshot_time)."""

    @staticmethod
    def _depth_seq() -> list[dict]:
        return [
            {
                "timestamp": BASE_TS_MS,
                "bids": [[50_000.0, 1.0], [49_999.0, 2.0]],
                "asks": [[50_001.0, 1.5], [50_002.0, 0.5]],
            },
            {
                # Segundo snapshot: REMOVED_LEVEL de 2.0 BTC (bid 49_999) y
                # PULLING de 0.7 (ask 50_001) → significativos para pulling;
                # STACKING de 0.5 (bid 50_000) → significativo para stacking.
                "timestamp": BASE_TS_MS + 500,
                "bids": [[50_000.0, 1.5], [49_998.5, 3.0]],
                "asks": [[50_001.0, 0.8], [50_003.0, 2.0]],
            },
            {
                "timestamp": BASE_TS_MS + 1_000,
                "bids": [[50_000.0, 1.5], [49_998.5, 3.0]],
                "asks": [[50_001.0, 0.8]],
            },
        ]

    def _run(self) -> dict:
        registry = IndicatorRegistry()
        module = DepthModule(registry=registry)
        registry.register_module(module)
        for depth in self._depth_seq():
            module.process_depth_sync(depth)
        return registry.get_snapshot()

    def test_two_module_runs_bit_exact_without_exclusions(self) -> None:
        snap_a = self._run()
        snap_b = self._run()
        assert snap_a == snap_b

        depth = snap_a.get("depth", {})
        sig_pull = depth.get("pulling_significant_last")
        sig_stack = depth.get("stacking_significant_last")
        assert sig_pull is not None, "la secuencia debe producir pulling significativo"
        assert sig_stack is not None, "la secuencia debe producir stacking significativo"
        # BookChange.timestamp lleva el ts del snapshot ANTERIOR (convención
        # del BookTracker): los cambios del snapshot 2 sellan BASE_TS_MS y los
        # del snapshot 3 sellan BASE_TS_MS+500 — nunca wall-clock del proceso.
        assert sig_pull["timestamp"] in (BASE_TS_MS / 1000.0, (BASE_TS_MS + 500) / 1000.0)
        assert sig_stack["timestamp"] in (BASE_TS_MS / 1000.0, (BASE_TS_MS + 500) / 1000.0)
