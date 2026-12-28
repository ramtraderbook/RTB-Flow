"""Behavior tests for S6 — supervisor fleet safety fields and dead-with-position marker."""
from __future__ import annotations

import inspect
import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

import scripts.trading_supervisor as ts
from scripts.trading_supervisor import NodeSpec, NodeState, NodeSupervisor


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


def _spec(name="node_a", strategy="momentum_long", session_id="sid_a"):
    return NodeSpec(
        name=name,
        strategy=strategy,
        session_id=session_id,
        venv_python="/fake/venv/python",
        extra_args=[],
    )


def _proc(*, poll_return=None):
    proc = MagicMock()
    proc.poll.return_value = poll_return
    proc.kill = MagicMock()
    return proc


def _node(tmp_path, snapshot=None, proc=None):
    proc = proc or _proc()
    snapshots = {}
    if snapshot is not None:
        snapshots["value"] = snapshot

    def read_snapshot(_path):
        return snapshots.get("value")

    node = NodeSupervisor(
        _spec(),
        str(tmp_path),
        spawn_fn=lambda cmd: proc,
        read_snapshot_fn=read_snapshot,
    )
    return node, proc, snapshots


POSITION = {"side": "LONG", "entry_price": 95000.0, "remaining_pct": 100.0}


def _snapshot(**overrides):
    base = {
        "status": "running",
        "mode": "testnet",
        "symbol": "BTCUSDT-PERP",
        "execution_venue": "binance_testnet",
        "heartbeat_ts": 1_000_000,  # ms; fresh relative to now=1000.0s
        "position": None,
    }
    base.update(overrides)
    return base


def test_hard_crash_with_position_is_marked_distinct_from_clean_stop(tmp_path):
    snapshot = _snapshot(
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
        flatten_execution_failure_count=1,
        flatten_last_error="boom",
    )
    node, proc, _ = _node(tmp_path, snapshot)
    node.start(100.0)
    proc.poll.return_value = 1
    node.tick(101.0)

    entry = node.to_fleet_dict()
    assert entry["state"] == NodeState.RESTARTING.value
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


def test_heartbeat_stop_with_position_is_marked(tmp_path):
    snapshot = _snapshot(
        heartbeat_ts=900_000,  # 900s; spawn_time=900s so it is not leftover; now=1000s -> age 100s
        position=POSITION,
    )
    node, proc, _ = _node(tmp_path, snapshot)
    node.start(900.0)
    node.tick(1000.0)

    entry = node.to_fleet_dict()
    assert entry["state"] == NodeState.RESTARTING.value
    assert entry["possible_open_position"] is True
    assert entry["died_with_position"] is True
    assert entry["flatten_command"] == _expected_command("testnet", "BTCUSDT", fresh=False)


def test_clean_stop_is_not_marked_as_died_with_position(tmp_path):
    snapshot = _snapshot(status="offline", position=None, heartbeat_ts=100_000)
    node, proc, _ = _node(tmp_path, snapshot)
    node.start(100.0)
    proc.poll.return_value = 0
    node.request_stop()
    node.tick(101.0)

    entry = node.to_fleet_dict()
    assert entry["state"] == NodeState.STOPPED.value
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
    tmp_path, overrides, has_exposure,
):
    snapshot = _snapshot(
        status="offline", position=None, heartbeat_ts=100_000,
    )
    snapshot.update(overrides)
    node, proc, _ = _node(tmp_path, snapshot)
    node.start(100.0)
    proc.poll.return_value = 0
    node.request_stop()
    node.tick(101.0)
    entry = node.to_fleet_dict()
    assert entry["unconfirmed_flat"] is True
    assert entry["died_with_position"] is False
    if has_exposure:
        assert entry["flatten_command"] == _expected_command(
            "testnet", "BTCUSDT", fresh=False,
        )
    else:
        assert entry["flatten_command"] is None


def test_missing_snapshot_reports_unknown_not_flat(tmp_path):
    node, proc, _ = _node(tmp_path, None)
    node.start(100.0)
    entry = node.to_fleet_dict()
    assert entry["possible_open_position"] is None
    assert entry["died_with_position"] is False
    assert entry["flatten_command"] is None
    assert entry["protection_fault_count"] is None
    assert entry["safety_net_count"] is None
    assert entry["data_delay_entry_hold"] is None
    assert entry["unproved_in_a_row"] is None
    assert entry["kill_switch_tripped"] is None
    assert entry["flatten_failure"] is None
    assert entry["daily_loss_used_usdt"] is None
    assert entry["daily_loss_limit_usdt"] is None


def test_absent_safety_fields_stay_missing_and_zeros_are_false(tmp_path):
    node, proc, _ = _node(tmp_path, _snapshot(position=POSITION))
    node.start(100.0)
    proc.poll.return_value = 1
    node.tick(101.0)
    entry = node.to_fleet_dict()
    assert entry["protection_fault_count"] is None
    assert entry["safety_net_count"] is None
    assert entry["data_delay_entry_hold"] is None
    assert entry["unproved_in_a_row"] is None
    assert entry["kill_switch_tripped"] is None
    assert entry["flatten_failure"] is None
    assert entry["daily_loss_used_usdt"] is None
    assert entry["daily_loss_limit_usdt"] is None

    node2, proc2, _ = _node(tmp_path / "b", _snapshot(
        position=None,
        protection_fault_count=0,
        safety_net_count=0,
        data_delay={"entry_hold": False},
        mass_status_reconciliation={"unproved_in_a_row": 0},
        gate_status={
            "kill_switch_tripped": False,
            "max_daily_loss_usdt": 50.0,
            "daily_loss_used_usdt": 0.0,
        },
        flatten_last_result="ok",
        flatten_execution_failure_count=0,
    ))
    node2.start(100.0)
    entry2 = node2.to_fleet_dict()
    assert entry2["possible_open_position"] is False
    assert entry2["protection_fault_count"] == 0
    assert entry2["safety_net_count"] == 0
    assert entry2["data_delay_entry_hold"] is False
    assert entry2["unproved_in_a_row"] == 0
    assert entry2["kill_switch_tripped"] is False
    assert entry2["flatten_failure"] is False
    assert entry2["daily_loss_used_usdt"] == 0.0
    assert entry2["daily_loss_limit_usdt"] == 50.0


def test_mainnet_dead_node_command_uses_mainnet_flag_and_confirmation(tmp_path):
    node, proc, _ = _node(tmp_path, _snapshot(
        position=POSITION, mode="mainnet", symbol="BTCUSDT-PERP",
        execution_venue="binance_mainnet",
    ))
    node.start(100.0)
    proc.poll.return_value = 1
    node.tick(101.0)
    entry = node.to_fleet_dict()
    assert entry["possible_open_position"] is True
    assert entry["died_with_position"] is True
    assert entry["flatten_command"] == _expected_command("mainnet", "BTCUSDT", fresh=False)


def test_supervisor_never_flattens_or_writes_flatten_request(tmp_path):
    node, proc, _ = _node(tmp_path, _snapshot(position=POSITION))
    node.start(100.0)
    proc.poll.return_value = 1
    node.tick(101.0)

    session_dir = Path(tmp_path) / "logs" / "sessions" / "sid_a"
    assert session_dir.exists()
    assert not (session_dir / "flatten.request").exists()
    source = inspect.getsource(ts)
    assert "flatten.request" not in source
    assert "venue_flatten" not in source


def test_flatten_command_only_for_venue_execution_lane(tmp_path):
    base = _snapshot(
        position=POSITION, symbol="BTCUSDT-PERP",
        heartbeat_ts=None,
    )
    for venue, mode in ((None, "testnet"), ("simulated", "testnet"), ("simulated", "paper")):
        snap = dict(base, mode=mode)
        snap.pop("execution_venue", None)
        if venue is not None:
            snap["execution_venue"] = venue
        node, proc, _ = _node(tmp_path / f"{venue}-{mode}", snap)
        node.start(100.0)
        proc.poll.return_value = 1
        node.tick(101.0)
        entry = node.to_fleet_dict()
        assert entry["possible_open_position"] is True
        assert entry["flatten_command"] is None
    # The lane comes from execution_venue, not mode.
    node, proc, _ = _node(tmp_path / "venue-lane", dict(
        base, mode="paper", execution_venue="binance_mainnet",
    ))
    node.start(100.0)
    proc.poll.return_value = 1
    node.tick(101.0)
    assert node.to_fleet_dict()["flatten_command"] == _expected_command(
        "mainnet", "BTCUSDT", fresh=False,
    )


def test_supervisor_refuses_declare_daily_result_in_extra_args(tmp_path):
    spec = NodeSpec(
        name="node_declare", strategy="momentum_long", session_id="sid_declare",
        venv_python="/fake/python",
        extra_args=["--declare-daily-result", "-5"],
    )
    node = NodeSupervisor(spec, str(tmp_path), spawn_fn=lambda cmd: _proc())
    with pytest.raises(ValueError, match="declare-daily-result"):
        node._build_cmd()
    spec_eq = NodeSpec(
        name="node_declare_eq", strategy="momentum_long", session_id="sid_declare_eq",
        venv_python="/fake/python",
        extra_args=["--declare-daily-result=-5"],
    )
    with pytest.raises(ValueError, match="declare-daily-result"):
        NodeSupervisor(spec_eq, str(tmp_path), spawn_fn=lambda cmd: _proc())._build_cmd()
