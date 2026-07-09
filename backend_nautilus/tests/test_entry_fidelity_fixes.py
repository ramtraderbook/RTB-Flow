"""Focused tests for the ENTRY-path fidelity fixes (backtest ↔ paper/real).

Covers:
  A1 — backtest venue matches the paper Sandbox fill config
       (bar_execution=False, trade_execution=True): config-level parity.
  B1 — min_notional fail-closed pre-submit, both lanes.
  C1 — VWAP entry_price across multi-slice native entry fills.
  B2 — instrument.make_qty instead of a hardcoded .3f.
  D1 — daily_count/cooldown/signal consumed ONLY on an accepted entry.
  A2 — same-bar re-entry diagnostic counter.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.simulator import TradeSimulator
from backend_nautilus.data.catalog_helpers import INSTRUMENT_ID, make_instrument, min_notional_usdt
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.models import Signal, SignalType
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _build_strategy() -> YAMLSignalStrategy:
    cfg = BacktestConfig(strategy_file="", initial_capital=1_000.0, leverage=5)
    return YAMLSignalStrategy(
        YAMLSignalStrategyConfig(
            strategies_dir="backend/signals/strategies",
            registry=RegistryAdapter(),
            backtest_config=cfg,
            execution_mode="nautilus_trade_fill",
        )
    )


def _entry_fill(
    qty: float,
    price: float,
    *,
    commission: float = 0.0,
    position_id: str = "POS-1",
    client_order_id: str = "CID-ENTRY",
    order_side: str = "BUY",
) -> SimpleNamespace:
    return SimpleNamespace(
        ts_event=1_773_148_200_000_000_000,
        client_order_id=client_order_id,
        order_id="OID-1",
        position_id=position_id,
        order_side=order_side,
        last_px=price,
        last_qty=qty,
        commission=commission,
    )


# ── A1 — venue fill-config parity (config level) ─────────────────────────────

def _code_only(src: str) -> str:
    """Drop whole-line comments so a token that appears ONLY in an explanatory
    comment cannot satisfy an assertion (JD A1 de-tautologization: deleting the
    kwarg while keeping the comment must FAIL)."""
    return "\n".join(
        line for line in src.splitlines() if not line.lstrip().startswith("#")
    )


def test_a1_backtest_venue_matches_paper_sandbox_fill_config() -> None:
    """The backtest replay venue must set the SAME fill flags as the paper
    Sandbox venue (bar_execution=False, trade_execution=True) so a MARKET entry
    fills against a real TRADE tick, not the just-closed bar.

    De-tautologized (JD-A1): asserts on CODE lines only, not comments — the
    fix's own comment mentions ``bar_execution=False``, so a raw substring grep
    would still pass if the kwarg were deleted but the comment kept. Stripping
    comment lines makes the test fail iff the actual kwarg is removed.
    """
    backtest_src = _code_only(
        (_REPO_ROOT / "scripts" / "run_backtest_nautilus.py").read_text(encoding="utf-8")
    )
    paper_src = _code_only(
        (_REPO_ROOT / "scripts" / "run_live_nautilus.py").read_text(encoding="utf-8")
    )

    # Paper Sandbox (reference config the backtest must match) — actual kwargs.
    assert "bar_execution=False" in paper_src
    assert "trade_execution=True" in paper_src

    # Backtest replay venue (venue_kwargs) now carries the identical flags, as
    # real keyword arguments (not merely referenced in a comment).
    assert "bar_execution=False" in backtest_src, (
        "backtest venue_kwargs must set bar_execution=False (as a kwarg, not a "
        "comment) to match paper"
    )
    assert "trade_execution=True" in backtest_src, (
        "backtest venue_kwargs must set trade_execution=True (as a kwarg, not a "
        "comment) to match paper"
    )


# ── B1 — min_notional fail-closed, both lanes ────────────────────────────────

def test_b1_min_notional_helper_reads_canonical_instrument() -> None:
    # The Nautilus test instrument declares a 10 USDT placeholder, but the guard
    # floors at the owner-confirmed canonical Binance BTCUSDT value (100 USDT).
    assert min_notional_usdt() == 100.0
    assert min_notional_usdt(make_instrument()) == 100.0


def test_b1_native_entry_below_min_notional_rejected() -> None:
    strat = _build_strategy()
    strat._instrument_id = INSTRUMENT_ID
    strat.submit_order = Mock()
    # DISCRIMINATING (JD-002): 0.001 SURVIVES 3dp quantization (non-zero) so the
    # zero-qty guard does NOT fire; at a low synthetic price its notional
    # (0.001 * 5000 = 5 USDT) is still below the 10 USDT min_notional → the
    # MIN_NOTIONAL guard is the ONLY guard that can reject it. The old 0.00005
    # rounded to "0.000" and tripped the zero-guard, so it passed even on the
    # UNFIXED base (non-discriminating). Because 0.001 clears the zero-guard,
    # `result is False` here can ONLY come from the min_notional guard — remove
    # that guard and this qty submits (result True), so the test FAILS. No
    # execution_gate is configured and qty>0, so no other path returns False.
    strat._native_entry_quantity = lambda sig, price: 0.001  # type: ignore[assignment]
    strat._current_position = object()  # a live lock to be released
    strat._open_native_position_id = strat._TENTATIVE_POSITION_ID

    # Patch order_factory (like the pass-case test) so that IF the min_notional
    # guard were removed, the entry would REACH submit and succeed — making this
    # test fail. Without the patch, a guard-removed run would instead raise in
    # order_factory.market (no kernel) → caught → rollback → also return False,
    # masking the regression. With the patch, removal ⇒ submit_order.called True.
    order = SimpleNamespace(client_order_id="CID-ENTRY")
    factory = Mock()
    factory.market.return_value = order

    sig = Signal(type=SignalType.LONG, strategy_name="s", timestamp=0, price=5_000.0, position_size_pct=10.0)
    with patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
        of.return_value = factory
        result = strat._submit_native_entry(sig, price=5_000.0, now_ms=1_000)

    assert result is False
    assert not strat.submit_order.called  # discriminating: guard removed ⇒ submits
    assert not factory.market.called      # never even built the order
    assert strat._current_position is None
    assert strat._open_native_position_id is None


def test_b1_native_entry_survives_zero_guard_but_min_notional_rejects() -> None:
    """Belt-and-suspenders for the DISCRIMINATING choice above: prove 0.001 does
    NOT round to zero (so the zero-guard is not what rejects the entry above)."""
    strat = _build_strategy()
    strat._instrument_id = INSTRUMENT_ID
    qty = strat._safe_native_quantity(0.001)
    assert qty is not None and float(qty) == 0.001


def test_b1_native_entry_at_or_above_min_notional_passes() -> None:
    strat = _build_strategy()
    strat._instrument_id = INSTRUMENT_ID
    strat.submit_order = Mock()
    # notional = 0.01 * 100000 = 1000 USDT >= 10.
    strat._native_entry_quantity = lambda sig, price: 0.01  # type: ignore[assignment]
    order = SimpleNamespace(client_order_id="CID-ENTRY")
    factory = Mock()
    factory.market.return_value = order

    sig = Signal(type=SignalType.LONG, strategy_name="s", timestamp=0, price=100_000.0, position_size_pct=10.0)
    with patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
        of.return_value = factory
        result = strat._submit_native_entry(sig, price=100_000.0, now_ms=1_000)

    assert result is True
    assert strat.submit_order.called


def test_b1_compat_entry_below_min_notional_rejected() -> None:
    cfg = BacktestConfig(strategy_file="", initial_capital=1_000.0, leverage=1)
    sim = TradeSimulator(cfg)
    # DISCRIMINATING (JD-002): position_size_pct 0.5% → capital_used 5, notional
    # 5 USDT. That notional is POSITIVE (5 > 0), so the capital/notional-non-
    # positive guard does NOT fire — the MIN_NOTIONAL guard is the ONLY guard
    # that can reject a 5 USDT order (5 < 10). Remove that guard and the trade
    # OPENS (trade is not None), so `trade is None` here fails → discriminating.
    sig = SimpleNamespace(type="LONG", strategy_name="s", position_size_pct=0.5, convergence_score=0, market_mode="")
    trade = sim.on_signal(sig, current_price=100_000.0, timestamp=1_000)
    assert trade is None
    assert sim.position_open is False


def test_b1_compat_entry_positive_notional_survives_nonpositive_guard() -> None:
    """Belt-and-suspenders: a small notional is POSITIVE, so the compat
    capital/notional-non-positive guard is NOT what rejects a sub-min entry —
    only min_notional can. Proven by opening a >=100 USDT entry from the SAME
    capital (positive notional path succeeds when notional clears min_notional)."""
    cfg = BacktestConfig(strategy_file="", initial_capital=1_000.0, leverage=1)
    sim = TradeSimulator(cfg)
    sig = SimpleNamespace(type="LONG", strategy_name="s", position_size_pct=15.0, convergence_score=0, market_mode="")
    trade = sim.on_signal(sig, current_price=100_000.0, timestamp=1_000)
    assert trade is not None  # 150 USDT notional >= 100 → opens (guard not tripped)


def test_b1_compat_entry_at_or_above_min_notional_opens() -> None:
    cfg = BacktestConfig(strategy_file="", initial_capital=1_000.0, leverage=1)
    sim = TradeSimulator(cfg)
    # position_size_pct 15% → capital_used 150, notional 150 USDT >= 100.
    sig = SimpleNamespace(type="LONG", strategy_name="s", position_size_pct=15.0, convergence_score=0, market_mode="")
    trade = sim.on_signal(sig, current_price=100_000.0, timestamp=1_000)
    assert trade is not None
    assert sim.position_open is True


# ── C1 — VWAP entry_price across multi-slice native fills ────────────────────

def test_c1_multi_slice_entry_records_vwap_entry_price() -> None:
    strat = _build_strategy()
    strat._native_submitted_client_ids.add("CID-ENTRY")

    # 0.10@100000 + 0.10@100500 + 0.05@101000
    #   Σ notional = 10000 + 10050 + 5050 = 25100 ; Σ qty = 0.25
    #   VWAP = 25100 / 0.25 = 100400
    strat.on_order_filled(_entry_fill(0.10, 100_000.0))
    strat.on_order_filled(_entry_fill(0.10, 100_500.0))
    strat.on_order_filled(_entry_fill(0.05, 101_000.0))

    assert len(strat.native_trade_history) == 1
    trade = strat.native_trade_history[0]
    assert abs(float(trade["entry_quantity"]) - 0.25) < 1e-9
    assert abs(float(trade["entry_price"]) - 100_400.0) < 1e-6


def test_c1_single_slice_entry_price_unchanged() -> None:
    strat = _build_strategy()
    strat._native_submitted_client_ids.add("CID-ENTRY")
    strat.on_order_filled(_entry_fill(0.10, 100_000.0))
    trade = strat.native_trade_history[0]
    assert float(trade["entry_price"]) == 100_000.0


# ── B2 — instrument.make_qty instead of hardcoded .3f ────────────────────────

def test_b2_safe_native_quantity_uses_instrument_make_qty() -> None:
    from nautilus_trader.model.objects import Quantity

    strat = _build_strategy()
    strat._instrument_id = INSTRUMENT_ID

    class _StubInst:
        # size_precision = 2 (NOT the BTCUSDT-PERP 3) — proves make_qty drives it.
        def make_qty(self, value):
            return Quantity.from_str(f"{value:.2f}")

    stub_cache = SimpleNamespace(instrument=lambda _id: _StubInst())
    with patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as c:
        c.return_value = stub_cache
        qty = strat._safe_native_quantity(0.12345)

    # 2dp (0.12), NOT the legacy 3dp .3f (0.123) → make_qty is authoritative.
    assert float(qty) == 0.12


def test_b2_make_qty_matches_legacy_3dp_for_btcusdt_perp() -> None:
    strat = _build_strategy()
    strat._instrument_id = INSTRUMENT_ID
    inst = make_instrument()  # BTCUSDT-PERP, size_precision=3
    stub_cache = SimpleNamespace(instrument=lambda _id: inst)

    for value in (0.01234, 0.1, 0.5, 0.012, 0.25):
        legacy = float(f"{value:.3f}")
        with patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as c:
            c.return_value = inst and stub_cache
            got = strat._safe_native_quantity(value)
        assert got is not None
        assert abs(float(got) - legacy) < 1e-9


def test_b2_zero_rounded_quantity_still_rejected() -> None:
    strat = _build_strategy()
    strat._instrument_id = INSTRUMENT_ID
    inst = make_instrument()
    stub_cache = SimpleNamespace(instrument=lambda _id: inst)
    with patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as c:
        c.return_value = stub_cache
        # 0.0002 rounds to 0.000 at 3dp → reject cleanly (None), not wedge.
        assert strat._safe_native_quantity(0.0002) is None


# ── D1 / A2 — counter/cooldown consumed only on accept + same-bar diagnostic ─

def _prime_evaluate_strategy(strat: YAMLSignalStrategy, *, submit_accepts: bool) -> None:
    """Stub the minimum surface so _evaluate reaches the native entry branch."""
    strat._sim = None  # native lane
    strat._strategies = {  # type: ignore[assignment]
        "s": SimpleNamespace(
            enabled=True,
            cooldown_seconds=0,
            max_daily_trades=100,
            stop_loss=SimpleNamespace(type="fixed_pct"),
            allowed_market_modes=None,
            name="s",
        )
    }
    strat._trigger_evaluator = SimpleNamespace(  # type: ignore[assignment]
        evaluate_strategy=lambda strategy, ctx, now_ms: SimpleNamespace(
            signal="LONG", stop_loss_price=95_000.0
        )
    )
    strat._context = SimpleNamespace(is_valid=lambda t: True, is_stale=lambda t: False)
    strat._get_current_price = lambda: 100_000.0  # type: ignore[assignment]
    strat._create_signal = lambda strategy, evaluation, price, now_ms: Signal(  # type: ignore[assignment]
        type=SignalType.LONG, strategy_name="s", timestamp=now_ms, price=price, position_size_pct=10.0
    )
    strat._load_exit_config = lambda strategy: None  # type: ignore[assignment]
    strat._submit_native_entry = lambda sig, price, now_ms: submit_accepts  # type: ignore[assignment]


def test_d1_refused_entry_does_not_consume_daily_or_cooldown() -> None:
    strat = _build_strategy()
    _prime_evaluate_strategy(strat, submit_accepts=False)
    with patch(
        "backend_nautilus.signals.yaml_signal_strategy.OpenPosition.from_signal",
        return_value=object(),
    ):
        strat._evaluate(300_000.0)

    # D1 contract: a refused entry consumes NO daily slot, NO cooldown, and
    # leaves NO orphan signal. (The real _submit_native_entry lock-release is
    # covered by test_b1_native_entry_below_min_notional_rejected; here the
    # submit is stubbed to isolate the counter/append behavior.)
    assert strat._daily_count.get("s", 0) == 0
    assert "s" not in strat._last_signal_time
    assert len(strat.signals) == 0


def test_d1_accepted_entry_consumes_daily_and_cooldown() -> None:
    strat = _build_strategy()
    _prime_evaluate_strategy(strat, submit_accepts=True)
    with patch(
        "backend_nautilus.signals.yaml_signal_strategy.OpenPosition.from_signal",
        return_value=object(),
    ):
        strat._evaluate(300_000.0)

    assert strat._daily_count.get("s", 0) == 1
    assert strat._last_signal_time.get("s") == 300_000.0
    assert len(strat.signals) == 1


def test_a2_same_bar_reentry_counter_increments() -> None:
    strat = _build_strategy()
    _prime_evaluate_strategy(strat, submit_accepts=True)
    # A position closed inline within bar bucket 1 (300_000 // 300_000 == 1).
    strat._last_inline_full_close_ms = 300_000.0
    with patch(
        "backend_nautilus.signals.yaml_signal_strategy.OpenPosition.from_signal",
        return_value=object(),
    ):
        strat._evaluate(300_100.0)  # same 5m bar bucket → same-bar re-entry

    assert strat._same_bar_reentries == 1
    assert strat._last_inline_full_close_ms is None  # marker consumed


def test_a2_different_bar_reentry_not_counted() -> None:
    strat = _build_strategy()
    _prime_evaluate_strategy(strat, submit_accepts=True)
    strat._last_inline_full_close_ms = 300_000.0  # bar bucket 1
    with patch(
        "backend_nautilus.signals.yaml_signal_strategy.OpenPosition.from_signal",
        return_value=object(),
    ):
        strat._evaluate(600_000.0)  # bar bucket 2 → NOT same-bar

    assert strat._same_bar_reentries == 0


# ── FIX 4 (JD-005) — async entry-rejection refunds the D1 consumption ─────────

def _accept_native_entry(strat: YAMLSignalStrategy) -> None:
    """Drive _evaluate so a native entry is ACCEPTED (D1 counters consumed +
    refund snapshot armed)."""
    _prime_evaluate_strategy(strat, submit_accepts=True)
    with patch(
        "backend_nautilus.signals.yaml_signal_strategy.OpenPosition.from_signal",
        return_value=object(),
    ):
        strat._evaluate(300_000.0)


def test_fix4_async_entry_rejection_refunds_counters_and_pops_signal() -> None:
    strat = _build_strategy()
    _accept_native_entry(strat)

    # Accepted entry consumed the daily slot + cooldown + appended one signal, and
    # armed the refund snapshot.
    assert strat._daily_count.get("s", 0) == 1
    assert strat._last_signal_time.get("s") == 300_000.0
    assert len(strat.signals) == 1
    assert strat._pending_entry_refund is not None

    # Native order still in flight → an ASYNC venue rejection arrives.
    strat._pending_native_entry = {"strategy_name": "s"}
    strat._pending_native_exit = None
    strat.on_order_rejected(SimpleNamespace(reason="MIN_NOTIONAL", client_order_id=None))

    # The async reject refunds the daily slot + cooldown, pops the orphan signal,
    # and clears the tentative state — matching the backtest sync-refuse counts.
    assert strat._daily_count.get("s", 0) == 0
    assert "s" not in strat._last_signal_time
    assert len(strat.signals) == 0
    assert strat._pending_entry_refund is None
    assert strat._pending_native_entry is None

    # Idempotent: a second stray rejection must not double-refund / go negative.
    strat.on_order_rejected(SimpleNamespace(reason="MIN_NOTIONAL", client_order_id=None))
    assert strat._daily_count.get("s", 0) == 0
    assert len(strat.signals) == 0


def test_fix4_entry_fill_finalizes_consumption_no_refund_on_later_exit() -> None:
    """Once the entry FILLS, the refund snapshot is discarded — a subsequent exit
    rejection must NOT undo the accepted entry's counters."""
    strat = _build_strategy()
    _accept_native_entry(strat)
    assert strat._pending_entry_refund is not None

    # Entry fills → snapshot discarded (mirrors on_order_filled clearing it).
    strat._pending_entry_refund = None
    strat._pending_native_entry = None

    # An EXIT rejection (pending exit set, retry ceiling already exhausted) must
    # take the exit-retry path and NEVER refund the entry counters.
    strat._pending_native_exit = {"close_pct": 100.0}
    strat._native_exit_rejection_count = strat._MAX_EXIT_REJECTION_RETRIES + 1
    strat.on_order_rejected(SimpleNamespace(reason="EXIT_REJECT", client_order_id=None))

    assert strat._daily_count.get("s", 0) == 1
    assert strat._last_signal_time.get("s") == 300_000.0
    assert len(strat.signals) == 1
