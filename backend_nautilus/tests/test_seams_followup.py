"""Regression tests for the PR #209-#212 seams follow-up fixes.

  A  — Cribado CACHE lane defers price-INDEPENDENT condition exits to seg_close
       (extends #212's C2 compat debias to the sibling cache evaluator).
  B1 — a REFUSED native entry resets _open_native_position_id (TENTATIVE sentinel
       must not survive a refused entry).
  C  — additive per-leg ROE field pnl_pct_per_leg (display-only); pnl_pct unchanged.

Run via .venv-nautilus:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
        -m pytest backend_nautilus/tests/test_seams_followup.py -q
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.nautilus_cache_evaluator import StrategyContext, _feed_snapshot
from backend_nautilus.backtest.simulator import TradeSimulator
from backend_nautilus.signals.context_state import ContextState
from backend_nautilus.signals.exit_manager import ExitConfig, ExitManager, OpenPosition
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy


# ── shared helpers ──────────────────────────────────────────────────────────

def _zero_cost_config() -> BacktestConfig:
    cfg = BacktestConfig(strategy_file="test")
    cfg.initial_capital = 1000.0
    cfg.leverage = 1
    cfg.slippage_pct = 0.0
    cfg.taker_fee = 0.0
    cfg.maker_fee = 0.0
    cfg.verbose = False
    return cfg


def _signal_stub(direction: str, price: float):
    sig = MagicMock()
    sig.type.value = direction
    sig.strategy_name = "test_strategy"
    sig.convergence_score = 3
    sig.market_mode = "RANGE"
    sig.position_size_pct = 100.0
    sig.sizing_mode = "convergence"
    sig.entry_price = price
    sig.price = price
    sig.timestamp = 0.0
    return sig


class _DictRegistry:
    """Minimal dict-backed registry with the get/set surface _feed_snapshot uses."""

    def __init__(self):
        self._d: dict = {}

    def set(self, key, value):
        self._d[key] = value

    def get(self, key, default=None):
        return self._d.get(key, default)


# ── A — Cribado cache lane defers condition exits to seg_close (no bias) ──────

_NOW_DUE = 100_000.0  # 100s > 60s max_hold


def _cache_short_maxhold_ctx():
    """Build a StrategyContext whose SHORT position has a DUE max_hold, mirroring
    the compat control setup (test_exec_fills_r4._compat_short_maxhold_strategy)."""
    cfg = _zero_cost_config()
    sim = TradeSimulator(cfg)
    sim.on_signal(_signal_stub("SHORT", 100.0), 100.0, 0.0)
    assert sim.position_open

    exit_cfg = ExitConfig(
        trailing_enabled=False,
        exit_on_context_invalidation=False,
        max_hold_seconds=60,     # due at ts >= 60_000
        exit_on_exhaustion=False,
    )
    pos = OpenPosition(
        strategy_name="test_strategy",
        direction="SHORT",
        entry_price=100.0,
        entry_time_ms=0.0,
        initial_sl=110.0,        # above entry (SHORT SL) — not hit this bar
        current_sl=110.0,
        tp1_price=90.0,          # below the bar low (95) — not reached this bar
        position_size_pct=100.0,
        exit_config=exit_cfg,
    )
    pos.highest_price = 100.0
    pos.lowest_price = 100.0

    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._sim = sim
    strat._current_position = pos
    strat._exit_manager = ExitManager(registry=MagicMock())
    strat._context = ContextState()
    strat._config = SimpleNamespace(live_mode=False)
    strat._pending_native_exit = None
    strat._pending_native_exit_reason = None
    strat._eval_exit_conditions = lambda *a, **k: None
    # Neutralize the parts of _feed_snapshot unrelated to the exit sweep.
    strat._maybe_daily_reset = lambda ts: None
    strat._evaluate = lambda ts: None
    strat._last_eval_ms = 0.0

    ctx = StrategyContext(registry=_DictRegistry(), bridge=MagicMock(), strategy=strat)
    return ctx, sim


def test_a_cache_lane_defers_condition_exit_to_seg_close():
    """A due max_hold on a SHORT bar with low(95) < close(98) must book at
    seg_close (98), NOT the favorable bar low (95). This is the #212 C2 debias
    extended to the Cribado cache lane."""
    ctx, sim = _cache_short_maxhold_ctx()
    # seg_low=95, seg_high=100, seg_close=98 → seg_low<seg_close (SHORT-favorable low).
    values = {
        "ohlcv_close": 98.0,
        "ohlcv_5m_close": 98.0,
        "ohlcv_5m_high": 100.0,
        "ohlcv_5m_low": 95.0,
    }
    _feed_snapshot(ctx, values, int(_NOW_DUE))

    assert ctx.strategy._current_position is None, "max_hold must have closed the position"
    trade = sim.trade_history[-1]
    assert trade.exit_reason == "max_hold_time"
    assert trade.exit_price == pytest.approx(98.0), (
        "condition exit must book at seg_close (98), not the bar low (95) — matches compat lane"
    )


def test_a_cache_lane_price_dependent_exit_still_fires_every_pass():
    """Price-DEPENDENT exits (SL/TP) are unaffected: a SHORT TP reached at the bar
    low must still fill within the bar (not deferred)."""
    ctx, sim = _cache_short_maxhold_ctx()
    # TP1 at 90; make the bar low reach it. No max_hold due yet (ts < 60_000).
    ctx.strategy._current_position.tp1_price = 96.0  # reached by seg_low=95
    values = {
        "ohlcv_close": 98.0,
        "ohlcv_5m_close": 98.0,
        "ohlcv_5m_high": 100.0,
        "ohlcv_5m_low": 95.0,
    }
    _feed_snapshot(ctx, values, 10_000)  # ts < max_hold (60_000) → no condition exit
    # A take-profit fired from the price sweep (reason is a TP, not a condition exit).
    trade = sim.trade_history[-1]
    assert trade.exit_reason in ("take_profit_1", "take_profit_2"), (
        f"price-dependent TP must still fire on the sweep, got {trade.exit_reason!r}"
    )


# ── B1 — refused native entry resets the TENTATIVE position-id sentinel ───────

def test_b1_rollback_resets_open_native_position_id():
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._current_position = "phantom"
    strat._pending_native_entry = {"x": 1}
    strat._open_native_position_id = YAMLSignalStrategy._TENTATIVE_POSITION_ID
    strat._bracket_sl_id = "sl"
    strat._bracket_tp1_id = "tp1"
    strat._bracket_tp2_id = "tp2"

    strat._rollback_tentative_native_entry()

    assert strat._current_position is None
    assert strat._open_native_position_id is None, (
        "TENTATIVE must not survive a rolled-back entry"
    )


def test_b1_non_positive_qty_refuse_resets_open_native_position_id():
    """Drive the REAL qty<=0 refuse path in _submit_native_entry after TENTATIVE is
    armed → _open_native_position_id must be back to None."""
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._current_position = "phantom"
    strat._open_native_position_id = YAMLSignalStrategy._TENTATIVE_POSITION_ID
    strat._native_current_equity = 0.0
    # This __new__ harness skips __init__, so set _config the way the real
    # constructor (line 196) and the sibling helper _native_strat_for_submit do —
    # the qty<=0 refuse branch logs `self._config.backtest_config` leverage.
    # backtest_config=None exercises the getattr(..., None) fallback (no crash).
    strat._config = SimpleNamespace(execution_gate=None, backtest_config=None)
    # Non-positive quantity → the entry is refused.
    strat._native_entry_quantity = lambda sig, price: 0.0

    sig = _signal_stub("LONG", 100.0)
    ok = strat._submit_native_entry(sig, 100.0, 0.0)

    assert ok is False
    assert strat._current_position is None
    assert strat._open_native_position_id is None, (
        "TENTATIVE must not survive a refused (qty<=0) entry"
    )


# ── B1 (coverage) — drive the two previously-untested refuse reset sites ──────


class _RefusingGate:
    """Minimal ExecutionGate stub: refuses every entry."""

    def allow_entry(self, **kwargs) -> bool:  # noqa: D401 - stub
        return False


def _native_strat_for_submit(*, gate=None, qty: float = 1.0) -> YAMLSignalStrategy:
    """Build a kernel-free strategy able to drive _submit_native_entry up to the
    refuse branches. The TENTATIVE arm (done by _evaluate at the call site) is set
    by the caller just before invoking _submit_native_entry, mirroring production."""
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._current_position = "phantom"
    strat._native_current_equity = 1000.0
    strat._native_entry_quantity = lambda sig, price: qty
    # _config.execution_gate is read via getattr(..., "execution_gate", None);
    # backtest_config None → the leverage lookup uses its built-in fallback.
    strat._config = SimpleNamespace(execution_gate=gate, backtest_config=None)
    return strat


def test_b1_execution_gate_refuse_resets_open_native_position_id():
    """Drive the ExecutionGate-refusal reset site: TENTATIVE armed, positive qty,
    but the gate refuses → _open_native_position_id must be back to None."""
    strat = _native_strat_for_submit(gate=_RefusingGate(), qty=1.0)
    strat._open_native_position_id = strat._TENTATIVE_POSITION_ID  # armed by _evaluate

    ok = strat._submit_native_entry(_signal_stub("LONG", 100.0), 100.0, 0.0)

    assert ok is False
    assert strat._current_position is None
    assert strat._open_native_position_id is None, (
        "TENTATIVE must not survive an ExecutionGate-refused entry"
    )


def test_b1_rounded_qty_zero_refuse_resets_open_native_position_id():
    """Drive the rounded-qty-zero reset site: a tiny positive qty that survives the
    qty<=0 check but rounds to '0.000' at instrument precision → refuse → reset."""
    # 0.0004 > 0 (passes the first guard) but f"{0.0004:.3f}" == "0.000" → refuse.
    strat = _native_strat_for_submit(gate=None, qty=0.0004)
    strat._open_native_position_id = strat._TENTATIVE_POSITION_ID

    ok = strat._submit_native_entry(_signal_stub("LONG", 100.0), 100.0, 0.0)

    assert ok is False
    assert strat._current_position is None
    assert strat._open_native_position_id is None, (
        "TENTATIVE must not survive a rounded-qty-zero refused entry"
    )


def test_b1_refused_entry_unwedges_close_tracking_contract():
    """CONTRACT (the actual bug B1 fixes): after a refused native entry the position
    tracking must be UN-WEDGED — a future genuine close/new-position must not be
    permanently blocked by a stuck TENTATIVE sentinel.

    The assertions target _close_applies_to_tracked_position (the decision the bug
    corrupted), not just the private field, so a future edit that reset to some
    other non-None placeholder would still fail here."""
    strat = _native_strat_for_submit(gate=_RefusingGate(), qty=1.0)

    # ── 1. Arm TENTATIVE as _evaluate does. During the tentative window NO async
    #        close applies (C1 protection for the pending entry).
    strat._open_native_position_id = strat._TENTATIVE_POSITION_ID
    assert strat._close_applies_to_tracked_position("pid_prev") is False

    # ── 2. Refuse the entry.
    assert strat._submit_native_entry(_signal_stub("LONG", 100.0), 100.0, 0.0) is False

    # ── 3. Un-wedged: nothing tracked → a future close is a harmless no-op (True).
    #        Pre-B1 the sentinel lingered → this returned False FOREVER.
    assert strat._open_native_position_id is None
    assert strat._close_applies_to_tracked_position("pid_new") is True, (
        "a refused entry must not permanently block future closes"
    )

    # ── 4. Same-bar RE-ENTRY re-arms TENTATIVE → C1 protection restored for the new
    #        entry (stale async close blocked again).
    strat._open_native_position_id = strat._TENTATIVE_POSITION_ID
    assert strat._close_applies_to_tracked_position("pid_new") is False, (
        "re-armed TENTATIVE must block stale async closes again (C1 restored)"
    )

    # ── 5. on_position_opened confirms the real id → the new position's own close
    #        applies, and an unrelated pid does NOT clear it (correctly scoped).
    strat._open_native_position_id = "pid_confirmed"
    assert strat._close_applies_to_tracked_position("pid_confirmed") is True
    assert strat._close_applies_to_tracked_position("pid_other") is False, (
        "a confirmed position's close must be scoped to its own id"
    )


def test_b1_r1_002_stale_close_after_refuse_is_harmless():
    """R1-002 live-interleave lock: arm TENTATIVE, refuse (reset to None), then a
    stale/delayed PositionClosed for a PRIOR real position (already closed, no live
    trade) must resolve as a harmless no-op — no PnL row written, clean cleanup."""
    strat = _native_strat_for_submit(gate=_RefusingGate(), qty=1.0)

    # Prior real position already fully closed → no live open/pending-close trade.
    strat._native_open_trade = None
    strat._native_ledger_trade_pending_close = None
    strat._native_ledger = MagicMock()
    strat._pending_native_exit = None
    strat._pending_native_exit_reason = None
    strat._native_exit_rejection_count = 0
    strat._native_bracket_exits = False
    strat._native_event_dict = lambda ev, kind: {
        "position_id": "pid_prior", "realized_pnl": 0.0,
    }

    # Arm + refuse the NEW entry → tracked reset to None.
    strat._open_native_position_id = strat._TENTATIVE_POSITION_ID
    assert strat._submit_native_entry(_signal_stub("LONG", 100.0), 100.0, 0.0) is False
    assert strat._open_native_position_id is None

    # Deliver the stale close. Nothing tracked + no matching live trade → harmless.
    strat._current_position = "harmless_to_clear"
    strat.on_position_closed(object())  # must not raise

    # No ledger PnL row written (the close matched no live trade → no corruption).
    strat._native_ledger.record_trade.assert_not_called()
    # Clean state: the harmless clear ran, no live trade resurrected.
    assert strat._current_position is None
    assert strat._native_open_trade is None


# ── C — additive per-leg ROE field; pnl_pct unchanged ────────────────────────

def _leveraged_config() -> BacktestConfig:
    cfg = _zero_cost_config()
    cfg.leverage = 5  # notional = 5 * capital so ROE magnitudes are visible
    return cfg


def test_c_partial_close_per_leg_roe_and_pnl_pct_unchanged():
    """On a partial close, pnl_pct_per_leg is the leg ROE (higher magnitude than
    pnl_pct, which stays % of ORIGINAL capital)."""
    cfg = _leveraged_config()
    sim = TradeSimulator(cfg)
    sim.on_signal(_signal_stub("LONG", 100.0), 100.0, 0.0)
    trade = sim.current_trade
    assert trade is not None
    capital_at_entry = trade.capital_at_entry
    full_notional = trade.position_size_usdt

    # Close 50% at +10% price move.
    partial = sim._partial_close(110.0, 1_000.0, "take_profit_1", close_pct=50.0)

    assert partial.is_partial is True
    # pnl_pct: dollar pnl / ORIGINAL capital (unchanged legacy semantics).
    expected_pnl_pct = partial.pnl_net / capital_at_entry * 100
    assert partial.pnl_pct == pytest.approx(expected_pnl_pct)

    # pnl_pct_per_leg: dollar pnl / leg capital (= capital * leg_notional/full_notional).
    leg_capital = capital_at_entry * (partial.position_size_usdt / full_notional)
    expected_per_leg = partial.pnl_net / leg_capital * 100
    assert partial.pnl_pct_per_leg == pytest.approx(expected_per_leg)

    # A partial (half notional) → per-leg ROE is ~2x the whole-capital pnl_pct.
    assert abs(partial.pnl_pct_per_leg) > abs(partial.pnl_pct)


def test_c_full_close_per_leg_equals_pnl_pct():
    """On a full close (no prior partial), leg_capital == capital_at_entry so
    pnl_pct_per_leg == pnl_pct exactly."""
    cfg = _leveraged_config()
    sim = TradeSimulator(cfg)
    sim.on_signal(_signal_stub("LONG", 100.0), 100.0, 0.0)
    closed = sim._close_position(110.0, 1_000.0, "take_profit_2")

    assert closed.is_partial is False
    assert closed.pnl_pct_per_leg == pytest.approx(closed.pnl_pct)


def test_c_per_leg_guard_zero_capital():
    """capital_at_entry == 0 → pnl_pct_per_leg is 0.0 (guarded, no ZeroDivisionError)."""
    cfg = _zero_cost_config()
    sim = TradeSimulator(cfg)
    sim.on_signal(_signal_stub("LONG", 100.0), 100.0, 0.0)
    trade = sim.current_trade
    assert trade is not None
    trade.capital_at_entry = 0.0
    closed = sim._close_position(110.0, 1_000.0, "take_profit_2")
    assert closed.pnl_pct_per_leg == 0.0


def test_c_default_field_is_zero():
    """The additive field defaults to 0.0 so no existing constructor/snapshot breaks."""
    from backend_nautilus.backtest.simulator import SimulatedTrade

    t = SimulatedTrade(
        id=1, strategy_name="s", direction="LONG",
        entry_time=0.0, entry_price=100.0, entry_price_raw=100.0, entry_fee=0.0,
    )
    assert t.pnl_pct_per_leg == 0.0
    assert t.to_dict()["pnl_pct_per_leg"] == 0.0
