"""Unit tests — scripts/derive_mainnet_evidence.py (paso8-mainnet-hardening, item 4b).

Pure filesystem tests against synthetic `logs/sessions/<id>/snapshot.json`
fixtures — no Nautilus, no network, no real recorded sessions required.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Resolve project root DYNAMICALLY from this file's own location — this file
# lives at <repo-root>/backend_nautilus/tests/test_derive_mainnet_evidence.py,
# so parents[2] is always the repo root of WHATEVER checkout/worktree this
# test is running from (W2 fix, judgment-day WARNING). A hardcoded absolute
# path to the main checkout would import the wrong scripts.derive_mainnet_evidence
# when this test runs inside a worktree on a different branch — and worse,
# once the wrong 'scripts' package is cached in sys.modules, later imports of
# 'scripts.derive_mainnet_evidence' resolve against that stale package's
# __path__ regardless of sys.path order, causing confusing order-dependent
# failures.
_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

# Defense-in-depth: if an earlier-collected test module already imported a
# 'scripts' package from a DIFFERENT root (e.g. another hardcoded-path test
# file collected first), sys.modules caching would silently keep serving
# that stale package here even with the correct sys.path above. Detect and
# evict it so this test always binds to ITS OWN checkout's runner.
_cached_scripts = sys.modules.get("scripts")
if _cached_scripts is not None:
    _cached_root = str(Path(getattr(_cached_scripts, "__file__", "") or _cached_scripts.__path__[0]).resolve())
    if not _cached_root.startswith(str(Path(_PROJECT_ROOT).resolve())):
        for _mod_name in [k for k in sys.modules if k == "scripts" or k.startswith("scripts.")]:
            del sys.modules[_mod_name]

import scripts.derive_mainnet_evidence as deriver  # noqa: E402
from backend_nautilus.live.execution_gate import validate_mainnet_evidence  # noqa: E402

assert str(Path(sys.modules["scripts.derive_mainnet_evidence"].__file__).resolve()) == str(
    (Path(_PROJECT_ROOT) / "scripts" / "derive_mainnet_evidence.py").resolve()
), "test_derive_mainnet_evidence imported scripts.derive_mainnet_evidence from the WRONG root"


def _write_snapshot(sessions_dir: Path, session_id: str, snapshot: dict) -> Path:
    session_dir = sessions_dir / session_id
    session_dir.mkdir(parents=True, exist_ok=True)
    snapshot_file = session_dir / "snapshot.json"
    snapshot_file.write_text(json.dumps(snapshot), encoding="utf-8")
    return session_dir


def _real_gate_status(**overrides) -> dict:
    """A gate_status proving a REAL testnet-exec session (C2 fix): the
    ExecutionGate was armed (`enabled=True`) and NOT in dry-run
    (`dry_run=False`), i.e. it could actually submit orders."""
    base = {
        "enabled": True,
        "dry_run": False,
        "max_position_usdt": 100.0,
        "max_daily_loss_usdt": 25.0,
        "max_leverage": 3,
        "allowed_symbols": ["BTCUSDT"],
        "kill_switch_tripped": False,
    }
    base.update(overrides)
    return base


def _base_snapshot(**overrides) -> dict:
    base = {
        "status": "offline",
        "mode": "testnet",
        "session_id": "sess-default",
        "pnl_total": 12.5,
        "heartbeat_ts": 1_780_000_000_000,  # arbitrary valid epoch ms
        # Real testnet-exec gate by default — the C2 fix requires this to
        # count as evidence. Tests that need to exercise the paper-fill or
        # dry-run rejection paths override/remove this explicitly.
        "gate_status": _real_gate_status(),
        # S2: venue where the execution client was built + proof of a real
        # closed fill with venue order ids.
        "execution_venue": "binance_testnet",
        "strategy": "momentum_long",
        "strategy_yaml_sha256": "a" * 64,
        "trade_history": [
            {
                "status": "CLOSED",
                "entry_order_id": "venue-entry-1",
                "exit_order_id": "venue-exit-1",
            }
        ],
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
            "execution_venue": "binance_testnet",
            "venue_order_ids": ["venue-entry-1", "venue-exit-1"],
            "strategy": "momentum_long",
            "strategy_yaml_sha256": "a" * 64,
        }
    ]


def test_evidence_requires_strategy_identity(tmp_path):
    sessions_dir = tmp_path / "sessions"
    for sid, field in (
        ("sess-no-strategy", "strategy"),
        ("sess-no-sha", "strategy_yaml_sha256"),
    ):
        snap = _base_snapshot(session_id=sid, pnl_total=42.0)
        del snap[field]
        _write_snapshot(sessions_dir, sid, snap)

    evidence, n_found, n_testnet_offline, n_written = deriver.build_evidence(sessions_dir)

    assert n_found == 2
    assert n_testnet_offline == 2
    assert n_written == 0
    assert evidence["sessions"] == []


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


# ── C2 (judgment-day CONFIRMED CRITICAL): mode=="testnet" alone is spoofable ─
# `mode=="testnet"` is set for ANY `--testnet` run, including PLAIN
# `--testnet` (testnet market data, paper/Sandbox fills, `testnet_exec=False`,
# ZERO real orders) and dry-run testnet-exec. Only a session whose
# `gate_status` proves a REAL, non-dry-run ExecutionGate was armed counts as
# mainnet evidence.

def test_paper_fill_testnet_session_without_gate_status_excluded(tmp_path):
    """A `--testnet` PLAIN session (paper/Sandbox fills, no ExecutionGate
    injected at all — gate_status is None) must NOT count as evidence, even
    though mode=='testnet', status=='offline', and pnl_total>0."""
    sessions_dir = tmp_path / "sessions"
    snap = _base_snapshot(session_id="sess-paperfill", pnl_total=50.0)
    snap["gate_status"] = None
    _write_snapshot(sessions_dir, "sess-paperfill", snap)

    evidence, n_found, n_testnet_offline, n_written = deriver.build_evidence(sessions_dir)

    assert n_found == 1
    assert n_testnet_offline == 1  # mode/status structurally qualify
    assert n_written == 0          # ...but no real ExecutionGate evidence
    assert evidence["sessions"] == []


def test_dry_run_testnet_exec_session_excluded(tmp_path):
    """A testnet-exec session where the ExecutionGate was armed but still in
    dry-run (`dry_run=True`) never actually submitted a real order — must NOT
    count as evidence."""
    sessions_dir = tmp_path / "sessions"
    snap = _base_snapshot(
        session_id="sess-dryrun", pnl_total=50.0,
        gate_status=_real_gate_status(dry_run=True),
    )
    _write_snapshot(sessions_dir, "sess-dryrun", snap)

    evidence, n_found, n_testnet_offline, n_written = deriver.build_evidence(sessions_dir)

    assert n_found == 1
    assert n_testnet_offline == 1
    assert n_written == 0
    assert evidence["sessions"] == []


def test_disabled_gate_testnet_session_excluded(tmp_path):
    """A session where gate_status is present but enabled=False (gate never
    armed) must NOT count as evidence."""
    sessions_dir = tmp_path / "sessions"
    snap = _base_snapshot(
        session_id="sess-disabled", pnl_total=50.0,
        gate_status=_real_gate_status(enabled=False, dry_run=False),
    )
    _write_snapshot(sessions_dir, "sess-disabled", snap)

    evidence, _, _, n_written = deriver.build_evidence(sessions_dir)
    assert n_written == 0
    assert evidence["sessions"] == []


def test_real_testnet_exec_session_written(tmp_path):
    """The genuine positive case (C2 fix, test c): gate_status.enabled is
    True and dry_run is False → the session IS written as evidence."""
    sessions_dir = tmp_path / "sessions"
    _write_snapshot(
        sessions_dir, "sess-real",
        _base_snapshot(session_id="sess-real", pnl_total=50.0),
    )

    evidence, _, _, n_written = deriver.build_evidence(sessions_dir)
    assert n_written == 1
    assert evidence["sessions"][0]["session_id"] == "sess-real"


def test_candidate_evidence_is_separate_and_bound_to_snapshot_bytes(tmp_path):
    sessions_dir = tmp_path / "sessions"
    _write_snapshot(sessions_dir, "s1", _base_snapshot(
        session_id="s1", campaign_id="c", candidate_id="id", strategy="S",
        strategy_yaml_sha256="a" * 64,
        trade_history=[{
            "status": "CLOSED",
            "entry_order_id": "venue-entry-1",
            "exit_order_id": "venue-exit-1",
        }],
    ))
    evidence = deriver.build_candidate_evidence(sessions_dir)
    assert evidence["sessions"][0]["snapshot_path"] == "s1/snapshot.json"
    assert len(evidence["sessions"][0]["snapshot_sha256"]) == 64
    assert deriver.build_evidence(sessions_dir)[0]["sessions"][0]["session_id"] == "s1"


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


# ── CLI argument validation (FIX B) ─────────────────────────────────────────

def test_main_rejects_nonexistent_sessions_dir(tmp_path):
    missing = tmp_path / "does_not_exist"
    out_path = tmp_path / "out" / "mainnet_evidence.json"

    exit_code = deriver.main([
        "--sessions-dir", str(missing),
        "--out", str(out_path),
    ])

    assert exit_code == 1
    assert not out_path.exists()


def test_main_rejects_sessions_dir_that_is_a_file(tmp_path):
    not_a_dir = tmp_path / "sessions_dir_is_a_file.txt"
    not_a_dir.write_text("not a directory", encoding="utf-8")
    out_path = tmp_path / "out" / "mainnet_evidence.json"

    exit_code = deriver.main([
        "--sessions-dir", str(not_a_dir),
        "--out", str(out_path),
    ])

    assert exit_code == 1
    assert not out_path.exists()


def test_main_rejects_out_path_that_is_a_directory(tmp_path):
    sessions_dir = tmp_path / "sessions"
    _write_snapshot(sessions_dir, "s-x", _base_snapshot(session_id="s-x", pnl_total=1.0))
    out_is_dir = tmp_path / "out_is_a_dir"
    out_is_dir.mkdir()

    exit_code = deriver.main([
        "--sessions-dir", str(sessions_dir),
        "--out", str(out_is_dir),
    ])

    assert exit_code == 1


def test_main_creates_missing_out_parent_dir(tmp_path):
    sessions_dir = tmp_path / "sessions"
    _write_snapshot(sessions_dir, "s-y", _base_snapshot(session_id="s-y", pnl_total=1.0))
    out_path = tmp_path / "nested" / "does" / "not" / "exist" / "evidence.json"

    exit_code = deriver.main([
        "--sessions-dir", str(sessions_dir),
        "--out", str(out_path),
    ])

    assert exit_code == 0
    assert out_path.exists()


# ── atomic write (FIX A) ─────────────────────────────────────────────────────

def test_main_writes_evidence_atomically_no_stray_tmp_file(tmp_path):
    """After a successful run, only the final file exists in the output
    directory — no leftover `.tmp` artifact from the atomic write."""
    sessions_dir = tmp_path / "sessions"
    _write_snapshot(sessions_dir, "s-atomic", _base_snapshot(session_id="s-atomic", pnl_total=1.0))
    out_dir = tmp_path / "out"
    out_path = out_dir / "mainnet_evidence.json"

    exit_code = deriver.main([
        "--sessions-dir", str(sessions_dir),
        "--out", str(out_path),
    ])

    assert exit_code == 0
    remaining = sorted(p.name for p in out_dir.iterdir())
    assert remaining == ["mainnet_evidence.json"]


def test_atomic_write_json_helper_writes_valid_json(tmp_path):
    out_path = tmp_path / "sub" / "evidence.json"
    deriver._atomic_write_json(out_path, {"sessions": [{"a": 1}]}, indent=2)

    assert out_path.exists()
    assert json.loads(out_path.read_text(encoding="utf-8")) == {"sessions": [{"a": 1}]}
    # No leftover temp file in the same directory.
    remaining = sorted(p.name for p in out_path.parent.iterdir())
    assert remaining == ["evidence.json"]


# ── FIX C: deriver → validate_mainnet_evidence round-trip ──────────────────
# The KEY producer/consumer test: feed the deriver's OWN output into the
# real gate validator. Without this, a schema drift between the two (field
# rename, stale-by-construction ended_at) would go undetected — the two are
# otherwise only ever tested in isolation.

def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def test_roundtrip_deriver_output_passes_validate_mainnet_evidence(tmp_path):
    """Build synthetic snapshot.json fixtures with a NOW-relative fresh
    heartbeat_ts, run the deriver's main() to produce the evidence file on
    disk, then feed that exact file into validate_mainnet_evidence with the
    SAME fixed `now` — it must return True."""
    now = datetime(2026, 7, 7, 12, 0, 0, tzinfo=timezone.utc)
    sessions_dir = tmp_path / "sessions"
    for i in range(3):
        _write_snapshot(
            sessions_dir,
            f"sess-fresh-{i}",
            _base_snapshot(
                session_id=f"sess-fresh-{i}",
                pnl_total=10.0 + i,
                heartbeat_ts=_ms(now - timedelta(hours=i)),
            ),
        )
    out_path = tmp_path / "logs" / "mainnet_evidence.json"

    exit_code = deriver.main([
        "--sessions-dir", str(sessions_dir),
        "--out", str(out_path),
    ])
    assert exit_code == 0

    assert validate_mainnet_evidence(str(out_path), min_sessions=3, now=now) is True


def test_roundtrip_deriver_output_all_stale_fails_validation(tmp_path):
    """When every derived session is older than max_age_days, the deriver
    still writes them (it has no recency opinion — that is the validator's
    job) but validate_mainnet_evidence correctly rejects the artifact."""
    now = datetime(2026, 7, 7, 12, 0, 0, tzinfo=timezone.utc)
    sessions_dir = tmp_path / "sessions"
    for i in range(3):
        _write_snapshot(
            sessions_dir,
            f"sess-stale-{i}",
            _base_snapshot(
                session_id=f"sess-stale-{i}",
                pnl_total=10.0 + i,
                heartbeat_ts=_ms(now - timedelta(days=90 + i)),
            ),
        )
    out_path = tmp_path / "logs" / "mainnet_evidence.json"

    exit_code = deriver.main([
        "--sessions-dir", str(sessions_dir),
        "--out", str(out_path),
    ])
    assert exit_code == 0
    # The deriver wrote all 3 sessions — it does not apply a recency filter.
    written = json.loads(out_path.read_text(encoding="utf-8"))
    assert len(written["sessions"]) == 3

    assert validate_mainnet_evidence(
        str(out_path), min_sessions=3, max_age_days=30, now=now,
    ) is False


# ── S2: only real testnet venue sessions with filled trades count ───────────

def test_snapshot_without_execution_venue_is_skipped_with_reason(tmp_path, caplog):
    sessions_dir = tmp_path / "sessions"
    snap = _base_snapshot(session_id="old-snapshot")
    del snap["execution_venue"]
    _write_snapshot(sessions_dir, "old-snapshot", snap)

    with caplog.at_level("INFO"):
        evidence, _, _, n_written = deriver.build_evidence(sessions_dir)

    assert n_written == 0
    assert evidence["sessions"] == []
    assert "execution_venue" in caplog.text


def test_simulated_and_mainnet_execution_venue_never_count(tmp_path):
    sessions_dir = tmp_path / "sessions"
    for sid, venue in (("sim", "simulated"), ("mn", "binance_mainnet"), ("bad", None)):
        snap = _base_snapshot(session_id=sid, execution_venue=venue)
        if venue is None:
            del snap["execution_venue"]
        _write_snapshot(sessions_dir, sid, snap)

    evidence, _, _, n_written = deriver.build_evidence(sessions_dir)
    assert n_written == 0
    assert evidence["sessions"] == []


def test_testnet_venue_without_closed_trade_venue_ids_never_counts(tmp_path, caplog):
    sessions_dir = tmp_path / "sessions"
    cases = [
        ("no-trades", []),
        ("open-trade", [{"status": "OPEN", "entry_order_id": "oe", "exit_order_id": "xe"}]),
        ("no-venue-ids", [{"status": "CLOSED"}]),
        ("entry-only", [{"status": "CLOSED", "entry_order_id": "oe"}]),
        ("exit-only", [{"status": "CLOSED", "exit_order_id": "xe"}]),
    ]
    for sid, trades in cases:
        _write_snapshot(
            sessions_dir, sid,
            _base_snapshot(session_id=sid, trade_history=trades),
        )

    with caplog.at_level("INFO"):
        evidence, _, _, n_written = deriver.build_evidence(sessions_dir)

    assert n_written == 0
    assert evidence["sessions"] == []
    assert "venue order ids" in caplog.text


def test_real_testnet_venue_snapshot_with_venue_filled_closed_trade_counts(tmp_path):
    sessions_dir = tmp_path / "sessions"
    _write_snapshot(
        sessions_dir, "real-venue",
        _base_snapshot(
            session_id="real-venue", pnl_total=7.5,
            trade_history=[
                {"status": "OPEN", "entry_order_id": "oe0"},
                {"status": "CLOSED", "entry_order_id": "oe1", "exit_order_id": "xe1"},
            ],
        ),
    )
    evidence, _, _, n_written = deriver.build_evidence(sessions_dir)
    assert n_written == 1
    entry = evidence["sessions"][0]
    assert entry["execution_venue"] == "binance_testnet"
    assert entry["venue_order_ids"] == ["oe1", "xe1"]
