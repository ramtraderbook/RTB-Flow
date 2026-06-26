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
import json
import math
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

    def test_offline_snapshot_without_position_falls_back_to_state_position(self, tmp_path) -> None:
        session_dir = tmp_path / "logs" / "sessions" / "test_session"
        session_dir.mkdir(parents=True)
        snapshot_path = session_dir / "snapshot.json"
        state_path = session_dir / "state.json"
        snapshot_path.write_text(
            json.dumps({"status": "offline", "capital": 500.0, "strategy": "offline_strategy"}),
            encoding="utf-8",
        )
        state_path.write_text(
            json.dumps({
                "capital": 1234.56,
                "strategy": "state_strategy",
                "position": {"side": "LONG", "entry_price": 50000.0},
            }),
            encoding="utf-8",
        )

        result = rln._read_crash_recovery_state(
            str(state_path),
            str(snapshot_path),
            default_capital=500.0,
        )

        assert result["capital"] == pytest.approx(1234.56)
        assert result["strategy"] == "state_strategy"
        assert result["position"] == {"side": "LONG", "entry_price": 50000.0}


class TestSessionIdContainment:
    @pytest.mark.parametrize("bad_session_id", ["../escape", "..\\escape", "/absolute", "", ".", "..", "nested/session"])
    def test_invalid_session_id_rejected_before_path_resolution(self, bad_session_id: str) -> None:
        """Runtime must reject malformed or escaping session ids before write paths exist."""
        args = _make_args(session_id=bad_session_id)

        with pytest.raises(ValueError, match="session_id"):
            rln._resolve_session_paths(args)

    def test_valid_session_id_paths_remain_contained(self) -> None:
        """Valid IDs resolve under logs/sessions/<id> only."""
        args = _make_args(session_id="valid-session_01.abc")
        paths = rln._resolve_session_paths(args)
        session_root = os.path.realpath(os.path.join(_PROJECT_ROOT, "logs", "sessions"))

        for path in paths:
            assert os.path.commonpath([session_root, os.path.realpath(path)]) == session_root


class TestAtomicPaperStateWrites:
    def test_atomic_write_json_keeps_previous_valid_json_if_replace_fails(self, tmp_path, monkeypatch) -> None:
        """Atomic writer leaves old JSON readable when final replace is interrupted."""
        target = tmp_path / "state.json"
        target.write_text(json.dumps({"version": "old"}), encoding="utf-8")

        def fail_replace(src: str, dst: str) -> None:
            raise OSError("simulated replace failure")

        monkeypatch.setattr(rln.os, "replace", fail_replace)

        with pytest.raises(OSError, match="simulated replace failure"):
            rln._atomic_write_json(str(target), {"version": "new"})

        assert json.loads(target.read_text(encoding="utf-8")) == {"version": "old"}

    def test_save_state_uses_atomic_json_writer(self, tmp_path, monkeypatch) -> None:
        """_save_state must delegate the final write to the atomic JSON writer."""
        calls: list[tuple[str, dict]] = []

        def fake_atomic_write(path: str, payload: dict) -> None:
            calls.append((path, payload))

        monkeypatch.setattr(rln, "_atomic_write_json", fake_atomic_write)
        target = tmp_path / "state.json"

        rln._save_state(str(target), "paper_strategy", 1234.56789, {"side": "LONG"})

        assert calls[0][0] == str(target)
        assert calls[0][1]["strategy"] == "paper_strategy"
        assert calls[0][1]["capital"] == 1234.5679
        assert calls[0][1]["position"] == {"side": "LONG"}


# ---------------------------------------------------------------------------
# Test _sanitize_finite — non-finite JSON sanitizer (Phase 6)
# ---------------------------------------------------------------------------


class TestSanitizeFiniteUnit:
    """Unit tests for _sanitize_finite() recursive sanitizer."""

    def test_nan_in_top_level_dict_becomes_none(self) -> None:
        """NaN at top-level dict value is replaced with None."""
        obj = {"a": float("nan"), "b": 42}
        result = rln._sanitize_finite(obj)
        assert result["a"] is None
        assert result["b"] == 42

    def test_infinity_in_top_level_dict_becomes_none(self) -> None:
        """Infinity at top-level dict value is replaced with None."""
        obj = {"x": float("inf"), "y": 3.14}
        result = rln._sanitize_finite(obj)
        assert result["x"] is None
        assert result["y"] == 3.14

    def test_neg_infinity_in_top_level_dict_becomes_none(self) -> None:
        """-Infinity at top-level dict value is replaced with None."""
        obj = {"x": float("-inf"), "y": 3.14}
        result = rln._sanitize_finite(obj)
        assert result["x"] is None
        assert result["y"] == 3.14

    def test_nan_in_nested_dict_becomes_none(self) -> None:
        """NaN deep inside a nested dict is replaced with None."""
        obj = {"level1": {"level2": {"value": float("nan"), "ok": True}}}
        result = rln._sanitize_finite(obj)
        assert result["level1"]["level2"]["value"] is None
        assert result["level1"]["level2"]["ok"] is True

    def test_nan_in_list_becomes_none(self) -> None:
        """NaN inside a list is replaced with None."""
        obj = {"scores": [1.0, float("nan"), 2.0, float("inf")]}
        result = rln._sanitize_finite(obj)
        assert result["scores"] == [1.0, None, 2.0, None]

    def test_nan_in_nested_list_of_dicts(self) -> None:
        """NaN inside nested list-of-dicts is replaced with None."""
        obj = {
            "trades": [
                {"id": 1, "pnl": float("nan")},
                {"id": 2, "pnl": float("inf")},
                {"id": 3, "pnl": 150.0},
            ]
        }
        result = rln._sanitize_finite(obj)
        assert result["trades"][0]["pnl"] is None
        assert result["trades"][1]["pnl"] is None
        assert result["trades"][2]["pnl"] == 150.0

    def test_all_finite_values_unchanged(self) -> None:
        """When all values are finite, the sanitizer is a no-op (returns equal structure)."""
        obj = {
            "capital": 1234.56,
            "pnl": -50.0,
            "name": "test",
            "active": True,
            "nullable": None,
            "nested": {"x": 1.0, "y": 2.0},
            "list": [1, 2, 3],
        }
        result = rln._sanitize_finite(obj)
        # Bit-identical after sanitization (modulo allow_nan behavior at serialization time)
        assert result == obj

    def test_primitives_pass_through(self) -> None:
        """Strings, ints, bools, None pass through unchanged."""
        assert rln._sanitize_finite("hello") == "hello"
        assert rln._sanitize_finite(42) == 42
        assert rln._sanitize_finite(True) is True
        assert rln._sanitize_finite(None) is None

    def test_nan_float_directly_sanitized(self) -> None:
        """A bare NaN float (not in container) is sanitized to None."""
        result = rln._sanitize_finite(float("nan"))
        assert result is None

    def test_inf_float_directly_sanitized(self) -> None:
        """A bare Infinity float (not in container) is sanitized to None."""
        result = rln._sanitize_finite(float("inf"))
        assert result is None

    def test_serializable_after_sanitization(self) -> None:
        """Sanitized output must be serializable with allow_nan=False."""
        obj = {
            "capital": float("nan"),
            "equity": [float("inf"), 100.0, float("-inf")],
            "indicators": {"rsi": float("nan"), "vwap": 95000.0},
        }
        sanitized = rln._sanitize_finite(obj)
        # Round-trip through json.dumps with allow_nan=False must NOT raise
        import json
        dumped = json.dumps(sanitized, allow_nan=False)
        reloaded = json.loads(dumped)
        assert reloaded["capital"] is None
        assert reloaded["equity"] == [None, 100.0, None]
        assert reloaded["indicators"]["rsi"] is None
        assert reloaded["indicators"]["vwap"] == 95000.0


class TestSanitizeFiniteIntegration:
    """Integration tests: verify snapshot/trade/indicator/equity fields are sanitized."""

    def test_snapshot_capital_nan_sanitized_before_write(self, tmp_path) -> None:
        """_atomic_write_json must succeed even when snapshot capital is NaN."""
        payload = {
            "status": "running",
            "capital": float("nan"),
            "pnl_total": float("nan"),
            "pnl_pct": float("inf"),
            "initial_capital": 500.0,
        }
        unsanitized_target = tmp_path / "unsanitized.json"
        # Without sanitization, allow_nan=False should reject
        with pytest.raises(ValueError, match="Out of range float values"):
            rln._atomic_write_json(str(unsanitized_target), payload)
        # With sanitization, write must succeed
        sanitized = rln._sanitize_finite(payload)
        target = tmp_path / "sanitized.json"
        rln._atomic_write_json(str(target), sanitized)
        reloaded = json.loads(target.read_text(encoding="utf-8"))
        assert reloaded["capital"] is None
        assert reloaded["pnl_total"] is None
        assert reloaded["pnl_pct"] is None
        assert reloaded["initial_capital"] == 500.0

    def test_trade_record_nan_pnl_sanitized(self) -> None:
        """Trade record with NaN pnl_net is sanitized to None."""
        trade = {
            "id": 1,
            "pnl_net": float("nan"),
            "pnl_gross": float("inf"),
            "pnl_pct": float("-inf"),
            "entry_price": 95000.0,
        }
        sanitized = rln._sanitize_finite(trade)
        assert sanitized["pnl_net"] is None
        assert sanitized["pnl_gross"] is None
        assert sanitized["pnl_pct"] is None
        assert sanitized["entry_price"] == 95000.0

    def test_indicator_rolling_metric_nan_sanitized(self) -> None:
        """Indicator dict with NaN values is sanitized to None."""
        indicators = {
            "rsi_5m": float("nan"),
            "cvd_15m": float("inf"),
            "vwap_weekly": 95200.0,
            "vpoc_4h": None,
        }
        sanitized = rln._sanitize_finite(indicators)
        assert sanitized["rsi_5m"] is None
        assert sanitized["cvd_15m"] is None
        assert sanitized["vwap_weekly"] == 95200.0
        assert sanitized["vpoc_4h"] is None

    def test_equity_history_nan_sanitized(self) -> None:
        """Equity history list with NaN entries is sanitized."""
        equity = [[1000, float("nan")], [2000, 1050.0], [3000, float("inf")]]
        sanitized = rln._sanitize_finite(equity)
        assert sanitized[0][1] is None
        assert sanitized[1][1] == 1050.0
        assert sanitized[2][1] is None

    def test_persisted_capital_nan_replaced_with_default(self) -> None:
        """When persisted capital is NaN, _finite_float_or_default returns the default."""
        result = rln._finite_float_or_default(float("nan"), 500.0)
        assert result == 500.0

    def test_persisted_capital_inf_replaced_with_default(self) -> None:
        """When persisted capital is Infinity, _finite_float_or_default returns the default."""
        result = rln._finite_float_or_default(float("inf"), 500.0)
        assert result == 500.0

    def test_persisted_capital_valid_unchanged(self) -> None:
        """When persisted capital is finite, _finite_float_or_default returns it."""
        result = rln._finite_float_or_default(1234.56, 500.0)
        assert result == 1234.56

    def test_ohlc_buffer_nan_sanitized(self) -> None:
        """OHLC buffer bar with NaN close is sanitized."""
        ohlc = [
            {"ts_ms": 1000, "open": 95000.0, "high": 95100.0, "low": 94900.0, "close": float("nan")},
            {"ts_ms": 2000, "open": 95100.0, "high": 95200.0, "low": 95000.0, "close": 95150.0},
        ]
        sanitized = rln._sanitize_finite(ohlc)
        assert sanitized[0]["close"] is None
        assert sanitized[1]["close"] == 95150.0

    def test_save_state_capital_nan_sanitized(self, tmp_path, monkeypatch) -> None:
        """_save_state with NaN capital sanitizes before atomic write."""
        calls: list[dict] = []

        def fake_atomic_write(path: str, payload: dict) -> None:
            calls.append(payload)

        monkeypatch.setattr(rln, "_atomic_write_json", fake_atomic_write)
        target = tmp_path / "state.json"

        rln._save_state(str(target), "test", float("nan"), {"side": "LONG"})

        # round(math.nan, 4) is still NaN — after _sanitize_finite, it becomes None.
        # _sanitize_finite is now called inside _save_state before _atomic_write_json.
        assert calls[0]["capital"] is None

    def test_rolling_metrics_nan_entries_sanitized(self) -> None:
        """Rolling metrics dict with NaN values is sanitized."""
        metrics = {
            "drawdown_max_pct": float("nan"),
            "win_rate": float("inf"),
            "profit_factor": 1.5,
            "avg_duration_s": 120.0,
        }
        sanitized = rln._sanitize_finite(metrics)
        assert sanitized["drawdown_max_pct"] is None
        assert sanitized["win_rate"] is None
        assert sanitized["profit_factor"] == 1.5
        assert sanitized["avg_duration_s"] == 120.0


class TestAtomicWriteJson:
    def test_atomic_write_uses_unique_temp_and_does_not_clobber_existing_tmp(self, tmp_path) -> None:
        target = tmp_path / "state.json"
        legacy_tmp = tmp_path / f".state.json.{os.getpid()}.tmp"
        legacy_tmp.write_text("do-not-clobber", encoding="utf-8")

        rln._atomic_write_json(str(target), {"ok": True})

        assert json.loads(target.read_text(encoding="utf-8")) == {"ok": True}
        assert legacy_tmp.read_text(encoding="utf-8") == "do-not-clobber"

    def test_atomic_write_rejects_non_finite_json_numbers(self, tmp_path) -> None:
        target = tmp_path / "state.json"

        with pytest.raises(ValueError, match="Out of range float values"):
            rln._atomic_write_json(str(target), {"lowest_price": math.inf})

        assert not target.exists()


class TestOpenPositionSerialization:
    def test_missing_or_non_finite_extremes_fall_back_to_entry_price(self) -> None:
        pos = argparse.Namespace(
            strategy_name="paper_strategy",
            direction="LONG",
            entry_price=50_000.0,
            entry_time_ms=1_000.0,
            initial_sl=49_000.0,
            current_sl=49_000.0,
            tp1_price=51_000.0,
            tp2_price=None,
            position_size_pct=100.0,
            convergence_score=8,
            trailing_activated=False,
            highest_price=math.inf,
            lowest_price=math.inf,
            tp1_hit=False,
            remaining_pct=100.0,
        )

        payload = rln._serialize_open_position(pos)

        assert payload["highest_price"] == pytest.approx(50_000.0)
        assert payload["lowest_price"] == pytest.approx(50_000.0)
        json.dumps(payload, allow_nan=False)
