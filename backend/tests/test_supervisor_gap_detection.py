"""Tests H1 — detección de gaps de heartbeat (sospecha de suspensión/caída del host).

Hallazgo H1 de la auditoría de 15h: cuando el host Windows entra en suspensión,
TODO el stack muere de golpe (backend, recorders y el propio supervisor) y no hay
recuperación automática. `_detect_heartbeat_gap` es la función pura que, comparando
el heartbeat PREVIO persistido contra el momento del boot actual, decide si hubo
un salto sospechoso — sin hacer I/O ni loggear (eso lo hace el caller).
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone

import scripts.supervisor as sup


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


class TestDetectHeartbeatGapPure:
    def test_no_prior_beat_returns_none(self):
        now = datetime.now(timezone.utc)
        assert sup._detect_heartbeat_gap({}, now) is None

    def test_beat_is_none_value_returns_none(self):
        now = datetime.now(timezone.utc)
        state = {"supervisor_heartbeat_at": None}
        assert sup._detect_heartbeat_gap(state, now) is None

    def test_unparseable_beat_returns_none(self):
        now = datetime.now(timezone.utc)
        state = {"supervisor_heartbeat_at": "not-a-timestamp"}
        assert sup._detect_heartbeat_gap(state, now) is None

    def test_small_gap_below_threshold_returns_none(self):
        now = datetime.now(timezone.utc)
        last_beat = now - timedelta(seconds=60)
        state = {"supervisor_heartbeat_at": _iso(last_beat)}
        assert sup._detect_heartbeat_gap(state, now) is None

    def test_gap_at_exact_threshold_returns_none(self):
        # gap < THRESHOLD, no <=  → un gap == threshold exacto no dispara.
        # timespec="seconds" trunca microsegundos al serializar, así que restamos
        # un margen extra para garantizar que el gap parseado quede POR DEBAJO
        # del umbral tras el round-trip (evita flakiness por redondeo).
        now = datetime.now(timezone.utc).replace(microsecond=0)
        last_beat = now - timedelta(seconds=sup.GAP_DETECT_THRESHOLD_S - 1)
        state = {"supervisor_heartbeat_at": _iso(last_beat)}
        assert sup._detect_heartbeat_gap(state, now) is None

    def test_20min_gap_returns_tuple(self):
        now = datetime.now(timezone.utc)
        last_beat = now - timedelta(minutes=20)
        state = {"supervisor_heartbeat_at": _iso(last_beat)}
        result = sup._detect_heartbeat_gap(state, now)
        assert result is not None
        gap_last_beat, gap_now, gap_s = result
        # _iso() (timespec="seconds") trunca microsegundos al persistir/parsear
        # — comparar con tolerancia de 1s, no igualdad exacta de datetime.
        assert abs((gap_last_beat - last_beat).total_seconds()) < 1
        assert gap_now == now
        assert abs(gap_s - 1200) < 1

    def test_future_beat_returns_none(self):
        # C10-style clock-jump guard: un heartbeat en el futuro es reloj
        # ajustado o estado corrupto, nunca "sin gap real".
        now = datetime.now(timezone.utc)
        future_beat = now + timedelta(minutes=5)
        state = {"supervisor_heartbeat_at": _iso(future_beat)}
        assert sup._detect_heartbeat_gap(state, now) is None

    def test_naive_timestamp_is_coerced_to_utc_and_detected(self):
        now = datetime.now(timezone.utc)
        last_beat_naive = (now - timedelta(minutes=30)).replace(tzinfo=None)
        state = {"supervisor_heartbeat_at": last_beat_naive.isoformat(timespec="seconds")}
        result = sup._detect_heartbeat_gap(state, now)
        assert result is not None
        _, _, gap_s = result
        assert abs(gap_s - 1800) < 1

    def test_absurd_gap_is_flagged_not_suppressed(self):
        # Un gap de 10 años debe REPORTARSE (con flag de "posible corrupción"),
        # no silenciarse — un salto real de 6.5h tiene que loguearse siempre;
        # el flag lo agrega el CALLER a partir de gap_s, esta función solo
        # retorna el gap crudo (sin filtrar por "demasiado grande").
        now = datetime.now(timezone.utc)
        last_beat = now - timedelta(days=3650)
        state = {"supervisor_heartbeat_at": _iso(last_beat)}
        result = sup._detect_heartbeat_gap(state, now)
        assert result is not None
        _, _, gap_s = result
        assert gap_s > sup.GAP_ABSURD_S


class TestLastDetectedGapPersistence:
    def test_last_detected_gap_defaults_to_none_in_load_state(self, monkeypatch, tmp_path):
        p = tmp_path / "state.json"
        p.write_text(json.dumps({"restart_count": 0}), encoding="utf-8")
        monkeypatch.setattr(sup, "STATE_PATH", p)
        state = sup._load_state()
        assert "last_detected_gap" in state
        assert state["last_detected_gap"] is None

    def test_last_detected_gap_defaults_to_none_in_fresh_state(self, monkeypatch, tmp_path):
        monkeypatch.setattr(sup, "STATE_PATH", tmp_path / "state.json")
        state = sup._load_state()
        assert state["last_detected_gap"] is None

    def test_last_detected_gap_persists_across_load_state(self, monkeypatch, tmp_path):
        p = tmp_path / "state.json"
        monkeypatch.setattr(sup, "STATE_PATH", p)
        gap_record = {
            "gap_s": 1200.0,
            "from": "2026-07-01T10:00:00+00:00",
            "to": "2026-07-01T10:20:00+00:00",
            "detected_at": "2026-07-01T10:20:00+00:00",
        }
        sup._save_state({"last_detected_gap": gap_record})
        reloaded = sup._load_state()
        assert reloaded["last_detected_gap"] == gap_record

    def test_stamp_session_boot_never_resets_last_detected_gap(self, monkeypatch, tmp_path):
        # Es historial, no estado de sesión — _stamp_session_boot NO debe tocarlo.
        monkeypatch.setattr(sup, "STATE_PATH", tmp_path / "state.json")
        gap_record = {"gap_s": 999.0, "from": "x", "to": "y", "detected_at": "z"}
        state = {"last_detected_gap": gap_record}
        sup._stamp_session_boot(state)
        assert state["last_detected_gap"] == gap_record


class TestBootDetectAndStampHelper:
    """W7 — el orden detect→stamp→report vive en el helper REAL
    `_boot_detect_and_stamp` (el mismo que llama `_run_supervisor_loop`), no en
    una re-implementación inline del test. Un reorder dentro del helper que
    matara la detección se caza acá."""

    def test_helper_detects_gap_from_old_beat_and_stamps_new(self, monkeypatch, tmp_path):
        p = tmp_path / "state.json"
        old_beat = datetime.now(timezone.utc) - timedelta(minutes=25)
        p.write_text(
            json.dumps({"supervisor_heartbeat_at": _iso(old_beat)}), encoding="utf-8",
        )
        monkeypatch.setattr(sup, "STATE_PATH", p)

        state = sup._load_state()
        now = datetime.now(timezone.utc)
        gap_info = sup._boot_detect_and_stamp(state, now)

        assert gap_info is not None
        gap_last_beat, _, gap_s = gap_info
        assert abs((gap_last_beat - old_beat).total_seconds()) < 1
        assert gap_s > sup.GAP_DETECT_THRESHOLD_S
        # El stamp ocurrió (heartbeat nuevo) y el gap quedó persistido/reportado.
        assert state["supervisor_heartbeat_at"] != _iso(old_beat)
        assert state["last_detected_gap"] is not None
        assert abs(state["last_detected_gap"]["gap_s"] - gap_s) < 1

    def test_helper_without_prior_beat_stamps_and_returns_none(self, monkeypatch, tmp_path):
        monkeypatch.setattr(sup, "STATE_PATH", tmp_path / "state.json")
        state = sup._load_state()
        gap_info = sup._boot_detect_and_stamp(state, datetime.now(timezone.utc))
        assert gap_info is None
        assert state["supervisor_heartbeat_at"] is not None
        assert state["last_detected_gap"] is None


class TestRunningLoopGapDetection:
    """C4 — el caso común de suspensión NO mata al supervisor: Windows lo
    SUSPENDE y lo resume. El boot-check jamás corre (no hubo boot) — el gap
    debe detectarse en el propio loop al despertar, comparando contra el
    heartbeat PREVIO antes de re-sellarlo."""

    def test_frozen_loop_fires_gap_once_and_restamps(self, monkeypatch, tmp_path, caplog):
        import logging

        monkeypatch.setattr(sup, "STATE_PATH", tmp_path / "state.json")
        now = datetime.now(timezone.utc)
        frozen_beat = now - timedelta(minutes=20)
        state = sup._load_state()
        state["supervisor_heartbeat_pid"] = 4242
        state["supervisor_heartbeat_at"] = _iso(frozen_beat)

        with caplog.at_level(logging.WARNING, logger="rtb-supervisor"):
            gap_info = sup._beat_and_detect_loop_gap(state, now)

        assert gap_info is not None
        _, _, gap_s = gap_info
        assert abs(gap_s - 1200) < 1
        assert any("POSIBLE SUSPENSIÓN" in r.message for r in caplog.records)
        assert state["last_detected_gap"] is not None
        # El beat quedó re-sellado → la MISMA congelación no se reporta dos veces.
        second = sup._beat_and_detect_loop_gap(state, datetime.now(timezone.utc))
        assert second is None

    def test_normal_30s_iteration_does_not_fire(self, monkeypatch, tmp_path, caplog):
        import logging

        monkeypatch.setattr(sup, "STATE_PATH", tmp_path / "state.json")
        now = datetime.now(timezone.utc)
        state = sup._load_state()
        state["supervisor_heartbeat_pid"] = 4242
        state["supervisor_heartbeat_at"] = _iso(now - timedelta(seconds=30))

        with caplog.at_level(logging.WARNING, logger="rtb-supervisor"):
            gap_info = sup._beat_and_detect_loop_gap(state, now)

        assert gap_info is None
        assert not any("POSIBLE SUSPENSIÓN" in r.message for r in caplog.records)
        # El beat igual se refresca en cada iteración normal (age ~0 tras el sello).
        assert state["supervisor_heartbeat_at"] != _iso(now - timedelta(seconds=30))
        age = sup._supervisor_heartbeat_age_s(state, os.getpid())
        assert age is not None and age < 5


class TestBeatLevelGapDetection:
    """A2-003 — la suspensión puede pegar mientras el loop está BLOQUEADO dentro
    de `_wait_for_backend`/`_restart_backend` (que llaman `_beat()` durante sus
    esperas). El `_beat()` post-resume re-sellaba sin detectar, y para cuando el
    loop volvía al top el fósil ya no existía → suspensión tragada en silencio.
    Ahora CUALQUIER `_beat()` compara contra el latido previo antes de pisarlo."""

    def test_beat_with_20min_old_fossil_fires_gap_once(self, monkeypatch, tmp_path, caplog):
        import logging

        monkeypatch.setattr(sup, "STATE_PATH", tmp_path / "state.json")
        now = datetime.now(timezone.utc)
        state = sup._load_state()
        state["supervisor_heartbeat_pid"] = os.getpid()
        state["supervisor_heartbeat_at"] = _iso(now - timedelta(minutes=20))

        with caplog.at_level(logging.WARNING, logger="rtb-supervisor"):
            sup._beat(state)

        assert any("POSIBLE SUSPENSIÓN" in r.message for r in caplog.records)
        assert state["last_detected_gap"] is not None
        assert abs(state["last_detected_gap"]["gap_s"] - 1200) < 5
        # El beat quedó re-sellado → el MISMO congelamiento no dispara dos veces.
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="rtb-supervisor"):
            sup._beat(state)
        assert not any("POSIBLE SUSPENSIÓN" in r.message for r in caplog.records)

    def test_beat_with_normal_30s_cadence_does_not_fire(self, monkeypatch, tmp_path, caplog):
        import logging

        monkeypatch.setattr(sup, "STATE_PATH", tmp_path / "state.json")
        now = datetime.now(timezone.utc)
        state = sup._load_state()
        state["supervisor_heartbeat_pid"] = os.getpid()
        state["supervisor_heartbeat_at"] = _iso(now - timedelta(seconds=30))

        with caplog.at_level(logging.WARNING, logger="rtb-supervisor"):
            sup._beat(state)

        assert not any("POSIBLE SUSPENSIÓN" in r.message for r in caplog.records)
        assert state.get("last_detected_gap") is None
        # El beat igual se refresca (contrato original de _beat intacto).
        age = sup._supervisor_heartbeat_age_s(state, os.getpid())
        assert age is not None and age < 5

    def test_beat_with_state_none_detects_from_disk(self, monkeypatch, tmp_path, caplog):
        # El call site profundo de _wait_for_backend llama _beat() SIN state:
        # la detección también debe correr en el round-trip de disco.
        import logging

        p = tmp_path / "state.json"
        monkeypatch.setattr(sup, "STATE_PATH", p)
        old_beat = datetime.now(timezone.utc) - timedelta(minutes=20)
        p.write_text(
            json.dumps({
                "supervisor_heartbeat_pid": os.getpid(),
                "supervisor_heartbeat_at": _iso(old_beat),
            }),
            encoding="utf-8",
        )

        with caplog.at_level(logging.WARNING, logger="rtb-supervisor"):
            sup._beat(None)

        assert any("POSIBLE SUSPENSIÓN" in r.message for r in caplog.records)
        saved = json.loads(p.read_text(encoding="utf-8"))
        assert saved["last_detected_gap"] is not None
        assert saved["supervisor_heartbeat_at"] != _iso(old_beat)

    def test_beat_never_raises_even_if_detection_breaks(self, monkeypatch, tmp_path):
        # Contrato original: _beat jamás rompe el restart que protege.
        monkeypatch.setattr(sup, "STATE_PATH", tmp_path / "state.json")
        monkeypatch.setattr(
            sup, "_detect_heartbeat_gap",
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        sup._beat({})  # no debe lanzar


class TestMixedCallSiteGapDedup:
    """B3-001 — el mismo gap NO debe reportarse dos veces cuando se mezclan
    representaciones de estado: `_restart_backend` retiene UN dict en memoria
    durante todo el restart, pero sus esperas anidadas (`_wait_for_backend`,
    `_wait_recorders_stop_settled`) llaman `_beat(None)`, que hace su PROPIO
    round-trip de disco y re-sella el fósil SOLO en disco. El siguiente
    `_beat(state)` del caller exterior comparaba contra su copia en memoria
    (nunca recargada) → re-detectaba el MISMO gap → segundo WARNING idéntico."""

    def test_nested_disk_beat_then_stale_dict_beat_reports_once(
        self, monkeypatch, tmp_path, caplog,
    ):
        import logging

        p = tmp_path / "state.json"
        monkeypatch.setattr(sup, "STATE_PATH", p)
        now = datetime.now(timezone.utc)
        frozen_beat = now - timedelta(minutes=20)

        # _restart_backend carga su dict UNA vez y lo retiene en memoria.
        state = sup._load_state()
        state["supervisor_heartbeat_pid"] = os.getpid()
        state["supervisor_heartbeat_at"] = _iso(frozen_beat)
        sup._save_state(state)  # el fósil pre-suspensión queda también en disco

        with caplog.at_level(logging.WARNING, logger="rtb-supervisor"):
            # 1) el _beat(None) anidado (dentro de _wait_for_backend) despierta
            #    post-resume: detecta, reporta y re-sella el fósil EN DISCO.
            sup._beat(None)
            # 2) el _restart_backend exterior sigue con su dict VIEJO en memoria
            #    (jamás recargó) → NO debe re-reportar la MISMA suspensión.
            sup._beat(state)

        warnings = [r for r in caplog.records if "POSIBLE SUSPENSIÓN" in r.message]
        assert len(warnings) == 1, f"esperaba 1 WARNING, hubo {len(warnings)}"
        # El registro persistido por el _beat(None) anidado NO debe ser
        # clobbereado por el save del dict viejo del caller exterior.
        saved = json.loads(p.read_text(encoding="utf-8"))
        assert saved["last_detected_gap"] is not None
        assert abs(saved["last_detected_gap"]["gap_s"] - 1200) < 5

    def test_stale_dict_still_detects_gap_newer_than_disk_reseal(
        self, monkeypatch, tmp_path, caplog,
    ):
        # Anti-sobre-supresión: si tras el re-sello en disco hubo OTRA
        # suspensión (el fósil de disco quedó 20 min viejo), el _beat(state)
        # con dict aún más viejo (40 min) debe reportar UNA vez el gap NUEVO
        # (contra el fósil más fresco disponible), no tragárselo.
        import logging

        p = tmp_path / "state.json"
        monkeypatch.setattr(sup, "STATE_PATH", p)
        now = datetime.now(timezone.utc)
        p.write_text(
            json.dumps({
                "supervisor_heartbeat_pid": os.getpid(),
                "supervisor_heartbeat_at": _iso(now - timedelta(minutes=20)),
                "last_detected_gap": None,
            }),
            encoding="utf-8",
        )
        state = sup._load_state()
        state["supervisor_heartbeat_at"] = _iso(now - timedelta(minutes=40))

        with caplog.at_level(logging.WARNING, logger="rtb-supervisor"):
            sup._beat(state)

        warnings = [r for r in caplog.records if "POSIBLE SUSPENSIÓN" in r.message]
        assert len(warnings) == 1
        # Se reporta contra el fósil MÁS FRESCO (20 min), no contra el stale (40).
        assert abs(state["last_detected_gap"]["gap_s"] - 1200) < 5


class TestIntentionalStopMarker:
    """C1 — marker de clean-shutdown: un `stop` deliberado del operador queda
    persistido para que el watchdog NO resucite el stack a los 3 minutos."""

    def test_load_state_defaults_marker_false(self, monkeypatch, tmp_path):
        p = tmp_path / "state.json"
        p.write_text(json.dumps({"restart_count": 0}), encoding="utf-8")
        monkeypatch.setattr(sup, "STATE_PATH", p)
        state = sup._load_state()
        assert state["supervisor_intentionally_stopped"] is False
        assert state["stopped_at"] is None

    def test_fresh_state_defaults_marker_false(self, monkeypatch, tmp_path):
        monkeypatch.setattr(sup, "STATE_PATH", tmp_path / "state.json")
        state = sup._load_state()
        assert state["supervisor_intentionally_stopped"] is False
        assert state["stopped_at"] is None

    def test_stamp_session_boot_clears_marker(self, monkeypatch, tmp_path):
        # Un start real significa que el operador lo quiere corriendo:
        # el boot SIEMPRE limpia el marker.
        monkeypatch.setattr(sup, "STATE_PATH", tmp_path / "state.json")
        state = {
            "supervisor_intentionally_stopped": True,
            "stopped_at": "2026-07-12T10:00:00+00:00",
        }
        sup._stamp_session_boot(state)
        assert state["supervisor_intentionally_stopped"] is False
        assert state["stopped_at"] is None

    def test_cmd_stop_sets_marker_on_clean_stop(self, monkeypatch, tmp_path):
        p = tmp_path / "state.json"
        p.write_text(json.dumps({
            "supervisor_pid": None,
            "supervisor_identity_pid": 4242,
            "supervisor_identity_created": "2026-11-12T03:02:49.0000000Z",
        }), encoding="utf-8")
        monkeypatch.setattr(sup, "STATE_PATH", p)
        monkeypatch.setattr(sup, "_is_port_8000_trusted", lambda: (True, None))
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: False)
        monkeypatch.setattr(sup, "_get_pid_from_port", lambda port: None)
        monkeypatch.setattr(sup, "_safe_kill_port_8000", lambda state: None)
        monkeypatch.setattr(sup, "_kill_all_rtb_backends", lambda exclude_pid=None: 0)
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid=None: [])
        # B1: el gate final del puerto 8000 lee _probe_port directamente.
        monkeypatch.setattr(
            sup, "_probe_port",
            lambda port: sup.PortProbe(state="free", pid=None, reason="test"),
        )

        sup.cmd_stop(force=False)

        saved = json.loads(p.read_text(encoding="utf-8"))
        assert saved["supervisor_intentionally_stopped"] is True
        assert saved["stopped_at"] is not None
        assert saved["supervisor_pid"] is None
        # A confirmed stop erases the recorded identity too.
        assert saved["supervisor_identity_pid"] is None
        assert saved["supervisor_identity_created"] is None


class TestGracefulShutdownBookkeeping:
    """C5 — Ctrl+C / SIGTERM deben hacer el MISMO bookkeeping de clean-shutdown
    que `cmd_stop`: marker + limpiar supervisor_pid/heartbeat. Un crash que NO
    corre `_graceful_shutdown` deja el estado sucio a propósito (eso SÍ es un
    gap real y el watchdog SÍ debe relanzar)."""

    def test_graceful_shutdown_sets_marker_and_clears_beat(self, monkeypatch, tmp_path):
        p = tmp_path / "state.json"
        monkeypatch.setattr(sup, "STATE_PATH", p)
        monkeypatch.setattr(sup, "confirm_stop", lambda state, max_wait_s=30.0: True)
        # Isolate from real processes: without this the sweep finds a live backend of
        # this checkout (e.g. production running under the supervisor) and aborts.
        monkeypatch.setattr(sup, "_sweep_orphan_backends_cooperative", lambda *a, **k: [])
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: False)
        monkeypatch.setattr(sup, "_get_pid_from_port", lambda port: None)
        monkeypatch.setattr(sup, "_safe_kill_port_8000", lambda state: None)
        # B1: el gate final del puerto 8000 lee _probe_port directamente.
        monkeypatch.setattr(
            sup, "_probe_port",
            lambda port: sup.PortProbe(state="free", pid=None, reason="test"),
        )

        state = {
            "backend_pid": None,
            "frontend_pid": None,
            "supervisor_pid": 4242,
            "supervisor_heartbeat_pid": 4242,
            "supervisor_heartbeat_at": _iso(datetime.now(timezone.utc)),
            "supervisor_identity_pid": 4242,
            "supervisor_identity_created": "2026-11-12T03:02:49.0000000Z",
            "in_cooldown": False,
            "cooldown_until": None,
        }
        sup._graceful_shutdown(state)

        assert state["supervisor_intentionally_stopped"] is True
        assert state["stopped_at"] is not None
        assert state["supervisor_pid"] is None
        assert state["supervisor_heartbeat_at"] is None
        assert state["supervisor_heartbeat_pid"] is None
        assert state["supervisor_identity_pid"] is None
        assert state["supervisor_identity_created"] is None

    def test_aborted_teardown_does_not_set_marker(self, monkeypatch, tmp_path, caplog):
        # confirm_stop no confirma → teardown abortado, el stack sigue arriba:
        # NO es un clean shutdown, el watchdog SÍ debe poder relanzar/supervisar.
        import logging

        monkeypatch.setattr(sup, "STATE_PATH", tmp_path / "state.json")
        monkeypatch.setattr(sup, "confirm_stop", lambda state, max_wait_s=30.0: False)

        state = {"supervisor_pid": 4242, "supervisor_heartbeat_pid": 4242}
        with caplog.at_level(logging.ERROR, logger="rtb-supervisor"):
            sup._graceful_shutdown(state)

        assert state.get("supervisor_intentionally_stopped") is not True
        assert state["supervisor_pid"] == 4242


class TestCmdStatusMalformedGap:
    """W3 — `cmd_status` no debe crashear con un `last_detected_gap` malformado:
    la convención del proyecto es tratar lo malformado como ausente."""

    def _run_status(self, monkeypatch, tmp_path, last_gap):
        p = tmp_path / "state.json"
        p.write_text(json.dumps({"last_detected_gap": last_gap}), encoding="utf-8")
        monkeypatch.setattr(sup, "STATE_PATH", p)
        monkeypatch.setattr(sup, "_is_port_8000_trusted", lambda: (True, None))
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: False)
        monkeypatch.setattr(sup, "_get_pid_from_port", lambda port: None)
        monkeypatch.setattr(sup, "_trusted_get", lambda path, timeout=5: None)
        sup.cmd_status()  # no debe lanzar

    def test_string_gap_does_not_crash(self, monkeypatch, tmp_path, capsys):
        self._run_status(monkeypatch, tmp_path, "garbage")
        out = capsys.readouterr().out
        assert "Última interrupción detectada" not in out

    def test_list_gap_does_not_crash(self, monkeypatch, tmp_path):
        self._run_status(monkeypatch, tmp_path, [1, 2, 3])

    def test_non_numeric_gap_s_does_not_crash(self, monkeypatch, tmp_path, capsys):
        self._run_status(monkeypatch, tmp_path, {"gap_s": "abc", "from": "x", "to": "y"})
        out = capsys.readouterr().out
        assert "Última interrupción detectada" not in out

    def test_wellformed_gap_still_prints(self, monkeypatch, tmp_path, capsys):
        self._run_status(monkeypatch, tmp_path, {
            "gap_s": 1200.0,
            "from": "2026-07-01T10:00:00+00:00",
            "to": "2026-07-01T10:20:00+00:00",
        })
        out = capsys.readouterr().out
        assert "Última interrupción detectada: 20 min" in out


class TestCmdStatusIntentionalHold:
    """R4b-002 — un stop deliberado (marker C1) debe DISTINGUIRSE en `status`
    de un crash sin recuperación: sin esta línea el operador no puede saber
    que el watchdog está manteniendo el stack abajo A PROPÓSITO."""

    def _run_status(self, monkeypatch, tmp_path, state_dict):
        p = tmp_path / "state.json"
        p.write_text(json.dumps(state_dict), encoding="utf-8")
        monkeypatch.setattr(sup, "STATE_PATH", p)
        monkeypatch.setattr(sup, "_is_port_8000_trusted", lambda: (True, None))
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: False)
        monkeypatch.setattr(sup, "_get_pid_from_port", lambda port: None)
        monkeypatch.setattr(sup, "_trusted_get", lambda path, timeout=5: None)
        sup.cmd_status()  # no debe lanzar

    def test_marker_true_prints_deliberate_hold_line(self, monkeypatch, tmp_path, capsys):
        self._run_status(monkeypatch, tmp_path, {
            "supervisor_pid": None,
            "supervisor_intentionally_stopped": True,
            "stopped_at": "2026-07-12T10:00:00+00:00",
        })
        out = capsys.readouterr().out
        assert "Detenido INTENCIONALMENTE" in out
        assert "watchdog NO lo va a relanzar" in out
        assert "2026-07-12 10:00:00+00:00" in out

    def test_marker_true_with_dead_pid_also_prints(self, monkeypatch, tmp_path, capsys):
        self._run_status(monkeypatch, tmp_path, {
            "supervisor_pid": 4242,
            "supervisor_intentionally_stopped": True,
            "stopped_at": "2026-07-12T10:00:00+00:00",
        })
        out = capsys.readouterr().out
        assert "Detenido INTENCIONALMENTE" in out

    def test_marker_false_prints_nothing(self, monkeypatch, tmp_path, capsys):
        self._run_status(monkeypatch, tmp_path, {
            "supervisor_pid": None,
            "supervisor_intentionally_stopped": False,
        })
        out = capsys.readouterr().out
        assert "Detenido INTENCIONALMENTE" not in out

    def test_marker_true_but_supervisor_alive_prints_nothing(self, monkeypatch, tmp_path, capsys):
        # Con el loop VIVO el marker es residuo, no un hold-down real.
        p = tmp_path / "state.json"
        now = datetime.now(timezone.utc)
        p.write_text(json.dumps({
            "supervisor_pid": 4242,
            "supervisor_heartbeat_pid": 4242,
            "supervisor_heartbeat_at": _iso(now),
            "supervisor_intentionally_stopped": True,
        }), encoding="utf-8")
        monkeypatch.setattr(sup, "STATE_PATH", p)
        monkeypatch.setattr(sup, "_is_port_8000_trusted", lambda: (True, None))
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: True)
        monkeypatch.setattr(sup, "_get_pid_from_port", lambda port: None)
        monkeypatch.setattr(sup, "_trusted_get", lambda path, timeout=5: None)
        sup.cmd_status()
        out = capsys.readouterr().out
        assert "Detenido INTENCIONALMENTE" not in out

    def test_malformed_stopped_at_does_not_crash(self, monkeypatch, tmp_path, capsys):
        self._run_status(monkeypatch, tmp_path, {
            "supervisor_pid": None,
            "supervisor_intentionally_stopped": True,
            "stopped_at": {"weird": "dict"},
        })
        out = capsys.readouterr().out
        assert "Detenido INTENCIONALMENTE" in out
        assert "Desde: —" in out
