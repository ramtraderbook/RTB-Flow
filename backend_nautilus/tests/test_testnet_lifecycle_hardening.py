"""Unit tests — fix/live-order-lifecycle-r1 (WU-2): testnet-exec safety-posture
hardening.

Closes the gap where the --testnet-exec lane was a "poor cousin" of the
mainnet lane: naive reconcile (silently abandoned/adopted a possibly-still-
open real testnet position), non-sticky kill-switch across restarts, no
--session-id requirement, and raw (non-finite-guarded) money-cap env parsing.

Covers:
  - G1/G2: `_reconcile_testnet_state` / `_handle_testnet_reconciliation` /
    `TestnetReconciliationRefusedError` (mirrors `test_reconcile_real_state.py`'s
    structure for the mainnet sibling).
  - G7: --testnet-exec now hard-requires --session-id (mirrors mainnet F6).
  - G14: TESTNET_MAX_POSITION_USDT / TESTNET_MAX_DAILY_LOSS_USDT now parsed
    via the same finite-guarded parser mainnet uses.
  - G15: paper lane's pass-through ExecutionGate (`_build_paper_pass_through_gate`)
    never blocks a plausible paper order.

No Nautilus TradingNode construction, no network — mirrors the mocked-object
style of test_reconcile_real_state.py.
"""
from __future__ import annotations

import inspect
import json
import math
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import scripts.run_live_nautilus as runner


def _make_strategy():
    """Minimal stand-in for YAMLSignalStrategy exposing the fields/methods
    `_reconcile_testnet_state` and its A+C invariant backstop touch."""
    calls = {"flat_restart": [], "resume": []}

    strategy = SimpleNamespace(
        _pending_native_exit=None,
        _pending_native_exit_reason=None,
        _current_position=None,
        _native_open_trade=None,
        _calls=calls,
    )

    def reconcile_flat_restart(persisted_capital=None):
        calls["flat_restart"].append(persisted_capital)

    def reconcile_resume(portfolio_position):
        calls["resume"].append(portfolio_position)
        strategy._current_position = portfolio_position

    strategy.reconcile_flat_restart = reconcile_flat_restart
    strategy.reconcile_resume = reconcile_resume
    return strategy


# ── G1/G2 — _reconcile_testnet_state ────────────────────────────────────────


class TestReconcileTestnetState:
    def test_fresh_start_no_persisted_no_portfolio(self):
        strategy = _make_strategy()
        outcome = runner._reconcile_testnet_state(
            strategy, {"position": None, "capital": 500.0}, portfolio_position=None,
        )
        assert outcome["outcome"] == "fresh_start"
        assert strategy._calls["flat_restart"] == [500.0]
        assert strategy._calls["resume"] == []

    def test_g1_persisted_open_refuses_even_when_portfolio_flat(self):
        """G1: the paper lane's Case-3 policy (flat-restart) would silently
        abandon a possibly-still-OPEN real testnet position. Must refuse."""
        strategy = _make_strategy()
        persisted = {"side": "LONG", "qty": 0.01, "avg_price": 50000.0}
        with pytest.raises(runner.TestnetReconciliationRefusedError):
            runner._reconcile_testnet_state(
                strategy, {"position": persisted, "capital": 500.0}, portfolio_position=None,
            )
        assert strategy._calls["flat_restart"] == []
        assert strategy._calls["resume"] == []

    def test_g1_persisted_open_refuses_even_when_portfolio_matches(self):
        strategy = _make_strategy()
        persisted = {"side": "LONG", "qty": 0.01, "avg_price": 50000.0}
        portfolio = {"side": "LONG", "qty": 0.01, "avg_price": 50000.0}
        with pytest.raises(runner.TestnetReconciliationRefusedError):
            runner._reconcile_testnet_state(
                strategy, {"position": persisted, "capital": 500.0}, portfolio_position=portfolio,
            )
        assert strategy._calls["resume"] == []
        assert strategy._calls["flat_restart"] == []

    def test_case4_anomaly_refuses(self):
        strategy = _make_strategy()
        portfolio = {"side": "SHORT", "qty": 0.02, "avg_price": 49000.0}
        with pytest.raises(runner.TestnetReconciliationRefusedError):
            runner._reconcile_testnet_state(
                strategy, {"position": None, "capital": 500.0}, portfolio_position=portfolio,
            )
        assert strategy._calls["flat_restart"] == []
        assert strategy._calls["resume"] == []

    def test_g2_kill_switch_tripped_refuses_before_position_logic(self):
        strategy = _make_strategy()
        with pytest.raises(runner.TestnetReconciliationRefusedError, match="kill-switch"):
            runner._reconcile_testnet_state(
                strategy,
                {
                    "position": None, "capital": 500.0,
                    "recovery_status": "loaded", "kill_switch_tripped": True,
                },
                portfolio_position=None,
            )
        assert strategy._calls["flat_restart"] == []

    def test_g2_kill_switch_not_tripped_proceeds_normally(self):
        strategy = _make_strategy()
        outcome = runner._reconcile_testnet_state(
            strategy,
            {
                "position": None, "capital": 500.0,
                "recovery_status": "loaded", "kill_switch_tripped": False,
            },
            portfolio_position=None,
        )
        assert outcome["outcome"] == "fresh_start"

    def test_refused_recovery_status_raises_before_position_logic(self):
        strategy = _make_strategy()
        with pytest.raises(runner.TestnetReconciliationRefusedError):
            runner._reconcile_testnet_state(
                strategy,
                {"position": None, "capital": 500.0, "recovery_status": "refused"},
                portfolio_position=None,
            )
        assert strategy._calls["flat_restart"] == []

    def test_ambiguous_recovery_status_raises(self):
        strategy = _make_strategy()
        with pytest.raises(runner.TestnetReconciliationRefusedError):
            runner._reconcile_testnet_state(
                strategy,
                {"position": None, "capital": 500.0, "recovery_status": "ambiguous"},
                portfolio_position=None,
            )

    def test_missing_recovery_status_key_backward_compatible(self):
        strategy = _make_strategy()
        outcome = runner._reconcile_testnet_state(
            strategy, {"position": None, "capital": 500.0}, portfolio_position=None,
        )
        assert outcome["outcome"] == "fresh_start"

    def test_ac_invariant_violation_raises_runtime_error(self):
        strategy = _make_strategy()
        strategy._current_position = object()  # bug elsewhere: not actually flat
        with pytest.raises(RuntimeError, match="A\\+C reconciliation invariant violated"):
            runner._reconcile_testnet_state(
                strategy, {"position": None, "capital": 500.0}, portfolio_position=None,
            )


# ── G1/G2 — _handle_testnet_reconciliation (main()-slice, mirrors mainnet F3) ──


class TestHandleTestnetReconciliation:
    def _fake_node(self):
        node = MagicMock()
        node.portfolio = None
        return node

    def test_refusal_exits_2_writes_snapshot_never_touches_node_run(self, tmp_path):
        strategy = _make_strategy()
        node = self._fake_node()
        paper_state = {"position": {"side": "LONG", "qty": 0.01, "avg_price": 50000.0}, "capital": 500.0}
        args = SimpleNamespace(strategy="momentum_long", session_id="tn-session-1")
        snapshot_file = str(tmp_path / "snapshot.json")

        with pytest.raises(SystemExit) as exc_info:
            runner._handle_testnet_reconciliation(
                node, strategy, paper_state, "BTCUSDT-PERP.BINANCE", args, snapshot_file,
            )
        assert exc_info.value.code == 2
        node.run.assert_not_called()

        with open(snapshot_file, encoding="utf-8") as f:
            diagnostic = json.load(f)
        assert diagnostic["status"] == "reconciliation_refused"
        assert diagnostic["mode"] == "testnet"
        assert diagnostic["session_id"] == "tn-session-1"
        assert diagnostic["persisted_position"] == paper_state["position"]

    def test_fresh_start_returns_normally_no_exit(self, tmp_path):
        strategy = _make_strategy()
        node = self._fake_node()
        paper_state = {"position": None, "capital": 500.0}
        args = SimpleNamespace(strategy="momentum_long", session_id="tn-session-2")
        snapshot_file = str(tmp_path / "snapshot.json")

        outcome = runner._handle_testnet_reconciliation(
            node, strategy, paper_state, "BTCUSDT-PERP.BINANCE", args, snapshot_file,
        )
        assert outcome["outcome"] == "fresh_start"
        node.run.assert_not_called()
        assert not (tmp_path / "snapshot.json").exists()

    def test_refusal_survives_a_second_restart(self, tmp_path):
        """G2 sticky-refusal round-trip: a refusal must survive a SECOND
        restart via the shared crash-recovery reader, not just be caught once."""
        strategy = _make_strategy()
        node = self._fake_node()
        persisted_position = {"side": "SHORT", "qty": 0.02, "avg_price": 48000.0}
        paper_state = {"position": persisted_position, "capital": 500.0}
        args = SimpleNamespace(strategy="momentum_long", session_id="tn-rt-1")
        snapshot_file = str(tmp_path / "snapshot.json")
        state_file = str(tmp_path / "state.json")

        with pytest.raises(SystemExit):
            runner._handle_testnet_reconciliation(
                node, strategy, paper_state, "BTCUSDT-PERP.BINANCE", args, snapshot_file,
            )

        # Restart #2: re-read via the shared (lane-agnostic) reader.
        recovered = runner._read_crash_recovery_state_mainnet(state_file, snapshot_file, 500.0)
        assert recovered["recovery_status"] == "refused"

        strategy2 = _make_strategy()
        node2 = self._fake_node()
        with pytest.raises(SystemExit) as exc_info2:
            runner._handle_testnet_reconciliation(
                node2, strategy2, recovered, "BTCUSDT-PERP.BINANCE", args, snapshot_file,
            )
        assert exc_info2.value.code == 2
        node2.run.assert_not_called()
        assert strategy2._calls["flat_restart"] == []


def test_paper_lane_never_calls_testnet_or_real_reconciliation():
    """Static guard: paper's `else:` branch must never call
    `_reconcile_testnet_state(` or `_reconcile_real_state(` — only
    `_reconcile_paper_state(`."""
    source = inspect.getsource(runner.main)
    mainnet_marker = 'if getattr(args, "mainnet_exec", False):\n        # (F1 item 4)'
    assert mainnet_marker in source
    paper_else_start = source.index(mainnet_marker)
    paper_else_start = source.index("else:", source.index("elif getattr(args, \"testnet_exec\", False):\n        # (G2)", paper_else_start))
    paper_block_end = source.index("LiveTradeRecorder", paper_else_start)
    paper_block = source[paper_else_start:paper_block_end]
    assert "_reconcile_testnet_state(" not in paper_block
    assert "_reconcile_real_state(" not in paper_block
    assert "_reconcile_paper_state(" in paper_block


# ── G7 — --testnet-exec now hard-requires --session-id ─────────────────────


class TestG7TestnetExecRequiresSessionId:
    def test_testnet_exec_without_session_id_exits_2(self, monkeypatch, capsys):
        monkeypatch.setattr(
            sys, "argv",
            ["run_live_nautilus.py", "--strategy", "momentum_long", "--testnet-exec"],
        )
        with pytest.raises(SystemExit) as exc_info:
            runner.main()
        assert exc_info.value.code == 2
        captured = capsys.readouterr()
        assert "--testnet-exec requires --session-id" in captured.err

    def test_mainnet_exec_without_session_id_still_exits_2(self, monkeypatch, capsys):
        """Regression guard: moving the testnet guard up must not weaken/
        reorder the pre-existing mainnet F6 guard."""
        monkeypatch.setattr(
            sys, "argv",
            ["run_live_nautilus.py", "--strategy", "momentum_long", "--real"],
        )
        with pytest.raises(SystemExit) as exc_info:
            runner.main()
        assert exc_info.value.code == 2
        captured = capsys.readouterr()
        assert "--real/--mainnet-exec requires --session-id" in captured.err

    def test_testnet_exec_guard_runs_before_latency_receipt_gate(self):
        """G7 guard must be textually BEFORE the M1 latency-receipt gate call
        so a missing --session-id fails fast without touching the filesystem-
        dependent gate."""
        source = inspect.getsource(runner.main)
        g7_marker_pos = source.index("--testnet-exec requires --session-id")
        m1_gate_pos = source.index("_check_latency_receipt(")
        assert g7_marker_pos < m1_gate_pos


# ── G14 — TESTNET_MAX_*_USDT parsed via the finite-guarded parser ──────────


class TestG14TestnetMoneyCapParsing:
    def test_testnet_exec_branch_uses_parse_finite_money_cap_env(self):
        """Static guard: the testnet_exec LiveConfig block must call
        `_parse_finite_money_cap_env` for both caps, not a raw float()."""
        source = inspect.getsource(runner.main)
        testnet_block_start = source.index('if getattr(args, "testnet_exec", False):\n        from backend_nautilus.live.execution_gate import ExecutionGate, assert_testnet_safe')
        mainnet_block_start = source.index('elif getattr(args, "mainnet_exec", False):')
        testnet_block = source[testnet_block_start:mainnet_block_start]
        assert '_parse_finite_money_cap_env(\n            "TESTNET_MAX_POSITION_USDT"' in testnet_block
        assert '_parse_finite_money_cap_env(\n            "TESTNET_MAX_DAILY_LOSS_USDT"' in testnet_block
        assert 'float(os.getenv("TESTNET_MAX_POSITION_USDT"' not in testnet_block
        assert 'float(os.getenv("TESTNET_MAX_DAILY_LOSS_USDT"' not in testnet_block

    def test_parse_finite_money_cap_env_accepts_valid_testnet_value(self, monkeypatch):
        called = []
        monkeypatch.setattr(sys, "exit", lambda code: called.append(code) or (_ for _ in ()).throw(SystemExit(code)))
        result = runner._parse_finite_money_cap_env("TESTNET_MAX_POSITION_USDT", "500")
        assert result == 500.0
        assert called == []

    def test_parse_finite_money_cap_env_hard_exits_on_nan(self, monkeypatch):
        monkeypatch.setattr(sys, "exit", MagicMock(side_effect=SystemExit(2)))
        with pytest.raises(SystemExit) as exc_info:
            runner._parse_finite_money_cap_env("TESTNET_MAX_POSITION_USDT", "nan")
        assert exc_info.value.code == 2

    def test_parse_finite_money_cap_env_hard_exits_on_non_numeric(self, monkeypatch):
        monkeypatch.setattr(sys, "exit", MagicMock(side_effect=SystemExit(2)))
        with pytest.raises(SystemExit) as exc_info:
            runner._parse_finite_money_cap_env("TESTNET_MAX_DAILY_LOSS_USDT", "not-a-number")
        assert exc_info.value.code == 2


# ── G15 — paper lane pass-through ExecutionGate never blocks a plausible order ──


class TestG15PaperPassThroughGate:
    def test_build_paper_pass_through_gate_enabled_not_dry_run(self):
        gate = runner._build_paper_pass_through_gate(1000.0, 5)
        assert gate.enabled is True
        assert gate.dry_run is False

    def test_never_blocks_a_plausible_paper_entry(self):
        """The whole point of G15: `allow_entry` must reach step 9 (allow)
        for any notional a paper session with this capital/leverage could
        plausibly submit — proving the gate is truly pass-through."""
        capital, leverage = 1000.0, 5
        gate = runner._build_paper_pass_through_gate(capital, leverage)
        # A generous but plausible paper order: full capital at max leverage.
        plausible_notional = capital * leverage
        assert gate.allow_entry(
            symbol="BTCUSDT-PERP.BINANCE",
            notional_usdt=plausible_notional,
            leverage=leverage,
            current_equity=capital,
        ) is True

    def test_never_blocks_even_a_small_capital_session(self):
        """Caps are floored at a large constant — a tiny --capital must not
        produce a tiny (accidentally blocking) cap."""
        gate = runner._build_paper_pass_through_gate(50.0, 3)
        assert gate.allow_entry(
            symbol="BTCUSDT-PERP.BINANCE",
            notional_usdt=50.0 * 3,
            leverage=3,
            current_equity=50.0,
        ) is True

    def test_max_leverage_never_below_operator_leverage(self):
        gate = runner._build_paper_pass_through_gate(1000.0, 200)
        assert gate.max_leverage >= 200

    def test_allow_exit_never_blocked_absent_a_kill_switch_trip(self):
        gate = runner._build_paper_pass_through_gate(1000.0, 5)
        assert gate.allow_exit(symbol="BTCUSDT-PERP.BINANCE") is True

    def test_degenerate_inputs_fall_back_to_safe_defaults(self):
        """Non-finite/zero/negative capital or leverage must never propagate
        into ExecutionGate as non-finite/zero values (which would trip the
        finiteness guard or a leverage_exceeded/over_position_cap block)."""
        gate = runner._build_paper_pass_through_gate(float("nan"), 0)
        assert math.isfinite(gate.max_position_usdt)
        assert math.isfinite(gate.max_daily_loss_usdt)
        assert math.isfinite(gate.session_start_equity)
        assert gate.max_leverage >= 1
        assert gate.allow_entry(
            symbol="BTCUSDT-PERP.BINANCE", notional_usdt=1000.0, leverage=1,
            current_equity=1000.0,
        ) is True

    def test_paper_else_branch_injects_execution_gate(self):
        """Static guard: the paper lane's `else:` branch must inject
        `_build_paper_pass_through_gate` into `strategy_inst._config.execution_gate`."""
        source = inspect.getsource(runner.main)
        paper_marker = "# ── Paper (Sandbox) path — native by default"
        assert paper_marker in source
        paper_start = source.index(paper_marker)
        paper_end = source.index("Register actors and strategy with the trader", paper_start)
        paper_block = source[paper_start:paper_end]
        assert "_build_paper_pass_through_gate(" in paper_block
        assert "strategy_inst._config.execution_gate = exec_gate" in paper_block
