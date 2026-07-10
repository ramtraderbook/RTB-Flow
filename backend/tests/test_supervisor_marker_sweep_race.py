"""C2 (JD round 2) — los sweeps de markers del supervisor no pueden hacer
unlink ciego tras la sonda.

El sweep leía el marker, sondeaba el PID (ventana de hasta 10s de tasklist) y
hacía `marker_path.unlink()` SIN re-leer. Escenario real: el marker es
genuinamente stale (PID X muerto), el supervisor bootea y arranca el sweep;
DURANTE la ventana de la sonda un backend huérfano/ya corriendo (caso que
este repo detecta y documenta) corre su propio start(), reclama el marker
stale y escribe uno FRESCO con su PID vivo. La sonda del PID muerto X retorna
False ⇒ el sweep borra el marker FRESCO ⇒ el backend que el supervisor lanza
después adquiere otro marker ⇒ DOS writers.

Fix: compare-and-delete espejado (re-read post-sonda, unlink SOLO si es
byte-idéntico a lo sondeado) bajo el MISMO reclaim lock inter-proceso que
usan los recorders (`.writer_lock.reclaim` — el supervisor es un proceso
separado; el lock es exactamente la herramienta para esto).

El reclaim legítimo confirmed-dead se preserva byte-por-byte
(test_sweep_still_reclaims_confirmed_dead_marker) — es lo que permitió al
supervisor recuperarse de 3 hard kills en el run real de 8h.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import supervisor as sup

ROOT = Path(__file__).resolve().parents[2]
CHILD_SCRIPT = ROOT / "backend" / "tests" / "_reclaim_marker_child.py"

SWEEPS = [
    ("hf", "depth_snapshots"),
    ("l2", "depth_l2_raw"),
]


def _sweep_fn(kind: str):
    return sup._sweep_stale_depthhf_marker if kind == "hf" else sup._sweep_stale_l2_raw_marker


def _marker_path(tmp_root: Path, subdir: str) -> Path:
    d = tmp_root / "data" / "btcusdt" / subdir
    d.mkdir(parents=True, exist_ok=True)
    return d / ".writer_lock"


def _write_stale_marker(marker_path: Path, pid: int = 424242) -> str:
    marker_path.write_text(
        json.dumps({"pid": pid, "started_at": "2020-01-01T00:00:00+00:00"}),
        encoding="utf-8",
    )
    return marker_path.read_text(encoding="utf-8")


def _reclaim_in_subprocess(kind: str, marker_path: Path, stale_raw: str, tmpdir: Path) -> bool:
    """Un backend REAL (proceso separado) reclama el marker stale."""
    raw_file = tmpdir / "probed_raw.txt"
    raw_file.write_text(stale_raw, encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(CHILD_SCRIPT), kind, str(marker_path), str(raw_file), str(tmpdir)],
        capture_output=True, text=True, timeout=120,
        cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)},
    )
    assert proc.returncode == 0, f"el hijo falló: stdout={proc.stdout!r} stderr={proc.stderr!r}"
    return "RESULT:True" in proc.stdout


@pytest.mark.parametrize("kind,subdir", SWEEPS)
def test_sweep_preserves_marker_reacquired_during_probe(
    kind: str, subdir: str, tmp_path: Path, monkeypatch
) -> None:
    """Interleaving exacta de C2, con un proceso real en la ventana de la sonda:

    1. El sweep lee el marker stale (PID 424242, muerto).
    2. DURANTE la sonda, un backend real (subprocess) reclama: remueve el
       stale y escribe su marker FRESCO (PID vivo del hijo).
    3. La sonda retorna False (el PID sondeado SÍ está muerto).
    4. Pre-fix: unlink ciego borra el marker FRESCO ⇒ dos writers después.
       Post-fix: el re-read bajo lock ve contenido distinto ⇒ preservar.
    """
    monkeypatch.setattr(sup, "ROOT_DIR", tmp_path)
    marker = _marker_path(tmp_path, subdir)
    stale_raw = _write_stale_marker(marker)

    reclaimed: dict = {}

    def probe_with_interleaved_reclaim(pid: int):
        # Ventana de la sonda: el backend hijo reclama el marker (real,
        # cross-process, bloqueante — ordering determinístico, sin sleeps).
        reclaimed["ok"] = _reclaim_in_subprocess(kind, marker, stale_raw, tmp_path)
        return False  # el PID sondeado (424242) está confirmado muerto

    monkeypatch.setattr(sup, "_pid_liveness", probe_with_interleaved_reclaim)

    cleaned = _sweep_fn(kind)({})

    assert reclaimed.get("ok") is True, "el backend hijo debió reclamar el marker durante la sonda"
    assert cleaned == 0, (
        "el sweep NO puede reportar limpieza: el marker fue re-adquirido durante la sonda"
    )
    assert marker.exists(), (
        "unlink ciego post-sonda: el sweep borró el marker FRESCO del backend vivo (dos writers)"
    )
    fresh = json.loads(marker.read_text(encoding="utf-8"))
    assert fresh["pid"] != 424242, "el marker sobreviviente debe ser el fresco del hijo"


@pytest.mark.parametrize("kind,subdir", SWEEPS)
def test_sweep_still_reclaims_confirmed_dead_marker(
    kind: str, subdir: str, tmp_path: Path, monkeypatch
) -> None:
    """El reclaim legítimo confirmed-dead se preserva: marker stale sin
    interferencia ⇒ unlink y cleaned == 1 (recuperación de hard kills)."""
    monkeypatch.setattr(sup, "ROOT_DIR", tmp_path)
    marker = _marker_path(tmp_path, subdir)
    _write_stale_marker(marker)
    monkeypatch.setattr(sup, "_pid_liveness", lambda pid: False)

    cleaned = _sweep_fn(kind)({})

    assert cleaned == 1, "PID confirmado muerto sin interferencia debe limpiar el marker"
    assert not marker.exists()


@pytest.mark.parametrize("kind,subdir", SWEEPS)
def test_sweep_fails_closed_when_reclaim_lock_busy(
    kind: str, subdir: str, tmp_path: Path, monkeypatch
) -> None:
    """Con el reclaim lock tomado por otro holder, el sweep debe preservar el
    marker aunque el PID esté confirmado muerto (fail-closed)."""
    monkeypatch.setattr(sup, "ROOT_DIR", tmp_path)
    marker = _marker_path(tmp_path, subdir)
    original = _write_stale_marker(marker)
    monkeypatch.setattr(sup, "_pid_liveness", lambda pid: False)

    with sup._reclaim_lock(str(marker) + ".reclaim") as acquired:
        assert acquired is True
        cleaned = _sweep_fn(kind)({})

    assert cleaned == 0
    assert marker.exists()
    assert marker.read_text(encoding="utf-8") == original


@pytest.mark.parametrize("kind,subdir", SWEEPS)
def test_sweep_corrupt_marker_still_removed_after_grace(
    kind: str, subdir: str, tmp_path: Path, monkeypatch
) -> None:
    """El barrido de markers corruptos (post-gracia) se preserva, ahora vía
    compare-and-delete: corrupto + viejo + sin cambios ⇒ unlink."""
    monkeypatch.setattr(sup, "ROOT_DIR", tmp_path)
    marker = _marker_path(tmp_path, subdir)
    marker.write_text("not json at all", encoding="utf-8")
    old = 10_000  # bien pasado el grace de 5s
    os.utime(marker, (os.path.getmtime(marker) - old, os.path.getmtime(marker) - old))

    cleaned = _sweep_fn(kind)({})

    assert cleaned == 1
    assert not marker.exists()


# ── W2 (JD round 2): --force sondea y anuncia el veredicto antes de borrar ──

CLEAR_CMDS = [
    ("hf", "depth_snapshots"),
    ("l2", "depth_l2_raw"),
]


def _clear_cmd(kind: str):
    return sup.cmd_clear_hf_marker if kind == "hf" else sup.cmd_clear_l2_marker


@pytest.mark.parametrize("kind,subdir", CLEAR_CMDS)
def test_force_clear_probes_and_warns_loudly_when_holder_alive(
    kind: str, subdir: str, tmp_path: Path, monkeypatch, capsys
) -> None:
    """W2: --force sigue borrando (override deliberado), pero ANTES sondea el
    PID holder y anuncia FUERTE si está VIVO — atrapa al operador que
    force-clearea el árbol equivocado."""
    monkeypatch.setattr(sup, "ROOT_DIR", tmp_path)
    marker = _marker_path(tmp_path, subdir)
    _write_stale_marker(marker, pid=12345)
    monkeypatch.setattr(sup, "_pid_liveness", lambda pid: True)

    _clear_cmd(kind)(force=True)

    out = capsys.readouterr().out
    assert "VIVO" in out, "el veredicto de la sonda (holder VIVO) debe imprimirse fuerte"
    assert "12345" in out, "debe citar el PID holder"
    assert not marker.exists(), "--force borra igual (es el override deliberado)"


@pytest.mark.parametrize("kind,subdir", CLEAR_CMDS)
def test_force_clear_reports_confirmed_dead_holder(
    kind: str, subdir: str, tmp_path: Path, monkeypatch, capsys
) -> None:
    """W2 (rama benigna): holder confirmado muerto ⇒ el veredicto lo dice y
    el marker se borra."""
    monkeypatch.setattr(sup, "ROOT_DIR", tmp_path)
    marker = _marker_path(tmp_path, subdir)
    _write_stale_marker(marker, pid=12345)
    monkeypatch.setattr(sup, "_pid_liveness", lambda pid: False)

    _clear_cmd(kind)(force=True)

    out = capsys.readouterr().out
    assert "muerto" in out.lower(), "el veredicto (confirmado muerto) debe imprimirse"
    assert not marker.exists()


@pytest.mark.parametrize("kind,subdir", CLEAR_CMDS)
def test_force_clear_reports_indeterminate_and_unreadable(
    kind: str, subdir: str, tmp_path: Path, monkeypatch, capsys
) -> None:
    """W2: liveness indeterminada y marker ilegible también anuncian su
    veredicto — y --force borra igual en ambos casos."""
    monkeypatch.setattr(sup, "ROOT_DIR", tmp_path)
    marker = _marker_path(tmp_path, subdir)
    _write_stale_marker(marker, pid=12345)
    monkeypatch.setattr(sup, "_pid_liveness", lambda pid: None)
    _clear_cmd(kind)(force=True)
    out = capsys.readouterr().out
    assert "INDETERMINADA" in out
    assert not marker.exists()

    marker.write_text("not json", encoding="utf-8")
    _clear_cmd(kind)(force=True)
    out = capsys.readouterr().out
    assert "sin PID legible" in out
    assert not marker.exists()


@pytest.mark.parametrize("kind,subdir", SWEEPS)
def test_sweep_corrupt_marker_preserved_if_replaced_during_sweep(
    kind: str, subdir: str, tmp_path: Path, monkeypatch
) -> None:
    """Si el marker corrupto fue reemplazado por uno fresco entre la lectura
    y el unlink, el re-read bajo lock lo detecta y preserva."""
    monkeypatch.setattr(sup, "ROOT_DIR", tmp_path)
    marker = _marker_path(tmp_path, subdir)
    marker.write_text("not json at all", encoding="utf-8")
    old = 10_000
    os.utime(marker, (os.path.getmtime(marker) - old, os.path.getmtime(marker) - old))

    real_read_text = Path.read_text
    swapped: dict = {}

    def read_text_then_swap(self, *args, **kwargs):
        content = real_read_text(self, *args, **kwargs)
        # Tras la PRIMERA lectura (la del sweep), un writer nuevo reemplaza
        # el marker corrupto por el suyo fresco.
        if self == marker and "done" not in swapped:
            swapped["done"] = True
            marker.write_text(
                json.dumps({"pid": 777777, "started_at": "2030-01-01T00:00:00+00:00"}),
                encoding="utf-8",
            )
        return content

    monkeypatch.setattr(Path, "read_text", read_text_then_swap)
    cleaned = _sweep_fn(kind)({})
    monkeypatch.undo()

    assert cleaned == 0
    assert marker.exists(), "el marker fresco que reemplazó al corrupto debe preservarse"
    assert json.loads(marker.read_text(encoding="utf-8"))["pid"] == 777777
