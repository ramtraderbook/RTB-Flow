"""Tests H3 — rotación por sesión de backend.log y supervisor.log.

La rotación de backend.log era solo por tamaño (10 MB): un archivo chico
acumulaba días y 19 reinicios mezclados sin rotar nunca. Ahora rota en CADA
lanzamiento de uvicorn (un archivo rotado = una sesión del backend), con
banner grep-able de sesión, y supervisor.log rota en cada boot foreground.
"""

import logging
import os
from datetime import datetime, timedelta, timezone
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


class TestBootBannerResolvedPaths:
    """C2 (JD round 1) — visibilidad del override RTB_SUPERVISOR_LOGS_DIR."""

    def test_boot_banner_logs_resolved_paths(self, isolated_paths, monkeypatch, caplog):
        # El banner nombra SIEMPRE los LOGS_DIR/STATE_PATH resueltos (antes solo
        # ROOT_DIR), y sin la var seteada NO hay warning de override.
        monkeypatch.setattr(sup, "_save_state", lambda s: None)
        monkeypatch.delenv("RTB_SUPERVISOR_LOGS_DIR", raising=False)
        with caplog.at_level(logging.INFO, logger="supervisor"):
            sup._stamp_session_boot({})
        messages = [r.getMessage() for r in caplog.records]
        assert any(str(sup.LOGS_DIR) in m and str(sup.STATE_PATH) in m for m in messages)
        assert not any(
            r.levelno >= logging.WARNING and "RTB_SUPERVISOR_LOGS_DIR" in r.getMessage()
            for r in caplog.records
        )

    def test_boot_banner_warns_loudly_when_logs_dir_overridden(
        self, isolated_paths, monkeypatch, caplog
    ):
        # Con la var seteada (footgun split-brain en producción), el boot emite
        # UN warning ruidoso nombrando el LOGS_DIR redirigido.
        monkeypatch.setattr(sup, "_save_state", lambda s: None)
        monkeypatch.setenv("RTB_SUPERVISOR_LOGS_DIR", str(isolated_paths))
        with caplog.at_level(logging.INFO, logger="supervisor"):
            sup._stamp_session_boot({})
        warnings_ = [
            r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
        ]
        assert any(
            "RTB_SUPERVISOR_LOGS_DIR" in m and str(sup.LOGS_DIR) in m
            for m in warnings_
        )


def _burst_state(prev_healthy: bool) -> dict:
    """Estado simulado: la sesión previa del backend fue sana o un crash rápido."""
    started = datetime.now(timezone.utc) - timedelta(hours=2)
    healthy_span = timedelta(seconds=3600 if prev_healthy else 30)
    return {
        "backend_started_at": started.isoformat(timespec="seconds"),
        "backend_last_healthy_at": (started + healthy_span).isoformat(
            timespec="seconds"
        ),
        "backend_first_crash_captured": False,
    }


class TestCrashLoopRetention:
    """C3 (JD round 1) — la rotación por lanzamiento no debe perder la causa raíz.

    En un crash loop sostenido (overnight), rotar en CADA lanzamiento recicla
    los 10 slots y expulsa la PRIMERA sesión del burst (el traceback de la causa
    raíz) antes de que el operador despierte. Fix: al relanzar tras una sesión
    previa NO sana, la primera rotación del burst preserva una copia en
    ``backend.first-crash.log`` que no se sobreescribe hasta que una sesión sana
    resetee el marcador.
    """

    def _launch(self, state, content_after=None, tmp=None):
        sup._start_uvicorn(reason="dead", session_restart_count=1, state=state)
        sup._backend_log_handle.close()
        sup._backend_log_handle = None
        if content_after is not None:
            (tmp / "backend.log").write_text(content_after, encoding="utf-8")

    def test_prev_session_health_helper(self):
        assert sup._prev_backend_session_was_healthy(_burst_state(True)) is True
        assert sup._prev_backend_session_was_healthy(_burst_state(False)) is False
        # Sin datos (estado fresco / nunca healthy) → conservador: NO sana.
        assert sup._prev_backend_session_was_healthy({}) is False
        assert (
            sup._prev_backend_session_was_healthy(
                {"backend_started_at": "no-es-iso", "backend_last_healthy_at": "x"}
            )
            is False
        )
        # last_healthy ANTERIOR al launch (quedó de la sesión previa) → NO sana.
        now = datetime.now(timezone.utc)
        assert (
            sup._prev_backend_session_was_healthy(
                {
                    "backend_started_at": now.isoformat(timespec="seconds"),
                    "backend_last_healthy_at": (
                        now - timedelta(hours=1)
                    ).isoformat(timespec="seconds"),
                }
            )
            is False
        )

    def test_first_crash_log_survives_crash_burst(self, isolated_paths, monkeypatch):
        tmp = isolated_paths
        monkeypatch.setattr(
            sup.subprocess, "Popen", lambda *a, **k: SimpleNamespace(pid=1234)
        )

        # Sesión previa SANA → rotación normal, sin captura.
        (tmp / "backend.log").write_text("SESION-SANA\n", encoding="utf-8")
        state = _burst_state(prev_healthy=True)
        self._launch(state, content_after="ROOT-CAUSE-TRACEBACK\n", tmp=tmp)
        assert not (tmp / "backend.first-crash.log").exists()
        assert state["backend_first_crash_captured"] is False

        # Primer crash del burst → se captura backend.first-crash.log.
        state.update(_burst_state(prev_healthy=False))
        state["backend_first_crash_captured"] = False
        self._launch(state, content_after="crash-2\n", tmp=tmp)
        first_crash = (tmp / "backend.first-crash.log").read_text(encoding="utf-8")
        assert "ROOT-CAUSE-TRACEBACK" in first_crash
        assert state["backend_first_crash_captured"] is True

        # 12 relanzamientos más del burst: los slots .1...10 churnean pero el
        # first-crash NO se sobreescribe.
        for i in range(12):
            self._launch(state, content_after=f"crash-{i + 3}\n", tmp=tmp)
        preserved = (tmp / "backend.first-crash.log").read_text(encoding="utf-8")
        assert "ROOT-CAUSE-TRACEBACK" in preserved
        assert "crash-" not in preserved
        # El burst expulsó la causa raíz de la ventana rodante — por eso existe
        # la copia preservada.
        rolling = [
            (tmp / f"backend.log.{i}").read_text(encoding="utf-8")
            for i in range(1, sup.BACKEND_LOG_BACKUPS + 1)
            if (tmp / f"backend.log.{i}").exists()
        ]
        assert not any("ROOT-CAUSE-TRACEBACK" in c for c in rolling)

    def test_healthy_session_resets_marker_and_next_burst_recaptures(
        self, isolated_paths, monkeypatch
    ):
        tmp = isolated_paths
        monkeypatch.setattr(
            sup.subprocess, "Popen", lambda *a, **k: SimpleNamespace(pid=1234)
        )

        # Burst 1 capturado.
        (tmp / "backend.log").write_text("BURST-1-ROOT\n", encoding="utf-8")
        state = _burst_state(prev_healthy=False)
        self._launch(state, content_after="SESION-SANA-LARGA\n", tmp=tmp)
        assert "BURST-1-ROOT" in (tmp / "backend.first-crash.log").read_text(
            encoding="utf-8"
        )

        # Una sesión SANA resetea el marcador (la copia queda en disco).
        state.update(_burst_state(prev_healthy=True))
        self._launch(state, content_after="BURST-2-ROOT\n", tmp=tmp)
        assert state["backend_first_crash_captured"] is False

        # Burst 2 → recaptura (sobreescribe el incidente viejo, ya obsoleto).
        state.update(_burst_state(prev_healthy=False))
        self._launch(state, tmp=tmp)
        assert "BURST-2-ROOT" in (tmp / "backend.first-crash.log").read_text(
            encoding="utf-8"
        )

    def test_launch_without_state_keeps_legacy_behavior(self, isolated_paths, monkeypatch):
        # Compat: los call sites sin state (tests existentes) rotan sin capturar.
        tmp = isolated_paths
        monkeypatch.setattr(
            sup.subprocess, "Popen", lambda *a, **k: SimpleNamespace(pid=1234)
        )
        (tmp / "backend.log").write_text("ALGO\n", encoding="utf-8")
        sup._start_uvicorn(reason="dead", session_restart_count=1)
        assert not (tmp / "backend.first-crash.log").exists()
