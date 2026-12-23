"""Regression tests for the exec/exit/fill-fidelity fixes (fix/exec-fills-r4).

One test (or small cluster) per confirmed Judgment-Day finding:

  A1 — TradeSimulator: capital wiped to 0 must NOT open a phantom 0-notional trade,
       and the pnl_pct division must not raise ZeroDivisionError (compat lane).
  A2 — strategy validator rejects a dead `tp1_close_pct: 0` (and out-of-range) at
       load; a valid 50 (partial) and 100 (terminal) still load (canonical, all lanes).
  B1 — reconcile_resume seeds the native trade state so a post-resume partial exit
       has a quantity basis (canonical native, gated path).
  C2 — compat bar poll defers price-INDEPENDENT condition exits to seg_close so a
       time/state exit does not book at the bar extreme (compat lane bias).

  (C1 — the native-bracket trailing "adverse intrabar extreme" breach + SL-capping
   mechanism — was REVERTED (JD R4): the cap generated same-bar-re-entry ledger
   races. Its tests were removed with it. See _recompute_bracket_trailing in
   backend_nautilus/signals/yaml_signal_strategy.py and the deferral note in
   docs/ADR/ADR-0009-native-intrabar-bracket-exits.md.)

Run via .venv-nautilus:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
        -m pytest backend_nautilus/tests/test_exec_fills_r4.py -q
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.simulator import TradeSimulator
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.context_state import ContextState
from backend_nautilus.signals.exit_manager import (
    ExitConfig,
    ExitManager,
    ExitSignal,
    OpenPosition,
)
from backend_nautilus.signals.strategy_loader import parse_strategy_dict
from backend_nautilus.signals.strategy_validator import (
    StrategyValidationError,
    validate_and_normalize_strategy,
)
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)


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


# ── A1 — capital wiped to 0 → no phantom trade, no ZeroDivisionError ─────────

def test_a1_zero_capital_skips_entry_no_phantom_trade():
    cfg = _zero_cost_config()
    sim = TradeSimulator(cfg)
    # Simulate a full wipe: capital floored to 0.
    sim.capital = 0.0
    n_before = len(sim.trade_history)

    result = sim.on_signal(_signal_stub("LONG", 100.0), 100.0, 0.0)

    assert result is None, "0-capital entry must be skipped (no trade returned)"
    assert sim.position_open is False, "no position may be opened with 0 capital"
    assert sim.current_trade is None
    assert len(sim.trade_history) == n_before, "no phantom trade may be recorded"


def test_a1_run_completes_after_wipe_then_new_signal():
    """A losing trade wipes capital to 0; a subsequent signal must not crash."""
    cfg = _zero_cost_config()
    cfg.leverage = 10  # leveraged so a big adverse move can overshoot capital
    sim = TradeSimulator(cfg)

    # Open a LONG then close it at a catastrophic loss that floors capital at 0.
    sim.on_signal(_signal_stub("LONG", 100.0), 100.0, 0.0)
    assert sim.position_open
    # -20% at 10x = -200% of capital → equity floored to 0 by _update_equity.
    sim._close_position(80.0, 1_000.0, "stop_loss")
    assert sim.capital == 0.0  # floored by _update_equity

    # New signal after the wipe: must be skipped cleanly, no ZeroDivisionError.
    result = sim.on_signal(_signal_stub("LONG", 100.0), 100.0, 2_000.0)
    assert result is None
    assert sim.position_open is False


def test_a1_pnl_pct_guard_when_capital_at_entry_zero():
    """Direct guard: a close with capital_at_entry == 0 yields pnl_pct 0.0, no raise."""
    cfg = _zero_cost_config()
    sim = TradeSimulator(cfg)
    sim.on_signal(_signal_stub("LONG", 100.0), 100.0, 0.0)
    trade = sim.current_trade
    assert trade is not None
    # Force the degenerate baseline the guard protects against.
    trade.capital_at_entry = 0.0
    closed = sim._close_position(110.0, 1_000.0, "take_profit_2")
    assert closed.pnl_pct == 0.0  # guarded, not a ZeroDivisionError


# ── A2 — reject dead tp1_close_pct: 0 at the canonical validator ─────────────

def _strategy_dict(tp1_close_pct=None):
    d = {
        "name": "a2_strat",
        "direction": "LONG",
        "required_conditions": [
            {
                "module": "general",
                "indicator": "ohlcv_close",
                "operator": ">",
                "value": 1.0,
                "description": "d",
            }
        ],
        "stop_loss": {"type": "fixed_pct", "value": 0.5},
        "exit_config": {"context_invalidation": True},
    }
    if tp1_close_pct is not None:
        d["exit_config"]["tp1_close_pct"] = tp1_close_pct
    return d


def _load(d):
    parsed = parse_strategy_dict(d, source="a2_strat")
    return validate_and_normalize_strategy(parsed, d, source="a2_strat")


def test_a2_tp1_close_pct_zero_rejected():
    with pytest.raises(StrategyValidationError, match="tp1_close_pct"):
        _load(_strategy_dict(tp1_close_pct=0))


def test_a2_tp1_close_pct_negative_rejected():
    with pytest.raises(StrategyValidationError, match="tp1_close_pct"):
        _load(_strategy_dict(tp1_close_pct=-10))


def test_a2_tp1_close_pct_over_100_rejected():
    with pytest.raises(StrategyValidationError, match="tp1_close_pct"):
        _load(_strategy_dict(tp1_close_pct=150))


def test_a2_tp1_close_pct_just_over_100_rejected():
    """Boundary: 100.0001 must be rejected — pins the strict `> 100` comparator
    (100 exactly is a valid terminal TP1; anything above cannot close >100%)."""
    with pytest.raises(StrategyValidationError, match="tp1_close_pct"):
        _load(_strategy_dict(tp1_close_pct=100.0001))


def test_a2_tp1_close_pct_partial_and_terminal_load():
    # A partial (50) and a terminal full-qty TP1 (100) are both valid.
    assert _load(_strategy_dict(tp1_close_pct=50)) is not None
    assert _load(_strategy_dict(tp1_close_pct=100)) is not None
    # Absent → loader default (50) → valid.
    assert _load(_strategy_dict(tp1_close_pct=None)) is not None


# ── B1 — reconcile_resume seeds native trade state (quantity basis) ──────────

def _resume_strategy():
    d = {
        "name": "resume_strat",
        "direction": "LONG",
        "required_conditions": [
            {
                "module": "general",
                "indicator": "ohlcv_close",
                "operator": ">",
                "value": 1.0,
                "description": "d",
            }
        ],
        "stop_loss": {"type": "fixed_pct", "value": 0.5},
        "allowed_market_modes": ["RANGE"],
        "exit_config": {"context_invalidation": True, "max_hold_seconds": 0},
    }
    loaded = _load(d)
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._strategies = {loaded.name: loaded}
    strat._current_position = None
    strat._pending_native_exit = None
    strat._pending_native_exit_reason = None
    strat.native_order_events = []
    return strat


def _resume_payload():
    return {
        "strategy_name": "resume_strat",
        "side": "LONG",
        "entry_price": 100_000.0,
        "entry_time_ms": 1_700_000_000_000.0,
        "initial_sl": 90_000.0,
        "current_sl": 90_000.0,
        "tp1_price": 200_000.0,
        "tp2_price": None,
        "position_size_pct": 100.0,
    }


def test_b1_resume_with_quantity_seeds_qty_basis():
    strat = _resume_strategy()
    payload = _resume_payload()
    payload["quantity"] = 0.05  # base-asset (BTC) qty from a real portfolio read

    strat.reconcile_resume(payload)

    assert strat._native_open_trade is not None, "native trade must be seeded"
    # This is the exact basis a post-resume partial TP1 reads; before the fix it
    # returned 0.0 → CRITICAL + no reduce-only order.
    assert strat._native_open_trade_quantity() == pytest.approx(0.05)
    assert strat._current_position is not None


def test_b1_resume_without_quantity_pins_fail_closed():
    """No base-asset qty in payload → seeded trade but entry_quantity unset → the
    quantity basis stays 0.0 (fail-closed by design; documented limitation)."""
    strat = _resume_strategy()
    strat.reconcile_resume(_resume_payload())  # no quantity key

    assert strat._native_open_trade is not None  # identity seeded (full-close ledger)
    assert "entry_quantity" not in strat._native_open_trade
    assert strat._native_open_trade_quantity() == 0.0


# ── C2 — compat condition exits book at seg_close, not the bar extreme ───────

def _compat_short_maxhold_strategy():
    cfg = _zero_cost_config()
    sim = TradeSimulator(cfg)
    sim.on_signal(_signal_stub("SHORT", 100.0), 100.0, 0.0)
    assert sim.position_open

    exit_cfg = ExitConfig(
        trailing_enabled=False,
        exit_on_context_invalidation=False,
        max_hold_seconds=60,   # due at now_ms >= 60_000
        exit_on_exhaustion=False,
    )
    pos = OpenPosition(
        strategy_name="test_strategy",
        direction="SHORT",
        entry_price=100.0,
        entry_time_ms=0.0,
        initial_sl=110.0,   # above (SHORT SL) — not hit in this bar
        current_sl=110.0,
        tp1_price=90.0,     # below — not reached in this bar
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
    return strat, sim


_NOW_DUE = 100_000.0  # 100s > 60s max_hold


def test_c2_maxhold_defers_to_seg_close_no_bias():
    strat, sim = _compat_short_maxhold_strategy()
    # seg_low pass (skip conditions): a due max_hold must NOT fire at the bar LOW.
    closed = strat._check_exit_at_price(95.0, _NOW_DUE, skip_condition_exits=True)
    assert closed is False
    assert strat._current_position is not None
    # seg_close pass (conditions on): max_hold fires at seg_close, not seg_low.
    closed = strat._check_exit_at_price(98.0, _NOW_DUE, skip_condition_exits=False)
    assert closed is True
    trade = sim.trade_history[-1]
    assert trade.exit_reason == "max_hold_time"
    assert trade.exit_price == pytest.approx(98.0)  # seg_close, NOT the low (95)


def test_c2_control_without_skip_books_at_bar_low():
    """Demonstrates the bias the fix removes: without the skip, the seg_low pass
    books the time exit at the bar LOW (favorable for a SHORT)."""
    strat, sim = _compat_short_maxhold_strategy()
    closed = strat._check_exit_at_price(95.0, _NOW_DUE, skip_condition_exits=False)
    assert closed is True
    trade = sim.trade_history[-1]
    assert trade.exit_reason == "max_hold_time"
    assert trade.exit_price == pytest.approx(95.0)  # the biased bar-low booking


# ── B1 — a resumed trade's computed duration is sane (ns units) ───────────────

def test_b1_resumed_trade_duration_is_sane_seconds():
    """reconcile_resume seeds entry_time in NANOSECONDS (like every other row) so
    native_trades_for_metrics computes a sane duration. Before the ms/ns fix the
    entry_time was 1e6x too small → duration ~decades."""
    strat = _resume_strategy()
    payload = _resume_payload()  # entry_time_ms = 1_700_000_000_000 ms
    payload["quantity"] = 0.05
    strat.reconcile_resume(payload)

    # entry_time must be the payload ms converted to ns.
    assert strat._native_open_trade["entry_time"] == pytest.approx(1_700_000_000_000 * 1_000_000)

    # Close it 5 minutes (300 s) later in ns and export metrics.
    entry_ns = 1_700_000_000_000 * 1_000_000
    exit_ns = entry_ns + 300 * 1_000_000_000
    strat._native_open_trade["exit_time"] = exit_ns
    strat._native_open_trade["status"] = "CLOSED"
    # __new__ harness has no ledger-bound history list; point it at the resumed row
    # (native_trades_for_metrics iterates native_trade_history).
    strat.native_trade_history = [strat._native_open_trade]
    exported = strat.native_trades_for_metrics()
    dur = exported[-1]["duration_seconds"]
    assert dur == pytest.approx(300.0)  # sane seconds, not decades


# ── A1 (strategy level) — compat entry-skip releases the position lock ────────

def test_a1_strategy_releases_lock_when_compat_refuses_entry():
    """FIX A1 at the strategy level (R3-001): drives the REAL ``_evaluate`` compat
    entry branch (yaml_signal_strategy.py:1010-1022). When the compat simulator
    refuses a wiped-capital entry (``on_signal`` → None) the strategy must CLEAR
    ``_current_position`` so the re-entry gate does not wedge on a phantom position
    with no backing trade. A regression that drops the set-then-clear leaves
    ``_current_position`` non-None → FAILS here.
    """
    from backend_nautilus.signals.models import SignalType

    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    sim = TradeSimulator(_zero_cost_config())
    sim.capital = 0.0  # wiped → on_signal will refuse the entry
    strat._sim = sim
    strat._current_position = None
    strat._pending_native_exit = None
    strat._get_current_price = lambda: 100.0
    strat._context = SimpleNamespace(is_valid=lambda t: True, is_stale=lambda t: False)
    strat.signals = []
    strat._last_signal_time = {}
    strat._daily_count = {}
    strat._check_cooldown = lambda *a, **k: True
    strat._check_daily_limit = lambda *a, **k: True
    strat._load_exit_config = lambda s: ExitConfig()

    entry_sig = _signal_stub("LONG", 100.0)
    entry_sig.type = SignalType.LONG  # real enum so the LONG/SHORT branch executes
    strat._create_signal = lambda *a, **k: entry_sig

    strategy_obj = SimpleNamespace(
        enabled=True, cooldown_seconds=0, max_daily_trades=0,
        stop_loss=SimpleNamespace(type="fixed_pct"), allowed_market_modes=None,
    )
    strat._strategies = {"s": strategy_obj}
    strat._trigger_evaluator = SimpleNamespace(
        evaluate_strategy=lambda *a, **k: SimpleNamespace(signal="LONG", stop_loss_price=95.0)
    )

    with patch.object(OpenPosition, "from_signal", return_value="phantom-position"):
        strat._evaluate(1_000.0)

    # The compat entry was refused (0 capital) → the lock the branch set must be
    # released, not left dangling.
    assert sim.position_open is False
    assert strat._current_position is None
