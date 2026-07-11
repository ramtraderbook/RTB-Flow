"""Tests H3 — rotación por sesión de backend.log y supervisor.log.

La rotación de backend.log era solo por tamaño (10 MB): un archivo chico
acumulaba días y 19 reinicios mezclados sin rotar nunca. Ahora rota en CADA
lanzamiento de uvicorn (un archivo rotado = una sesión del backend), con
banner grep-able de sesión, y supervisor.log rota en cada boot foreground.
"""

import logging
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

import scripts.supervisor as sup


@pytest.fixture()
def isolated_paths(monkeypatch, tmp_path):
    """Redirige los paths del supervisor a un tmp_path por-test."""
    monkeypatch.setattr(sup, "LOGS_DIR", tmp_path)
    monkeypatch.setattr(sup, "LOG_PATH", tmp_path / "supervisor.log")
    monkeypatch.setattr(sup, "BACKEND_LOG_PATH", tmp_path / "backend.log")
    monkeypatch.setattr(sup, "FRONTEND_LOG_PATH", tmp_path / "frontend.log")
    monkeypatch.setattr(sup, "STATE_PATH", tmp_path / "supervisor_state.json")
    yield tmp_path
    # Cerrar el handle del backend.log que _start_uvicorn deja abierto.
    if sup._backend_log_handle is not None:
        try:
            sup._backend_log_handle.close()
        except Exception:
            pass
        sup._backend_log_handle = None


class TestBackendLogLaunchRotation:
    def test_rotation_cascade_on_every_launch(self, isolated_paths):
        # (a) rota SIEMPRE que el archivo exista con contenido, sin umbral de
        # tamaño: .log → .1 y el .1 previo → .2.
        tmp = isolated_paths
        (tmp / "backend.log").write_text("SESSION-A", encoding="utf-8")
        (tmp / "backend.log.1").write_text("SESSION-Z", encoding="utf-8")

        sup._rotate_backend_log()

        assert (tmp / "backend.log.1").read_text(encoding="utf-8") == "SESSION-A"
        assert (tmp / "backend.log.2").read_text(encoding="utf-8") == "SESSION-Z"
        assert not (tmp / "backend.log").exists()

    def test_zero_byte_file_is_not_rotated(self, isolated_paths):
        # (b) un backend.log vacío no genera archivos rotados vacíos.
        tmp = isolated_paths
        (tmp / "backend.log").write_text("", encoding="utf-8")

        sup._rotate_backend_log()

        assert (tmp / "backend.log").exists()
        assert not (tmp / "backend.log.1").exists()

    def test_sessions_never_mix_and_banner_present(self, isolated_paths, monkeypatch):
        # (c) e2e: dos lanzamientos consecutivos — el backend.log activo tiene
        # SOLO la sesión 2 (más su banner NUEVA SESIÓN BACKEND); la sesión 1
        # queda entera en .log.1.
        tmp = isolated_paths
        monkeypatch.setattr(
            sup.subprocess, "Popen",
            lambda *a, **k: SimpleNamespace(pid=1234),
        )

        sup._start_uvicorn(reason="boot", session_restart_count=0)
        sup._backend_log_handle.write("SESSION-1-LINE\n")
        sup._backend_log_handle.flush()

        sup._start_uvicorn(reason="dead", session_restart_count=1)
        sup._backend_log_handle.flush()

        active = (tmp / "backend.log").read_text(encoding="utf-8")
        rotated = (tmp / "backend.log.1").read_text(encoding="utf-8")
        assert "SESSION-1-LINE" not in active
        assert "SESSION-1-LINE" in rotated
        assert "NUEVA SESIÓN BACKEND" in active
        assert "motivo=dead" in active
        assert "reinicio de sesión #1" in active
        assert f"supervisor PID {os.getpid()}" in active
        # La sesión 1 también arrancó con su banner (quedó en el rotado).
        assert "NUEVA SESIÓN BACKEND" in rotated
        assert "motivo=boot" in rotated

    def test_windows_lock_fallback_appends_with_banner(
        self, isolated_paths, monkeypatch, caplog
    ):
        # (d) si el rename falla (PermissionError: tail del operador, proceso
        # ajeno), degrada a append con warning — y el banner igual delimita la
        # sesión nueva dentro del archivo compartido.
        tmp = isolated_paths
        (tmp / "backend.log").write_text("SESSION-A\n", encoding="utf-8")
        monkeypatch.setattr(
            sup.subprocess, "Popen",
            lambda *a, **k: SimpleNamespace(pid=1234),
        )

        def _deny_rename(self, target):
            raise PermissionError("locked by another process")

        monkeypatch.setattr(Path, "rename", _deny_rename)

        with caplog.at_level(logging.WARNING, logger="supervisor"):
            proc = sup._start_uvicorn(reason="dead", session_restart_count=3)

        assert proc.pid == 1234
        content = (tmp / "backend.log").read_text(encoding="utf-8")
        assert content.startswith("SESSION-A")  # degradó a append, no perdió nada
        assert "NUEVA SESIÓN BACKEND" in content
        assert any(
            "backend.log" in r.getMessage() and "append" in r.getMessage()
            for r in caplog.records
        )


class TestSupervisorLogBootRotation:
    def test_setup_logging_rolls_over_previous_session(self, isolated_paths):
        # (e) el boot foreground rota supervisor.log: lo viejo queda en .1,
        # los logs nuevos arrancan en un archivo fresco.
        tmp = isolated_paths
        (tmp / "supervisor.log").write_text("OLD-SESSION-LINE\n", encoding="utf-8")

        sup._setup_logging()
        sup.logger.info("fresh-session-line")
        for handler in sup.logger.handlers:
            handler.flush()

        rotated = (tmp / "supervisor.log.1").read_text(encoding="utf-8")
        active = (tmp / "supervisor.log").read_text(encoding="utf-8")
        assert "OLD-SESSION-LINE" in rotated
        assert "fresh-session-line" in active
        assert "OLD-SESSION-LINE" not in active

    def test_setup_logging_with_empty_log_does_not_rotate(self, isolated_paths):
        tmp = isolated_paths
        sup._setup_logging()
        assert not (tmp / "supervisor.log.1").exists()

    def test_boot_banner_has_grep_anchor(self, isolated_paths, monkeypatch, caplog):
        # El banner de boot contiene el literal grep-able con PID y timestamp.
        monkeypatch.setattr(sup, "_save_state", lambda s: None)
        with caplog.at_level(logging.INFO, logger="supervisor"):
            sup._stamp_session_boot({})
        messages = [r.getMessage() for r in caplog.records]
        assert any(
            "NUEVA SESIÓN DEL SUPERVISOR" in m and f"PID {os.getpid()}" in m
            for m in messages
        )
