"""Tests bit-exact para B4 (snapshot del book fuera del loop) y B3 (yield del GIL).

B4: `DOMProcessor.copy_book_raw()` (copia C-level en el loop) +
`materialize_snapshot()` (comprensión legacy VERBATIM, corre en el worker
thread del scheduler). La única diferencia permitida es DÓNDE corre la
materialización — nunca QUÉ se computa. Cada test acá compara contra un
oráculo legacy congelado (la expresión original de `get_book_snapshot()`),
incluyendo el orden de las listas (dict de CPython preserva insertion order).

B3: `IndicatorScheduler._maybe_yield()` — cede el GIL con `time.sleep(>0)`
cuando el cómputo continuo supera el budget. Cambio de interleaving puro:
mismas llamadas, mismo orden, solo se intercala un sleep.

Run:
    python -m pytest backend/tests/test_scheduler_gil_and_book_snapshot.py -v
"""
from __future__ import annotations

import asyncio
import random
import tempfile
import time

from backend.engine.dom import DOMProcessor
from backend.indicators.base import IndicatorRegistry
from backend.indicators.depth.module import DepthModule
from backend.recorder.depth_l2_raw_recorder import DepthL2RawRecorder
from backend.utils.indicator_scheduler import IndicatorScheduler


# ── Oráculo legacy (VERBATIM de la implementación histórica) ─────────────

def _legacy_get_book_snapshot(processor: DOMProcessor) -> dict:
    """Copia VERBATIM de la expresión legacy de get_book_snapshot().

    Se mantiene acá como oráculo independiente: si la implementación
    productiva cambia QUÉ computa (no solo dónde), este test lo caza.
    """
    return {
        "bids": [[price, round(qty, 4)] for price, qty in processor._bids.items() if qty > 0],
        "asks": [[price, round(qty, 4)] for price, qty in processor._asks.items() if qty > 0],
        "timestamp": processor._last_depth_timestamp,
    }


# ── Fixtures sintéticas ──────────────────────────────────────────────────

def _build_processor_with_random_book(
    seed: int, n_levels: int = 3_000, n_diffs: int = 300
) -> DOMProcessor:
    """DOMProcessor con book grande randomizado + diffs randomizados aplicados.

    Los diffs mezclan updates, deletes (qty=0) y niveles nuevos para
    randomizar el insertion order de los dicts internos — el orden de las
    listas materializadas depende de ese orden, así que el test lo cubre.
    """
    rng = random.Random(seed)
    proc = DOMProcessor()

    bid_prices = [round(50_000.0 - i * 0.5, 1) for i in range(n_levels)]
    ask_prices = [round(50_000.5 + i * 0.5, 1) for i in range(n_levels)]
    proc.initialize_book(
        bids=[[p, rng.uniform(0.00001, 80.0)] for p in bid_prices],
        asks=[[p, rng.uniform(0.00001, 80.0)] for p in ask_prices],
    )

    last_u = 0
    for i in range(n_diffs):
        bids_diff: list[list[float]] = []
        asks_diff: list[list[float]] = []
        for _ in range(rng.randint(1, 20)):
            side = bids_diff if rng.random() < 0.5 else asks_diff
            base = bid_prices if side is bids_diff else ask_prices
            action = rng.random()
            if action < 0.15:
                # Delete de un nivel existente
                side.append([rng.choice(base), 0.0])
            elif action < 0.30:
                # Nivel NUEVO (cambia insertion order)
                offset = round(rng.uniform(1_600.0, 3_200.0), 1)
                price = 50_000.0 - offset if side is bids_diff else 50_000.5 + offset
                side.append([round(price, 1), rng.uniform(0.00001, 25.0)])
            else:
                # Update de qty (con >4 decimales para ejercitar round(q, 4))
                side.append([rng.choice(base), rng.uniform(0.00001, 120.0)])
        first_u = last_u + 1
        final_u = first_u + rng.randint(0, 5)
        proc.apply_depth_update(
            {
                "timestamp": 1_700_000_000_000 + i * 100,
                "first_update_id": first_u,
                "final_update_id": final_u,
                "prev_final_update_id": last_u if i > 0 else -1,
                "bids": bids_diff,
                "asks": asks_diff,
            }
        )
        last_u = final_u

    assert proc.is_book_valid()
    return proc


def _synthetic_trades(seed: int, n: int = 2_000) -> list[dict]:
    """Trades sintéticos determinísticos (timestamps de exchange, no wall-clock)."""
    rng = random.Random(seed)
    trades = []
    for i in range(n):
        trades.append(
            {
                "price": round(50_000.0 + rng.uniform(-500.0, 500.0), 1),
                "quantity": round(rng.uniform(0.0001, 3.0), 4),
                "timestamp": 1_700_000_000_000 + i * 37,
                "is_buyer_maker": rng.random() < 0.5,
            }
        )
    return trades


# ── Test 1 — B4: materialize(copy_raw) == legacy, bit-exact + orden ──────

class TestBookSnapshotBitExact:
    def test_materialize_of_raw_copy_matches_legacy_snapshot_bit_exact(self) -> None:
        proc = _build_processor_with_random_book(seed=1234)

        frozen_legacy = _legacy_get_book_snapshot(proc)

        raw = proc.copy_book_raw()
        materialized = DOMProcessor.materialize_snapshot(raw)

        # == anidado sobre floats = bit-exact; == de listas = orden incluido.
        assert materialized == frozen_legacy
        # La API síncrona sigue siendo el oráculo de referencia (fallback legacy).
        assert proc.get_book_snapshot() == frozen_legacy

    def test_raw_copy_is_frozen_against_later_book_mutations(self) -> None:
        """La copia cruda no debe ver mutaciones posteriores del book vivo."""
        proc = _build_processor_with_random_book(seed=77, n_levels=50, n_diffs=10)
        raw = proc.copy_book_raw()
        frozen = DOMProcessor.materialize_snapshot(raw)

        proc.apply_diff(bids=[[49_999.5, 999.0]], asks=[[50_001.0, 0.0]])

        assert DOMProcessor.materialize_snapshot(raw) == frozen

    def test_copy_book_raw_returns_raw_dict_form(self) -> None:
        proc = _build_processor_with_random_book(seed=5, n_levels=10, n_diffs=3)
        raw = proc.copy_book_raw()
        assert isinstance(raw["bids"], dict)
        assert isinstance(raw["asks"], dict)
        assert raw["timestamp"] == proc._last_depth_timestamp


def _normalize_snapshot(snap: dict) -> dict:
    """Neutraliza el ÚNICO campo wall-clock conocido embebido en un value.

    `pulling_significant_last["timestamp"]` es un sello wall-clock de display
    del PullingDetector (Módulo 3.2 live-only, sin portar a Nautilus): dos
    runs secuenciales del MISMO código jamás pueden coincidir en él porque
    corren en instantes distintos — artefacto de correr código live dos
    veces, no una divergencia old-path vs new-path. Todo lo demás se compara
    bit-exact sin tocar.
    """
    import copy

    out = copy.deepcopy(snap)
    entry = out.get("depth", {}).get("pulling_significant_last")
    if isinstance(entry, dict):
        entry.pop("timestamp", None)
    return out


# ── Test 2 — B4: identidad de indicadores depth OLD path vs NEW path ────

def _feed_depth_module(module: DepthModule, trades: list[dict], depth_seq: list[dict]) -> None:
    """Reproduce el orden del ciclo del scheduler: trades → depth (x N ciclos)."""
    for trade in trades:
        module.process_trade_sync(trade)
    for depth in depth_seq:
        module.process_depth_sync(depth)


class TestDepthIndicatorIdentity:
    def test_depth_indicators_identical_via_old_and_new_path(self) -> None:
        """OLD: materializado en el loop (legacy). NEW: crudo → materializado en
        el worker. `process_depth_sync` recibe la MISMA forma lista en ambos —
        los valores publicados en el registry deben ser idénticos (bit-exact)."""
        trades = _synthetic_trades(seed=42, n=500)

        # Secuencia de books: snapshot legacy congelado + copia cruda por paso.
        legacy_seq: list[dict] = []
        raw_seq: list[dict] = []
        proc = _build_processor_with_random_book(seed=9, n_levels=800, n_diffs=0)
        last_u = 0
        for i in range(6):
            proc.apply_depth_update(
                {
                    "timestamp": 1_700_000_000_000 + i * 500,
                    "first_update_id": last_u + 1,
                    "final_update_id": last_u + 1,
                    "prev_final_update_id": last_u if i > 0 else -1,
                    "bids": [[round(49_999.0 - i * 0.5, 1), 5.0 + i]],
                    "asks": [[round(50_001.0 + i * 0.5, 1), 4.0 + i]],
                }
            )
            last_u += 1
            legacy_seq.append(_legacy_get_book_snapshot(proc))
            raw_seq.append(proc.copy_book_raw())

        # OLD path — forma lista construida en el "loop" (oráculo legacy).
        registry_old = IndicatorRegistry()
        module_old = DepthModule(registry=registry_old)
        registry_old.register_module(module_old)
        _feed_depth_module(module_old, trades, legacy_seq)

        # NEW path — forma cruda materializada "en el worker" justo antes.
        registry_new = IndicatorRegistry()
        module_new = DepthModule(registry=registry_new)
        registry_new.register_module(module_new)
        _feed_depth_module(
            module_new, trades, [DOMProcessor.materialize_snapshot(r) for r in raw_seq]
        )

        snap_old = registry_old.get_snapshot()
        snap_new = registry_new.get_snapshot()
        assert _normalize_snapshot(snap_new) == _normalize_snapshot(snap_old)
        # Sanity: el fixture efectivamente publicó keys del Módulo 3.2.
        assert any(k.startswith("dom_") for k in snap_old.get("depth", {}))


# ── Test 3 — B4: identidad del checkpoint row del L2 raw recorder ────────

class TestCheckpointRowIdentity:
    def test_checkpoint_row_from_raw_dict_matches_legacy_list_form(self) -> None:
        proc = _build_processor_with_random_book(seed=321, n_levels=400, n_diffs=60)
        raw = proc.copy_book_raw()
        list_form = _legacy_get_book_snapshot(proc)

        with tempfile.TemporaryDirectory() as tmpdir:
            rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
            row_new = rec._checkpoint_row(raw, event_ts_ms=1_700_000_123_456, last_u=42)
            row_old = rec._checkpoint_row(list_form, event_ts_ms=1_700_000_123_456, last_u=42)

        # Campo por campo, bit-exact (floats incluidos).
        assert set(row_new.keys()) == set(row_old.keys())
        for field in row_old:
            assert row_new[field] == row_old[field], f"campo divergente: {field}"

    def test_checkpoint_row_from_raw_dict_respects_level_cap_slicing(self) -> None:
        proc = _build_processor_with_random_book(seed=654, n_levels=200, n_diffs=30)
        raw = proc.copy_book_raw()
        list_form = _legacy_get_book_snapshot(proc)

        with tempfile.TemporaryDirectory() as tmpdir:
            rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt", level_cap=25)
            row_new = rec._checkpoint_row(raw, event_ts_ms=999, last_u=7)
            row_old = rec._checkpoint_row(list_form, event_ts_ms=999, last_u=7)

        assert row_new == row_old
        assert len(row_new["bid_prices"]) == 25
        assert len(row_new["ask_prices"]) == 25


# ── Test 4 — B3: yield budget no cambia ningún valor computado ───────────

def _run_scheduler_cycle(budget_ms: float, seed: int = 2024) -> tuple[dict, dict, IndicatorScheduler]:
    """Corre _compute_cycle_sync sobre un fixture determinístico y retorna
    (snapshot frontend, snapshot completo del registry, scheduler)."""
    registry = IndicatorRegistry()
    depth = DepthModule(registry=registry)
    registry.register_module(depth)

    scheduler = IndicatorScheduler(
        interval_s=2.0,
        depth_module=depth,
        indicator_registry=registry,
    )
    scheduler._gil_yield_budget_ms = budget_ms

    proc = _build_processor_with_random_book(seed=seed, n_levels=1_000, n_diffs=100)
    scheduler.push_trades(_synthetic_trades(seed=seed, n=2_000))
    scheduler.push_depth(proc.copy_book_raw())

    snapshot = scheduler._compute_cycle_sync()
    return snapshot, registry.get_snapshot(), scheduler


class TestYieldBudgetBitExact:
    def test_tiny_yield_budget_produces_identical_registry_snapshots(self, monkeypatch) -> None:
        # Run A: budget infinito → _maybe_yield jamás duerme.
        snap_inf, reg_inf, sched_inf = _run_scheduler_cycle(budget_ms=float("inf"))

        # Run B: budget 0 → duerme en CADA safe boundary. sleep monkeypatcheado
        # a un contador (prueba que el path de yield ejecutó de verdad).
        sleep_calls = {"n": 0}

        def _counting_sleep(seconds: float) -> None:
            sleep_calls["n"] += 1

        monkeypatch.setattr(time, "sleep", _counting_sleep)
        snap_tiny, reg_tiny, sched_tiny = _run_scheduler_cycle(budget_ms=0.0)
        monkeypatch.undo()

        assert sleep_calls["n"] > 0, "el path de yield nunca ejecutó — test sin valor"
        # Bit-exact: interleaving puro, ningún valor computado puede cambiar.
        # (_normalize_snapshot neutraliza SOLO el sello wall-clock de display
        # de pulling_significant_last — ver su docstring.)
        assert _normalize_snapshot(reg_tiny) == _normalize_snapshot(reg_inf)
        assert _normalize_snapshot(snap_tiny) == _normalize_snapshot(snap_inf)

    def test_max_gil_hold_ms_exposed_and_reset_per_cycle(self) -> None:
        _, _, scheduler = _run_scheduler_cycle(budget_ms=float("inf"))
        stats = scheduler.get_stats()
        assert "max_gil_hold_ms" in stats
        assert stats["max_gil_hold_ms"] > 0.0

        # W1 (revert-sensitive): inyectar un carry-over centinela imposible.
        # Si el reset per-cycle de `_cycle_max_gil_hold_ms` se borrara, el
        # ciclo vacío publicaría el centinela (1e9) tal cual — un `<=` contra
        # el ciclo anterior NO caza esa regresión (pasa por igualdad).
        sentinel_ms = 1e9
        scheduler._cycle_max_gil_hold_ms = sentinel_ms
        scheduler._compute_cycle_sync()
        stats2 = scheduler.get_stats()
        assert stats2["max_gil_hold_ms"] < sentinel_ms, (
            "el máximo por ciclo NO se reseteó: el ciclo vacío publicó el "
            "carry-over del estado anterior (métrica lifetime, no per-cycle)"
        )
        # El ciclo vacío real debe reportar un hold chico, no el del ciclo pesado.
        assert stats2["max_gil_hold_ms"] < stats["max_gil_hold_ms"]


# ── Test 4b — C2: el wait de signal_eval NO cuenta como GIL hold ─────────

class TestSignalEvalWaitNotCountedAsGilHold:
    def test_signal_eval_wait_does_not_inflate_max_gil_hold(self) -> None:
        """C2 (judgment-day round 1): mientras el worker espera en
        `future.result()` (signal_engine.evaluate() corriendo en el MAIN loop)
        el GIL está LIBERADO — ese span no puede reportarse como gil_hold.
        Antes del fix, un evaluate() de N ms en el loop inflaba
        `max_gil_hold_ms` ≈ N y la telemetría mentía sobre el propio fix B3."""
        eval_block_s = 0.25

        class _FakeSignalEngine:
            async def evaluate(self) -> None:
                # Bloquea al WORKER (future.result), no al loop: el loop corre.
                await asyncio.sleep(eval_block_s)

        async def run() -> IndicatorScheduler:
            loop = asyncio.get_running_loop()
            scheduler = IndicatorScheduler(
                interval_s=2.0,
                signal_engine=_FakeSignalEngine(),
                main_loop=loop,
            )
            await asyncio.to_thread(scheduler._compute_cycle_sync)
            return scheduler

        scheduler = asyncio.run(run())
        stats = scheduler.get_stats()
        # El ciclo no computa nada pesado: el hold real es de µs. Umbral
        # generoso para CI, pero ≪ eval_block_s — si el wait se contara,
        # la métrica sería ≈ 250ms.
        assert stats["max_gil_hold_ms"] < eval_block_s * 1000.0 / 2, (
            f"max_gil_hold_ms={stats['max_gil_hold_ms']:.1f}ms incluye el wait "
            f"GIL-liberado de signal_eval (~{eval_block_s * 1000:.0f}ms)"
        )


# ── Test 5 — B3: _maybe_yield acota el starvation del event loop ─────────

class TestEventLoopStarvation:
    def _run_burn(self, yields_enabled: bool) -> tuple[float, float]:
        """Heartbeat asyncio ~5ms mientras un burn puro-Python (~400ms)
        instrumentado con `_maybe_yield()` corre en to_thread.

        Retorna (max_heartbeat_gap_s, max_gil_hold_ms trackeado).
        """
        scheduler = IndicatorScheduler(interval_s=2.0)
        scheduler._gil_yield_budget_ms = 10.0 if yields_enabled else float("inf")

        gaps: list[float] = []
        stop = {"flag": False}

        async def heartbeat() -> None:
            last = time.perf_counter()
            while not stop["flag"]:
                await asyncio.sleep(0.005)
                now = time.perf_counter()
                gaps.append(now - last)
                last = now

        def burn() -> int:
            scheduler._yield_marker = time.perf_counter()
            scheduler._cycle_max_gil_hold_ms = 0.0
            acc = 0
            deadline = time.perf_counter() + 0.4
            while time.perf_counter() < deadline:
                for i in range(20_000):
                    acc += i * i
                scheduler._maybe_yield()
            return acc

        async def run() -> None:
            hb = asyncio.create_task(heartbeat())
            try:
                await asyncio.to_thread(burn)
            finally:
                stop["flag"] = True
                await hb

        asyncio.run(run())
        assert gaps, "el heartbeat nunca corrió"
        return max(gaps), scheduler._cycle_max_gil_hold_ms

    def test_yields_bound_heartbeat_gap_and_continuous_gil_hold(self) -> None:
        _max_gap_yield, gil_hold_yield_ms = self._run_burn(yields_enabled=True)
        _max_gap_no_yield, gil_hold_no_yield_ms = self._run_burn(yields_enabled=False)

        # W2: NO se asserta sobre el gap del heartbeat (wall-clock). En un
        # runner cargado (granularidad de timers de Windows ~15,6ms + drift
        # del heartbeat asyncio de 5-50ms) puede pasar de 100ms sin que el
        # mecanismo esté roto — era flaky por diseño. La señal autoritativa
        # son los asserts determinísticos de gil_hold de abajo.

        # Sanity del mecanismo, en la métrica DETERMINÍSTICA trackeada (el gap
        # del heartbeat sin yields es ruido del scheduler del OS en Python
        # 3.14/Windows — medido 5-50ms de varianza run-a-run con y sin yields,
        # no separa señal): sin yields el GIL-hold continuo crece hasta ~todo
        # el burn (>300ms); con yields queda acotado cerca del budget.
        assert gil_hold_no_yield_ms > 300.0, (
            f"sin yields el hold continuo debió crecer sin límite: {gil_hold_no_yield_ms:.1f}ms"
        )
        assert gil_hold_yield_ms < 100.0, (
            f"con yields el hold continuo debió quedar acotado: {gil_hold_yield_ms:.1f}ms"
        )
        assert gil_hold_no_yield_ms > gil_hold_yield_ms


# ── Test 6 — B4: copy_book_raw es mucho más barato que el snapshot legacy ─

class TestCopyBookRawTiming:
    def test_copy_book_raw_is_cheaper_than_legacy_materialization(self) -> None:
        """Guard de regresión (no benchmark): la copia C-level debe costar menos
        que la doble comprensión con round() por nivel. min-of-N para reducir
        ruido del scheduler del OS."""
        proc = _build_processor_with_random_book(seed=11, n_levels=100_000, n_diffs=0)

        def _min_time(fn, n: int = 5) -> float:
            best = float("inf")
            for _ in range(n):
                t0 = time.perf_counter()
                fn()
                best = min(best, time.perf_counter() - t0)
            return best

        t_copy = _min_time(proc.copy_book_raw)
        t_legacy = _min_time(proc.get_book_snapshot)

        assert t_copy < t_legacy, (
            f"copy_book_raw {t_copy * 1000:.2f}ms >= legacy {t_legacy * 1000:.2f}ms"
        )
