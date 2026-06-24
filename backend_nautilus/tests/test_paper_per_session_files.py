"""Tests for PSA-0 — per-session file parameterization of run_live_nautilus.py.

Change: nautilus-paper-unattended · PR2a (PSA-0)

MUST run under .venv-nautilus:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
        -m pytest backend_nautilus/tests/test_paper_per_session_files.py -v

Collection isolation: pytest.ini sets testpaths = backend/tests, so this file
(under backend_nautilus/tests/) is NOT collected by a bare `pytest` run.
"""
from __future__ import annotations

import argparse
import os

import pytest

import scripts.run_live_nautilus as rln

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_PROJECT_ROOT = rln.PROJECT_ROOT


def _make_args(
    *,
    strategy: str = "my_strategy",
    session_id: str | None = None,
    state_file: str | None = None,
) -> argparse.Namespace:
    """Build a minimal Namespace mimicking parse_args() output."""
    ns = argparse.Namespace(
        strategy=strategy,
        session_id=session_id,
        capital=500.0,
        leverage=5,
        slippage_pct=0.01,
        fees_pct=0.055,
        testnet=False,
        testnet_exec=False,
        verbose=False,
        heartbeat=60,
        execution_mode="nautilus_trade_fill",
        strategies_dir=os.path.join(_PROJECT_ROOT, "backend", "signals", "strategies"),
        data_dir=os.path.join(_PROJECT_ROOT, "data"),
        state_file=state_file
        if state_file is not None
        else os.path.join(_PROJECT_ROOT, "logs", "live_paper_state.json"),
    )
    return ns


# ---------------------------------------------------------------------------
# Test 1 — path derivation with an explicit --session-id
# ---------------------------------------------------------------------------


class TestPathDerivationWithSessionId:
    def test_session_dir_layout(self) -> None:
        """--session-id foo → per-session paths under logs/sessions/foo/."""
        args = _make_args(session_id="foo")
        state, snapshot, snapshot_tmp, stop = rln._resolve_session_paths(args)

        expected_dir = os.path.join(_PROJECT_ROOT, "logs", "sessions", "foo")
        assert state == os.path.join(expected_dir, "state.json")
        assert snapshot == os.path.join(expected_dir, "snapshot.json")
        assert snapshot_tmp == os.path.join(expected_dir, "snapshot.json.tmp")
        assert stop == os.path.join(expected_dir, "stop.request")

    def test_session_id_appears_in_paths(self) -> None:
        """The session_id value is present in all resolved paths."""
        sid = "strategy_abc__20260101_120000"
        args = _make_args(session_id=sid)
        paths = rln._resolve_session_paths(args)
        for p in paths:
            assert sid in p, f"session_id not found in path: {p}"

    def test_different_session_ids_different_dirs(self) -> None:
        """Two distinct session IDs resolve to different directories."""
        args_a = _make_args(session_id="session_alpha")
        args_b = _make_args(session_id="session_beta")
        paths_a = rln._resolve_session_paths(args_a)
        paths_b = rln._resolve_session_paths(args_b)
        for pa, pb in zip(paths_a, paths_b):
            assert pa != pb, f"Paths collide: {pa} == {pb}"


# ---------------------------------------------------------------------------
# Test 2 — no --session-id → backward-compat singleton paths
# ---------------------------------------------------------------------------


class TestBackwardCompatLegacyPaths:
    def test_no_session_id_returns_singleton_paths(self) -> None:
        """When --session-id is absent, legacy singleton paths are returned unchanged."""
        args = _make_args(session_id=None)
        state, snapshot, snapshot_tmp, stop = rln._resolve_session_paths(args)

        assert state == os.path.join(_PROJECT_ROOT, "logs", "live_paper_state.json")
        assert snapshot == os.path.join(_PROJECT_ROOT, "logs", "live_state_snapshot.json")
        assert snapshot_tmp == os.path.join(_PROJECT_ROOT, "logs", "live_state_snapshot.json.tmp")
        assert stop == os.path.join(_PROJECT_ROOT, "logs", "live_paper_stop.request")

    def test_legacy_paths_do_not_contain_sessions_dir(self) -> None:
        """Legacy paths must not be under logs/sessions/ (that would break FastAPI readers)."""
        args = _make_args(session_id=None)
        for p in rln._resolve_session_paths(args):
            assert "sessions" not in p.replace(os.sep, "/"), (
                f"Legacy path should not be inside logs/sessions/: {p}"
            )


# ---------------------------------------------------------------------------
# Test 3 — no-collision test for two concurrent sessions
# ---------------------------------------------------------------------------


class TestNoCollisionTwoSessions:
    def test_state_files_do_not_collide(self) -> None:
        """Two sessions with different IDs resolve to different state files."""
        args1 = _make_args(strategy="strategy_a", session_id="s1")
        args2 = _make_args(strategy="strategy_b", session_id="s2")
        state1, _, _, _ = rln._resolve_session_paths(args1)
        state2, _, _, _ = rln._resolve_session_paths(args2)
        assert state1 != state2

    def test_snapshot_files_do_not_collide(self) -> None:
        """Two sessions with different IDs resolve to different snapshot files."""
        args1 = _make_args(strategy="strategy_a", session_id="s1")
        args2 = _make_args(strategy="strategy_b", session_id="s2")
        _, snap1, _, _ = rln._resolve_session_paths(args1)
        _, snap2, _, _ = rln._resolve_session_paths(args2)
        assert snap1 != snap2

    def test_stop_files_do_not_collide(self) -> None:
        """Two sessions with different IDs resolve to different stop files."""
        args1 = _make_args(strategy="strategy_a", session_id="s1")
        args2 = _make_args(strategy="strategy_b", session_id="s2")
        _, _, _, stop1 = rln._resolve_session_paths(args1)
        _, _, _, stop2 = rln._resolve_session_paths(args2)
        assert stop1 != stop2

    def test_same_strategy_different_session_ids_do_not_collide(self) -> None:
        """Same strategy name with different session IDs must not collide."""
        strategy = "momentum_long"
        args1 = _make_args(strategy=strategy, session_id="run_1")
        args2 = _make_args(strategy=strategy, session_id="run_2")
        paths1 = rln._resolve_session_paths(args1)
        paths2 = rln._resolve_session_paths(args2)
        for p1, p2 in zip(paths1, paths2):
            assert p1 != p2


# ---------------------------------------------------------------------------
# Test 4 — A+C continuity: crash-recovery reads the per-session snapshot
# ---------------------------------------------------------------------------


class TestACCrashRecoveryReadsPerSessionSnapshot:
    """Verify that _read_crash_recovery_state() uses the same snapshot path
    that _resolve_session_paths() returns — i.e., the A+C reconciliation reads
    the per-session snapshot, not the old singleton path.

    This is the critical invariant: per-session snapshot path is what reconciliation
    reads so crashes of one node cannot be confused with another node's snapshot.
    """

    def test_with_session_id_snapshot_path_is_per_session(self) -> None:
        """Per-session snapshot path returned by _resolve_session_paths() contains session_id."""
        args = _make_args(session_id="my_session_123")
        _, snapshot_file, _, _ = rln._resolve_session_paths(args)
        assert "my_session_123" in snapshot_file

    def test_without_session_id_snapshot_path_is_singleton(self) -> None:
        """Without --session-id, snapshot path is the legacy singleton — matches FastAPI reader."""
        args = _make_args(session_id=None)
        _, snapshot_file, _, _ = rln._resolve_session_paths(args)
        assert snapshot_file == os.path.join(
            _PROJECT_ROOT, "logs", "live_state_snapshot.json"
        )

    def test_crash_recovery_reads_correct_snapshot(self, tmp_path) -> None:
        """_read_crash_recovery_state() reads from the snapshot_file it receives.

        Writes a mock snapshot to a temp per-session path and verifies the function
        reads position+capital from that specific file (not from a hardcoded singleton).
        """
        import json

        # Build a mock per-session snapshot
        snapshot = {
            "capital": 1234.56,
            "position": {"side": "LONG", "entry_price": 50000.0},
            "strategy": "test_strategy",
        }
        session_dir = tmp_path / "logs" / "sessions" / "test_session"
        session_dir.mkdir(parents=True)
        snapshot_path = session_dir / "snapshot.json"
        snapshot_path.write_text(json.dumps(snapshot), encoding="utf-8")

        state_path = tmp_path / "logs" / "sessions" / "test_session" / "state.json"

        result = rln._read_crash_recovery_state(
            str(state_path),
            str(snapshot_path),
            default_capital=500.0,
        )

        assert result["capital"] == pytest.approx(1234.56)
        assert result["position"] is not None
        assert result["position"]["side"] == "LONG"

    def test_two_sessions_read_independent_snapshots(self, tmp_path) -> None:
        """Two sessions with different snapshot files don't interfere with each other."""
        import json

        for session_id, capital in [("session_a", 1000.0), ("session_b", 2000.0)]:
            session_dir = tmp_path / "logs" / "sessions" / session_id
            session_dir.mkdir(parents=True)
            snap = {"capital": capital, "position": None, "strategy": session_id}
            (session_dir / "snapshot.json").write_text(json.dumps(snap), encoding="utf-8")

        result_a = rln._read_crash_recovery_state(
            str(tmp_path / "logs" / "sessions" / "session_a" / "state.json"),
            str(tmp_path / "logs" / "sessions" / "session_a" / "snapshot.json"),
            default_capital=500.0,
        )
        result_b = rln._read_crash_recovery_state(
            str(tmp_path / "logs" / "sessions" / "session_b" / "state.json"),
            str(tmp_path / "logs" / "sessions" / "session_b" / "snapshot.json"),
            default_capital=500.0,
        )

        assert result_a["capital"] == pytest.approx(1000.0)
        assert result_b["capital"] == pytest.approx(2000.0)
