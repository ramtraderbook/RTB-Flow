"""Tests fail-closed del writer marker de ambos recorders (B1/B2 del 8h report).

B1: si la sonda de liveness del PID holder es INDETERMINADA (None) —
tasklist lanzó, expiró, rc != 0, o estamos en POSIX sin tasklist — el
recorder NO debe robar el marker: rechaza el start y deja el marker intacto.
Solo un False confirmado (sonda limpia, PID ausente) habilita el barrido.

B2: la sonda es bloqueante (subprocess hasta 5s); start() es async y las
rutas FastAPI lo await-ean ⇒ debe correr off-loop (asyncio.to_thread), no
congelar el event loop (medido en prod: lags de 2.3-3.4s por recycle).
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time

import pytest

from backend.recorder.depth_hf_recorder import DepthHFRecorder
from backend.recorder.depth_l2_raw_recorder import DepthL2RawRecorder


def _make_recorder(kind: str, tmpdir: str):
    if kind == "l2":
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
    else:
        rec = DepthHFRecorder(data_dir=tmpdir, symbol="btcusdt")
    return rec


def _write_marker(rec, pid: int) -> str:
    marker_path = rec._writer_marker_path
    os.makedirs(os.path.dirname(marker_path), exist_ok=True)
    with open(marker_path, "w", encoding="utf-8") as f:
        json.dump({"pid": pid, "started_at": "2020-01-01T00:00:00+00:00"}, f)
    with open(marker_path, "rb") as f:
        return f.read().decode("utf-8")


RECORDER_KINDS = ["l2", "hf"]


# ── B1: sonda indeterminada (None) ⇒ FAIL-CLOSED ─────────────────────────

@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_start_refuses_and_preserves_marker_when_liveness_indeterminate(
    kind: str, monkeypatch
) -> None:
    """Sonda None (indeterminada) ⇒ start() rechaza y el marker queda
    byte-idéntico en disco (nunca robar un marker no probado huérfano)."""
    monkeypatch.setattr(
        "backend.utils.process_liveness.pid_liveness",
        lambda pid, timeout_s=5.0: None,
    )

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = _make_recorder(kind, tmpdir)
            original = _write_marker(rec, pid=424242)

            ok = await rec.start()
            assert ok is False, "liveness indeterminada debe rechazar el start (fail-closed)"
            assert rec._running is False

            with open(rec._writer_marker_path, "rb") as f:
                assert f.read().decode("utf-8") == original, (
                    "el marker no debe tocarse cuando la liveness es indeterminada"
                )

    asyncio.run(run())


@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_start_refuses_when_probe_subprocess_raises(kind: str, monkeypatch) -> None:
    """Sonda que LANZA (p.ej. FileNotFoundError en POSIX sin tasklist, o
    TimeoutExpired) ⇒ indeterminada ⇒ rechazar, no robar."""
    import backend.utils.process_liveness as pl

    def boom(*args, **kwargs):
        raise FileNotFoundError("tasklist not found (POSIX)")

    monkeypatch.setattr(pl, "_IS_WINDOWS", True)  # forzar rama tasklist
    monkeypatch.setattr(pl.subprocess, "run", boom)

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = _make_recorder(kind, tmpdir)
            original = _write_marker(rec, pid=424242)

            ok = await rec.start()
            assert ok is False
            with open(rec._writer_marker_path, "rb") as f:
                assert f.read().decode("utf-8") == original

    asyncio.run(run())


@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_start_refuses_when_probe_returns_nonzero_rc(kind: str, monkeypatch) -> None:
    """tasklist con rc != 0 y stdout vacío ⇒ indeterminada ⇒ rechazar."""
    import backend.utils.process_liveness as pl
    from types import SimpleNamespace

    monkeypatch.setattr(pl, "_IS_WINDOWS", True)
    monkeypatch.setattr(
        pl.subprocess, "run",
        lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr=""),
    )

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = _make_recorder(kind, tmpdir)
            original = _write_marker(rec, pid=424242)

            ok = await rec.start()
            assert ok is False
            with open(rec._writer_marker_path, "rb") as f:
                assert f.read().decode("utf-8") == original

    asyncio.run(run())


# ── Comportamiento existente preservado ──────────────────────────────────

@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_start_refuses_when_holder_confirmed_alive(kind: str, monkeypatch) -> None:
    monkeypatch.setattr(
        "backend.utils.process_liveness.pid_liveness",
        lambda pid, timeout_s=5.0: True,
    )

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = _make_recorder(kind, tmpdir)
            _write_marker(rec, pid=424242)
            ok = await rec.start()
            assert ok is False
            assert os.path.exists(rec._writer_marker_path)

    asyncio.run(run())


@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_start_reclaims_marker_when_holder_confirmed_dead(kind: str, monkeypatch) -> None:
    """False confirmado ⇒ barrer y readquirir (el supervisor depende de esto
    para recuperarse de hard kills — pasó 3 veces en el run live de 8h)."""
    monkeypatch.setattr(
        "backend.utils.process_liveness.pid_liveness",
        lambda pid, timeout_s=5.0: False,
    )

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = _make_recorder(kind, tmpdir)
            _write_marker(rec, pid=424242)

            ok = await rec.start()
            assert ok is True, "PID confirmado muerto debe permitir readquirir el marker"
            with open(rec._writer_marker_path, encoding="utf-8") as f:
                assert json.load(f)["pid"] == os.getpid()
            await rec.stop()

    asyncio.run(run())


# ── B2: la sonda no bloquea el event loop ────────────────────────────────

@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_start_liveness_probe_does_not_block_event_loop(kind: str, monkeypatch) -> None:
    """Sonda lenta (300ms, simulando tasklist) ⇒ el loop sigue vivo durante
    start(). Antes del fix, subprocess.run corría inline en el loop y lo
    congelaba 2-3s por recycle ([LOOP-LAG] del 8h report)."""
    def slow_probe(pid, timeout_s=5.0):
        time.sleep(0.3)
        return True  # vivo ⇒ rechaza; solo medimos la responsividad del loop

    monkeypatch.setattr("backend.utils.process_liveness.pid_liveness", slow_probe)

    async def run() -> int:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = _make_recorder(kind, tmpdir)
            _write_marker(rec, pid=424242)

            ticks = 0

            async def ticker():
                nonlocal ticks
                while True:
                    ticks += 1
                    await asyncio.sleep(0.01)

            t = asyncio.ensure_future(ticker())
            try:
                ok = await rec.start()
                assert ok is False
            finally:
                t.cancel()
            return ticks

    ticks = asyncio.run(run())
    # Loop bloqueado 300ms ⇒ ticks ~1. Off-loop ⇒ >10 con margen.
    assert ticks > 10, f"start() bloqueó el event loop durante la sonda (ticks={ticks})"
