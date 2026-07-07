"""Unit tests — scripts/derive_mainnet_evidence.py (paso8-mainnet-hardening, item 4b).

Pure filesystem tests against synthetic `logs/sessions/<id>/snapshot.json`
fixtures — no Nautilus, no network, no real recorded sessions required.
"""
from __future__ import annotations

import json
from pathlib import Path

import scripts.derive_mainnet_evidence as deriver


def _write_snapshot(sessions_dir: Path, session_id: str, snapshot: dict) -> Path:
    session_dir = sessions_dir / session_id
    session_dir.mkdir(parents=True, exist_ok=True)
    snapshot_file = session_dir / "snapshot.json"
    snapshot_file.write_text(json.dumps(snapshot), encoding="utf-8")
    return session_dir


def _base_snapshot(**overrides) -> dict:
    base = {
        "status": "offline",
        "mode": "testnet",
        "session_id": "sess-default",
        "pnl_total": 12.5,
        "heartbeat_ts": 1_780_000_000_000,  # arbitrary valid epoch ms
    }
    base.update(overrides)
    return base


# ── derive_sessions / build_evidence: happy paths ───────────────────────────

def test_derives_genuine_testnet_positive_session(tmp_path):
    sessions_dir = tmp_path / "sessions"
    _write_snapshot(sessions_dir, "sess-1", _base_snapshot(session_id="sess-1", pnl_total=42.0))

    evidence, n_found, n_testnet_offline, n_written = deriver.build_evidence(sessions_dir)

    assert n_found == 1
    assert n_testnet_offline == 1
    assert n_written == 1
    assert evidence["sessions"] == [
        {
            "session_id": "sess-1",
            "net_pnl_usdt": 42.0,
            "ended_at": "2026-05-28T20:26:40+00:00",
            "mode": "testnet",
        }
    ]


def test_negative_pnl_testnet_session_excluded_by_default(tmp_path):
    sessions_dir = tmp_path / "sessions"
    _write_snapshot(sessions_dir, "sess-neg", _base_snapshot(session_id="sess-neg", pnl_total=-3.0))

    evidence, n_found, n_testnet_offline, n_written = deriver.build_evidence(sessions_dir)

    assert n_found == 1
    assert n_testnet_offline == 1  # qualifies structurally...
    assert n_written == 0          # ...but excluded on PnL sign
    assert evidence["sessions"] == []


def test_zero_pnl_excluded_at_default_threshold(tmp_path):
    sessions_dir = tmp_path / "sessions"
    _write_snapshot(sessions_dir, "sess-zero", _base_snapshot(session_id="sess-zero", pnl_total=0.0))

    evidence, _, _, n_written = deriver.build_evidence(sessions_dir)
    assert n_written == 0
    assert evidence["sessions"] == []


def test_paper_mode_session_skipped(tmp_path):
    sessions_dir = tmp_path / "sessions"
    _write_snapshot(sessions_dir, "sess-paper", _base_snapshot(session_id="sess-paper", mode="paper", pnl_total=100.0))

    evidence, n_found, n_testnet_offline, n_written = deriver.build_evidence(sessions_dir)

    assert n_found == 1
    assert n_testnet_offline == 0
    assert n_written == 0
    assert evidence["sessions"] == []


def test_mainnet_mode_session_skipped(tmp_path):
    sessions_dir = tmp_path / "sessions"
    _write_snapshot(sessions_dir, "sess-mainnet", _base_snapshot(session_id="sess-mainnet", mode="mainnet", pnl_total=100.0))

    evidence, _, _, n_written = deriver.build_evidence(sessions_dir)
    assert n_written == 0
    assert evidence["sessions"] == []


def test_still_running_session_skipped(tmp_path):
    """status != 'offline' means the session has not ended — no final PnL yet."""
    sessions_dir = tmp_path / "sessions"
    _write_snapshot(sessions_dir, "sess-running", _base_snapshot(session_id="sess-running", status="running", pnl_total=100.0))

    evidence, n_found, n_testnet_offline, n_written = deriver.build_evidence(sessions_dir)

    assert n_found == 1
    assert n_testnet_offline == 0
    assert n_written == 0
    assert evidence["sessions"] == []


# ── malformed / missing fields — fail-closed, never fabricate data ─────────

def test_missing_pnl_total_skipped(tmp_path):
    sessions_dir = tmp_path / "sessions"
    snap = _base_snapshot(session_id="sess-nopnl")
    del snap["pnl_total"]
    _write_snapshot(sessions_dir, "sess-nopnl", snap)

    evidence, n_found, n_testnet_offline, n_written = deriver.build_evidence(sessions_dir)
    assert n_found == 1
    assert n_testnet_offline == 1  # mode/status still valid
    assert n_written == 0
    assert evidence["sessions"] == []


def test_non_numeric_pnl_total_skipped(tmp_path):
    sessions_dir = tmp_path / "sessions"
    _write_snapshot(sessions_dir, "sess-badpnl", _base_snapshot(session_id="sess-badpnl", pnl_total="not-a-number"))

    evidence, _, _, n_written = deriver.build_evidence(sessions_dir)
    assert n_written == 0
    assert evidence["sessions"] == []


def test_missing_heartbeat_ts_skipped(tmp_path):
    sessions_dir = tmp_path / "sessions"
    snap = _base_snapshot(session_id="sess-nohb")
    del snap["heartbeat_ts"]
    _write_snapshot(sessions_dir, "sess-nohb", snap)

    evidence, _, _, n_written = deriver.build_evidence(sessions_dir)
    assert n_written == 0
    assert evidence["sessions"] == []


def test_malformed_json_skipped(tmp_path):
    sessions_dir = tmp_path / "sessions"
    session_dir = sessions_dir / "sess-badjson"
    session_dir.mkdir(parents=True)
    (session_dir / "snapshot.json").write_text("{not valid json", encoding="utf-8")

    evidence, n_found, n_testnet_offline, n_written = deriver.build_evidence(sessions_dir)
    assert n_found == 1
    assert n_testnet_offline == 0
    assert n_written == 0
    assert evidence["sessions"] == []


def test_missing_snapshot_file_skipped(tmp_path):
    sessions_dir = tmp_path / "sessions"
    (sessions_dir / "sess-empty").mkdir(parents=True)  # no snapshot.json inside

    evidence, n_found, n_testnet_offline, n_written = deriver.build_evidence(sessions_dir)
    assert n_found == 1
    assert n_testnet_offline == 0
    assert n_written == 0
    assert evidence["sessions"] == []


def test_missing_sessions_dir_returns_empty(tmp_path):
    sessions_dir = tmp_path / "does_not_exist"
    evidence, n_found, n_testnet_offline, n_written = deriver.build_evidence(sessions_dir)
    assert n_found == 0
    assert n_testnet_offline == 0
    assert n_written == 0
    assert evidence == {"sessions": []}


def test_session_id_falls_back_to_directory_name(tmp_path):
    sessions_dir = tmp_path / "sessions"
    snap = _base_snapshot()
    del snap["session_id"]  # snapshot lacks it — directory name must be used
    _write_snapshot(sessions_dir, "dir-name-as-id", snap)

    evidence, _, _, n_written = deriver.build_evidence(sessions_dir)
    assert n_written == 1
    assert evidence["sessions"][0]["session_id"] == "dir-name-as-id"


# ── mixed fixture set — the exact scenario the CLI docstring describes ─────

def test_mixed_fixture_set_only_genuine_testnet_positive_written(tmp_path):
    sessions_dir = tmp_path / "sessions"
    _write_snapshot(sessions_dir, "s-good", _base_snapshot(session_id="s-good", pnl_total=15.0))
    _write_snapshot(sessions_dir, "s-neg", _base_snapshot(session_id="s-neg", pnl_total=-9.0))
    _write_snapshot(sessions_dir, "s-paper", _base_snapshot(session_id="s-paper", mode="paper", pnl_total=8.0))
    snap_missing = _base_snapshot(session_id="s-missing")
    del snap_missing["pnl_total"]
    _write_snapshot(sessions_dir, "s-missing", snap_missing)

    evidence, n_found, n_testnet_offline, n_written = deriver.build_evidence(sessions_dir)

    assert n_found == 4
    assert n_testnet_offline == 3  # good, neg, missing (all mode=testnet/status=offline)
    assert n_written == 1
    assert [s["session_id"] for s in evidence["sessions"]] == ["s-good"]


# ── --min-net-pnl CLI override ──────────────────────────────────────────────

def test_min_net_pnl_override_raises_bar(tmp_path):
    sessions_dir = tmp_path / "sessions"
    _write_snapshot(sessions_dir, "s-10", _base_snapshot(session_id="s-10", pnl_total=10.0))
    _write_snapshot(sessions_dir, "s-100", _base_snapshot(session_id="s-100", pnl_total=100.0))

    evidence, _, _, n_written = deriver.build_evidence(sessions_dir, min_net_pnl=50.0)
    assert n_written == 1
    assert evidence["sessions"][0]["session_id"] == "s-100"


# ── main() CLI entry point writes the file ─────────────────────────────────

def test_main_writes_evidence_json_file(tmp_path):
    sessions_dir = tmp_path / "sessions"
    _write_snapshot(sessions_dir, "s-cli", _base_snapshot(session_id="s-cli", pnl_total=5.0))
    out_path = tmp_path / "out" / "mainnet_evidence.json"

    exit_code = deriver.main([
        "--sessions-dir", str(sessions_dir),
        "--out", str(out_path),
    ])

    assert exit_code == 0
    assert out_path.exists()
    written = json.loads(out_path.read_text(encoding="utf-8"))
    assert written["sessions"][0]["session_id"] == "s-cli"
    assert written["sessions"][0]["mode"] == "testnet"
