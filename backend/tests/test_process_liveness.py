"""Tests del helper tri-estado de liveness de PIDs (backend/utils/process_liveness.py).

Contrato (mismo que ``scripts/supervisor.py::_pid_liveness``, fix C1):
    True  = PID confirmado presente.
    False = PID confirmado ausente (la sonda corrió limpia y el PID no está).
    None  = INDETERMINADO (excepción, timeout o rc != 0). Colapsar None en
            "muerto" es el bug C1 — los consumidores fail-closed deben tratar
            None como "todavía ocupado".
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import time
from types import SimpleNamespace

import pytest

from backend.utils import process_liveness as pl


# ── Windows branch (tasklist) ────────────────────────────────────────────

def _fake_run(returncode: int, stdout: str):
    def run(*args, **kwargs):
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr="")
    return run


def test_windows_nonzero_rc_returns_none(monkeypatch) -> None:
    """rc != 0 con stdout vacío NO es 'muerto' — es indeterminado (None)."""
    monkeypatch.setattr(pl.subprocess, "run", _fake_run(1, ""))
    assert pl._pid_liveness_windows(12345, timeout_s=5.0) is None


def test_windows_probe_exception_returns_none(monkeypatch) -> None:
    """Si tasklist lanza (timeout, FileNotFoundError, etc.) ⇒ None."""
    def boom(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="tasklist", timeout=5)
    monkeypatch.setattr(pl.subprocess, "run", boom)
    assert pl._pid_liveness_windows(12345, timeout_s=5.0) is None


def test_windows_pid_listed_returns_true(monkeypatch) -> None:
    stdout = '"python.exe","12345","Console","1","50.000 K"\r\n'
    monkeypatch.setattr(pl.subprocess, "run", _fake_run(0, stdout))
    assert pl._pid_liveness_windows(12345, timeout_s=5.0) is True


def test_windows_no_match_info_line_returns_false(monkeypatch) -> None:
    """'PID eq N' sin match imprime una línea informativa (rc 0) — eso es
    ausencia CONFIRMADA, no error."""
    stdout = "INFO: No tasks are running which match the specified criteria.\r\n"
    monkeypatch.setattr(pl.subprocess, "run", _fake_run(0, stdout))
    assert pl._pid_liveness_windows(12345, timeout_s=5.0) is False


def test_windows_pid_match_is_exact_not_substring(monkeypatch) -> None:
    """PID 123 NO debe matchear una fila del PID 12345 (match por campo CSV
    exacto, no substring del stdout)."""
    stdout = '"python.exe","12345","Console","1","50.000 K"\r\n'
    monkeypatch.setattr(pl.subprocess, "run", _fake_run(0, stdout))
    assert pl._pid_liveness_windows(123, timeout_s=5.0) is False


def test_windows_rc0_empty_stdout_is_none(monkeypatch) -> None:
    """W1: rc == 0 con stdout VACÍO es anómalo (tasklist sano siempre imprime
    una fila CSV o la línea INFO de no-match) — debe ser None, no False.
    Clasificarlo como 'ausente confirmado' habilita robar el marker de un
    holder vivo (el desastre B1)."""
    monkeypatch.setattr(pl.subprocess, "run", _fake_run(0, ""))
    assert pl._pid_liveness_windows(12345, timeout_s=5.0) is None


def test_windows_rc0_whitespace_stdout_is_none(monkeypatch) -> None:
    """W1: stdout solo-whitespace (pipe truncado / glitch de captura) tampoco
    es evidencia de ausencia — None."""
    monkeypatch.setattr(pl.subprocess, "run", _fake_run(0, "\r\n  \r\n"))
    assert pl._pid_liveness_windows(12345, timeout_s=5.0) is None


# ── W4: guard de PID inválido en el helper compartido ────────────────────

@pytest.mark.parametrize("bad_pid", [0, -1, -12345])
def test_nonpositive_pid_returns_none(bad_pid) -> None:
    """W4: pid <= 0 en POSIX sondea el process group entero (os.kill(0,0)) o
    TODOS los procesos señalizables (os.kill(-1,0)) — un 'vivo' sin sentido.
    El helper compartido debe rechazarlo con None (defensa en profundidad)."""
    assert pl.pid_liveness(bad_pid) is None


@pytest.mark.parametrize("bad_pid", [True, False, 1.0, 12345.7, "123", None])
def test_non_integral_pid_returns_none(bad_pid) -> None:
    """W4: int(True) == 1 (PID 1, vivo para siempre en POSIX) y los floats se
    truncan — tipos no-int se rechazan con None."""
    assert pl.pid_liveness(bad_pid) is None


# ── POSIX branch (os.kill(pid, 0)) ───────────────────────────────────────

def test_posix_live_pid_is_true(monkeypatch) -> None:
    """Un PID vivo NO debe reportarse muerto (el bug de Linux: tasklist no
    existe ⇒ except ⇒ False ⇒ robo del marker en CADA start)."""
    monkeypatch.setattr(pl.os, "kill", lambda pid, sig: None)
    assert pl._pid_liveness_posix(os.getpid()) is True


def test_posix_process_lookup_error_is_false(monkeypatch) -> None:
    def kill(pid, sig):
        raise ProcessLookupError
    monkeypatch.setattr(pl.os, "kill", kill)
    assert pl._pid_liveness_posix(999999) is False


def test_posix_permission_error_is_true(monkeypatch) -> None:
    """PermissionError = el proceso EXISTE pero no podemos señalizarlo ⇒ vivo."""
    def kill(pid, sig):
        raise PermissionError
    monkeypatch.setattr(pl.os, "kill", kill)
    assert pl._pid_liveness_posix(1) is True


def test_posix_unexpected_error_is_none(monkeypatch) -> None:
    def kill(pid, sig):
        raise OSError("weird")
    monkeypatch.setattr(pl.os, "kill", kill)
    assert pl._pid_liveness_posix(1) is None


# ── Dispatcher + simulación POSIX completa (sin tasklist) ────────────────

def test_dispatch_posix_platform_uses_os_kill_not_tasklist(monkeypatch) -> None:
    """En una plataforma no-Windows el helper NO invoca tasklist: usa os.kill
    y un PID vivo retorna True. Este es el test que hubiera cazado el
    comportamiento en Linux."""
    monkeypatch.setattr(pl, "_IS_WINDOWS", False)

    def no_subprocess(*args, **kwargs):
        raise AssertionError("pid_liveness no debe invocar subprocess en POSIX")
    monkeypatch.setattr(pl.subprocess, "run", no_subprocess)
    monkeypatch.setattr(pl.os, "kill", lambda pid, sig: None)

    assert pl.pid_liveness(os.getpid()) is True


def test_dispatch_windows_platform_uses_tasklist(monkeypatch) -> None:
    monkeypatch.setattr(pl, "_IS_WINDOWS", True)
    stdout = '"python.exe","777","Console","1","1.000 K"\r\n'
    monkeypatch.setattr(pl.subprocess, "run", _fake_run(0, stdout))
    assert pl.pid_liveness(777) is True


def test_pid_liveness_real_current_pid_is_true() -> None:
    """Smoke real (sin mocks): el PID propio siempre está vivo."""
    assert pl.pid_liveness(os.getpid()) is True


# ── Async wrapper ────────────────────────────────────────────────────────

def test_async_wrapper_returns_same_result(monkeypatch) -> None:
    monkeypatch.setattr(pl, "pid_liveness", lambda pid, timeout_s=5.0: None)
    result = asyncio.run(pl.pid_liveness_async(12345))
    assert result is None


def test_async_wrapper_bounds_executor_queueing(monkeypatch) -> None:
    """W5: el await de pid_liveness_async debe estar acotado. Si el executor
    default está saturado (writes de parquet de ~12s en cola), el timeout del
    subprocess NUNCA empieza a contar — el wait_for externo garantiza que
    start() no queda colgado; timeout ⇒ None (fail-closed)."""
    def stuck_probe(pid, timeout_s=5.0):
        time.sleep(5.0)  # simula quedar en cola / colgado
        return True

    monkeypatch.setattr(pl, "pid_liveness", stuck_probe)
    monkeypatch.setattr(pl, "ASYNC_PROBE_GRACE_S", 0.05)

    async def run():
        t0 = time.monotonic()
        result = await pl.pid_liveness_async(12345, timeout_s=0.1)
        elapsed = time.monotonic() - t0
        return result, elapsed

    result, elapsed = asyncio.run(run())
    assert result is None, "timeout del await debe ser indeterminado (fail-closed), no True/False"
    assert elapsed < 3.0, f"el await no quedó acotado (tardó {elapsed:.1f}s)"


# ── W6: contrato real de tasklist (Windows-only, sin mocks) ──────────────

_ON_WINDOWS = pl._IS_WINDOWS


@pytest.mark.skipif(not _ON_WINDOWS, reason="requiere el binario tasklist real (Windows)")
def test_real_tasklist_own_pid_is_true() -> None:
    """W6: la sonda real contra el PID propio retorna True — pinnea el
    contrato rc/stdout de tasklist con un match (fila CSV)."""
    assert pl._pid_liveness_windows(os.getpid(), timeout_s=10.0) is True


@pytest.mark.skipif(not _ON_WINDOWS, reason="requiere el binario tasklist real (Windows)")
def test_real_tasklist_unused_pid_is_false_not_none() -> None:
    """W6: un PID altísimo casi seguro inexistente retorna False (ausencia
    CONFIRMADA), NO None — pinnea que el no-match de tasklist es rc 0 + línea
    INFO, la suposición de la que depende W1."""
    result = pl._pid_liveness_windows(99_999_999, timeout_s=10.0)
    assert result is False, f"esperaba False (ausencia confirmada), obtuve {result!r}"


def test_async_wrapper_does_not_block_event_loop(monkeypatch) -> None:
    """La sonda sync (que puede tardar segundos) corre off-loop: mientras
    dura, el loop sigue procesando otras tasks."""
    def slow_probe(pid, timeout_s=5.0):
        time.sleep(0.3)
        return True

    monkeypatch.setattr(pl, "pid_liveness", slow_probe)

    async def run() -> int:
        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                ticks += 1
                await asyncio.sleep(0.01)

        t = asyncio.ensure_future(ticker())
        try:
            assert await pl.pid_liveness_async(12345) is True
        finally:
            t.cancel()
        return ticks

    ticks = asyncio.run(run())
    # Con el loop bloqueado 300ms, ticks sería ~1. Off-loop debe superar 10.
    assert ticks > 10, f"el loop quedó bloqueado durante la sonda (ticks={ticks})"
