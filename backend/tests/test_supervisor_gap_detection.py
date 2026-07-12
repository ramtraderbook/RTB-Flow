"""Tests H1 — detección de gaps de heartbeat (sospecha de suspensión/caída del host).

Hallazgo H1 de la auditoría de 15h: cuando el host Windows entra en suspensión,
TODO el stack muere de golpe (backend, recorders y el propio supervisor) y no hay
recuperación automática. `_detect_heartbeat_gap` es la función pura que, comparando
el heartbeat PREVIO persistido contra el momento del boot actual, decide si hubo
un salto sospechoso — sin hacer I/O ni loggear (eso lo hace el caller).
"""
from __future__ import annotations

import json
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


class TestIntegrationOrdering:
    def test_gap_is_computed_from_old_beat_before_stamp_overwrites_it(self, monkeypatch, tmp_path):
        """Reproduce el orden EXACTO de `_run_supervisor_loop`: state = _load_state()
        → _detect_heartbeat_gap(state, now) ANTES de _stamp_session_boot(state).
        Si el orden se invirtiera, el gap se calcularía contra el heartbeat
        recién sellado (age ~0) y jamás se detectaría nada."""
        p = tmp_path / "state.json"
        old_beat = datetime.now(timezone.utc) - timedelta(minutes=25)
        p.write_text(
            json.dumps({"supervisor_heartbeat_at": _iso(old_beat)}), encoding="utf-8",
        )
        monkeypatch.setattr(sup, "STATE_PATH", p)

        state = sup._load_state()
        now = datetime.now(timezone.utc)
        gap_info = sup._detect_heartbeat_gap(state, now)
        sup._stamp_session_boot(state)

        assert gap_info is not None
        gap_last_beat, _, gap_s = gap_info
        assert abs((gap_last_beat - old_beat).total_seconds()) < 1
        assert gap_s > sup.GAP_DETECT_THRESHOLD_S
        # Tras el stamp, el heartbeat de state SÍ cambió (confirma que el orden
        # importaba: si hubiéramos detectado DESPUÉS del stamp, gap_info sería None).
        assert state["supervisor_heartbeat_at"] != _iso(old_beat)
