"""W2 (JD round 1) — la copia del supervisor de la sonda de liveness debe ser
semánticamente ESPEJO del helper compartido (backend/utils/process_liveness.py).

Antes de este fix, `scripts/supervisor.py::_pid_liveness` hacía substring-match
sobre el stdout de `tasklist /NH` (sin /FO CSV): el PID 123 matcheaba dentro de
12345 o dentro de una columna "50,123 K" de Mem Usage ⇒ falso "vivo" — mientras
los comentarios y docs afirmaban paridad con el helper compartido (match exacto
por campo CSV). También se pinnea la semántica W1 (rc 0 + stdout vacío ⇒ None).
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from scripts import supervisor as sup


def _fake_run(returncode: int, stdout: str):
    def run(*args, **kwargs):
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr="")
    return run


def test_pid_match_is_exact_csv_field_not_substring(monkeypatch) -> None:
    """PID 123 NO debe matchear la fila del PID 12345 (falso 'vivo' que
    bloquearía un kill legítimo o validaría un marker ajeno)."""
    stdout = '"python.exe","12345","Console","1","50.123 K"\r\n'
    monkeypatch.setattr(sup.subprocess, "run", _fake_run(0, stdout))
    assert sup._pid_liveness(123) is False


def test_pid_does_not_match_mem_usage_column(monkeypatch) -> None:
    """El PID tampoco puede matchear dentro de otra columna (Mem Usage)."""
    stdout = '"node.exe","99887","Console","1","50.123 K"\r\n'
    monkeypatch.setattr(sup.subprocess, "run", _fake_run(0, stdout))
    assert sup._pid_liveness(123) is False


def test_pid_listed_returns_true(monkeypatch) -> None:
    stdout = '"python.exe","12345","Console","1","50.000 K"\r\n'
    monkeypatch.setattr(sup.subprocess, "run", _fake_run(0, stdout))
    assert sup._pid_liveness(12345) is True


def test_no_match_info_line_returns_false(monkeypatch) -> None:
    stdout = "INFO: No tasks are running which match the specified criteria.\r\n"
    monkeypatch.setattr(sup.subprocess, "run", _fake_run(0, stdout))
    assert sup._pid_liveness(12345) is False


def test_rc0_empty_stdout_is_none(monkeypatch) -> None:
    """W1 (paridad con el helper compartido): stdout vacío con rc 0 es un
    glitch de captura, no ausencia confirmada ⇒ None."""
    monkeypatch.setattr(sup.subprocess, "run", _fake_run(0, ""))
    assert sup._pid_liveness(12345) is None


def test_nonzero_rc_is_none(monkeypatch) -> None:
    monkeypatch.setattr(sup.subprocess, "run", _fake_run(1, ""))
    assert sup._pid_liveness(12345) is None


def test_probe_exception_is_none(monkeypatch) -> None:
    def boom(*args, **kwargs):
        raise OSError("glitch")
    monkeypatch.setattr(sup.subprocess, "run", boom)
    assert sup._pid_liveness(12345) is None


# ── W3 (JD round 2): la causa de la sonda debe verse a nivel WARNING ──────

def test_probe_exception_cause_logged_at_warning(monkeypatch, caplog) -> None:
    """W3: el nivel default del proyecto es INFO — un logger.debug de la causa
    (tasklist lanzó / rc != 0) es invisible en un incidente. Paridad con el
    helper compartido (backend/utils/process_liveness.py): WARNING."""
    import logging

    def boom(*args, **kwargs):
        raise OSError("glitch")

    monkeypatch.setattr(sup.subprocess, "run", boom)
    with caplog.at_level(logging.WARNING):
        assert sup._pid_liveness(12345) is None
    joined = " ".join(r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING)
    assert "tasklist" in joined and "12345" in joined, (
        "la causa concreta de la sonda debe loguearse a WARNING (visible con nivel INFO)"
    )


def test_probe_nonzero_rc_cause_logged_at_warning(monkeypatch, caplog) -> None:
    import logging

    monkeypatch.setattr(sup.subprocess, "run", _fake_run(2, ""))
    with caplog.at_level(logging.WARNING):
        assert sup._pid_liveness(12345) is None
    joined = " ".join(r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING)
    assert "rc=" in joined and "12345" in joined
