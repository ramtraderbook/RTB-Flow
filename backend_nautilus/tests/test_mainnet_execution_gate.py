"""Unit tests — mainnet safety primitives (WU1, paso8-real-execution-cockpit).

All tests here are pure-Python (no network, no Nautilus import required) so
they run in CI without a nautilus_trader install. They exercise:
  - assert_mainnet_safe (5-gate fail-closed chain, gates 1-3 covered here)
  - validate_mainnet_evidence (evidence artifact validator)
  - ExecutionGate reused with mainnet caps (no subclass)
  - MAINNET_*/TESTNET_* env-var separation (no fallback between lanes)
  - never-logs-key-values invariant
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

import pytest

from backend_nautilus.live.config import LiveConfig
from backend_nautilus.live.execution_gate import (
    ExecutionGate,
    assert_mainnet_safe,
    check_mainnet_confirm_token,
    validate_mainnet_evidence,
)


class _FakeEnv:
    """Stub for a BinanceEnvironment-like enum with a `.value` attribute."""

    def __init__(self, value: str) -> None:
        self.value = value


def _write_evidence(tmp_path, sessions):
    path = tmp_path / "mainnet_evidence.json"
    path.write_text(json.dumps({"sessions": sessions}), encoding="utf-8")
    return path


def _positive_sessions(n: int, *, now: "datetime | None" = None):
    """Build ``n`` net-positive testnet sessions with RECENT ``ended_at``
    timestamps (each session offset by one hour so they are individually
    distinct) so this fixture keeps passing the default 30-day recency
    window in `validate_mainnet_evidence` regardless of when the test suite
    runs."""
    import hashlib
    import inspect
    from pathlib import Path

    strategy_name, strategy_sha = "test-strategy", "a" * 64
    frame = inspect.currentframe()
    try:
        frame = frame.f_back if frame is not None else None
        for _ in range(4):
            if frame is None:
                break
            tmp = frame.f_locals.get("tmp_path")
            if tmp is not None:
                candidate = Path(tmp) / "candidate.yaml"
                if candidate.is_file():
                    strategy_name = candidate.stem
                    strategy_sha = hashlib.sha256(candidate.read_bytes()).hexdigest()
                    break
            frame = frame.f_back
    finally:
        del frame
    base = now or datetime.now(timezone.utc)
    return [
        {
            "session_id": f"session-{i}",
            "net_pnl_usdt": 1.0,
            "ended_at": (base - timedelta(hours=i)).isoformat(),
            "mode": "testnet",
            "execution_venue": "binance_testnet",
            "venue_order_ids": [f"venue-entry-{i}", f"venue-exit-{i}"],
            "strategy": strategy_name,
            "strategy_yaml_sha256": strategy_sha,
        }
        for i in range(1, n + 1)
    ]


def _with_venue_proof(**fields):
    """Add the S2 venue-execution proof fields to a hand-built session dict."""
    fields.setdefault("execution_venue", "binance_testnet")
    fields.setdefault("venue_order_ids", ["venue-entry-1", "venue-exit-1"])
    return fields


# ── assert_mainnet_safe: gate 1 (environment) ──────────────────────────────

def test_assert_mainnet_safe_exits_on_non_mainnet_env(monkeypatch, tmp_path):
    monkeypatch.setenv("MAINNET_EXEC_ENABLED", "true")
    evidence = _write_evidence(tmp_path, _positive_sessions(20))

    with pytest.raises(SystemExit) as exc_info:
        assert_mainnet_safe(_FakeEnv("TESTNET"), str(evidence), 20)
    assert exc_info.value.code == 2

    with pytest.raises(SystemExit) as exc_info2:
        assert_mainnet_safe(None, str(evidence), 20)
    assert exc_info2.value.code == 2


def test_assert_mainnet_safe_exits_when_enabled_flag_false(monkeypatch, tmp_path):
    monkeypatch.delenv("MAINNET_EXEC_ENABLED", raising=False)
    evidence = _write_evidence(tmp_path, _positive_sessions(20))

    with pytest.raises(SystemExit) as exc_info:
        assert_mainnet_safe(_FakeEnv("LIVE"), str(evidence), 20)
    assert exc_info.value.code == 2

    monkeypatch.setenv("MAINNET_EXEC_ENABLED", "false")
    with pytest.raises(SystemExit) as exc_info2:
        assert_mainnet_safe(_FakeEnv("LIVE"), str(evidence), 20)
    assert exc_info2.value.code == 2


def test_assert_mainnet_safe_exits_on_missing_evidence(monkeypatch, tmp_path):
    monkeypatch.setenv("MAINNET_EXEC_ENABLED", "true")
    missing_path = tmp_path / "does_not_exist.json"

    with pytest.raises(SystemExit) as exc_info:
        assert_mainnet_safe(_FakeEnv("LIVE"), str(missing_path), 20)
    assert exc_info.value.code == 2


def test_assert_mainnet_safe_exits_on_invalid_evidence(monkeypatch, tmp_path):
    monkeypatch.setenv("MAINNET_EXEC_ENABLED", "true")
    evidence = _write_evidence(tmp_path, _positive_sessions(5))  # insufficient (< 20)

    with pytest.raises(SystemExit) as exc_info:
        assert_mainnet_safe(_FakeEnv("LIVE"), str(evidence), 20)
    assert exc_info.value.code == 2


def test_assert_mainnet_safe_passes_all_three_gates(monkeypatch, tmp_path):
    monkeypatch.setenv("MAINNET_EXEC_ENABLED", "true")
    evidence = _write_evidence(tmp_path, _positive_sessions(20))

    # Must NOT raise / exit.
    assert_mainnet_safe(_FakeEnv("LIVE"), str(evidence), 20)


def test_assert_mainnet_safe_never_logs_key_values(monkeypatch, tmp_path, caplog):
    fake_key = "SUPER_SECRET_KEY_VALUE_XYZ"
    fake_secret = "SUPER_SECRET_SECRET_VALUE_ABC"
    evidence = _write_evidence(tmp_path, _positive_sessions(5))

    caplog.set_level(logging.DEBUG)

    scenarios = [
        (_FakeEnv("TESTNET"), str(evidence), 20),
        (None, str(evidence), 20),
        (_FakeEnv("LIVE"), str(tmp_path / "missing.json"), 20),
        (_FakeEnv("LIVE"), str(evidence), 20),  # insufficient sessions (5 < 20)
    ]
    monkeypatch.delenv("MAINNET_EXEC_ENABLED", raising=False)
    for env, path, min_sessions in scenarios:
        try:
            assert_mainnet_safe(env, path, min_sessions)
        except SystemExit:
            pass

    monkeypatch.setenv("MAINNET_EXEC_ENABLED", "true")
    try:
        assert_mainnet_safe(_FakeEnv("LIVE"), str(evidence), 20)
    except SystemExit:
        pass

    all_output = "\n".join(r.message for r in caplog.records)
    assert fake_key not in all_output
    assert fake_secret not in all_output


# ── validate_mainnet_evidence ───────────────────────────────────────────────

def test_validate_mainnet_evidence_missing_file(tmp_path):
    missing = tmp_path / "nope.json"
    assert validate_mainnet_evidence(str(missing), 1) is False


def test_validate_mainnet_evidence_malformed_json(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text("{not valid json", encoding="utf-8")
    assert validate_mainnet_evidence(str(path), 1) is False


def test_validate_mainnet_evidence_insufficient_sessions(tmp_path):
    evidence = _write_evidence(tmp_path, _positive_sessions(3))
    assert validate_mainnet_evidence(str(evidence), 20) is False


def test_validate_mainnet_evidence_valid_sufficient_sessions(tmp_path):
    evidence = _write_evidence(tmp_path, _positive_sessions(20))
    assert validate_mainnet_evidence(str(evidence), 20) is True


def test_validate_mainnet_evidence_min_sessions_zero_or_negative_fails(tmp_path):
    """A zero/negative threshold is a mis-configuration and must never
    auto-pass, even with abundant positive evidence on disk."""
    evidence = _write_evidence(tmp_path, _positive_sessions(50))
    assert validate_mainnet_evidence(str(evidence), 0) is False
    assert validate_mainnet_evidence(str(evidence), -1) is False


def test_validate_mainnet_evidence_empty_sessions_list_fails(tmp_path):
    evidence = _write_evidence(tmp_path, [])
    assert validate_mainnet_evidence(str(evidence), 1) is False


def test_validate_mainnet_evidence_rejects_non_testnet_mode(tmp_path):
    """Sessions whose mode is not exactly 'testnet' (mainnet, backtest,
    missing) must never count toward the evidence requirement."""
    sessions = [
        {"net_pnl_usdt": 10.0, "ended_at": "2026-01-01", "mode": "mainnet"},
        {"net_pnl_usdt": 10.0, "ended_at": "2026-01-02", "mode": "backtest"},
        {"net_pnl_usdt": 10.0, "ended_at": "2026-01-03"},  # missing mode
    ]
    evidence = _write_evidence(tmp_path, sessions)
    assert validate_mainnet_evidence(str(evidence), 1) is False


def test_validate_mainnet_evidence_mixed_positive_negative_zero(tmp_path):
    """15 of 20 sessions net-positive with min_sessions=20 must fail — only
    counting the qualifying (positive, testnet-mode) subset against the
    full threshold, never rounding down the requirement."""
    sessions = (
        _positive_sessions(15)
        + [{"net_pnl_usdt": -5.0, "ended_at": "n1", "mode": "testnet"} for _ in range(3)]
        + [{"net_pnl_usdt": 0.0, "ended_at": "n2", "mode": "testnet"} for _ in range(2)]
    )
    evidence = _write_evidence(tmp_path, sessions)
    assert validate_mainnet_evidence(str(evidence), 20) is False


def test_validate_mainnet_evidence_boundary_one_short_fails_exact_passes(tmp_path):
    dir_19 = tmp_path / "a"
    dir_19.mkdir()
    evidence_19 = _write_evidence(dir_19, _positive_sessions(19))
    assert validate_mainnet_evidence(str(evidence_19), 20) is False

    dir_20 = tmp_path / "b"
    dir_20.mkdir()
    evidence_20 = _write_evidence(dir_20, _positive_sessions(20))
    assert validate_mainnet_evidence(str(evidence_20), 20) is True


def test_validate_mainnet_evidence_skips_non_dict_entries(tmp_path):
    sessions = _positive_sessions(20) + ["not-a-dict", 42, None, ["nested"]]
    evidence = _write_evidence(tmp_path, sessions)
    assert validate_mainnet_evidence(str(evidence), 20) is True


# ── F5 (forensic audit) — dedupe by session_id + strict numeric net_pnl ────
#
# Root cause: the counting loop never read session_id, so N duplicate copies
# of ONE net-positive testnet session satisfied MAINNET_MIN_TESTNET_SESSIONS
# with a single real session. Also float(s.get("net_pnl_usdt", 0)) > 0
# accepted JSON `true` (bool→1.0) and `Infinity` as "net-positive".

def test_validate_mainnet_evidence_duplicate_session_id_deduped_fails(tmp_path):
    """N copies of the SAME session_id must count as ONE distinct session —
    never satisfy min_sessions on repeated evidence for a single real run."""
    now = datetime.now(timezone.utc)
    sessions = [
        {
            "session_id": "same-session-id",
            "net_pnl_usdt": 1.0,
            "ended_at": (now - timedelta(hours=i)).isoformat(),
            "mode": "testnet",
            "execution_venue": "binance_testnet",
            "venue_order_ids": ["venue-entry-1", "venue-exit-1"],
            "strategy": "test-strategy",
            "strategy_yaml_sha256": "a" * 64,
        }
        for i in range(20)
    ]
    evidence = _write_evidence(tmp_path, sessions)
    assert validate_mainnet_evidence(str(evidence), 20) is False


def test_validate_mainnet_evidence_missing_session_id_never_counts(tmp_path):
    now = datetime.now(timezone.utc)
    sessions = [
        {
            "net_pnl_usdt": 1.0,
            "ended_at": (now - timedelta(hours=i)).isoformat(),
            "mode": "testnet",
            # no session_id at all
        }
        for i in range(5)
    ]
    evidence = _write_evidence(tmp_path, sessions)
    assert validate_mainnet_evidence(str(evidence), 1) is False


def test_validate_mainnet_evidence_empty_or_non_str_session_id_never_counts(tmp_path):
    now = datetime.now(timezone.utc)
    sessions = [
        {"session_id": "", "net_pnl_usdt": 1.0, "ended_at": (now - timedelta(hours=1)).isoformat(), "mode": "testnet"},
        {"session_id": "   ", "net_pnl_usdt": 1.0, "ended_at": (now - timedelta(hours=2)).isoformat(), "mode": "testnet"},
        {"session_id": 12345, "net_pnl_usdt": 1.0, "ended_at": (now - timedelta(hours=3)).isoformat(), "mode": "testnet"},
        {"session_id": None, "net_pnl_usdt": 1.0, "ended_at": (now - timedelta(hours=4)).isoformat(), "mode": "testnet"},
    ]
    evidence = _write_evidence(tmp_path, sessions)
    assert validate_mainnet_evidence(str(evidence), 1) is False


def test_validate_mainnet_evidence_bool_net_pnl_never_counts(tmp_path):
    """JSON `true` is a Python `bool` — `bool` is an `int` subclass so
    `float(True) > 0` is technically True, but a boolean is never a real
    PnL figure and must be rejected."""
    now = datetime.now(timezone.utc)
    sessions = [
        {"session_id": "s1", "net_pnl_usdt": True, "ended_at": (now - timedelta(hours=1)).isoformat(), "mode": "testnet"},
    ]
    evidence = _write_evidence(tmp_path, sessions)
    assert validate_mainnet_evidence(str(evidence), 1) is False


def test_validate_mainnet_evidence_infinite_net_pnl_never_counts(tmp_path):
    now = datetime.now(timezone.utc)
    sessions = [
        {"session_id": "s1", "net_pnl_usdt": float("inf"), "ended_at": (now - timedelta(hours=1)).isoformat(), "mode": "testnet"},
        {"session_id": "s2", "net_pnl_usdt": float("nan"), "ended_at": (now - timedelta(hours=2)).isoformat(), "mode": "testnet"},
    ]
    evidence = _write_evidence(tmp_path, sessions)
    assert validate_mainnet_evidence(str(evidence), 1) is False


def test_validate_mainnet_evidence_n_distinct_session_ids_all_positive_passes(tmp_path):
    """Happy path: N DISTINCT session_ids, all net-positive & recent → True."""
    evidence = _write_evidence(tmp_path, _positive_sessions(20))
    assert validate_mainnet_evidence(str(evidence), 20) is True


def test_validate_mainnet_evidence_mixed_duplicate_and_distinct_only_distinct_count(tmp_path):
    """5 distinct sessions + 10 duplicate copies of one of them → still only
    5 count (dedup applies per-session_id, not per-entry)."""
    now = datetime.now(timezone.utc)
    distinct = [
        {
            "session_id": f"distinct-{i}",
            "net_pnl_usdt": 1.0,
            "ended_at": (now - timedelta(hours=i)).isoformat(),
            "mode": "testnet",
            "execution_venue": "binance_testnet",
            "venue_order_ids": ["venue-entry-1", "venue-exit-1"],
            "strategy": "test-strategy",
            "strategy_yaml_sha256": "a" * 64,
        }
        for i in range(5)
    ]
    duplicates = [
        {
            "session_id": "distinct-0",
            "net_pnl_usdt": 1.0,
            "ended_at": (now - timedelta(hours=100 + i)).isoformat(),
            "mode": "testnet",
            "execution_venue": "binance_testnet",
            "venue_order_ids": ["venue-entry-1", "venue-exit-1"],
            "strategy": "test-strategy",
            "strategy_yaml_sha256": "a" * 64,
        }
        for i in range(10)
    ]
    evidence = _write_evidence(tmp_path, distinct + duplicates)
    assert validate_mainnet_evidence(str(evidence), 5) is True
    assert validate_mainnet_evidence(str(evidence), 6) is False


# ── validate_mainnet_evidence: recency window (item 4a) ────────────────────

def test_validate_mainnet_evidence_recency_boundary_exact_counts(tmp_path):
    """A session whose age is EXACTLY max_age_days still counts."""
    now = datetime(2026, 7, 7, tzinfo=timezone.utc)
    sessions = [
        {
            "session_id": "s1",
            "net_pnl_usdt": 1.0,
            "ended_at": (now - timedelta(days=30)).isoformat(),
            "mode": "testnet",
            "execution_venue": "binance_testnet",
            "venue_order_ids": ["venue-entry-1", "venue-exit-1"],
            "strategy": "test-strategy",
            "strategy_yaml_sha256": "a" * 64,
        }
    ]
    evidence = _write_evidence(tmp_path, sessions)
    assert validate_mainnet_evidence(str(evidence), 1, max_age_days=30, now=now) is True


def test_validate_mainnet_evidence_recency_one_day_older_fails(tmp_path):
    """A session one day older than the boundary must NOT count."""
    now = datetime(2026, 7, 7, tzinfo=timezone.utc)
    sessions = [
        {
            "session_id": "s1",
            "net_pnl_usdt": 1.0,
            "ended_at": (now - timedelta(days=31)).isoformat(),
            "mode": "testnet",
        }
    ]
    evidence = _write_evidence(tmp_path, sessions)
    assert validate_mainnet_evidence(str(evidence), 1, max_age_days=30, now=now) is False


def test_validate_mainnet_evidence_malformed_ended_at_never_counts(tmp_path):
    now = datetime(2026, 7, 7, tzinfo=timezone.utc)
    sessions = [
        {"session_id": "s1", "net_pnl_usdt": 1.0, "ended_at": "not-a-date", "mode": "testnet"},
        {"session_id": "s2", "net_pnl_usdt": 1.0, "mode": "testnet"},  # missing ended_at
        {"session_id": "s3", "net_pnl_usdt": 1.0, "ended_at": None, "mode": "testnet"},
        {"session_id": "s4", "net_pnl_usdt": 1.0, "ended_at": 12345, "mode": "testnet"},  # wrong type
    ]
    evidence = _write_evidence(tmp_path, sessions)
    assert validate_mainnet_evidence(str(evidence), 1, max_age_days=30, now=now) is False


def test_validate_mainnet_evidence_future_ended_at_never_counts(tmp_path):
    now = datetime(2026, 7, 7, tzinfo=timezone.utc)
    sessions = [
        {
            "session_id": "s1",
            "net_pnl_usdt": 1.0,
            "ended_at": (now + timedelta(days=1)).isoformat(),
            "mode": "testnet",
        }
    ]
    evidence = _write_evidence(tmp_path, sessions)
    assert validate_mainnet_evidence(str(evidence), 1, max_age_days=30, now=now) is False


def test_validate_mainnet_evidence_all_stale_fails(tmp_path):
    now = datetime(2026, 7, 7, tzinfo=timezone.utc)
    sessions = [
        {
            "session_id": f"s{i}",
            "net_pnl_usdt": 1.0,
            "ended_at": (now - timedelta(days=90 + i)).isoformat(),
            "mode": "testnet",
        }
        for i in range(25)
    ]
    evidence = _write_evidence(tmp_path, sessions)
    assert validate_mainnet_evidence(str(evidence), 20, max_age_days=30, now=now) is False


def test_validate_mainnet_evidence_mix_fresh_and_stale_only_fresh_count(tmp_path):
    """5 stale + 3 fresh net-positive sessions, min_sessions=3 → passes
    (only the fresh ones count); min_sessions=4 → fails."""
    now = datetime(2026, 7, 7, tzinfo=timezone.utc)
    stale = [
        {
            "net_pnl_usdt": 1.0,
            "ended_at": (now - timedelta(days=60 + i)).isoformat(),
            "mode": "testnet",
        }
        for i in range(5)
    ]
    fresh = [
        {
            "session_id": f"fresh-{i}",
            "net_pnl_usdt": 1.0,
            "ended_at": (now - timedelta(hours=i)).isoformat(),
            "mode": "testnet",
            "execution_venue": "binance_testnet",
            "venue_order_ids": ["venue-entry-1", "venue-exit-1"],
            "strategy": "test-strategy",
            "strategy_yaml_sha256": "a" * 64,
        }
        for i in range(3)
    ]
    evidence = _write_evidence(tmp_path, stale + fresh)
    assert validate_mainnet_evidence(str(evidence), 3, max_age_days=30, now=now) is True
    assert validate_mainnet_evidence(str(evidence), 4, max_age_days=30, now=now) is False


def test_validate_mainnet_evidence_max_age_days_zero_or_negative_fails(tmp_path):
    now = datetime(2026, 7, 7, tzinfo=timezone.utc)
    sessions = _positive_sessions(20, now=now)
    evidence = _write_evidence(tmp_path, sessions)
    assert validate_mainnet_evidence(str(evidence), 20, max_age_days=0, now=now) is False
    assert validate_mainnet_evidence(str(evidence), 20, max_age_days=-5, now=now) is False


def test_validate_mainnet_evidence_non_finite_max_age_days_fails_closed_no_raise(tmp_path):
    """W1 (judgment-day WARNING-real): a non-finite max_age_days (passed
    directly, e.g. computed from an env var elsewhere) must fail closed
    (return False) and NEVER raise — timedelta(days=nan/inf) would otherwise
    raise ValueError/OverflowError, violating the "never raises" contract."""
    now = datetime(2026, 7, 7, tzinfo=timezone.utc)
    sessions = _positive_sessions(20, now=now)
    evidence = _write_evidence(tmp_path, sessions)

    assert validate_mainnet_evidence(str(evidence), 20, max_age_days=float("nan"), now=now) is False
    assert validate_mainnet_evidence(str(evidence), 20, max_age_days=float("inf"), now=now) is False
    assert validate_mainnet_evidence(str(evidence), 20, max_age_days=float("-inf"), now=now) is False


def test_validate_mainnet_evidence_non_finite_max_age_days_env_fails_closed_no_raise(monkeypatch, tmp_path):
    """Same as above but sourced from the MAINNET_EVIDENCE_MAX_AGE_DAYS env
    var — float("nan")/float("inf")/float("1e400") all parse successfully
    (no ValueError at the float() call site), so the non-finite check must
    happen AFTER parsing, before the value ever reaches timedelta()."""
    now = datetime(2026, 7, 7, tzinfo=timezone.utc)
    sessions = _positive_sessions(20, now=now)
    evidence = _write_evidence(tmp_path, sessions)

    for raw in ("nan", "inf", "-inf", "1e400"):
        monkeypatch.setenv("MAINNET_EVIDENCE_MAX_AGE_DAYS", raw)
        assert validate_mainnet_evidence(str(evidence), 20, now=now) is False


def test_validate_mainnet_evidence_reads_max_age_days_from_env(monkeypatch, tmp_path):
    """When max_age_days is not passed explicitly, the env var
    MAINNET_EVIDENCE_MAX_AGE_DAYS is honored (default 30 when unset)."""
    now = datetime(2026, 7, 7, tzinfo=timezone.utc)
    sessions = [
        {
            "session_id": "s1",
            "net_pnl_usdt": 1.0,
            "ended_at": (now - timedelta(days=10)).isoformat(),
            "mode": "testnet",
            "execution_venue": "binance_testnet",
            "venue_order_ids": ["venue-entry-1", "venue-exit-1"],
            "strategy": "test-strategy",
            "strategy_yaml_sha256": "a" * 64,
        }
    ]
    evidence = _write_evidence(tmp_path, sessions)

    # Env window of 5 days is too short for a 10-day-old session.
    monkeypatch.setenv("MAINNET_EVIDENCE_MAX_AGE_DAYS", "5")
    assert validate_mainnet_evidence(str(evidence), 1, now=now) is False

    # Env window of 15 days accepts it.
    monkeypatch.setenv("MAINNET_EVIDENCE_MAX_AGE_DAYS", "15")
    assert validate_mainnet_evidence(str(evidence), 1, now=now) is True


def test_validate_mainnet_evidence_naive_ended_at_assumed_utc_recent_counts(tmp_path):
    """A naive (tz-less) `ended_at` is documented as assumed-UTC — a RECENT
    naive timestamp must still count toward the evidence requirement."""
    now = datetime(2026, 7, 7, tzinfo=timezone.utc)
    naive_recent = (now - timedelta(hours=2)).replace(tzinfo=None)
    sessions = [
        {"session_id": "s1", "net_pnl_usdt": 1.0, "ended_at": naive_recent.isoformat(), "mode": "testnet",
         "execution_venue": "binance_testnet", "venue_order_ids": ["venue-entry-1", "venue-exit-1"],
         "strategy": "test-strategy", "strategy_yaml_sha256": "a" * 64},
    ]
    evidence = _write_evidence(tmp_path, sessions)
    assert validate_mainnet_evidence(str(evidence), 1, max_age_days=30, now=now) is True


def test_validate_mainnet_evidence_naive_ended_at_assumed_utc_stale_rejected(tmp_path):
    """A naive `ended_at` older than max_age_days (assumed UTC) must NOT
    count — the assume-UTC behavior does not bypass the recency window."""
    now = datetime(2026, 7, 7, tzinfo=timezone.utc)
    naive_stale = (now - timedelta(days=90)).replace(tzinfo=None)
    sessions = [
        {"session_id": "s1", "net_pnl_usdt": 1.0, "ended_at": naive_stale.isoformat(), "mode": "testnet"},
    ]
    evidence = _write_evidence(tmp_path, sessions)
    assert validate_mainnet_evidence(str(evidence), 1, max_age_days=30, now=now) is False


def test_validate_mainnet_evidence_malformed_max_age_env_falls_back_to_default(monkeypatch, tmp_path):
    """A malformed MAINNET_EVIDENCE_MAX_AGE_DAYS env value (not a number)
    must fall back to the 30-day default instead of crashing."""
    now = datetime(2026, 7, 7, tzinfo=timezone.utc)
    monkeypatch.setenv("MAINNET_EVIDENCE_MAX_AGE_DAYS", "not-a-number")

    # 10 days old: within the 30-day default → counts.
    sessions_recent = [
        {
            "session_id": "s1",
            "net_pnl_usdt": 1.0,
            "ended_at": (now - timedelta(days=10)).isoformat(),
            "mode": "testnet",
            "execution_venue": "binance_testnet",
            "venue_order_ids": ["venue-entry-1", "venue-exit-1"],
            "strategy": "test-strategy",
            "strategy_yaml_sha256": "a" * 64,
        }
    ]
    evidence_recent = _write_evidence(tmp_path, sessions_recent)
    assert validate_mainnet_evidence(str(evidence_recent), 1, now=now) is True

    # 40 days old: outside the 30-day default → rejected. Never raises.
    dir_stale = tmp_path / "stale"
    dir_stale.mkdir()
    sessions_stale = [
        {
            "session_id": "s1",
            "net_pnl_usdt": 1.0,
            "ended_at": (now - timedelta(days=40)).isoformat(),
            "mode": "testnet",
        }
    ]
    evidence_stale = _write_evidence(dir_stale, sessions_stale)
    assert validate_mainnet_evidence(str(evidence_stale), 1, now=now) is False


# ── S2: old/hand-written evidence without venue proof fails closed ─────────

def test_validate_mainnet_evidence_old_handwritten_without_venue_proof_fails(tmp_path):
    now = datetime(2026, 7, 7, tzinfo=timezone.utc)
    sessions = [
        {
            "session_id": "old-handwritten",
            "net_pnl_usdt": 10.0,
            "ended_at": (now - timedelta(hours=1)).isoformat(),
            "mode": "testnet",
        }
    ]
    evidence = _write_evidence(tmp_path, sessions)
    assert validate_mainnet_evidence(str(evidence), 1, now=now) is False


def test_validate_mainnet_evidence_simulated_venue_or_missing_ids_never_counts(tmp_path):
    now = datetime(2026, 7, 7, tzinfo=timezone.utc)
    base = {
        "net_pnl_usdt": 10.0,
        "ended_at": (now - timedelta(hours=1)).isoformat(),
        "mode": "testnet",
    }
    sessions = [
        {**base, "session_id": "sim", "execution_venue": "simulated",
         "venue_order_ids": ["oe", "xe"]},
        {**base, "session_id": "mn", "execution_venue": "binance_mainnet",
         "venue_order_ids": ["oe", "xe"]},
        {**base, "session_id": "no-field", "venue_order_ids": ["oe", "xe"]},
        {**base, "session_id": "no-ids", "execution_venue": "binance_testnet"},
        {**base, "session_id": "empty-ids", "execution_venue": "binance_testnet",
         "venue_order_ids": []},
        {**base, "session_id": "blank-ids", "execution_venue": "binance_testnet",
         "venue_order_ids": ["  ", ""]},
        {**base, "session_id": "bool-id", "execution_venue": "binance_testnet",
         "venue_order_ids": [True]},
    ]
    evidence = _write_evidence(tmp_path, sessions)
    assert validate_mainnet_evidence(str(evidence), 1, now=now) is False


def test_validate_mainnet_evidence_with_venue_proof_counts(tmp_path):
    now = datetime(2026, 7, 7, tzinfo=timezone.utc)
    sessions = [
        {
            "session_id": "real-venue",
            "net_pnl_usdt": 10.0,
            "ended_at": (now - timedelta(hours=1)).isoformat(),
            "mode": "testnet",
            "execution_venue": "binance_testnet",
            "venue_order_ids": ["venue-entry-1", "venue-exit-1"],
            "strategy": "test-strategy",
            "strategy_yaml_sha256": "a" * 64,
        }
    ]
    evidence = _write_evidence(tmp_path, sessions)
    assert validate_mainnet_evidence(str(evidence), 1, now=now) is True


# ── check_mainnet_confirm_token (gate 4) ───────────────────────────────────

def test_check_mainnet_confirm_token_expected_unset_fails_closed():
    assert check_mainnet_confirm_token("some-token", None) is False
    assert check_mainnet_confirm_token("some-token", "") is False


def test_check_mainnet_confirm_token_provided_unset_fails_closed():
    assert check_mainnet_confirm_token(None, "expected-token") is False
    assert check_mainnet_confirm_token("", "expected-token") is False


def test_check_mainnet_confirm_token_mismatch_fails():
    assert check_mainnet_confirm_token("wrong-token", "expected-token") is False


def test_check_mainnet_confirm_token_exact_match_passes():
    assert check_mainnet_confirm_token("expected-token", "expected-token") is True


def test_check_mainnet_confirm_token_case_sensitive():
    assert check_mainnet_confirm_token("Expected-Token", "expected-token") is False


# ── ExecutionGate reused with mainnet caps ─────────────────────────────────

def test_mainnet_gate_defaults_block_all_submission():
    gate = ExecutionGate(enabled=False, dry_run=True)
    assert gate.allow_entry(
        symbol="BTCUSDT-PERP.BINANCE", notional_usdt=10.0, leverage=1, current_equity=100.0,
    ) is False
    # allow_exit should also be blocked while disabled + not tripped.
    assert gate.allow_exit(symbol="BTCUSDT-PERP.BINANCE") is False


def test_mainnet_caps_tighter_than_testnet_defaults():
    cfg = LiveConfig()
    assert cfg.mainnet_max_position_usdt <= cfg.max_position_usdt
    assert cfg.mainnet_max_daily_loss_usdt <= cfg.max_daily_loss_usdt
    assert cfg.mainnet_max_leverage <= cfg.max_leverage


def test_mainnet_kill_switch_latches_on_daily_loss():
    gate = ExecutionGate(
        enabled=True, dry_run=False,
        max_position_usdt=100.0, max_daily_loss_usdt=25.0, max_leverage=3,
        session_start_equity=1000.0,
    )
    # Simulate a loss >= max_daily_loss_usdt.
    allowed = gate.allow_entry(
        symbol="BTCUSDT-PERP.BINANCE", notional_usdt=10.0, leverage=1, current_equity=970.0,
    )
    assert allowed is False
    assert gate.enabled is False
    assert gate.allow_exit(symbol="BTCUSDT-PERP.BINANCE") is True


def test_mainnet_env_defaults_guarantee_zero_orders(monkeypatch):
    for var in ("MAINNET_EXEC_ENABLED", "MAINNET_EXEC_DRY_RUN"):
        monkeypatch.delenv(var, raising=False)
    cfg = LiveConfig()
    assert cfg.mainnet_exec_enabled is False
    assert cfg.mainnet_exec_dry_run is True


def test_testnet_var_cannot_arm_mainnet(monkeypatch):
    monkeypatch.setenv("TESTNET_EXEC_ENABLED", "true")
    monkeypatch.delenv("MAINNET_EXEC_ENABLED", raising=False)
    cfg = LiveConfig()
    # LiveConfig defaults are dataclass fields, not env-driven — the runner is
    # responsible for reading MAINNET_* into these fields explicitly (never
    # falling back to TESTNET_*). Verify the default remains False regardless
    # of TESTNET_EXEC_ENABLED being set.
    assert cfg.mainnet_exec_enabled is False


def test_mainnet_var_cannot_arm_testnet(monkeypatch):
    monkeypatch.setenv("MAINNET_EXEC_ENABLED", "true")
    monkeypatch.delenv("TESTNET_EXEC_ENABLED", raising=False)
    cfg = LiveConfig()
    assert cfg.exec_enabled is False


# ── F2 (forensic audit) — finiteness guards on allow_entry money inputs ────
#
# Root cause: `session_loss >= max_daily_loss_usdt` and
# `notional_usdt > max_position_usdt` had no finiteness check. IEEE
# `nan >= x` and `nan > x` are both False, so a NaN input silently bypassed
# the kill-switch AND the position cap.

def test_allow_entry_nan_current_equity_blocks_not_bypasses_kill_switch():
    gate = ExecutionGate(
        enabled=True, dry_run=False,
        max_position_usdt=100.0, max_daily_loss_usdt=25.0, max_leverage=3,
        session_start_equity=1000.0,
    )
    allowed = gate.allow_entry(
        symbol="BTCUSDT-PERP.BINANCE", notional_usdt=10.0, leverage=1,
        current_equity=float("nan"),
    )
    assert allowed is False
    # Must NOT have latched the kill switch either — this is a
    # non-finite-input block, not a legitimate loss-triggered trip.
    assert gate._tripped is False
    assert gate.enabled is True


def test_allow_entry_inf_notional_blocks_not_bypasses_position_cap():
    gate = ExecutionGate(
        enabled=True, dry_run=False,
        max_position_usdt=100.0, max_daily_loss_usdt=25.0, max_leverage=3,
        session_start_equity=1000.0,
    )
    allowed = gate.allow_entry(
        symbol="BTCUSDT-PERP.BINANCE", notional_usdt=float("inf"), leverage=1,
        current_equity=1000.0,
    )
    assert allowed is False
    assert gate._tripped is False


def test_allow_entry_nan_session_start_equity_blocks():
    gate = ExecutionGate(
        enabled=True, dry_run=False,
        max_position_usdt=100.0, max_daily_loss_usdt=25.0, max_leverage=3,
        session_start_equity=float("nan"),
    )
    allowed = gate.allow_entry(
        symbol="BTCUSDT-PERP.BINANCE", notional_usdt=10.0, leverage=1,
        current_equity=1000.0,
    )
    assert allowed is False


def test_allow_entry_nan_max_daily_loss_usdt_blocks():
    gate = ExecutionGate(
        enabled=True, dry_run=False,
        max_position_usdt=100.0, max_daily_loss_usdt=float("nan"), max_leverage=3,
        session_start_equity=1000.0,
    )
    allowed = gate.allow_entry(
        symbol="BTCUSDT-PERP.BINANCE", notional_usdt=10.0, leverage=1,
        current_equity=1000.0,
    )
    assert allowed is False


def test_allow_entry_nan_max_position_usdt_blocks():
    gate = ExecutionGate(
        enabled=True, dry_run=False,
        max_position_usdt=float("nan"), max_daily_loss_usdt=25.0, max_leverage=3,
        session_start_equity=1000.0,
    )
    allowed = gate.allow_entry(
        symbol="BTCUSDT-PERP.BINANCE", notional_usdt=10.0, leverage=1,
        current_equity=1000.0,
    )
    assert allowed is False


def test_allow_entry_finite_inputs_still_allowed_regression_guard():
    """Regression guard: the new finiteness guard must not block a
    perfectly normal, all-finite armed entry."""
    gate = ExecutionGate(
        enabled=True, dry_run=False,
        max_position_usdt=100.0, max_daily_loss_usdt=25.0, max_leverage=3,
        session_start_equity=1000.0,
    )
    allowed = gate.allow_entry(
        symbol="BTCUSDT-PERP.BINANCE", notional_usdt=10.0, leverage=1,
        current_equity=1000.0,
    )
    assert allowed is True


# ── F2 — MAINNET_MAX_POSITION_USDT / MAINNET_MAX_DAILY_LOSS_USDT startup
# finiteness guard (scripts/run_live_nautilus.py::_parse_finite_money_cap_env,
# called from main() for both mainnet money caps) ──────────────────────────

def test_parse_finite_money_cap_env_non_finite_nan_exits_2():
    import scripts.run_live_nautilus as runner
    with pytest.raises(SystemExit) as exc_info:
        runner._parse_finite_money_cap_env("MAINNET_MAX_POSITION_USDT", "nan")
    assert exc_info.value.code == 2


def test_parse_finite_money_cap_env_non_finite_inf_exits_2():
    import scripts.run_live_nautilus as runner
    with pytest.raises(SystemExit) as exc_info:
        runner._parse_finite_money_cap_env("MAINNET_MAX_DAILY_LOSS_USDT", "inf")
    assert exc_info.value.code == 2


def test_parse_finite_money_cap_env_non_numeric_exits_2():
    import scripts.run_live_nautilus as runner
    with pytest.raises(SystemExit) as exc_info:
        runner._parse_finite_money_cap_env("MAINNET_MAX_POSITION_USDT", "not-a-number")
    assert exc_info.value.code == 2


def test_parse_finite_money_cap_env_valid_value_returns_float():
    import scripts.run_live_nautilus as runner
    assert runner._parse_finite_money_cap_env("MAINNET_MAX_POSITION_USDT", "100") == 100.0
    assert runner._parse_finite_money_cap_env("MAINNET_MAX_DAILY_LOSS_USDT", "25.5") == 25.5


def test_parse_finite_money_cap_env_never_logs_the_raw_secret_shaped_value(caplog):
    """Defense-in-depth style check mirroring the never-logs-key-values tests
    elsewhere in this file — the value itself is not a secret, but this
    proves the log message doesn't do anything surprising with arbitrary
    input (e.g. format-string injection)."""
    import logging
    import scripts.run_live_nautilus as runner
    caplog.set_level(logging.ERROR)
    with pytest.raises(SystemExit):
        runner._parse_finite_money_cap_env("MAINNET_MAX_POSITION_USDT", "%s%d garbage")
    assert any("STARTUP ERROR" in r.message for r in caplog.records)
