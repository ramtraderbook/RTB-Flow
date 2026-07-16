"""G6 — direct regression locks for the 8 merged JD PROMPT B fixes (commit
49b4c8d: `merge: jd-promptb-liq-stale-state`).

Scope: F1, F2, F4 (initial-submit path), F6, F8. The other three
(F3/F7/F5) already have direct coverage elsewhere and are intentionally
NOT duplicated here — see the module docstrings of
`test_backtest_determinism.py` (F3/F7) and
`test_no_wall_clock_backtest_paths.py::test_ast_scan_covers_registry_utils_and_generator`
(F5).

TEST/DOC ONLY: this file adds no production-logic changes. Each test below
is written to FAIL if its corresponding fix were reverted — see the
per-test docstring for the "before" (buggy) value it distinguishes from
the "after" (fixed) value.

MUST run under .venv-nautilus:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_jd_promptb_r2_regression_locks.py -v

Collection isolation: pytest.ini sets testpaths = backend/tests, so this
file (under backend_nautilus/tests/) is NOT collected by a bare `pytest`
run — pass the path explicitly (see run_backtest_nautilus.py convention
followed across this test package).
"""
from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest

from nautilus_trader.model.identifiers import InstrumentId

import backend_nautilus.signals.yaml_signal_strategy as strategy_mod
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.simulator import TradeSimulator
from backend_nautilus.signals.exit_manager import ExitSignal
from backend_nautilus.signals.models import Signal, SignalType
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

from backend_nautilus.tests.test_liquidation_halt_golden import (
    _bare_liquidation_strategy,
    _mock_order_factory,
)
from backend_nautilus.tests.test_native_exit_rejection import (
    _build_strategy,
    _CidRejectedEvent,
    _FakeOrderFactory,
    _open_position,
)


# ═══════════════════════════════════════════════════════════════════════
# F1 — `_compute_liq_snapshot` sizes from the LIVE remaining exposure, not
# the stale original `entry_quantity`.
# ═══════════════════════════════════════════════════════════════════════


class TestF1LiqSnapshotLiveQuantity:
    def test_snapshot_qty_uses_live_remaining_not_stale_entry_quantity(self):
        """Deferred-partial window: entry_quantity=2.0 (stale/original) but
        remaining_quantity=1.0 (live, post-TP1). BEFORE the fix (basis =
        `_native_open_trade_quantity()`, which reads entry_quantity first)
        this would report qty=2.0 — an overstated liquidation size. AFTER
        the fix (basis = `_native_live_open_quantity()`, remaining-first)
        it must report qty=1.0."""
        strat = _bare_liquidation_strategy(
            side="LONG", entry_price=50_000.0, entry_quantity=2.0,
            entry_fee=20.0, equity=2_000.0,
        )
        strat._native_open_trade["remaining_quantity"] = 1.0

        snapshot = strat._compute_liq_snapshot()

        assert snapshot is not None
        assert snapshot["qty"] == pytest.approx(1.0)

    def test_snapshot_is_none_when_remaining_quantity_present_but_flat(self):
        """JA-C-007: `remaining_quantity` PRESENT but <= 0 must NOT fall back
        to `entry_quantity` — a flat/closing position has no exposure to
        liquidate. BEFORE the fix, `_native_open_trade_quantity()` would have
        read `entry_quantity=2.0` regardless (fabricating a snapshot on a
        flat position); AFTER the fix, this must be None."""
        strat = _bare_liquidation_strategy(
            side="LONG", entry_price=50_000.0, entry_quantity=2.0,
            entry_fee=20.0, equity=2_000.0,
        )
        strat._native_open_trade["remaining_quantity"] = 0.0

        snapshot = strat._compute_liq_snapshot()

        assert snapshot is None

    def test_snapshot_is_none_when_remaining_quantity_negative(self):
        """Same guard, negative remaining (defensive; should never occur but
        must not fabricate a snapshot if it does)."""
        strat = _bare_liquidation_strategy(
            side="LONG", entry_price=50_000.0, entry_quantity=2.0,
            entry_fee=20.0, equity=2_000.0,
        )
        strat._native_open_trade["remaining_quantity"] = -0.5

        snapshot = strat._compute_liq_snapshot()

        assert snapshot is None


# ═══════════════════════════════════════════════════════════════════════
# F2 — a venue-initiated terminal event on a bracket SL/TP leg clears the
# tracked order id, so `_liq_bracket_sl_stands_down` cannot defer to a
# dead order and suppress a real liquidation.
# ═══════════════════════════════════════════════════════════════════════


class TestF2BracketIdClearedOnTerminalEvent:
    def test_venue_rejected_sl_clears_bracket_sl_id(self):
        """BEFORE the fix, `_bracket_sl_id` was left stale (non-None) after a
        venue-initiated SL reject/cancel/expire — violating the "id is
        non-None iff a working SL order exists" invariant."""
        strat = _bare_liquidation_strategy(side="LONG")
        strat._pending_native_entry = None  # required attr on this handler path
        strat._bracket_sl_id = "SL-CID-1"

        YAMLSignalStrategy.on_order_rejected(strat, _CidRejectedEvent("SL-CID-1"))

        assert strat._bracket_sl_id is None

    def test_venue_canceled_tp1_clears_bracket_tp1_id(self):
        strat = _bare_liquidation_strategy(side="LONG")
        strat._pending_native_entry = None
        strat._bracket_sl_id = None
        strat._bracket_tp1_id = "TP1-CID-1"

        YAMLSignalStrategy.on_order_canceled(strat, _CidRejectedEvent("TP1-CID-1"))

        assert strat._bracket_tp1_id is None

    def test_venue_expired_tp2_clears_bracket_tp2_id(self):
        strat = _bare_liquidation_strategy(side="LONG")
        strat._pending_native_entry = None
        strat._bracket_sl_id = None
        strat._bracket_tp1_id = None
        strat._bracket_tp2_id = "TP2-CID-1"

        YAMLSignalStrategy.on_order_expired(strat, _CidRejectedEvent("TP2-CID-1"))

        assert strat._bracket_tp2_id is None

    def test_standdown_refuses_after_venue_clears_the_sl_id(self):
        """End-to-end lock: WITH a working `_bracket_sl_id`, a breached
        protective SL stands the liquidation halt down (existing JA2-003
        behavior, sanity-checked here). AFTER the venue kills that SL order
        (F2's terminal-event handling clears the id), the SAME snapshot/bar
        must NO LONGER stand down — a real liquidation on the now-unprotected
        position must be allowed to fire. BEFORE the F2 fix, the stale id
        would still be present and the stand-down would (incorrectly) keep
        returning True, suppressing a genuine liquidation halt."""
        strat = _bare_liquidation_strategy(
            side="LONG", entry_price=50_000.0, entry_quantity=1.0,
            entry_fee=20.0, equity=2_000.0,
        )
        strat._pending_native_entry = None
        strat._native_bracket_exits = True
        snapshot = strat._compute_liq_snapshot()
        liq = snapshot["liq"]
        sl = liq + 500.0
        strat._current_position = SimpleNamespace(current_sl=sl, tp1_price=None)
        strat._bracket_sl_id = "SL-CID-2"

        assert strat._liq_bracket_sl_stands_down(
            snapshot, bar_low=liq - 1.0, bar_high=50_100.0
        ) is True

        YAMLSignalStrategy.on_order_rejected(strat, _CidRejectedEvent("SL-CID-2"))

        assert strat._bracket_sl_id is None
        assert strat._liq_bracket_sl_stands_down(
            snapshot, bar_low=liq - 1.0, bar_high=50_100.0
        ) is False


# ═══════════════════════════════════════════════════════════════════════
# F4 — `_submit_native_exit` sizes the INITIAL partial submit from the LIVE
# remaining exposure, not the stale original `entry_quantity`. (The RETRY
# path is covered by test_native_partial_exit_resubmit_fill_aware.py.)
# ═══════════════════════════════════════════════════════════════════════


class TestF4InitialPartialExitLiveQuantity:
    def test_initial_partial_exit_sizes_from_live_remaining_not_stale_entry_qty(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Deferred-partial window: entry_quantity=2.0 (stale/original) but
        remaining_quantity=1.0 (live). A 50%-close_pct partial exit fired in
        this window must submit 50% of the LIVE remaining (0.5), not 50% of
        the stale original (1.0). BEFORE the fix (basis =
        `_native_open_trade_quantity()`), the submitted qty would be "1.000"
        — overshooting the true remainder by 2x."""
        strategy = _build_strategy()
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        strategy._current_position = _open_position("LONG")
        strategy._native_open_trade = {
            "entry_quantity": 2.0,
            "remaining_quantity": 1.0,
        }
        factory = _FakeOrderFactory()
        monkeypatch.setattr(
            YAMLSignalStrategy, "order_factory", property(lambda self: factory), raising=False
        )
        submitted: list[dict] = []
        monkeypatch.setattr(
            YAMLSignalStrategy, "submit_order",
            lambda self, order: submitted.append(order), raising=True,
        )

        strategy._submit_native_exit(
            ExitSignal(reason="take_profit_1", exit_price=110.0, close_pct=50.0),
            price=110.0,
            now_ms=1_000.0,
        )

        assert len(submitted) == 1
        assert str(submitted[0]["quantity"]) == "0.500"
        assert strategy._pending_native_exit["quantity"] == pytest.approx(0.5)

    def test_initial_partial_exit_falls_back_to_entry_quantity_when_remaining_absent(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Sanity/contrast case: with NO `remaining_quantity` key at all (the
        normal, non-deferred case), the live-quantity helper falls back to
        `entry_quantity` — so a 50% partial off entry_quantity=2.0 submits
        1.0, matching pre-fix behavior in the common case (no regression for
        the non-deferred path)."""
        strategy = _build_strategy()
        strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
        strategy._current_position = _open_position("LONG")
        strategy._native_open_trade = {"entry_quantity": 2.0}
        factory = _FakeOrderFactory()
        monkeypatch.setattr(
            YAMLSignalStrategy, "order_factory", property(lambda self: factory), raising=False
        )
        submitted: list[dict] = []
        monkeypatch.setattr(
            YAMLSignalStrategy, "submit_order",
            lambda self, order: submitted.append(order), raising=True,
        )

        strategy._submit_native_exit(
            ExitSignal(reason="take_profit_1", exit_price=110.0, close_pct=50.0),
            price=110.0,
            now_ms=1_000.0,
        )

        assert len(submitted) == 1
        assert str(submitted[0]["quantity"]) == "1.000"


# ═══════════════════════════════════════════════════════════════════════
# F6 — compat `TradeSimulator._open_position` clamps `fixed_usd` sizing by
# `max_position_size_pct`, for parity with the native lane.
# ═══════════════════════════════════════════════════════════════════════


def _make_sim_config(**overrides: object) -> BacktestConfig:
    cfg = BacktestConfig(strategy_file="test")
    cfg.initial_capital = 1_000.0
    cfg.leverage = 2
    cfg.slippage_pct = 0.0
    cfg.taker_fee = 0.0
    cfg.maker_fee = 0.0
    for key, value in overrides.items():
        setattr(cfg, key, value)
    return cfg


class TestF6CompatFixedUsdClampedByMaxPct:
    def test_config_override_branch_clamps_notional(self) -> None:
        """`sizing_mode_override="fixed_usd"` branch (UI/config override).
        capital=1000, fixed_usd_override=1000, max_position_size_pct=50 ->
        capital_used clamped to 1000*0.5=500 -> notional=500*leverage(2)=1000.
        BEFORE the fix (no clamp term, `min(fixed_usd, capital)`), capital_used
        would be 1000 (unclamped) -> notional=2000."""
        cfg = _make_sim_config(
            sizing_mode_override="fixed_usd",
            fixed_usd_amount_override=1000.0,
            max_position_size_pct=50.0,
        )
        sim = TradeSimulator(cfg)
        signal = Signal(
            type=SignalType.LONG, strategy_name="t", timestamp=1.0, price=50_000.0,
        )

        trade = sim._open_position(signal, "LONG", 50_000.0, 1_000.0)

        assert trade is not None
        assert trade.position_size_usdt == pytest.approx(1_000.0)

    def test_strategy_signal_branch_clamps_notional(self) -> None:
        """`sizing_mode_override="strategy"` (default) with the YAML
        signal itself declaring `sizing_mode="fixed_usd"`. Same clamp must
        apply: capital=1000, signal fixed_usd_amount=1000,
        max_position_size_pct=50 -> notional clamped to 1000, not 2000."""
        cfg = _make_sim_config(max_position_size_pct=50.0)
        sim = TradeSimulator(cfg)
        signal = Signal(
            type=SignalType.LONG, strategy_name="t", timestamp=1.0, price=50_000.0,
            sizing_mode="fixed_usd", fixed_usd_amount=1_000.0,
        )

        trade = sim._open_position(signal, "LONG", 50_000.0, 1_000.0)

        assert trade is not None
        assert trade.position_size_usdt == pytest.approx(1_000.0)

    def test_config_override_branch_100pct_default_is_a_noop(self) -> None:
        """The 100% default must be IDENTICAL to the pre-fix unclamped
        result: capital=1000, fixed_usd_override=500,
        max_position_size_pct=100 (default) -> capital*1.0=1000 never binds
        against fixed_usd=500, so capital_used stays 500 -> notional=1000,
        exactly what `min(fixed_usd, capital)` alone would have produced."""
        cfg = _make_sim_config(
            sizing_mode_override="fixed_usd",
            fixed_usd_amount_override=500.0,
        )
        assert cfg.max_position_size_pct == 100.0  # sanity: default untouched
        sim = TradeSimulator(cfg)
        signal = Signal(
            type=SignalType.LONG, strategy_name="t", timestamp=1.0, price=50_000.0,
        )

        trade = sim._open_position(signal, "LONG", 50_000.0, 1_000.0)

        assert trade is not None
        assert trade.position_size_usdt == pytest.approx(1_000.0)

    def test_strategy_signal_branch_100pct_default_is_a_noop(self) -> None:
        cfg = _make_sim_config()
        assert cfg.max_position_size_pct == 100.0
        sim = TradeSimulator(cfg)
        signal = Signal(
            type=SignalType.LONG, strategy_name="t", timestamp=1.0, price=50_000.0,
            sizing_mode="fixed_usd", fixed_usd_amount=500.0,
        )

        trade = sim._open_position(signal, "LONG", 50_000.0, 1_000.0)

        assert trade is not None
        assert trade.position_size_usdt == pytest.approx(1_000.0)


# ═══════════════════════════════════════════════════════════════════════
# F8 — `scripts/run_backtest_nautilus.py` funding reconciliation
# (funding_reconciled / funding_recon_delta).
#
# NOT directly unit-testable at a smaller seam: unlike F5's
# `_compute_funding_coverage` (a standalone, importable, pure function —
# see test_funding_coverage_banner.py), the F8 reconciliation block lives
# INLINE inside `main()` (scripts/run_backtest_nautilus.py, immediately
# after `metrics["funding_total"]` is set), inter-leaved with heavy CLI/
# cache/catalog plumbing. Extracting it into a standalone helper would be a
# production-logic change, out of scope for this TEST/DOC-ONLY pass.
# Driving it via a full `main()` invocation would require real on-disk
# aggTrades/cache data this sandboxed environment does not have — the
# existing `test_run_backtest_nautilus.py` already attempts exactly that
# and is flagged as a known pre-existing environmental failure in this
# repo for that reason.
#
# What follows is therefore a SOURCE-LEVEL regression lock (not an
# executed unit test — disclosed explicitly per the G6 instructions): it
# pins the exact reconciliation formula so a revert of the fix (dropping
# the tolerance check, or reverting the RONDA-2 follow-up that sums over
# `all_trades` instead of the OPEN-filtered `metrics_input_trades`) fails
# this test immediately.
# ═══════════════════════════════════════════════════════════════════════


class TestF8FundingReconciliationSourceLock:
    def test_reconciliation_formula_is_present_in_main(self) -> None:
        import scripts.run_backtest_nautilus as run_mod

        source = inspect.getsource(run_mod.main)

        assert (
            '_funding_ledger = sum(_safe_float(t.get("accrued_funding")) '
            "for t in all_trades)"
        ) in source, (
            "F8 R2: the ledger sum must iterate ALL_TRADES (open+closed), not "
            "the OPEN-filtered metrics_input_trades — else a position still "
            "OPEN at end-of-data (no EOD synthetic close) flags a spurious "
            "mismatch."
        )
        assert (
            'metrics["funding_recon_delta"] = _funding_recon_delta' in source
        )
        assert (
            'metrics["funding_reconciled"] = abs(_funding_recon_delta) '
            "<= _funding_recon_tol"
        ) in source
        assert (
            "_funding_recon_tol = 1e-6 + 1e-6 * abs(_funding_counter)" in source
        ), "reconciliation tolerance must combine an absolute + relative epsilon"
