"""Behavior tests for S6 — data_freshness_monitor watches trading sessions.

All tests use environment credentials (never the credentials file) and no
network: HTTP reads / Telegram are monkeypatched with fakes.
"""
from __future__ import annotations

import importlib.util
import json
import os
import time
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "monitor_sessions", Path(__file__).resolve().parents[2] / "scripts/data_freshness_monitor.py"
)
monitor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(monitor)


NOW = 1_000_000.0
POSITION = {"side": "LONG", "entry_price": 95000.0, "remaining_pct": 100.0}


def _hb_ms(now_s=NOW, age_s=0.0):
    return int((now_s - age_s) * 1000)


def _snapshot(**overrides):
    base = {
        "status": "running",
        "mode": "testnet",
        "symbol": "BTCUSDT-PERP",
        "strategy": "momentum_long",
        "heartbeat_ts": _hb_ms(age_s=0.0),
        "position": None,
        "execution_venue": "binance_testnet",
    }
    base.update(overrides)
    return base


def _write_session(root: Path, sid: str, snapshot: dict):
    path = root / sid / "snapshot.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(snapshot), encoding="utf-8")
    return path


def _expected_command(mode="testnet", symbol="BTCUSDT"):
    venv = ".venv-nautilus/Scripts/python.exe" if os.name == "nt" else ".venv-nautilus/bin/python"
    parts = [venv, "scripts/flatten_venue.py"]
    if mode == "mainnet":
        parts += ["--mainnet", "--flatten", "--confirm", f"FLATTEN-MAINNET-{symbol}"]
    else:
        parts += ["--flatten", "--confirm", f"FLATTEN-{symbol}"]
    return " ".join(parts)


def _observe(alerts, root, now_s=NOW):
    return alerts.observe(root, now_s=now_s)


# ── Death with a possible open position ──────────────────────────────────────

def test_death_with_position_alerts_once_and_recovers(tmp_path):
    root = tmp_path / "sessions"
    stale = _snapshot(heartbeat_ts=_hb_ms(age_s=120.0), position=POSITION)
    _write_session(root, "s1", stale)
    alerts = monitor.SessionAlerts(entry_hold_seconds=60.0, stale_seconds=45.0)

    first = _observe(alerts, root)
    assert len(first) == 1
    assert first[0].startswith(
        "ALERTA SESIÓN s1: muerte con posible posición abierta — aplanar con: "
    )
    assert first[0].endswith(_expected_command("testnet", "BTCUSDT"))
    assert _observe(alerts, root, now_s=NOW + 1.0) == []
    assert _observe(alerts, root, now_s=NOW + 2.0) == []

    # Heartbeat returns (same position): one recovery message.
    _write_session(root, "s1", _snapshot(heartbeat_ts=_hb_ms(now_s=NOW + 3.0, age_s=0.0), position=POSITION))
    recovered = _observe(alerts, root, now_s=NOW + 3.0)
    assert recovered == ["RECUPERACIÓN SESIÓN s1: muerte con posible posición abierta"]
    assert _observe(alerts, root, now_s=NOW + 4.0) == []

    # Dies again later: a new episode alerts again.
    _write_session(root, "s1", stale)
    again = _observe(alerts, root, now_s=NOW + 10.0)
    assert len(again) == 1 and again[0].startswith("ALERTA SESIÓN s1: muerte con posible posición abierta")


def test_death_alert_uses_mainnet_command_for_mainnet_snapshot(tmp_path):
    root = tmp_path / "sessions"
    _write_session(root, "m1", _snapshot(
        mode="mainnet", execution_venue="binance_mainnet",
        heartbeat_ts=_hb_ms(age_s=120.0), position=POSITION,
    ))
    alerts = monitor.SessionAlerts(stale_seconds=45.0)
    msgs = _observe(alerts, root)
    assert len(msgs) == 1
    assert msgs[0].endswith(_expected_command("mainnet", "BTCUSDT"))
    assert "--mainnet" in msgs[0]


def test_stale_session_without_position_never_alerts(tmp_path):
    root = tmp_path / "sessions"
    _write_session(root, "flat_dead", _snapshot(heartbeat_ts=_hb_ms(age_s=3600.0), position=None))
    alerts = monitor.SessionAlerts(stale_seconds=45.0)
    assert _observe(alerts, root) == []


def test_fresh_running_session_with_position_does_not_alert_death(tmp_path):
    root = tmp_path / "sessions"
    _write_session(root, "alive", _snapshot(heartbeat_ts=_hb_ms(age_s=1.0), position=POSITION))
    alerts = monitor.SessionAlerts(stale_seconds=45.0)
    assert _observe(alerts, root) == []


def test_live_orders_optional_field_counts_as_possible_position(tmp_path):
    root = tmp_path / "sessions"
    _write_session(root, "orders_dead", _snapshot(
        heartbeat_ts=_hb_ms(age_s=120.0), open_orders=[{"id": "1"}],
    ))
    alerts = monitor.SessionAlerts(stale_seconds=45.0)
    msgs = _observe(alerts, root)
    assert len(msgs) == 1
    assert "muerte con posible posición abierta" in msgs[0]


def test_old_clean_offline_session_never_alerts(tmp_path):
    root = tmp_path / "sessions"
    path = _write_session(root, "clean_old", {
        "status": "offline",
        "mode": "testnet",
        "heartbeat_ts": _hb_ms(age_s=86400.0),
        "position": None,
        "protection_fault_count": 3,
        "gate_status": {"kill_switch_tripped": True},
    })
    old = NOW - 86400.0
    os.utime(path, (old, old))
    alerts = monitor.SessionAlerts(stale_seconds=45.0)
    assert _observe(alerts, root, now_s=NOW) == []


@pytest.mark.parametrize("overrides,has_exposure", [
    ({"position": POSITION}, True),
    ({"open_orders": [{"id": "1"}]}, True),
    ({"result_incomplete_reason": "unexplained_result"}, False),
])
def test_offline_snapshot_not_flat_is_unconfirmed_flat_alert(
    tmp_path, overrides, has_exposure,
):
    root = tmp_path / "sessions"
    snap = _snapshot(
        status="offline", heartbeat_ts=_hb_ms(age_s=120.0), position=None,
    )
    snap.update(overrides)
    _write_session(root, "off1", snap)
    alerts = monitor.SessionAlerts(stale_seconds=45.0)
    first = _observe(alerts, root)
    if has_exposure:
        assert first == [
            "ALERTA SESIÓN off1: terminó sin confirmar plano — aplanar con: "
            + _expected_command("testnet", "BTCUSDT")
        ]
    else:
        assert first == [
            "ALERTA SESIÓN off1: terminó sin confirmar plano — "
            "verificar el venue en modo solo lectura"
        ]
    assert _observe(alerts, root) == []
    _write_session(root, "off1", _snapshot(
        status="offline", heartbeat_ts=_hb_ms(age_s=120.0), position=None,
    ))
    assert _observe(alerts, root) == [
        "RECUPERACIÓN SESIÓN off1: terminó sin confirmar plano"
    ]


def test_offline_unconfirmed_flat_without_venue_has_no_flatten_command(tmp_path):
    root = tmp_path / "sessions"
    snap = _snapshot(
        status="offline", heartbeat_ts=_hb_ms(age_s=120.0), position=None,
        result_incomplete_reason="unexplained_result",
    )
    snap.pop("execution_venue", None)
    _write_session(root, "simoff", snap)
    msgs = _observe(monitor.SessionAlerts(stale_seconds=45.0), root)
    assert msgs == [
        "ALERTA SESIÓN simoff: terminó sin confirmar plano — "
        "verificar el venue en modo solo lectura"
    ]


def test_unreadable_snapshot_after_alert_is_unknown_never_recovered(tmp_path):
    root = tmp_path / "sessions"
    _write_session(root, "u1", _snapshot(gate_status={"kill_switch_tripped": True}))
    alerts = monitor.SessionAlerts()
    assert _observe(alerts, root) == ["ALERTA SESIÓN u1: kill switch activado"]
    (root / "u1" / "snapshot.json").write_text("{broken", encoding="utf-8")
    assert _observe(alerts, root) == []
    assert _observe(alerts, root) == []
    # Readable again and still bad: no new alert (the episode never recovered).
    _write_session(root, "u1", _snapshot(gate_status={"kill_switch_tripped": True}))
    assert _observe(alerts, root) == []
    _write_session(root, "u1", _snapshot(gate_status={"kill_switch_tripped": False}))
    assert _observe(alerts, root) == [
        "RECUPERACIÓN SESIÓN u1: kill switch activado"
    ]


# ── Protection fault / unproved difference / kill switch ─────────────────────

def test_protection_fault_episode_and_recovery(tmp_path):
    root = tmp_path / "sessions"
    _write_session(root, "p1", _snapshot(protection_fault_count=2))
    alerts = monitor.SessionAlerts()

    assert _observe(alerts, root) == ["ALERTA SESIÓN p1: falla de protección (count=2)"]
    assert _observe(alerts, root) == []
    _write_session(root, "p1", _snapshot(protection_fault_count=0))
    assert _observe(alerts, root) == ["RECUPERACIÓN SESIÓN p1: falla de protección"]
    assert _observe(alerts, root) == []


def test_protection_fault_fallback_from_nested_dict(tmp_path):
    root = tmp_path / "sessions"
    _write_session(root, "p2", _snapshot(protection_faults={"count": 4}))
    alerts = monitor.SessionAlerts()
    assert _observe(alerts, root) == ["ALERTA SESIÓN p2: falla de protección (count=4)"]


def test_unproved_difference_episode_and_recovery(tmp_path):
    root = tmp_path / "sessions"
    _write_session(root, "u1", _snapshot(mass_status_reconciliation={"unproved_in_a_row": 3}))
    alerts = monitor.SessionAlerts()

    assert _observe(alerts, root) == [
        "ALERTA SESIÓN u1: diferencia sin probar con el venue (unproved_in_a_row=3)"
    ]
    assert _observe(alerts, root) == []
    _write_session(root, "u1", _snapshot(mass_status_reconciliation={"unproved_in_a_row": 0}))
    assert _observe(alerts, root) == [
        "RECUPERACIÓN SESIÓN u1: diferencia sin probar con el venue"
    ]


def test_missing_unproved_field_never_alerts(tmp_path):
    root = tmp_path / "sessions"
    _write_session(root, "u2", _snapshot(mass_status_reconciliation={"differences": 5}))
    alerts = monitor.SessionAlerts()
    assert _observe(alerts, root) == []


def test_kill_switch_episode_and_recovery(tmp_path):
    root = tmp_path / "sessions"
    _write_session(root, "k1", _snapshot(gate_status={"kill_switch_tripped": True}))
    alerts = monitor.SessionAlerts()

    assert _observe(alerts, root) == ["ALERTA SESIÓN k1: kill switch activado"]
    assert _observe(alerts, root) == []
    _write_session(root, "k1", _snapshot(gate_status={"kill_switch_tripped": False}))
    assert _observe(alerts, root) == ["RECUPERACIÓN SESIÓN k1: kill switch activado"]


def test_missing_gate_status_never_alerts(tmp_path):
    root = tmp_path / "sessions"
    _write_session(root, "k2", _snapshot())
    alerts = monitor.SessionAlerts()
    assert _observe(alerts, root) == []


# ── Entry hold longer than a stated time ─────────────────────────────────────

def test_entry_hold_alerts_only_after_stated_time_and_recovers(tmp_path):
    root = tmp_path / "sessions"
    _write_session(root, "h1", _snapshot(data_delay={"entry_hold": True}))
    alerts = monitor.SessionAlerts(entry_hold_seconds=60.0, stale_seconds=45.0)

    assert _observe(alerts, root, now_s=NOW) == []
    assert _observe(alerts, root, now_s=NOW + 30.0) == []
    assert _observe(alerts, root, now_s=NOW + 60.0) == [
        "ALERTA SESIÓN h1: retención de entradas por demora de datos (>60s)"
    ]
    assert _observe(alerts, root, now_s=NOW + 90.0) == []

    _write_session(root, "h1", _snapshot(data_delay={"entry_hold": False}))
    assert _observe(alerts, root, now_s=NOW + 100.0) == [
        "RECUPERACIÓN SESIÓN h1: retención de entradas por demora de datos"
    ]

    # Hold starts again: the timer restarts.
    _write_session(root, "h1", _snapshot(data_delay={"entry_hold": True}))
    assert _observe(alerts, root, now_s=NOW + 110.0) == []
    assert _observe(alerts, root, now_s=NOW + 169.0) == []
    assert _observe(alerts, root, now_s=NOW + 170.0) == [
        "ALERTA SESIÓN h1: retención de entradas por demora de datos (>60s)"
    ]


def test_entry_hold_flicker_resets_timer(tmp_path):
    root = tmp_path / "sessions"
    _write_session(root, "h2", _snapshot(data_delay={"entry_hold": True}))
    alerts = monitor.SessionAlerts(entry_hold_seconds=60.0)
    assert _observe(alerts, root, now_s=NOW) == []
    _write_session(root, "h2", _snapshot(data_delay={"entry_hold": False}))
    assert _observe(alerts, root, now_s=NOW + 40.0) == []
    _write_session(root, "h2", _snapshot(data_delay={"entry_hold": True}))
    assert _observe(alerts, root, now_s=NOW + 50.0) == []
    assert _observe(alerts, root, now_s=NOW + 109.0) == []
    assert _observe(alerts, root, now_s=NOW + 110.0) == [
        "ALERTA SESIÓN h2: retención de entradas por demora de datos (>60s)"
    ]


def test_absent_entry_hold_field_never_alerts(tmp_path):
    root = tmp_path / "sessions"
    _write_session(root, "h3", _snapshot(data_delay={}))
    alerts = monitor.SessionAlerts()
    assert _observe(alerts, root, now_s=NOW) == []
    assert _observe(alerts, root, now_s=NOW + 300.0) == []


def test_session_disappearing_recovers_active_episode(tmp_path):
    root = tmp_path / "sessions"
    _write_session(root, "gone1", _snapshot(gate_status={"kill_switch_tripped": True}))
    alerts = monitor.SessionAlerts()
    assert _observe(alerts, root) == ["ALERTA SESIÓN gone1: kill switch activado"]
    (root / "gone1" / "snapshot.json").unlink()
    assert _observe(alerts, root) == ["RECUPERACIÓN SESIÓN gone1: kill switch activado"]
    assert _observe(alerts, root) == []


def test_missing_sessions_dir_returns_no_messages(tmp_path):
    alerts = monitor.SessionAlerts()
    assert alerts.observe(tmp_path / "no_sessions", now_s=NOW) == []


# ── CLI integration (fake HTTP + fake Telegram, env credentials only) ────────

GOOD_HOT = {"healthy": True, "aggtrade_age_ms": 1, "websocket": {"connected": True}}


@pytest.fixture
def _monitor_env(monkeypatch):
    # Credentials come from the environment: the credentials file is never opened.
    monkeypatch.setenv("RTB_MONITOR_TELEGRAM_TOKEN", "123:fake")
    monkeypatch.setenv("RTB_MONITOR_TELEGRAM_CHAT_ID", "123")


def test_cli_delivers_session_alert_and_recovery_without_touching_data_checks(
    monkeypatch, tmp_path, _monitor_env
):
    sessions = tmp_path / "logs" / "sessions"
    stale = _snapshot(
        heartbeat_ts=_hb_ms(now_s=time.time(), age_s=3600.0),
        position=POSITION,
    )
    _write_session(sessions, "cli1", stale)
    sent = []
    ticks = {"n": 0}

    def fake_sleep(_seconds):
        ticks["n"] += 1
        if ticks["n"] == 1:
            # Process comes back / operator flattens: next poll is fresh + flat.
            _write_session(sessions, "cli1", _snapshot(
                heartbeat_ts=int(time.time() * 1000), position=None,
            ))
            return
        raise KeyboardInterrupt

    missing_env_file = tmp_path / "never_opened.ini"
    monkeypatch.setattr(
        monitor.sys, "argv",
        [
            "monitor", "--failures", "2", "--no-expect-indicator-node",
            "--sessions-dir", str(sessions),
            "--env-file", str(missing_env_file),
        ],
    )
    monkeypatch.setattr(monitor, "read_json", lambda url, timeout: GOOD_HOT)
    monkeypatch.setattr(
        monitor, "telegram", lambda token, chat, msg, timeout: sent.append(msg) or True
    )
    monkeypatch.setattr(monitor.time, "sleep", fake_sleep)

    assert monitor.main() == 0
    assert any(
        msg.startswith("ALERTA SESIÓN cli1: muerte con posible posición abierta — aplanar con: ")
        and msg.endswith(_expected_command("testnet", "BTCUSDT"))
        for msg in sent
    )
    assert "RECUPERACIÓN SESIÓN cli1: muerte con posible posición abierta" in sent
    # Data checks are unchanged: no Data alert was produced.
    assert not any(msg.startswith("ALERT: ") for msg in sent)
    assert not missing_env_file.exists()


def test_cli_data_checks_unchanged_with_sessions_configured(
    monkeypatch, tmp_path, _monitor_env
):
    sessions = tmp_path / "logs" / "sessions"
    _write_session(sessions, "healthy", _snapshot(heartbeat_ts=int(time.time() * 1000)))
    sent = []
    samples = iter([None, None, GOOD_HOT, GOOD_HOT])
    ticks = {"n": 0}

    def read(url, timeout):
        if url.endswith("/hot-path"):
            return next(samples)
        return None

    def fake_sleep(_seconds):
        ticks["n"] += 1
        if ticks["n"] >= 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(
        monitor.sys, "argv",
        [
            "monitor", "--failures", "2", "--no-expect-indicator-node",
            "--sessions-dir", str(sessions),
        ],
    )
    monkeypatch.setattr(monitor, "read_json", read)
    monkeypatch.setattr(
        monitor, "telegram", lambda token, chat, msg, timeout: sent.append(msg) or True
    )
    monkeypatch.setattr(monitor.time, "sleep", fake_sleep)

    assert monitor.main() == 0
    assert sent == ["ALERT: health_unreachable", "RECOVERY: health_unreachable"]


def test_cli_logs_dir_derives_sessions_subdir(monkeypatch, tmp_path, _monitor_env):
    logs = tmp_path / "logs"
    _write_session(logs / "sessions", "derived", _snapshot(
        heartbeat_ts=_hb_ms(now_s=time.time(), age_s=3600.0),
        gate_status={"kill_switch_tripped": True},
    ))
    sent = []
    ticks = {"n": 0}

    def fake_sleep(_seconds):
        ticks["n"] += 1
        raise KeyboardInterrupt

    monkeypatch.setattr(
        monitor.sys, "argv",
        [
            "monitor", "--failures", "2", "--no-expect-indicator-node",
            "--logs-dir", str(logs),
        ],
    )
    monkeypatch.setattr(monitor, "read_json", lambda url, timeout: GOOD_HOT)
    monkeypatch.setattr(
        monitor, "telegram", lambda token, chat, msg, timeout: sent.append(msg) or True
    )
    monkeypatch.setattr(monitor.time, "sleep", fake_sleep)

    assert monitor.main() == 0
    assert "ALERTA SESIÓN derived: kill switch activado" in sent


def test_cli_entry_hold_seconds_flag_parsed(monkeypatch, tmp_path, _monitor_env):
    sessions = tmp_path / "logs" / "sessions"
    _write_session(sessions, "hold", _snapshot(
        heartbeat_ts=_hb_ms(now_s=100.0, age_s=0.0), data_delay={"entry_hold": True},
    ))
    sent = []
    clock = {"t": 100.0}
    ticks = {"n": 0}

    def fake_sleep(_seconds):
        ticks["n"] += 1
        clock["t"] += 1.0
        if ticks["n"] >= 4:
            raise KeyboardInterrupt

    monkeypatch.setattr(monitor.time, "time", lambda: clock["t"])
    monkeypatch.setattr(
        monitor.sys, "argv",
        [
            "monitor", "--failures", "2", "--no-expect-indicator-node",
            "--sessions-dir", str(sessions), "--entry-hold-seconds", "2",
            "--session-stale-seconds", "90",
        ],
    )
    monkeypatch.setattr(monitor, "read_json", lambda url, timeout: GOOD_HOT)
    monkeypatch.setattr(
        monitor, "telegram", lambda token, chat, msg, timeout: sent.append(msg) or True
    )
    monkeypatch.setattr(monitor.time, "sleep", fake_sleep)

    assert monitor.main() == 0
    assert any(
        msg == "ALERTA SESIÓN hold: retención de entradas por demora de datos (>2s)"
        for msg in sent
    )


def test_flatten_command_only_for_venue_execution_lane(tmp_path):
    root = tmp_path / "sessions"
    for sid, venue, mode in (
        ("paper_no_venue", None, "paper"),
        ("sim_testnet", "simulated", "testnet"),
        ("sim_paper", "simulated", "paper"),
    ):
        snap = _snapshot(
            mode=mode, heartbeat_ts=_hb_ms(age_s=120.0), position=POSITION,
        )
        snap.pop("execution_venue", None)
        if venue is not None:
            snap["execution_venue"] = venue
        _write_session(root, sid, snap)
    alerts = monitor.SessionAlerts(stale_seconds=45.0)
    msgs = _observe(alerts, root)
    assert len(msgs) == 3
    for msg in msgs:
        assert "muerte con posible posición abierta" in msg
        assert "scripts/flatten_venue.py" not in msg
        assert "aplanar con:" not in msg


def test_flatten_lane_comes_from_execution_venue_not_mode(tmp_path):
    root = tmp_path / "sessions"
    _write_session(root, "t", _snapshot(
        mode="paper", execution_venue="binance_testnet",
        heartbeat_ts=_hb_ms(age_s=120.0), position=POSITION,
    ))
    msgs = _observe(monitor.SessionAlerts(stale_seconds=45.0), root)
    assert len(msgs) == 1
    assert msgs[0].endswith(_expected_command("testnet", "BTCUSDT"))
