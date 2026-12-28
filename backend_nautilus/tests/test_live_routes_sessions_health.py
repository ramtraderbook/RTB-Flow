"""Behavior tests for S6 — session list safety fields and dead-with-position marker."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from unittest.mock import patch

import pytest

pytest.importorskip("fastapi")


def _make_test_app():
    from fastapi import FastAPI
    from backend_nautilus.api.live_routes import router
    app = FastAPI()
    app.include_router(router)
    return app


@pytest.fixture
def client():
    from fastapi.testclient import TestClient
    app = _make_test_app()
    with TestClient(app) as c:
        yield c


def _expected_command(mode="testnet", symbol="BTCUSDT", fresh=False):
    venv = ".venv-nautilus/Scripts/python.exe" if os.name == "nt" else ".venv-nautilus/bin/python"
    if mode == "mainnet":
        parts = [
            venv, "scripts/flatten_venue.py", "--mainnet", "--flatten",
            "--confirm", f"FLATTEN-MAINNET-{symbol}",
        ]
    else:
        parts = [
            venv, "scripts/flatten_venue.py", "--flatten",
            "--confirm", f"FLATTEN-{symbol}",
        ]
    if fresh:
        parts.append("--confirm-live-process")
    return " ".join(parts)


def _stale_snapshot(**overrides):
    base = {
        "status": "running",
        "strategy": "momentum_long",
        "mode": "testnet",
        "symbol": "BTCUSDT-PERP",
        "capital": 1000.0,
        "pnl_pct": 0.0,
        "position": None,
        "execution_venue": "binance_testnet",
        "heartbeat_ts": 1748000000000,  # far in the past
    }
    base.update(overrides)
    return base


def _fresh_snapshot(**overrides):
    base = _stale_snapshot(heartbeat_ts=int(time.time() * 1000))
    base.update(overrides)
    return base


def _write(path: Path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
    else:
        path.write_text(json.dumps(payload), encoding="utf-8")


def _list(client, tmp_path, *, sessions=None, legacy=None):
    import backend_nautilus.api.live_routes as mod
    sessions_dir = tmp_path / "sessions"
    for sid, payload in (sessions or {}).items():
        _write(sessions_dir / sid / "snapshot.json", payload)
    legacy_file = tmp_path / "live_state_snapshot.json"
    if legacy is not None:
        _write(legacy_file, legacy)
    with patch.object(mod, "_SESSIONS_DIR", sessions_dir), \
         patch.object(mod, "_SNAPSHOT_FILE", legacy_file):
        resp = client.get("/api/nautilus/live/sessions")
    assert resp.status_code == 200
    return resp.json()


POSITION = {"side": "LONG", "entry_price": 95000.0, "remaining_pct": 100.0}


def test_dead_session_with_position_is_marked_and_exposes_all_safety_fields(client, tmp_path):
    snapshot = _stale_snapshot(
        position=POSITION,
        protection_fault_count=2,
        safety_net_count=1,
        data_delay={"entry_hold": True},
        mass_status_reconciliation={"unproved_in_a_row": 3},
        gate_status={
            "kill_switch_tripped": True,
            "max_daily_loss_usdt": 100.0,
            "daily_loss_used_usdt": 25.0,
        },
        flatten_last_result="error",
        flatten_execution_failure_count=2,
        flatten_last_error="boom",
    )
    data = _list(client, tmp_path, sessions={"dead_with_pos": snapshot})
    assert len(data) == 1
    entry = data[0]
    assert entry["status"] == "dead_with_position"
    assert entry["fresh"] is False
    assert entry["possible_open_position"] is True
    assert entry["died_with_position"] is True
    assert entry["flatten_command"] == _expected_command("testnet", "BTCUSDT", fresh=False)
    assert entry["protection_fault_count"] == 2
    assert entry["safety_net_count"] == 1
    assert entry["data_delay_entry_hold"] is True
    assert entry["unproved_in_a_row"] == 3
    assert entry["kill_switch_tripped"] is True
    assert entry["flatten_failure"] is True
    assert entry["daily_loss_used_usdt"] == 25.0
    assert entry["daily_loss_limit_usdt"] == 100.0


def test_missing_safety_fields_stay_missing_not_fine(client, tmp_path):
    data = _list(client, tmp_path, sessions={"dead_min": _stale_snapshot(position=POSITION)})
    entry = data[0]
    assert entry["status"] == "dead_with_position"
    assert entry["possible_open_position"] is True
    assert entry["protection_fault_count"] is None
    assert entry["safety_net_count"] is None
    assert entry["data_delay_entry_hold"] is None
    assert entry["unproved_in_a_row"] is None
    assert entry["kill_switch_tripped"] is None
    assert entry["flatten_failure"] is None
    assert entry["daily_loss_used_usdt"] is None
    assert entry["daily_loss_limit_usdt"] is None


def test_false_values_are_preserved_as_false_not_missing(client, tmp_path):
    snapshot = _stale_snapshot(
        position=POSITION,
        protection_fault_count=0,
        safety_net_count=0,
        data_delay={"entry_hold": False},
        mass_status_reconciliation={"unproved_in_a_row": 0},
        gate_status={
            "kill_switch_tripped": False,
            "max_daily_loss_usdt": 100.0,
            "daily_loss_used_usdt": 0.0,
        },
        flatten_last_result="ok",
        flatten_execution_failure_count=0,
    )
    entry = _list(client, tmp_path, sessions={"dead_ok_values": snapshot})[0]
    assert entry["protection_fault_count"] == 0
    assert entry["safety_net_count"] == 0
    assert entry["data_delay_entry_hold"] is False
    assert entry["unproved_in_a_row"] == 0
    assert entry["kill_switch_tripped"] is False
    assert entry["flatten_failure"] is False
    assert entry["daily_loss_used_usdt"] == 0.0
    assert entry["daily_loss_limit_usdt"] == 100.0


def test_clean_stop_is_distinct_from_dead_with_position(client, tmp_path):
    snapshot = _stale_snapshot(status="offline", position=None)
    entry = _list(client, tmp_path, sessions={"clean_stop": snapshot})[0]
    assert entry["status"] == "offline"
    assert entry["possible_open_position"] is False
    assert entry["died_with_position"] is False
    assert entry["unconfirmed_flat"] is False
    assert entry["flatten_command"] is None


@pytest.mark.parametrize("overrides,has_exposure", [
    ({"position": POSITION}, True),
    ({"open_orders": [{"id": "1"}]}, True),
    ({"result_incomplete_reason": "unexplained_result"}, False),
])
def test_offline_snapshot_not_flat_is_unconfirmed_flat(
    client, tmp_path, overrides, has_exposure,
):
    snapshot = _stale_snapshot(status="offline", position=None)
    snapshot.update(overrides)
    entry = _list(client, tmp_path, sessions={"off_unconfirmed": snapshot})[0]
    assert entry["status"] == "unconfirmed_flat"
    assert entry["unconfirmed_flat"] is True
    assert entry["died_with_position"] is False
    if has_exposure:
        assert entry["flatten_command"] == _expected_command(
            "testnet", "BTCUSDT", fresh=False,
        )
    else:
        assert entry["flatten_command"] is None


def test_stale_session_without_position_remains_offline(client, tmp_path):
    entry = _list(client, tmp_path, sessions={"dead_flat": _stale_snapshot()})[0]
    assert entry["status"] == "offline"
    assert entry["possible_open_position"] is False
    assert entry["died_with_position"] is False
    assert entry["flatten_command"] is None


def test_live_orders_in_optional_snapshot_field_mark_possible_position(client, tmp_path):
    snapshot = _stale_snapshot(open_orders=[{"id": "1"}])
    entry = _list(client, tmp_path, sessions={"dead_orders": snapshot})[0]
    assert entry["status"] == "dead_with_position"
    assert entry["possible_open_position"] is True
    assert entry["died_with_position"] is True
    assert entry["flatten_command"] == _expected_command("testnet", "BTCUSDT", fresh=False)


def test_fresh_running_session_with_position_is_not_dead_and_command_has_live_flag(client, tmp_path):
    snapshot = _fresh_snapshot(position=POSITION)
    entry = _list(client, tmp_path, sessions={"live_pos": snapshot})[0]
    assert entry["status"] == "running"
    assert entry["fresh"] is True
    assert entry["possible_open_position"] is True
    assert entry["died_with_position"] is False
    assert entry["flatten_command"] == _expected_command("testnet", "BTCUSDT", fresh=True)


def test_mainnet_dead_session_command_uses_mainnet_flag_and_confirmation(client, tmp_path):
    snapshot = _stale_snapshot(
        position=POSITION, mode="mainnet", symbol="BTCUSDT-PERP",
        execution_venue="binance_mainnet",
    )
    entry = _list(client, tmp_path, sessions={"mainnet_dead": snapshot})[0]
    assert entry["status"] == "dead_with_position"
    assert entry["flatten_command"] == _expected_command("mainnet", "BTCUSDT", fresh=False)
    assert "--mainnet" in entry["flatten_command"]
    assert "FLATTEN-MAINNET-BTCUSDT" in entry["flatten_command"]


def test_halted_node_with_position_is_marked(client, tmp_path):
    import backend_nautilus.api.live_routes as mod
    from unittest.mock import patch
    sessions_dir = tmp_path / "sessions"
    _write(sessions_dir / "halted_pos" / "snapshot.json", _stale_snapshot(position=POSITION))
    _write(sessions_dir / "halted_pos" / "gaveup.json", {"session_id": "halted_pos"})
    legacy = tmp_path / "none.json"
    with patch.object(mod, "_SESSIONS_DIR", sessions_dir), \
         patch.object(mod, "_SNAPSHOT_FILE", legacy):
        import json as _json
        from fastapi.testclient import TestClient
        with TestClient(_make_test_app()) as c:
            data = c.get("/api/nautilus/live/sessions").json()
    entry = data[0]
    assert entry["status"] == "halted"
    assert entry["possible_open_position"] is True
    assert entry["died_with_position"] is True
    assert entry["flatten_command"] == _expected_command("testnet", "BTCUSDT", fresh=False)


def test_legacy_singleton_dead_with_position_is_marked(client, tmp_path):
    data = _list(client, tmp_path, legacy=_stale_snapshot(position=POSITION))
    assert len(data) == 1
    entry = data[0]
    assert entry["session_id"] == "_legacy"
    assert entry["status"] == "dead_with_position"
    assert entry["possible_open_position"] is True
    assert entry["died_with_position"] is True
    assert entry["flatten_command"] == _expected_command("testnet", "BTCUSDT", fresh=False)


def test_corrupt_snapshot_reports_unknown_not_flat(client, tmp_path):
    data = _list(client, tmp_path, sessions={"corrupt": "{not json"})
    entry = data[0]
    assert entry["possible_open_position"] is None
    assert entry["died_with_position"] is False
    assert entry["flatten_command"] is None
    assert entry["protection_fault_count"] is None
    assert entry["kill_switch_tripped"] is None


def test_protection_fault_fallback_from_nested_dict(client, tmp_path):
    snapshot = _stale_snapshot(
        position=POSITION, protection_faults={"count": 4, "last": None, "recorded": 4},
    )
    entry = _list(client, tmp_path, sessions={"nested_faults": snapshot})[0]
    assert entry["protection_fault_count"] == 4
