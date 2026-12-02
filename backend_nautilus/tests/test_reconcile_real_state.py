"""Unit tests — `_reconcile_real_state` (WU3, paso8-real-execution-cockpit).

Mirrors the `_reconcile_paper_state` test structure: mocked real-portfolio
reads, no network, no Nautilus TradingNode construction.

JD round-1 fix F1/F2: `_reconcile_real_state` is now FAIL-CLOSED — ANY
persisted open position on the mainnet lane REFUSES TO ARM (raises
`RealReconciliationRefusedError`) rather than resuming or flat-restarting,
because the pre-run portfolio read (`_read_real_portfolio_position`, called
BEFORE `node.run()`) is not a trustworthy signal of the true venue state. Only
a genuinely clean fresh start (no persisted position, no portfolio-reported
position) is allowed to proceed automatically. This file also covers the F3
main()-slice helper `_handle_mainnet_reconciliation` (refusal → diagnostic
snapshot → sys.exit(2), node.run() never reached).
"""
from __future__ import annotations

import inspect
import json
import os
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import scripts.run_live_nautilus as runner


def _make_strategy():
    """A minimal stand-in for YAMLSignalStrategy exposing the fields/methods
    `_reconcile_real_state` and the A+C invariant check touch."""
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


# ── Case 1: fresh start — the ONLY case that proceeds automatically ────────

def test_no_persisted_no_portfolio_position_noop():
    strategy = _make_strategy()
    outcome = runner._reconcile_real_state(strategy, {"position": None, "capital": 500.0}, portfolio_position=None)
    assert outcome["outcome"] == "fresh_start"
    assert strategy._calls["flat_restart"] == [500.0]
    assert strategy._calls["resume"] == []


# ── Cases 2/3 collapsed: ANY persisted open position refuses to arm ────────

def test_persisted_open_refuses_to_arm_even_when_portfolio_matches():
    """Even if the (unreliable, pre-run) portfolio read happens to match the
    persisted position exactly, this is still a mid-trade mainnet restart
    whose true venue state cannot be verified before node.run() — must
    refuse, never silently resume."""
    strategy = _make_strategy()
    persisted = {"side": "LONG", "qty": 0.01, "avg_price": 50000.0}
    portfolio = {"side": "LONG", "qty": 0.01, "avg_price": 50000.0}
    with pytest.raises(runner.RealReconciliationRefusedError):
        runner._reconcile_real_state(
            strategy, {"position": persisted, "capital": 500.0}, portfolio_position=portfolio,
        )
    assert strategy._calls["resume"] == []
    assert strategy._calls["flat_restart"] == []


def test_persisted_open_portfolio_mismatch_refuses_to_arm():
    strategy = _make_strategy()
    persisted = {"side": "LONG", "qty": 0.01, "avg_price": 50000.0}
    portfolio = {"side": "SHORT", "qty": 0.02, "avg_price": 49000.0}
    with pytest.raises(runner.RealReconciliationRefusedError):
        runner._reconcile_real_state(
            strategy, {"position": persisted, "capital": 500.0}, portfolio_position=portfolio,
        )
    # Strategy must NOT have silently adopted either state.
    assert strategy._calls["resume"] == []
    assert strategy._calls["flat_restart"] == []


def test_persisted_open_portfolio_flat_refuses_to_arm():
    """Previously this flat-restarted (abandoning a potentially live real
    position). Now it must refuse to arm instead."""
    strategy = _make_strategy()
    persisted = {"side": "LONG", "qty": 0.01, "avg_price": 50000.0}
    with pytest.raises(runner.RealReconciliationRefusedError):
        runner._reconcile_real_state(
            strategy, {"position": persisted, "capital": 500.0}, portfolio_position=None,
        )
    assert strategy._calls["flat_restart"] == []
    assert strategy._calls["resume"] == []


# ── Case 4: anomaly (no persisted state, portfolio reports open) ──────────

def test_no_persisted_portfolio_open_anomaly_refuses_to_arm():
    strategy = _make_strategy()
    portfolio = {"side": "SHORT", "qty": 0.02, "avg_price": 49000.0}
    with pytest.raises(runner.RealReconciliationRefusedError):
        runner._reconcile_real_state(
            strategy, {"position": None, "capital": 500.0}, portfolio_position=portfolio,
        )
    assert strategy._calls["flat_restart"] == []
    assert strategy._calls["resume"] == []


# ── A+C invariant backstop ──────────────────────────────────────────────────

def test_ac_invariant_violation_raises_runtime_error_on_fresh_start():
    """If the strategy is somehow NOT flat after a fresh_start outcome (a bug
    elsewhere), the backstop must raise — never silently proceed."""
    strategy = _make_strategy()
    strategy._current_position = object()  # simulate a bug: not actually flat
    with pytest.raises(RuntimeError, match="A\\+C reconciliation invariant violated"):
        runner._reconcile_real_state(strategy, {"position": None, "capital": 500.0}, portfolio_position=None)


def test_paper_and_testnet_paths_never_call_real_reconciliation():
    """Static guard: `_reconcile_real_state` must only be invoked from the
    mainnet branch of main(), never from the paper (else:) or testnet-exec
    (`if getattr(args, "testnet_exec", ...)`) branches."""
    source = inspect.getsource(runner.main)
    # Find the mainnet elif block boundaries by locating the marker comment.
    mainnet_marker = "elif getattr(args, \"mainnet_exec\", False):"
    assert mainnet_marker in source

    testnet_block_start = source.index('if getattr(args, "testnet_exec", False):')
    mainnet_block_start = source.index(mainnet_marker)
    paper_else_start = source.index("else:", mainnet_block_start)
    # Bound the paper else-branch body to where the next top-level section
    # begins (actor/strategy registration, unconditional for all lanes) — this
    # keeps the slice scoped to the paper branch itself, not the unconditional
    # reconciliation dispatch that follows it.
    paper_block_end = source.index("Register actors and strategy with the trader", paper_else_start)

    testnet_block = source[testnet_block_start:mainnet_block_start]
    paper_block = source[paper_else_start:paper_block_end]

    assert "_reconcile_real_state(" not in testnet_block
    assert "_reconcile_real_state(" not in paper_block


# ── _handle_mainnet_reconciliation (JD round-1 fix F3) ──────────────────────


class TestHandleMainnetReconciliation:
    """main()-slice tests for the F3 fix: RealReconciliationRefusedError must
    be caught, a best-effort diagnostic snapshot persisted, and the process
    exit(2) — all BEFORE node.run() is ever reached. `_handle_mainnet_
    reconciliation` is called from main() strictly before node.run(), so
    proving it raises SystemExit(2) without touching node.run at all is
    sufficient to prove node.run() is unreachable on refusal.
    """

    def _fake_node(self):
        node = MagicMock()
        node.portfolio = None  # pre-run read: reports flat (root-cause behavior)
        return node

    def test_refusal_exits_2_writes_snapshot_and_never_touches_node_run(self, tmp_path):
        strategy = _make_strategy()
        node = self._fake_node()
        # Persisted open position → mainnet mid-trade-restart refusal.
        paper_state = {"position": {"side": "LONG", "qty": 0.01, "avg_price": 50000.0}, "capital": 500.0}
        args = SimpleNamespace(strategy="momentum_long", session_id="test-session-1")
        snapshot_file = str(tmp_path / "snapshot.json")

        with pytest.raises(SystemExit) as exc_info:
            runner._handle_mainnet_reconciliation(
                node, strategy, paper_state, "BTCUSDT-PERP.BINANCE", args, snapshot_file,
            )

        assert exc_info.value.code == 2
        node.run.assert_not_called()

        with open(snapshot_file, encoding="utf-8") as f:
            diagnostic = json.load(f)
        assert diagnostic["status"] == "reconciliation_refused"
        assert diagnostic["mode"] == "mainnet"
        assert diagnostic["strategy"] == "momentum_long"
        assert diagnostic["session_id"] == "test-session-1"
        assert "reason" in diagnostic and diagnostic["reason"]
        assert diagnostic["persisted_position"] == paper_state["position"]

    def test_anomaly_refusal_also_exits_2(self, tmp_path):
        strategy = _make_strategy()
        node = MagicMock()
        # Cache read reports a real open position for the requested instrument.
        from nautilus_trader.model.identifiers import PositionId
        from nautilus_trader.model.position import Position
        from nautilus_trader.test_kit.providers import TestInstrumentProvider
        from nautilus_trader.test_kit.stubs.events import TestEventStubs
        from nautilus_trader.test_kit.stubs.execution import TestExecStubs
        instrument = TestInstrumentProvider.btcusdt_perp_binance()
        order = TestExecStubs.market_order(instrument=instrument)
        fill = TestEventStubs.order_filled(order=order, instrument=instrument, position_id=PositionId('P-001'))
        pos = Position(instrument, fill)
        node.cache.positions_open.return_value = [pos]
        paper_state = {"position": None, "capital": 500.0}
        args = SimpleNamespace(strategy="momentum_long", session_id="test-session-2")
        snapshot_file = str(tmp_path / "snapshot.json")

        with pytest.raises(SystemExit) as exc_info:
            runner._handle_mainnet_reconciliation(
                node, strategy, paper_state, pos.instrument_id, args, snapshot_file,
            )

        assert exc_info.value.code == 2
        node.run.assert_not_called()

    def test_fresh_start_returns_normally_no_exit(self, tmp_path):
        strategy = _make_strategy()
        node = self._fake_node()
        paper_state = {"position": None, "capital": 500.0}
        args = SimpleNamespace(strategy="momentum_long", session_id="test-session-3")
        snapshot_file = str(tmp_path / "snapshot.json")

        outcome = runner._handle_mainnet_reconciliation(
            node, strategy, paper_state, "BTCUSDT-PERP.BINANCE", args, snapshot_file,
        )

        assert outcome["outcome"] == "fresh_start"
        node.run.assert_not_called()
        # No diagnostic snapshot written on the success path.
        assert not (tmp_path / "snapshot.json").exists()


# ── F1 (forensic audit) — _read_crash_recovery_state_mainnet recovery_status ──
#
# Root cause: `_read_crash_recovery_state` returns `{"position": None, ...}`
# indistinguishably for (a) a genuinely fresh session, (b) a corrupt/unreadable
# file, and (c) a snapshot overwritten by a prior `reconciliation_refused`
# diagnostic — all three used to satisfy `_reconcile_real_state`'s Case 1
# (fresh_start) and silently ARM the mainnet lane. These tests prove the new
# mainnet-only reader tells them apart, and that `_reconcile_real_state`'s
# leading guard refuses on "refused"/"ambiguous".


class TestReadCrashRecoveryStateMainnet:
    def test_clean_when_neither_file_exists(self, tmp_path):
        state_file = str(tmp_path / "state.json")
        snapshot_file = str(tmp_path / "snapshot.json")
        result = runner._read_crash_recovery_state_mainnet(state_file, snapshot_file, 500.0)
        assert result["recovery_status"] == "clean"
        assert result["position"] is None
        assert result["capital"] == 500.0

    def test_loaded_when_snapshot_parses_with_no_position(self, tmp_path):
        state_file = str(tmp_path / "state.json")
        snapshot_file = tmp_path / "snapshot.json"
        snapshot_file.write_text(
            json.dumps({"status": "running", "capital": 750.0, "position": None}),
            encoding="utf-8",
        )
        result = runner._read_crash_recovery_state_mainnet(state_file, str(snapshot_file), 500.0)
        assert result["recovery_status"] == "loaded"
        assert result["position"] is None
        assert result["capital"] == 750.0

    def test_loaded_when_snapshot_has_open_position(self, tmp_path):
        """A genuinely persisted open position — recovery_status='loaded', but
        `_reconcile_real_state` still refuses (existing Case 2/3 behavior)."""
        state_file = str(tmp_path / "state.json")
        snapshot_file = tmp_path / "snapshot.json"
        position = {"side": "LONG", "qty": 0.01, "avg_price": 50000.0}
        snapshot_file.write_text(
            json.dumps({"status": "running", "capital": 500.0, "position": position}),
            encoding="utf-8",
        )
        result = runner._read_crash_recovery_state_mainnet(state_file, str(snapshot_file), 500.0)
        assert result["recovery_status"] == "loaded"
        assert result["position"] == position

    def test_ambiguous_on_corrupt_snapshot_json(self, tmp_path):
        state_file = str(tmp_path / "state.json")
        snapshot_file = tmp_path / "snapshot.json"
        snapshot_file.write_text("{ not json", encoding="utf-8")
        result = runner._read_crash_recovery_state_mainnet(state_file, str(snapshot_file), 500.0)
        assert result["recovery_status"] == "ambiguous"
        assert result["position"] is None

    def test_ambiguous_on_corrupt_state_file_when_snapshot_absent(self, tmp_path):
        state_file = tmp_path / "state.json"
        state_file.write_text("{ not json", encoding="utf-8")
        snapshot_file = str(tmp_path / "snapshot.json")
        result = runner._read_crash_recovery_state_mainnet(str(state_file), snapshot_file, 500.0)
        assert result["recovery_status"] == "ambiguous"

    def test_refused_when_snapshot_is_reconciliation_refused_diagnostic(self, tmp_path):
        state_file = str(tmp_path / "state.json")
        snapshot_file = tmp_path / "snapshot.json"
        persisted_position = {"side": "LONG", "qty": 0.02, "avg_price": 49000.0}
        # Mirrors the exact shape `_handle_mainnet_reconciliation` now writes
        # (F1 item 3): "position" AND "persisted_position" both present.
        diagnostic = {
            "status": "reconciliation_refused",
            "mode": "mainnet",
            "reason": "mainnet mid-trade restart: refusing to arm",
            "position": persisted_position,
            "persisted_position": persisted_position,
            "capital": 500.0,
        }
        snapshot_file.write_text(json.dumps(diagnostic), encoding="utf-8")
        result = runner._read_crash_recovery_state_mainnet(state_file, str(snapshot_file), 500.0)
        assert result["recovery_status"] == "refused"
        assert result["position"] == persisted_position
        assert result["persisted_position"] == persisted_position

    def test_kill_switch_tripped_surfaced_from_gate_status(self, tmp_path):
        state_file = str(tmp_path / "state.json")
        snapshot_file = tmp_path / "snapshot.json"
        snapshot_file.write_text(
            json.dumps({
                "status": "running",
                "capital": 500.0,
                "position": None,
                "gate_status": {"enabled": False, "dry_run": False, "kill_switch_tripped": True},
            }),
            encoding="utf-8",
        )
        result = runner._read_crash_recovery_state_mainnet(state_file, str(snapshot_file), 500.0)
        assert result["recovery_status"] == "loaded"
        assert result["kill_switch_tripped"] is True

    def test_status_less_snapshot_is_ambiguous_not_loaded(self, tmp_path):
        """R2-F4 (round-2 forensic fix): a dict snapshot WITHOUT a `status`
        key (foreign/corrupt file) with no usable position must classify as
        `ambiguous` (refuse), never `loaded` (arm) — the publisher ALWAYS
        writes `status`, so a status-less snapshot is never legitimately
        produced."""
        state_file = str(tmp_path / "state.json")
        snapshot_file = tmp_path / "snapshot.json"
        snapshot_file.write_text(json.dumps({}), encoding="utf-8")
        result = runner._read_crash_recovery_state_mainnet(state_file, str(snapshot_file), 500.0)
        assert result["recovery_status"] == "ambiguous"
        assert result["position"] is None

    def test_kill_switch_not_tripped_default_false(self, tmp_path):
        state_file = str(tmp_path / "state.json")
        snapshot_file = tmp_path / "snapshot.json"
        snapshot_file.write_text(
            json.dumps({"status": "running", "capital": 500.0, "position": None}),
            encoding="utf-8",
        )
        result = runner._read_crash_recovery_state_mainnet(state_file, str(snapshot_file), 500.0)
        assert result["kill_switch_tripped"] is False


    # ── R2-F2 (round-2 forensic fix, judge A JD2-002) — sticky kill-switch
    # signal must survive the graceful-stop fall-through to the state file ──
    #
    # Root cause: when the reader sees status="offline" and position is None
    # (a normal graceful stop — write_final_snapshot writes status="offline"
    # AND gate_status.kill_switch_tripped), it falls through to the
    # state-file branch, and BOTH fall-through returns hardcoded
    # kill_switch_tripped=False instead of propagating the value already
    # computed from the offline snapshot's gate_status. Sequence: kill
    # switch trips -> graceful /stop -> restart -> tripped flag lost ->
    # fresh daily-loss budget re-seeded, defeating F4.

    def test_kill_switch_tripped_survives_offline_snapshot_fallthrough_to_state_file(self, tmp_path):
        state_file = tmp_path / "state.json"
        snapshot_file = tmp_path / "snapshot.json"
        snapshot_file.write_text(
            json.dumps({
                "status": "offline",
                "capital": 500.0,
                "position": None,
                "gate_status": {"enabled": False, "dry_run": False, "kill_switch_tripped": True},
            }),
            encoding="utf-8",
        )
        state_file.write_text(
            json.dumps({"capital": 480.0, "position": None, "strategy": "momentum_long"}),
            encoding="utf-8",
        )
        result = runner._read_crash_recovery_state_mainnet(
            str(state_file), str(snapshot_file), 500.0,
        )
        assert result["recovery_status"] == "loaded"
        assert result["kill_switch_tripped"] is True

        with pytest.raises(runner.RealReconciliationRefusedError, match="kill-switch"):
            runner._reconcile_real_state(
                _make_strategy(), result, portfolio_position=None,
            )


class TestReconcileRealStateLeadingGuards:
    """`_reconcile_real_state`'s leading guards (F1 item 2 / F4 item 1)."""

    def test_refused_recovery_status_raises_before_position_logic(self):
        strategy = _make_strategy()
        with pytest.raises(runner.RealReconciliationRefusedError):
            runner._reconcile_real_state(
                strategy,
                {"position": None, "capital": 500.0, "recovery_status": "refused"},
                portfolio_position=None,
            )
        # Never reached the Case 1 fresh_start no-op.
        assert strategy._calls["flat_restart"] == []
        assert strategy._calls["resume"] == []

    def test_ambiguous_recovery_status_raises(self):
        strategy = _make_strategy()
        with pytest.raises(runner.RealReconciliationRefusedError):
            runner._reconcile_real_state(
                strategy,
                {"position": None, "capital": 500.0, "recovery_status": "ambiguous"},
                portfolio_position=None,
            )
        assert strategy._calls["flat_restart"] == []

    def test_clean_recovery_status_proceeds_to_fresh_start(self):
        strategy = _make_strategy()
        outcome = runner._reconcile_real_state(
            strategy,
            {"position": None, "capital": 500.0, "recovery_status": "clean"},
            portfolio_position=None,
        )
        assert outcome["outcome"] == "fresh_start"

    def test_loaded_recovery_status_proceeds_normally(self):
        strategy = _make_strategy()
        outcome = runner._reconcile_real_state(
            strategy,
            {"position": None, "capital": 500.0, "recovery_status": "loaded"},
            portfolio_position=None,
        )
        assert outcome["outcome"] == "fresh_start"

    def test_missing_recovery_status_key_backward_compatible(self):
        """A plain dict without `recovery_status` (e.g. legacy caller/test)
        must proceed exactly as before — the leading guard is additive."""
        strategy = _make_strategy()
        outcome = runner._reconcile_real_state(
            strategy, {"position": None, "capital": 500.0}, portfolio_position=None,
        )
        assert outcome["outcome"] == "fresh_start"

    def test_kill_switch_tripped_refuses_to_arm(self):
        strategy = _make_strategy()
        with pytest.raises(runner.RealReconciliationRefusedError, match="kill-switch"):
            runner._reconcile_real_state(
                strategy,
                {
                    "position": None, "capital": 500.0,
                    "recovery_status": "loaded", "kill_switch_tripped": True,
                },
                portfolio_position=None,
            )
        assert strategy._calls["flat_restart"] == []

    def test_kill_switch_not_tripped_proceeds_normally(self):
        strategy = _make_strategy()
        outcome = runner._reconcile_real_state(
            strategy,
            {
                "position": None, "capital": 500.0,
                "recovery_status": "loaded", "kill_switch_tripped": False,
            },
            portfolio_position=None,
        )
        assert outcome["outcome"] == "fresh_start"


class TestMainnetRecoveryFailClosedRoundTrip:
    """The round-trip test that would have caught the original bug: write a
    `reconciliation_refused` diagnostic via `_handle_mainnet_reconciliation`'s
    own write path, read it back through the mainnet crash-recovery reader,
    then feed it to `_reconcile_real_state` — a refusal must survive a
    SECOND restart, not just be caught once."""

    def _fake_node_flat(self):
        node = MagicMock()
        node.portfolio = None
        return node

    def test_refusal_survives_a_second_restart(self, tmp_path):
        strategy = _make_strategy()
        node = self._fake_node_flat()
        persisted_position = {"side": "LONG", "qty": 0.01, "avg_price": 50000.0}
        paper_state = {"position": persisted_position, "capital": 500.0}
        args = SimpleNamespace(strategy="momentum_long", session_id="rt-session-1")
        snapshot_file = str(tmp_path / "snapshot.json")
        state_file = str(tmp_path / "state.json")

        # Restart #1: mid-trade restart refuses, writes the diagnostic.
        with pytest.raises(SystemExit) as exc_info:
            runner._handle_mainnet_reconciliation(
                node, strategy, paper_state, "BTCUSDT-PERP.BINANCE", args, snapshot_file,
            )
        assert exc_info.value.code == 2

        # Restart #2: re-read via the mainnet reader — must classify as
        # "refused" (sticky), NOT "clean"/"loaded" that would auto-arm.
        recovered = runner._read_crash_recovery_state_mainnet(state_file, snapshot_file, 500.0)
        assert recovered["recovery_status"] == "refused"

        strategy2 = _make_strategy()
        node2 = self._fake_node_flat()
        with pytest.raises(SystemExit) as exc_info2:
            runner._handle_mainnet_reconciliation(
                node2, strategy2, recovered, "BTCUSDT-PERP.BINANCE", args, snapshot_file,
            )
        assert exc_info2.value.code == 2
        node2.run.assert_not_called()
        # Never silently adopted fresh_start on the second restart.
        assert strategy2._calls["flat_restart"] == []
        assert strategy2._calls["resume"] == []

    def test_corrupt_snapshot_ambiguous_refuses(self, tmp_path):
        snapshot_file = tmp_path / "snapshot.json"
        snapshot_file.write_text("{ not json", encoding="utf-8")
        state_file = str(tmp_path / "state.json")

        recovered = runner._read_crash_recovery_state_mainnet(str(state_file), str(snapshot_file), 500.0)
        assert recovered["recovery_status"] == "ambiguous"

        strategy = _make_strategy()
        with pytest.raises(runner.RealReconciliationRefusedError):
            runner._reconcile_real_state(strategy, recovered, portfolio_position=None)

    def test_genuinely_absent_session_clean_arms(self, tmp_path):
        state_file = str(tmp_path / "state.json")
        snapshot_file = str(tmp_path / "snapshot.json")

        recovered = runner._read_crash_recovery_state_mainnet(state_file, snapshot_file, 500.0)
        assert recovered["recovery_status"] == "clean"

        strategy = _make_strategy()
        outcome = runner._reconcile_real_state(strategy, recovered, portfolio_position=None)
        assert outcome["outcome"] == "fresh_start"

    def test_snapshot_with_position_set_still_refuses(self, tmp_path):
        """Existing behavior preserved: a genuinely persisted open position
        (recovery_status='loaded', not 'refused') still refuses to arm via
        the pre-existing Case 2/3 logic."""
        state_file = str(tmp_path / "state.json")
        snapshot_file = tmp_path / "snapshot.json"
        position = {"side": "SHORT", "qty": 0.05, "avg_price": 48000.0}
        snapshot_file.write_text(
            json.dumps({"status": "running", "capital": 500.0, "position": position}),
            encoding="utf-8",
        )

        recovered = runner._read_crash_recovery_state_mainnet(state_file, str(snapshot_file), 500.0)
        assert recovered["recovery_status"] == "loaded"

        strategy = _make_strategy()
        with pytest.raises(runner.RealReconciliationRefusedError):
            runner._reconcile_real_state(strategy, recovered, portfolio_position=None)
