"""C1 (JD round 2) — el reclaim del writer marker debe ser una sección crítica
serializada ENTRE PROCESOS, no solo compare-and-delete.

El compare-and-delete (re-read → compare → remove → create O_EXCL) son varias
syscalls sin atomicidad inter-proceso: dos reclamadores pueden re-leer el
MISMO marker stale (ambos matchean), y el perdedor ejecutar su remove YA
DECIDIDO sobre el marker FRESCO del ganador ⇒ dos writers sobre el mismo
árbol parquet (data de mercado irrecuperable). Estos tests fuerzan esa
interleaving exacta con DOS PROCESOS REALES (este + un subprocess que corre
el mismo code path sin mocks) y ordering determinístico (el subprocess corre
bloqueante DENTRO de la ventana re-read→remove del proceso padre — no hay
sleeps ni timing).

Con el fix (reclaim lock exclusivo del SO — msvcrt.locking/flock sobre
`.writer_lock.reclaim`), el perdedor no puede ni ENTRAR a la sección mientras
el ganador la ejecuta: fail-closed (False) y el árbol conserva UN solo writer.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from backend.recorder.depth_hf_recorder import DepthHFRecorder
from backend.recorder.depth_l2_raw_recorder import DepthL2RawRecorder

ROOT = Path(__file__).resolve().parents[2]
CHILD_SCRIPT = ROOT / "backend" / "tests" / "_reclaim_marker_child.py"

RECORDER_KINDS = ["hf", "l2"]


def _make_recorder(kind: str, tmpdir: str):
    if kind == "l2":
        return DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
    return DepthHFRecorder(data_dir=tmpdir, symbol="btcusdt")


def _write_stale_marker(marker_path: str, pid: int = 424242) -> str:
    os.makedirs(os.path.dirname(marker_path), exist_ok=True)
    with open(marker_path, "w", encoding="utf-8") as f:
        json.dump({"pid": pid, "started_at": "2020-01-01T00:00:00+00:00"}, f)
    with open(marker_path, encoding="utf-8") as f:
        return f.read()


def run_reclaim_in_subprocess(kind: str, marker_path: str, stale_raw: str, tmpdir: str) -> tuple[bool, int]:
    """Corre el reclaim REAL en un proceso hijo. Retorna (resultado, pid_hijo)."""
    raw_file = os.path.join(tmpdir, "probed_raw.txt")
    with open(raw_file, "w", encoding="utf-8") as f:
        f.write(stale_raw)
    proc = subprocess.run(
        [sys.executable, str(CHILD_SCRIPT), kind, marker_path, raw_file, tmpdir],
        capture_output=True, text=True, timeout=120,
        cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)},
    )
    assert proc.returncode == 0, f"el hijo falló: stdout={proc.stdout!r} stderr={proc.stderr!r}"
    result: bool | None = None
    child_pid = -1
    for line in proc.stdout.splitlines():
        if line.startswith("RESULT:"):
            result = line.split(":", 1)[1].strip() == "True"
        elif line.startswith("PID:"):
            child_pid = int(line.split(":", 1)[1].strip())
    assert result is not None, f"el hijo no reportó resultado: {proc.stdout!r}"
    return result, child_pid


@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_cross_process_interleaved_reclaim_yields_single_writer(kind: str, monkeypatch) -> None:
    """Interleaving EXACTA de C1, con dos procesos reales:

    1. B (este proceso) re-lee el marker stale — matchea — y DECIDE remover.
    2. Antes de que el os.remove de B ejecute, A (subprocess real) completa
       su reclaim ENTERO sobre el mismo expected_raw: remove del stale +
       create de su marker fresco.
    3. B ejecuta su remove ya decidido.

    Sin lock inter-proceso: el remove de B borra el marker FRESCO de A, el
    O_EXCL de B triunfa, y ambos retornan True ⇒ dos writers. Con el reclaim
    lock: A ni siquiera entra a la sección mientras B la tiene (su intento de
    lock falla ⇒ False fail-closed) ⇒ exactamente UN True, siempre.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        rec_b = _make_recorder(kind, tmpdir)
        marker_path = rec_b._writer_marker_path
        stale_raw = _write_stale_marker(marker_path)

        child: dict = {}
        real_remove = os.remove

        def intercept_remove(path, *args, **kwargs):
            # Ventana re-read→remove de B: acá A (proceso real) corre su
            # reclaim completo, bloqueante — ordering determinístico.
            if os.fspath(path) == marker_path and "result" not in child:
                child["result"], child["pid"] = run_reclaim_in_subprocess(
                    kind, marker_path, stale_raw, tmpdir
                )
            return real_remove(path, *args, **kwargs)

        monkeypatch.setattr(os, "remove", intercept_remove)
        b_result = rec_b._replace_stale_writer_marker(
            marker_path, json, expected_raw=stale_raw
        )
        monkeypatch.undo()

        assert "result" in child, "el hijo debió correr dentro de la ventana re-read→remove de B"
        results = sorted([b_result, child["result"]])
        assert results == [False, True], (
            f"exactamente UN reclaim debe ganar, obtuve B={b_result} hijo={child['result']} — "
            "dos True = dos writers sobre el mismo árbol parquet (corrupción)"
        )
        # El marker sobreviviente pertenece al ganador, byte-verificable.
        with open(marker_path, encoding="utf-8") as f:
            surviving = json.load(f)
        winner_pid = os.getpid() if b_result else child["pid"]
        assert surviving["pid"] == winner_pid, (
            "el marker en disco debe ser el del ganador — si es de otro, hubo un remove ciego"
        )


@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_reclaim_fails_closed_while_another_process_holds_the_lock(kind: str) -> None:
    """Con el reclaim lock tomado por este proceso, un reclaim desde OTRO
    proceso real debe fail-closed (False) y dejar el marker stale intacto —
    aunque el marker esté genuinamente muerto y el expected_raw matchee."""
    from backend.utils.reclaim_lock import reclaim_lock, reclaim_lock_path

    with tempfile.TemporaryDirectory() as tmpdir:
        rec = _make_recorder(kind, tmpdir)
        marker_path = rec._writer_marker_path
        stale_raw = _write_stale_marker(marker_path)

        with reclaim_lock(reclaim_lock_path(marker_path)) as acquired:
            assert acquired is True
            result, _ = run_reclaim_in_subprocess(kind, marker_path, stale_raw, tmpdir)

        assert result is False, "reclaim con el lock ajeno tomado debe fail-closed"
        with open(marker_path, encoding="utf-8") as f:
            assert f.read() == stale_raw, "el marker no debe tocarse si no se obtuvo el lock"


@pytest.mark.parametrize("kind", RECORDER_KINDS)
def test_reclaim_lock_released_by_dead_holder_does_not_block_next_reclaim(kind: str) -> None:
    """Un lock file `.writer_lock.reclaim` residual (holder muerto — el SO ya
    liberó el lock al cerrar el proceso) NUNCA puede ser un vector de outage
    permanente: el próximo reclaim debe adquirir el lock y proceder normal."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = _make_recorder(kind, tmpdir)
        marker_path = rec._writer_marker_path
        stale_raw = _write_stale_marker(marker_path)

        # El subprocess adquiere el lock, reclama y MUERE (fin del proceso).
        # El lock file queda en disco; el lock del SO se liberó con el proceso.
        result, child_pid = run_reclaim_in_subprocess(kind, marker_path, stale_raw, tmpdir)
        assert result is True
        lock_file = marker_path + ".reclaim"
        assert os.path.exists(lock_file), "el lock file residual persiste (by-design, inocuo)"

        # Este proceso reclama el marker del hijo muerto — el lock residual
        # no lo bloquea.
        with open(marker_path, encoding="utf-8") as f:
            child_raw = f.read()
        ok = rec._replace_stale_writer_marker(marker_path, json, expected_raw=child_raw)
        assert ok is True, "un lock file residual de un holder muerto no debe bloquear el reclaim"
        with open(marker_path, encoding="utf-8") as f:
            assert json.load(f)["pid"] == os.getpid()
