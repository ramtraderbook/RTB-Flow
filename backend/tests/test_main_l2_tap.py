"""Tests para el tap del L2 raw recorder en AppState._handle_critical_event (PR4, C1).

`_handle_critical_event` procesa eventos "depth" en orden: aplica el update al
DOMProcessor, alimenta el DepthHFRecorder, alimenta el DepthL2RawRecorder (el
"tap"), y recién DESPUÉS empuja al IndicatorScheduler + hace el broadcast DOM
al frontend. `_critical_event_worker` atrapa excepciones a nivel de WORKER
(loguea y descarta TODO el evento) — así que una excepción sin capturar en el
tap del recorder (checkpoint_due/copy_book_raw/on_depth) tira abajo el
resto del procesamiento de ESE evento: el push al scheduler y el broadcast DOM
nunca corren, aunque el fallo esté aislado al recorder.

El fix envuelve SOLO el tap del L2 recorder en try/except con logging
rate-limited, para que una excepción del recorder no descarte el push al
scheduler ni el broadcast DOM.

Run:
    python -m pytest backend/tests/test_main_l2_tap.py -v
"""
from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from backend.main import AppState


def _build_state_for_depth_event() -> AppState:
    """AppState con solo los componentes necesarios para procesar un evento
    "depth", el resto mockeado/deshabilitado para aislar el tap del recorder."""
    state = AppState()

    state.dom_processor = MagicMock()
    state.dom_processor.apply_depth_update.return_value = True
    state.dom_processor.is_book_valid.return_value = True
    # B4: el hot path depth usa copy_book_raw() (forma cruda dict);
    # get_book_snapshot() queda solo para el fallback legacy sin scheduler.
    state.dom_processor.copy_book_raw.return_value = {"bids": {}, "asks": {}, "timestamp": 0}
    state.dom_processor.get_book_snapshot.return_value = {"bids": [], "asks": []}

    state.signal_engine = None
    state.depth_hf_recorder = None

    state.indicator_scheduler = MagicMock()
    state.enqueue_ui_update = MagicMock()

    return state


def _depth_event(ts_ms: int = 1_000) -> dict:
    return {"type": "depth", "data": {"timestamp": ts_ms}}


class TestL2TapExceptionDoesNotSkipDownstreamWork:
    """Task 4.3 (RED) / 4.4 (GREEN)."""

    def test_checkpoint_due_raising_does_not_skip_scheduler_push_or_broadcast(self):
        state = _build_state_for_depth_event()

        recorder = MagicMock()
        recorder.is_running = True
        recorder.checkpoint_due.side_effect = RuntimeError("boom: checkpoint_due")
        state.depth_l2_raw_recorder = recorder

        # Must NOT raise out of _handle_critical_event — the tap failure must
        # be isolated, not propagate and abort the whole event.
        asyncio.run(state._handle_critical_event(_depth_event()))

        assert state.indicator_scheduler.push_depth.call_count == 1, (
            "A recorder tap exception must not skip the indicator-scheduler push"
        )
        broadcast_calls = [
            call for call in state.enqueue_ui_update.call_args_list
            if call.args and call.args[0] == "dom_update"
        ]
        assert len(broadcast_calls) == 1, (
            "A recorder tap exception must not skip the DOM broadcast"
        )

    def test_copy_book_raw_raising_does_not_skip_scheduler_push_or_broadcast(self):
        state = _build_state_for_depth_event()

        recorder = MagicMock()
        recorder.is_running = True
        recorder.checkpoint_due.return_value = True
        state.depth_l2_raw_recorder = recorder

        # dom_processor.copy_book_raw() is called BOTH for the recorder tap
        # (only when checkpoint_due) AND for the scheduler push — raise only
        # on the first call (the tap), succeed on the second (scheduler push).
        state.dom_processor.copy_book_raw.side_effect = [
            RuntimeError("boom: copy_book_raw"),
            {"bids": {}, "asks": {}, "timestamp": 0},
        ]

        asyncio.run(state._handle_critical_event(_depth_event()))

        assert state.indicator_scheduler.push_depth.call_count == 1
        broadcast_calls = [
            call for call in state.enqueue_ui_update.call_args_list
            if call.args and call.args[0] == "dom_update"
        ]
        assert len(broadcast_calls) == 1

    def test_on_depth_raising_does_not_skip_scheduler_push_or_broadcast(self):
        state = _build_state_for_depth_event()

        recorder = MagicMock()
        recorder.is_running = True
        recorder.checkpoint_due.return_value = False
        recorder.on_depth.side_effect = RuntimeError("boom: on_depth")
        state.depth_l2_raw_recorder = recorder

        asyncio.run(state._handle_critical_event(_depth_event()))

        assert state.indicator_scheduler.push_depth.call_count == 1
        broadcast_calls = [
            call for call in state.enqueue_ui_update.call_args_list
            if call.args and call.args[0] == "dom_update"
        ]
        assert len(broadcast_calls) == 1

    def test_on_depth_raising_reports_via_record_tap_error(self):
        """G2 regression: an isolated tap exception must be reported through
        `record_tap_error()` so it surfaces in get_status() -- not just a
        rate-limited log line nobody polls."""
        state = _build_state_for_depth_event()

        recorder = MagicMock()
        recorder.is_running = True
        recorder.checkpoint_due.return_value = False
        boom = RuntimeError("boom: on_depth")
        recorder.on_depth.side_effect = boom
        state.depth_l2_raw_recorder = recorder

        asyncio.run(state._handle_critical_event(_depth_event()))

        recorder.record_tap_error.assert_called_once_with(boom)

    def test_healthy_recorder_tap_still_runs_normally(self):
        """Regression: no tap failure -> on_depth is still called as before."""
        state = _build_state_for_depth_event()

        recorder = MagicMock()
        recorder.is_running = True
        recorder.checkpoint_due.return_value = True
        state.depth_l2_raw_recorder = recorder

        asyncio.run(state._handle_critical_event(_depth_event()))

        assert recorder.on_depth.call_count == 1
        assert state.indicator_scheduler.push_depth.call_count == 1
