"""Tests bit-exact para H5 (resync REST del DOM fuera del event loop).

`_parse_depth_snapshot` (función pura de módulo en backend.main) hace el
`json.loads` + build de dicts float que antes corría inline en
`_periodic_depth_rest_fetch`. `DOMProcessor.swap_book` reemplaza el libro
de forma atómica con el MISMO post-estado que `initialize_book`. Ningún
test acá toca un path de backtest/replay — H5 es exclusivamente del carril
live (ver docstring de `swap_book`/`get_depth_raw`).

Run:
    python -m pytest backend/tests/test_dom_resync_offload.py -v
"""
from __future__ import annotations

import asyncio
import contextlib
import json

import backend.main as main_mod
from backend.engine.dom import DOMProcessor
from backend.main import _parse_depth_snapshot


# ── (a) swap_book == initialize_book, mismo post-estado ──────────────────


class TestSwapBookMatchesInitializeBook:
    def test_swap_book_produces_identical_state_to_initialize_book(self) -> None:
        bids = [[100.0, 1.0], [99.0, 0.0], [98.0, 2.5]]  # incluye qty=0 a filtrar
        asks = [[101.0, 1.5], [102.0, 0.0]]

        proc_init = DOMProcessor()
        proc_init.initialize_book(bids, asks)

        filtered_bids = {p: q for p, q in bids if q > 0}
        filtered_asks = {p: q for p, q in asks if q > 0}
        proc_swap = DOMProcessor()
        proc_swap.swap_book(filtered_bids, filtered_asks)

        assert proc_swap._bids == proc_init._bids
        assert proc_swap._asks == proc_init._asks
        assert proc_swap._last_update_id == proc_init._last_update_id
        assert proc_swap._book_valid == proc_init._book_valid
        assert proc_swap._initialized == proc_init._initialized
        assert proc_init.is_book_valid()
        assert proc_swap.is_book_valid()

    def test_initialize_book_now_delegates_to_swap_book_without_changing_contract(self) -> None:
        """Regresión: `initialize_book` sigue filtrando qty<=0 igual que
        siempre, aunque internamente delegue a `swap_book`."""
        proc = DOMProcessor()
        proc.initialize_book(
            bids=[[10.0, 5.0], [9.0, 0.0]],
            asks=[[11.0, 0.0], [12.0, 3.0]],
        )
        assert proc._bids == {10.0: 5.0}
        assert proc._asks == {12.0: 3.0}


# ── Parseo puro fuera del loop ─────────────────────────────────────────


class TestParseDepthSnapshot:
    def test_parse_depth_snapshot_filters_zero_qty_like_initialize_book(self) -> None:
        raw = json.dumps(
            {
                "bids": [["100.5", "1.2"], ["99.0", "0"]],
                "asks": [["101.0", "0.5"], ["103.25", "0.0"]],
            }
        ).encode()

        bids, asks = _parse_depth_snapshot(raw)

        assert bids == {100.5: 1.2}
        assert asks == {101.0: 0.5}

    def test_parse_depth_snapshot_output_feeds_swap_book_bit_exact(self) -> None:
        """El output de `_parse_depth_snapshot` alimentado a `swap_book` debe
        producir el MISMO book que `initialize_book` recibiendo la forma
        lista original (mismo contrato de filtrado, otra ruta)."""
        raw_bids = [["100.5", "1.2"], ["99.0", "3.4"]]
        raw_asks = [["101.0", "0.5"]]
        raw = json.dumps({"bids": raw_bids, "asks": raw_asks}).encode()

        proc_legacy = DOMProcessor()
        proc_legacy.initialize_book(
            bids=[[float(p), float(q)] for p, q in raw_bids],
            asks=[[float(p), float(q)] for p, q in raw_asks],
        )

        bids, asks = _parse_depth_snapshot(raw)
        proc_offloaded = DOMProcessor()
        proc_offloaded.swap_book(bids, asks)

        assert proc_offloaded._bids == proc_legacy._bids
        assert proc_offloaded._asks == proc_legacy._asks


# ── (b) resync corre el parseo en executor + diff-ordering preservado ────


class TestPeriodicDepthRestFetchOffload:
    def test_resync_offloads_parse_to_executor_and_applies_swap(self, monkeypatch) -> None:
        """El parseo debe pasar por `run_in_executor` con `_parse_depth_snapshot`
        como función pura — el loop nunca ejecuta el json.loads/comprehensions
        inline."""

        async def run() -> None:
            state = main_mod.state
            monkeypatch.setattr(state, "dom_processor", DOMProcessor())
            # Fresh Event() atado al loop de ESTE asyncio.run() — el objeto
            # module-level pudo quedar atado a un loop de un test anterior.
            monkeypatch.setattr(state, "_dom_resync_event", asyncio.Event())
            state._dom_resync_event.set()

            raw = json.dumps(
                {"bids": [["200.0", "5.0"]], "asks": [["210.0", "5.0"]]}
            ).encode()

            class _FakeRestClient:
                async def get_depth_raw(self, symbol: str, limit: int) -> bytes:
                    return raw

            monkeypatch.setattr(state, "rest_client", _FakeRestClient())

            loop = asyncio.get_running_loop()
            executor_calls: list[tuple] = []
            real_run_in_executor = loop.run_in_executor

            async def spy_run_in_executor(executor, fn, *args):
                executor_calls.append((executor, fn))
                return await real_run_in_executor(executor, fn, *args)

            monkeypatch.setattr(loop, "run_in_executor", spy_run_in_executor)

            task = asyncio.create_task(main_mod._periodic_depth_rest_fetch())
            try:
                # Esperar a que se aplique el swap (book pasa a tener 200.0/210.0).
                for _ in range(50):
                    if state.dom_processor._bids:
                        break
                    await asyncio.sleep(0.01)
            finally:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

            assert executor_calls, "el parseo NO pasó por run_in_executor"
            assert executor_calls[0][1] is main_mod._parse_depth_snapshot
            assert state.dom_processor._bids == {200.0: 5.0}
            assert state.dom_processor._asks == {210.0: 5.0}
            assert state.dom_processor._last_update_id is None
            assert state.dom_processor.is_book_valid()

        asyncio.run(run())

    def test_diff_ordering_around_resync_swap_is_preserved(self, monkeypatch) -> None:
        """Semántica de ordering NO cambiada por H5:
        - Un diff pre-swap con gap de secuencia se DESCARTA (False, book
          crudo sin tocar) — mismo comportamiento que siempre tuvo
          `apply_depth_update` ante una discontinuidad.
        - El swap reemplaza el libro entero y resetea el baseline de secuencia.
        - El primer diff post-swap fija el nuevo baseline sin importar su
          `prev_final_update_id` (alineación pragmática, sin cambios)."""

        async def run() -> None:
            state = main_mod.state
            proc = DOMProcessor()
            proc.initialize_book(bids=[[50.0, 1.0]], asks=[[60.0, 1.0]])
            proc.apply_depth_update(
                {
                    "first_update_id": 1, "final_update_id": 1,
                    "prev_final_update_id": -1,
                    "bids": [], "asks": [], "timestamp": 1,
                }
            )
            assert proc._last_update_id == 1
            assert proc.is_book_valid()
            monkeypatch.setattr(state, "dom_processor", proc)
            monkeypatch.setattr(state, "_dom_resync_event", asyncio.Event())

            raw = json.dumps(
                {"bids": [["200.0", "5.0"]], "asks": [["210.0", "5.0"]]}
            ).encode()

            class _FakeRestClient:
                async def get_depth_raw(self, symbol: str, limit: int) -> bytes:
                    return raw

            monkeypatch.setattr(state, "rest_client", _FakeRestClient())

            parse_started = asyncio.Event()
            release_parse = asyncio.Event()

            async def slow_run_in_executor(executor, fn, *args):
                parse_started.set()
                await release_parse.wait()
                return fn(*args)

            loop = asyncio.get_running_loop()
            monkeypatch.setattr(loop, "run_in_executor", slow_run_in_executor)

            state._dom_resync_event.set()
            task = asyncio.create_task(main_mod._periodic_depth_rest_fetch())
            try:
                await asyncio.wait_for(parse_started.wait(), timeout=1.0)

                # Diff PRE-swap con gap de secuencia (prev_u=40 != last_u=1) —
                # se descarta, el book crudo queda intacto.
                applied_pre = proc.apply_depth_update(
                    {
                        "first_update_id": 50, "final_update_id": 50,
                        "prev_final_update_id": 40,
                        "bids": [[999.0, 9.0]], "asks": [], "timestamp": 2,
                    }
                )
                assert applied_pre is False
                assert not proc.is_book_valid()
                assert proc._bids == {50.0: 1.0}

                release_parse.set()
                for _ in range(50):
                    if proc._bids == {200.0: 5.0}:
                        break
                    await asyncio.sleep(0.01)

                assert proc._bids == {200.0: 5.0}
                assert proc._asks == {210.0: 5.0}
                assert proc._last_update_id is None
                assert proc.is_book_valid()

                # Primer diff POST-swap: fija baseline pese a prev_u arbitrario.
                applied_post = proc.apply_depth_update(
                    {
                        "first_update_id": 500, "final_update_id": 500,
                        "prev_final_update_id": 999,
                        "bids": [[201.0, 1.0]], "asks": [], "timestamp": 3,
                    }
                )
                assert applied_post is True
                assert proc._last_update_id == 500
                assert proc._bids == {200.0: 5.0, 201.0: 1.0}
            finally:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

        asyncio.run(run())

    def test_periodic_resync_swap_discards_valid_diffs_applied_during_parse_window(
        self, monkeypatch
    ) -> None:
        """PIN del trade-off aceptado de H5 (resync PERIÓDICO, libro VÁLIDO).

        Durante la ventana off-loop del parseo (~5-20ms), un diff WS con
        cadena VÁLIDA sí se aplica al libro vivo (esto NO pasaba antes de
        H5: el parseo on-loop bloqueaba el loop). El `swap_book` posterior
        lo DESCARTA: el snapshot REST gana y el post-estado es EXACTAMENTE
        el snapshot (no snapshot+diff). Acotado y auto-corregible (diffs de
        Binance absolutos por nivel) — misma semántica "sin buffer
        pre-snapshot" que `initialize_book`. Si un refactor futuro cambia
        esta semántica silenciosamente (ej: buffer de diffs, o el diff
        sobrevive al swap), este test lo caza."""

        async def run() -> None:
            state = main_mod.state
            proc = DOMProcessor()
            proc.initialize_book(bids=[[50.0, 1.0]], asks=[[60.0, 1.0]])
            proc.apply_depth_update(
                {
                    "first_update_id": 1, "final_update_id": 1,
                    "prev_final_update_id": -1,
                    "bids": [], "asks": [], "timestamp": 1,
                }
            )
            assert proc._last_update_id == 1
            assert proc.is_book_valid()
            monkeypatch.setattr(state, "dom_processor", proc)
            monkeypatch.setattr(state, "_dom_resync_event", asyncio.Event())

            raw = json.dumps(
                {"bids": [["200.0", "5.0"]], "asks": [["210.0", "5.0"]]}
            ).encode()

            class _FakeRestClient:
                async def get_depth_raw(self, symbol: str, limit: int) -> bytes:
                    return raw

            monkeypatch.setattr(state, "rest_client", _FakeRestClient())

            parse_started = asyncio.Event()
            release_parse = asyncio.Event()

            async def slow_run_in_executor(executor, fn, *args):
                parse_started.set()
                await release_parse.wait()
                return fn(*args)

            loop = asyncio.get_running_loop()
            monkeypatch.setattr(loop, "run_in_executor", slow_run_in_executor)

            # Caso PERIÓDICO: sin gap previo — NO seteamos el resync event;
            # el fetch se dispara por el timeout de 60s (acá lo forzamos
            # parcheando wait_for para simular el timeout inmediato).
            real_wait_for = asyncio.wait_for
            fired_once = asyncio.Event()

            async def timeout_once(awaitable, timeout):
                if timeout == 60.0 and not fired_once.is_set():
                    fired_once.set()
                    # Consumir el awaitable para no dejar coroutine colgada.
                    inner = asyncio.ensure_future(awaitable)
                    inner.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await inner
                    raise asyncio.TimeoutError
                return await real_wait_for(awaitable, timeout)

            monkeypatch.setattr(main_mod.asyncio, "wait_for", timeout_once)

            task = asyncio.create_task(main_mod._periodic_depth_rest_fetch())
            try:
                await real_wait_for(parse_started.wait(), timeout=1.0)

                # Diff con cadena VÁLIDA (prev_u=1 == last_u=1) DURANTE la
                # ventana del parseo: SÍ se aplica al libro vivo.
                applied_mid = proc.apply_depth_update(
                    {
                        "first_update_id": 2, "final_update_id": 2,
                        "prev_final_update_id": 1,
                        "bids": [[55.0, 7.0]], "asks": [], "timestamp": 2,
                    }
                )
                assert applied_mid is True
                assert proc.is_book_valid()
                assert proc._bids == {50.0: 1.0, 55.0: 7.0}
                assert proc._last_update_id == 2

                release_parse.set()
                for _ in range(50):
                    if proc._bids == {200.0: 5.0}:
                        break
                    await asyncio.sleep(0.01)

                # El swap DESCARTA el diff aplicado en la ventana: el
                # post-estado es EXACTAMENTE el snapshot (55.0 NO sobrevive)
                # y el baseline de secuencia queda reseteado — determinístico.
                assert proc._bids == {200.0: 5.0}
                assert proc._asks == {210.0: 5.0}
                assert 55.0 not in proc._bids
                assert proc._last_update_id is None
                assert proc.is_book_valid()

                # Auto-corrección: el siguiente diff (absoluto por nivel)
                # re-publica el nivel y fija el nuevo baseline sin gap.
                applied_post = proc.apply_depth_update(
                    {
                        "first_update_id": 3, "final_update_id": 3,
                        "prev_final_update_id": 2,
                        "bids": [[55.0, 7.0]], "asks": [], "timestamp": 3,
                    }
                )
                assert applied_post is True
                assert proc._bids == {200.0: 5.0, 55.0: 7.0}
                assert proc._last_update_id == 3
            finally:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

        asyncio.run(run())
