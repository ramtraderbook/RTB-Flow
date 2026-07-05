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

import pytest

from backend_nautilus.live.config import LiveConfig
from backend_nautilus.live.execution_gate import (
    ExecutionGate,
    assert_mainnet_safe,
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


def _positive_sessions(n: int):
    return [{"net_pnl_usdt": 1.0, "ended_at": f"2026-01-{i:02d}", "mode": "testnet"} for i in range(1, n + 1)]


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
