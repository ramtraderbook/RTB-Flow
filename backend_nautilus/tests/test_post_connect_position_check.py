"""Unit tests — G2 post-connect venue-position verification (RONDA 2
re-audit, fix/live-order-lifecycle-r2 — LIVE-ONLY: testnet-exec/mainnet-exec).

Closes the Case-1 fail-open in `_reconcile_real_state`/`_reconcile_testnet_state`:
those functions arm "fresh_start" whenever BOTH the persisted state and the
PRE-`node.run()` portfolio read are None — but that pre-run read is documented
as unreliable (Nautilus has not yet connected/reconciled the venue at that
call site). If the process crashed before a just-opened position was ever
snapshotted (or the snapshot was lost, or a position was opened out-of-band),
`persisted=None` while a real venue position is genuinely open; Case-1 arms
fresh and a NEW entry could stack on top of it.

`_decide_post_connect_position_check` is the pure decision function (no I/O,
no threading) — tested directly and exhaustively here. `_run_post_connect_position_check`
is the impure wrapper that performs the venue read, calls the decision
function, and (on "block") trips the `ExecutionGate` — tested with mocked I/O,
no real Nautilus TradingNode/event loop.

Also covers the `_PublisherThread._build_snapshot` scheduling gate: LIVE-ONLY
(testnet-exec/mainnet-exec), one-shot latch, never scheduled on paper.
"""
from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import scripts.run_live_nautilus as runner
from backend_nautilus.live.execution_gate import ExecutionGate


FRESH_START = {"outcome": "fresh_start", "persisted_position": None, "portfolio": "FLAT"}
RESUMED = {"outcome": "resumed", "persisted_position": {"side": "LONG", "qty": 0.01}, "portfolio": "OPEN"}
OPEN_POS = {"side": "LONG", "qty": 0.01, "avg_price": 50000.0}


# ── _decide_post_connect_position_check — pure decision function ───────────


def test_not_fresh_start_is_noop_regardless_of_venue_read():
    decision = runner._decide_post_connect_position_check(
        RESUMED, current_position=None, venue_position=OPEN_POS, read_error=False,
    )
    assert decision == {"action": "noop", "reason": "not_fresh_start"}


def test_none_reconciliation_is_noop():
    decision = runner._decide_post_connect_position_check(
        None, current_position=None, venue_position=OPEN_POS, read_error=False,
    )
    assert decision["action"] == "noop"


def test_fresh_start_position_tracked_is_noop():
    """If the strategy already tracks a position (e.g. it opened one itself
    after arming), there is nothing untracked to react to."""
    decision = runner._decide_post_connect_position_check(
        FRESH_START, current_position={"side": "LONG"}, venue_position=OPEN_POS, read_error=False,
    )
    assert decision == {"action": "noop", "reason": "position_tracked"}


def test_fresh_start_flat_venue_is_noop_confirmed_flat():
    """Case-1 was correct — the post-connect (reliable) read confirms flat."""
    decision = runner._decide_post_connect_position_check(
        FRESH_START, current_position=None, venue_position=None, read_error=False,
    )
    assert decision == {"action": "noop", "reason": "confirmed_flat"}


def test_fresh_start_read_unavailable_warns_never_blocks():
    """A read failure ALONE must never block — only a POSITIVELY CONFIRMED
    untracked open position may block."""
    decision = runner._decide_post_connect_position_check(
        FRESH_START, current_position=None, venue_position=None, read_error=True,
    )
    assert decision == {"action": "warn", "reason": "venue_read_unavailable"}


def test_fresh_start_open_untracked_position_blocks():
    """THE case this function exists to catch: fresh_start + untracked open
    venue position → block, with the venue position surfaced for the CRITICAL
    log / gate trip."""
    decision = runner._decide_post_connect_position_check(
        FRESH_START, current_position=None, venue_position=OPEN_POS, read_error=False,
    )
    assert decision["action"] == "block"
    assert decision["reason"] == "untracked_open_position"
    assert decision["venue_position"] == OPEN_POS


# ── _run_post_connect_position_check — impure wrapper (mocked I/O) ─────────


def _make_strategy(gate=None, current_position=None):
    return SimpleNamespace(
        _current_position=current_position,
        _config=SimpleNamespace(execution_gate=gate),
    )


def test_run_check_blocks_gate_on_confirmed_untracked_open_position(monkeypatch, caplog):
    gate = ExecutionGate(enabled=True, dry_run=False)
    strategy = _make_strategy(gate=gate)
    node = MagicMock()

    monkeypatch.setattr(runner, "_read_real_portfolio_position", lambda n, iid, **kw: OPEN_POS)

    with caplog.at_level(logging.CRITICAL):
        runner._run_post_connect_position_check(node, strategy, "BTCUSDT-PERP.BINANCE", FRESH_START)

    assert gate.enabled is False
    assert gate._tripped is True
    assert strategy._post_connect_position_alert["action"] == "block"
    assert any("UNTRACKED" in rec.message for rec in caplog.records)


def test_run_check_flat_venue_is_noop_gate_untouched(monkeypatch):
    gate = ExecutionGate(enabled=True, dry_run=False)
    strategy = _make_strategy(gate=gate)
    node = MagicMock()

    monkeypatch.setattr(runner, "_read_real_portfolio_position", lambda n, iid, **kw: None)

    runner._run_post_connect_position_check(node, strategy, "BTCUSDT-PERP.BINANCE", FRESH_START)

    assert gate.enabled is True
    assert gate._tripped is False
    assert strategy._post_connect_position_alert == {"action": "noop", "reason": "confirmed_flat"}


def test_run_check_read_raises_warns_gate_untouched(monkeypatch, caplog):
    gate = ExecutionGate(enabled=True, dry_run=False)
    strategy = _make_strategy(gate=gate)
    node = MagicMock()

    def _raise(n, iid):
        raise RuntimeError("venue unreachable")

    monkeypatch.setattr(runner, "_read_real_portfolio_position", _raise)

    with caplog.at_level(logging.WARNING):
        runner._run_post_connect_position_check(node, strategy, "BTCUSDT-PERP.BINANCE", FRESH_START)

    assert gate.enabled is True
    assert gate._tripped is False
    assert strategy._post_connect_position_alert["action"] == "warn"
    assert strategy._post_connect_position_alert["reason"] == "venue_read_unavailable"


def test_run_check_never_raises_when_no_gate_configured(monkeypatch, caplog):
    """No execution_gate on the strategy config: must still log CRITICAL and
    record the alert, but must not raise."""
    strategy = _make_strategy(gate=None)
    node = MagicMock()

    monkeypatch.setattr(runner, "_read_real_portfolio_position", lambda n, iid, **kw: OPEN_POS)

    with caplog.at_level(logging.CRITICAL):
        runner._run_post_connect_position_check(node, strategy, "BTCUSDT-PERP.BINANCE", FRESH_START)

    assert strategy._post_connect_position_alert["action"] == "block"
    assert any("NO" in rec.message and "execution_gate" in rec.message for rec in caplog.records)


def test_run_check_tracked_position_is_noop_gate_untouched(monkeypatch):
    gate = ExecutionGate(enabled=True, dry_run=False)
    strategy = _make_strategy(gate=gate, current_position={"side": "LONG"})
    node = MagicMock()

    monkeypatch.setattr(runner, "_read_real_portfolio_position", lambda n, iid, **kw: OPEN_POS)

    runner._run_post_connect_position_check(node, strategy, "BTCUSDT-PERP.BINANCE", FRESH_START)

    assert gate.enabled is True
    assert gate._tripped is False
    assert strategy._post_connect_position_alert == {"action": "noop", "reason": "position_tracked"}


# ── _PublisherThread scheduling gate — LIVE-ONLY, one-shot ─────────────────


def _make_publisher(args_kwargs, node, reconciliation=FRESH_START):
    base_kwargs = dict(
        strategy="test_strategy",
        session_id="s1",
        mainnet_exec=False,
        testnet_exec=False,
        testnet=False,
    )
    base_kwargs.update(args_kwargs)
    args = SimpleNamespace(**base_kwargs)
    strategy = _make_strategy(gate=ExecutionGate(enabled=True, dry_run=False))
    registry = MagicMock()
    registry.get.return_value = None
    pub = runner._PublisherThread(
        strategy=strategy,
        registry=registry,
        args=args,
        start_ts=0.0,
        initial_capital=1000.0,
        snapshot_file="unused_snapshot.json",
        snapshot_file_tmp="unused_snapshot.json.tmp",
        reconciliation=reconciliation,
        node=node,
        instrument_id="BTCUSDT-PERP.BINANCE",
    )
    return pub, strategy


def _scheduled_position_checks(loop):
    """Only the post-connect check calls, ignoring other loop callbacks."""
    return [
        call for call in loop.call_soon_threadsafe.call_args_list
        if call.args and call.args[0] is runner._run_post_connect_position_check
    ]


def test_publisher_schedules_check_once_on_real_lane_when_running():
    node = MagicMock()
    node.is_running = True
    loop = MagicMock()
    node.kernel.loop = loop

    pub, _strategy = _make_publisher({"testnet_exec": True}, node)

    pub._build_snapshot()
    assert pub._post_connect_check_scheduled is True
    scheduled = _scheduled_position_checks(loop)
    assert len(scheduled) == 1
    assert scheduled[0].args[0] is runner._run_post_connect_position_check

    # Second tick: latch prevents a second schedule call.
    pub._build_snapshot()
    assert len(_scheduled_position_checks(loop)) == 1


def test_publisher_never_schedules_on_paper_lane():
    node = MagicMock()
    node.is_running = True
    loop = MagicMock()
    node.kernel.loop = loop

    pub, _strategy = _make_publisher({}, node)  # mainnet_exec/testnet_exec both False

    pub._build_snapshot()
    assert pub._post_connect_check_scheduled is False
    assert _scheduled_position_checks(loop) == []


def test_publisher_waits_for_is_running_before_scheduling():
    node = MagicMock()
    node.is_running = False
    loop = MagicMock()
    node.kernel.loop = loop

    pub, _strategy = _make_publisher({"mainnet_exec": True}, node)

    pub._build_snapshot()
    assert pub._post_connect_check_scheduled is False
    assert _scheduled_position_checks(loop) == []

    node.is_running = True
    pub._build_snapshot()
    assert pub._post_connect_check_scheduled is True
    assert len(_scheduled_position_checks(loop)) == 1


def test_publisher_snapshot_surfaces_alert_field(monkeypatch):
    node = MagicMock()
    node.is_running = True
    loop = MagicMock()
    node.kernel.loop = loop

    pub, strategy = _make_publisher({"testnet_exec": True}, node)
    strategy._post_connect_position_alert = {"action": "block", "reason": "untracked_open_position"}

    snapshot = pub._build_snapshot()
    assert snapshot["post_connect_position_alert"] == {
        "action": "block", "reason": "untracked_open_position",
    }
