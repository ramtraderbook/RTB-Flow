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
