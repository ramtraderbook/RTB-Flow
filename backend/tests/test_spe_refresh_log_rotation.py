"""The SPE daily refresh is launched by a Windows scheduled task, not by the
supervisor, so it never inherited the project's rotating handler. The task
appended raw stdout/stderr with ">>" and the file grew without a ceiling
(75 MB when this was added). These tests pin the cap.
"""
from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent.parent / "scripts" / "refresh_probability_books.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("_spe_refresh", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["_spe_refresh"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def spe(monkeypatch):
    module = _load_module()
    root = logging.getLogger()
    original = list(root.handlers)
    yield module
    root.handlers[:] = original


def test_rotation_caps_the_file_and_keeps_backups(spe, tmp_path, monkeypatch):
    monkeypatch.setattr(spe, "_LOG_PATH", tmp_path / "spe.log")
    monkeypatch.setattr(spe, "_LOG_MAX_BYTES", 2048)
    monkeypatch.setattr(spe, "_LOG_BACKUP_COUNT", 3)
    logging.getLogger().handlers.clear()

    spe._configure_logging(False)
    log = logging.getLogger("_spe_refresh_test")
    for i in range(400):
        log.info("relleno %d %s", i, "x" * 80)

    written = sorted(tmp_path.iterdir())
    assert len(written) > 1, "no rotó: un solo archivo"
    assert len(written) <= 4, f"más backups de los declarados: {[p.name for p in written]}"
    assert max(p.stat().st_size for p in written) < 2048 * 2


def test_defaults_match_the_supervisor_budget(spe):
    assert spe._LOG_MAX_BYTES == 5 * 1024 * 1024
    assert spe._LOG_BACKUP_COUNT == 5


def test_unopenable_log_does_not_abort_the_refresh(spe, tmp_path, monkeypatch):
    """A refresh that cannot open its log must still run."""
    monkeypatch.setattr(spe, "_LOG_PATH", tmp_path / "nope" / "spe.log")

    def _boom(*_a, **_k):
        raise OSError("disco lleno")

    monkeypatch.setattr(spe.logging.handlers, "RotatingFileHandler", _boom)
    logging.getLogger().handlers.clear()

    spe._configure_logging(False)  # no debe levantar

    assert any(isinstance(h, logging.StreamHandler) for h in logging.getLogger().handlers)
