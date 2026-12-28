"""T1/S2 — evidence only from real testnet venue sessions with venue fills.

No network, no orders, no credentials. All fixtures are synthetic snapshots.
"""
from __future__ import annotations

import argparse
import inspect
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import scripts.derive_mainnet_evidence as deriver
import scripts.run_live_nautilus as runner
from backend_nautilus.live.execution_gate import validate_mainnet_evidence


def _write_snapshot(root: Path, sid: str, snapshot: dict) -> None:
    d = root / sid
    d.mkdir(parents=True, exist_ok=True)
    (d / "snapshot.json").write_text(json.dumps(snapshot), encoding="utf-8")


def _snapshot(**overrides) -> dict:
    base = {
        "status": "offline",
        "mode": "testnet",
        "session_id": "s1",
        "strategy": "probe_strategy",
        "strategy_yaml_sha256": "a" * 64,
        "pnl_total": 10.0,
        "heartbeat_ts": int((datetime.now(timezone.utc) - timedelta(hours=1)).timestamp() * 1000),
        "gate_status": {"enabled": True, "dry_run": False},
        "execution_venue": "binance_testnet",
        "trade_history": [
            {"status": "CLOSED", "entry_order_id": "v-entry-1", "exit_order_id": "v-exit-1"}
        ],
    }
    base.update(overrides)
    return base


def test_derive_skips_missing_venue_and_explains(tmp_path, caplog):
    root = tmp_path / "sessions"
    snap = _snapshot()
    del snap["execution_venue"]
    _write_snapshot(root, "old", snap)
    with caplog.at_level("INFO"):
        evidence, _, _, n = deriver.build_evidence(root)
    assert n == 0 and evidence["sessions"] == []
    assert "execution_venue" in caplog.text


@pytest.mark.parametrize("venue", ["simulated", "binance_mainnet", "paper", ""])
def test_derive_skips_non_testnet_venue(tmp_path, venue):
    root = tmp_path / "sessions"
    _write_snapshot(root, "s1", _snapshot(execution_venue=venue))
    evidence, _, _, n = deriver.build_evidence(root)
    assert n == 0 and evidence["sessions"] == []


def test_derive_requires_closed_trade_with_both_venue_order_ids(tmp_path, caplog):
    root = tmp_path / "sessions"
    for sid, trades in (
        ("open-only", [{"status": "OPEN", "entry_order_id": "e", "exit_order_id": "x"}]),
        ("missing-ids", [{"status": "CLOSED"}]),
        ("entry-only", [{"status": "CLOSED", "entry_order_id": "e"}]),
        ("exit-only", [{"status": "CLOSED", "exit_order_id": "x"}]),
    ):
        _write_snapshot(root, sid, _snapshot(trade_history=trades))
    with caplog.at_level("INFO"):
        evidence, _, _, n = deriver.build_evidence(root)
    assert n == 0 and evidence["sessions"] == []
    assert "venue order ids" in caplog.text


def test_derive_writes_venue_proof_fields(tmp_path):
    root = tmp_path / "sessions"
    _write_snapshot(root, "real", _snapshot(session_id="real"))
    evidence, _, _, n = deriver.build_evidence(root)
    assert n == 1
    entry = evidence["sessions"][0]
    assert entry["execution_venue"] == "binance_testnet"
    assert entry["venue_order_ids"] == ["v-entry-1", "v-exit-1"]
    assert entry["strategy"] == "probe_strategy"
    assert entry["strategy_yaml_sha256"] == "a" * 64


def _evidence(tmp_path: Path, **fields) -> Path:
    now = datetime.now(timezone.utc)
    session = {
        "session_id": "s1",
        "net_pnl_usdt": 10.0,
        "ended_at": (now - timedelta(hours=1)).isoformat(),
        "mode": "testnet",
        **fields,
    }
    path = tmp_path / "evidence.json"
    path.write_text(json.dumps({"sessions": [session]}), encoding="utf-8")
    return path


def test_gate_rejects_old_handwritten_evidence_without_venue_proof(tmp_path):
    path = _evidence(tmp_path)
    assert validate_mainnet_evidence(str(path), 1) is False


def test_gate_rejects_wrong_venue_or_bad_ids(tmp_path):
    for fields in (
        {"execution_venue": "simulated", "venue_order_ids": ["e", "x"]},
        {"execution_venue": "binance_mainnet", "venue_order_ids": ["e", "x"]},
        {"execution_venue": "binance_testnet", "venue_order_ids": []},
    ):
        p = tmp_path / f"e-{fields['execution_venue']}-{len(fields['venue_order_ids'])}.json"
        now = datetime.now(timezone.utc)
        p.write_text(json.dumps({"sessions": [{
            "session_id": "s1", "net_pnl_usdt": 10.0,
            "ended_at": (now - timedelta(hours=1)).isoformat(), "mode": "testnet",
            **fields,
        }]}), encoding="utf-8")
        assert validate_mainnet_evidence(str(p), 1) is False


def test_gate_accepts_derived_evidence_with_venue_proof(tmp_path):
    root = tmp_path / "sessions"
    _write_snapshot(root, "real", _snapshot(session_id="real"))
    out = tmp_path / "out.json"
    assert deriver.main(["--sessions-dir", str(root), "--out", str(out)]) == 0
    assert validate_mainnet_evidence(
        str(out), 1, strategy="probe_strategy", strategy_yaml_sha256="a" * 64,
    ) is True


def test_snapshot_publisher_states_execution_venue():
    registry = SimpleNamespace(get=lambda _k: None)
    strategy = SimpleNamespace(
        _sim=None,
        _native_current_equity=1000.0,
        native_trades_for_metrics=lambda: [],
        _current_position=None,
        signals=[],
    )
    args = argparse.Namespace(strategy="s", testnet=False, mainnet_exec=False)
    pub = runner._PublisherThread(
        strategy, registry, args, time.time(), 1000.0, "snap.json", "snap.tmp",
        execution_venue="binance_testnet",
    )
    assert pub._build_snapshot()["execution_venue"] == "binance_testnet"
    pub_default = runner._PublisherThread(
        strategy, registry, args, time.time(), 1000.0, "snap.json", "snap.tmp",
    )
    # Missing assignment fails closed (never counts as binance_testnet).
    assert pub_default._build_snapshot()["execution_venue"] == "unknown"


def test_snapshot_trade_rows_carry_venue_order_ids():
    row = runner._PublisherThread._native_trade_to_snapshot({
        "id": 1, "status": "CLOSED", "entry_order_id": "oe-1", "exit_order_id": "xe-1",
        "entry_client_order_id": "ec-1", "exit_client_order_id": "xc-1",
        "position_id": "P-1",
    })
    assert row["entry_order_id"] == "oe-1"
    assert row["exit_order_id"] == "xe-1"
    assert row["position_id"] == "P-1"


def test_execution_venue_set_at_each_exec_client_construction_site():
    src = inspect.getsource(runner.main)
    shared = inspect.getsource(runner._build_real_venue_session)
    # Real venue (testnet + mainnet) is built by one shared function.
    assert "BinanceExecClientConfig(" in shared
    assert 'execution_venue = (\n        "binance_testnet" if lane_label == "TESTNET-EXEC" else "binance_mainnet"\n    )' in shared
    assert 'execution_venue = "binance_testnet"' not in src
    assert 'execution_venue = "binance_mainnet"' not in src
    # Paper keeps its Sandbox config and simulated venue marker.
    assert "SandboxExecutionClientConfig(" in src
    assert 'execution_venue = "simulated"' in src
    assert src.index("paper_exec_cfg = SandboxExecutionClientConfig(") < src.index(
        'execution_venue = "simulated"'
    )
    # Both real lanes pass through the shared builder.
    assert src.count("_build_real_venue_session(") >= 2
