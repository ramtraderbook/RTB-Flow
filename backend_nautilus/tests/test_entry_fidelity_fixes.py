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
from typing import Any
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

def _paper_sandbox_kwargs(source: str, *, intrabar: bool) -> dict[str, Any]:
    """Evaluate the paper ``SandboxExecutionClientConfig`` kwargs from the
    launcher's AST. Comments cannot satisfy the assertion, and the
    ``trade_execution`` expression is evaluated for both a bar_close run and
    an intrabar run."""
    import ast

    tree = ast.parse(source)
    assignments = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "paper_exec_cfg"
            for target in node.targets
        )
    ]
    assert len(assignments) == 1, "expected exactly one paper_exec_cfg assignment"
    call = assignments[0]
    assert isinstance(call, ast.Call), "paper_exec_cfg must be built by a call"
    func = call.func
    func_name = (
        func.id if isinstance(func, ast.Name)
        else func.attr if isinstance(func, ast.Attribute)
        else None
    )
    assert func_name == "SandboxExecutionClientConfig", (
        "paper_exec_cfg must be a SandboxExecutionClientConfig"
    )
    keywords = {kw.arg: kw.value for kw in call.keywords if kw.arg is not None}
    required = ("bar_execution", "trade_execution")
    missing = [name for name in required if name not in keywords]
    assert not missing, f"paper Sandbox config missing keywords: {missing}"
    scope = {
        "__builtins__": {},
        "_intrabar_run_requires_brackets": intrabar,
    }
    result: dict[str, Any] = {}
    for name in required:
        expression = ast.Expression(body=keywords[name])
        ast.fix_missing_locations(expression)
        result[name] = eval(
            compile(expression, "<paper_exec_cfg>", "eval"), scope, {}
        )
    return result


def test_a1_backtest_venue_matches_paper_sandbox_fill_config() -> None:
    """For bar_close strategies, the paper Sandbox fill flags must equal the
    Replay venue's (bar_execution=False, trade_execution=True) so a MARKET
    entry fills against a real TRADE tick, not the just-closed bar. Intrabar
    paper feeds the Sandbox book with real quotes only, so trade_execution is
    False there.

    The paper Sandbox kwargs are read from the launcher AST (not source text)
    and the trade_execution expression is evaluated for both cases; the
    backtest replay venue kwargs live in ``_build_replay_venue_kwargs``.
    """
    paper_source = (
        _REPO_ROOT / "scripts" / "run_live_nautilus.py"
    ).read_text(encoding="utf-8")
    bar_close_paper = _paper_sandbox_kwargs(paper_source, intrabar=False)
    intrabar_paper = _paper_sandbox_kwargs(paper_source, intrabar=True)

    # Backtest replay venue (market-only default: limit_fill_rule=None) must
    # carry the identical fill flags as the bar_close paper Sandbox venue.
    from scripts import run_backtest_nautilus as cli

    venue_kwargs = cli._build_replay_venue_kwargs(cli._parse_args([]), None)
    assert venue_kwargs["bar_execution"] is False, (
        "backtest venue must set bar_execution=False to match paper"
    )
    assert venue_kwargs["trade_execution"] is True, (
        "market-only backtest venue must set trade_execution=True to match paper"
    )

    assert bar_close_paper["bar_execution"] is False
    assert bar_close_paper["trade_execution"] is True
    assert bar_close_paper == {
        "bar_execution": venue_kwargs["bar_execution"],
        "trade_execution": venue_kwargs["trade_execution"],
    }

    assert intrabar_paper["bar_execution"] is False
    assert intrabar_paper["trade_execution"] is False, (
        "intrabar paper feeds the venue with quotes only (trade_execution=False)"
    )


def test_g1_market_entry_fills_at_real_trade_price_not_bar_close() -> None:
    """Behavioral anti-look-ahead guard (G1) — the config test above only proves
    the production kwargs are PRESENT in the config; it cannot catch a regression
    where the kwargs stop actually mattering (e.g. a Nautilus version change,
    or a copy-paste that drops them from a NEW call site). This test drives a
    REAL BacktestEngine with the production venue kwargs
    (bar_execution=False, trade_execution=True, via add_fidelity_venue) and
    proves the property those kwargs exist to guarantee: a MARKET order
    submitted in reaction to a bar close can ONLY fill at a price a REAL
    TradeTick actually printed — never at the bar's own (synthetic) close
    price, which no real trade necessarily touched.

    Setup: a real trade prints at 99.0, strictly BEFORE a 5m Bar closes at
    100.0 (a price NO trade tick in this test ever prints — chosen precisely
    so a fill AT 100.0 can only mean the venue matched against the bar
    itself, not a real trade). A second real trade prints at 101.0 strictly
    AFTER the bar. The strategy submits a MARKET BUY reacting to the bar
    close. Empirically (verified against this exact scenario): under the
    production kwargs the MARKET order fills at 99.0 — the last REAL trade
    price known to the venue at submission time — proving the fill is
    trade-tick-driven. Under Nautilus's DEFAULT (bar_execution=True, i.e.
    calling ``engine.add_venue`` WITHOUT these kwargs), the same scenario
    fills at 100.0 — the bar's own close, a price no real trade ever
    printed — the exact look-ahead divergence these kwargs (and this test)
    exist to close.
    """
    from decimal import Decimal

    from nautilus_trader.backtest.config import BacktestEngineConfig
    from nautilus_trader.backtest.engine import BacktestEngine
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.data import Bar, BarSpecification, BarType, TradeTick
    from nautilus_trader.model.enums import (
        AccountType,
        AggressorSide,
        BarAggregation,
        OmsType,
        OrderSide,
        PriceType,
    )
    from nautilus_trader.model.identifiers import TradeId, TraderId, Venue
    from nautilus_trader.model.objects import Money, Price, Quantity
    from nautilus_trader.trading.strategy import Strategy, StrategyConfig

    from backend_nautilus.tests._venue_helpers import add_fidelity_venue

    class _MarketOnBarProbe(Strategy):
        """Submits ONE MARKET BUY on the first bar close; records its fill price."""

        def __init__(self, bar_type: BarType) -> None:
            super().__init__(config=StrategyConfig(strategy_id="G1-BEHAVIOR-PROBE"))
            self._bar_type = bar_type
            self.submitted = False
            self.fill_price: float | None = None

        def on_start(self) -> None:
            self.subscribe_bars(self._bar_type)

        def on_bar(self, bar: Bar) -> None:  # type: ignore[override]
            if self.submitted:
                return
            self.submitted = True
            self.submit_order(self.order_factory.market(
                instrument_id=INSTRUMENT_ID,
                order_side=OrderSide.BUY,
                quantity=Quantity.from_str("0.010"),
            ))

        def on_order_filled(self, event) -> None:  # type: ignore[override]
            self.fill_price = float(event.last_px)

    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)
    bar_type = BarType(
        instrument_id=INSTRUMENT_ID,
        bar_spec=BarSpecification(5, BarAggregation.MINUTE, PriceType.LAST),
    )

    engine = BacktestEngine(config=BacktestEngineConfig(
        trader_id=TraderId("G1-BEHAVIOR-001"),
        logging=LoggingConfig(log_level="ERROR"),
    ))
    add_fidelity_venue(
        engine,
        venue=Venue("BINANCE"),
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(100_000.0, USDT)],
        default_leverage=Decimal("5"),
    )
    engine.add_instrument(instrument)
    probe = _MarketOnBarProbe(bar_type)
    engine.add_strategy(probe)

    ts_base = 1_700_000_000_000_000_000
    # tick_before: a REAL trade at 99.0, strictly before the bar event.
    # bar: closes at 100.0 — a price NO real trade ever prints in this test.
    # tick_after: a REAL trade at 101.0, strictly after the bar event.
    tick_before = TradeTick(
        instrument_id=INSTRUMENT_ID, price=Price.from_str("99.0"),
        size=Quantity.from_str("1.000"), aggressor_side=AggressorSide.BUYER,
        trade_id=TradeId("G1-T0"), ts_event=ts_base, ts_init=ts_base,
    )
    bar = Bar(
        bar_type=bar_type,
        open=Price.from_str("99.0"), high=Price.from_str("100.0"),
        low=Price.from_str("99.0"), close=Price.from_str("100.0"),
        volume=Quantity.from_str("1.000"),
        ts_event=ts_base + 500_000_000, ts_init=ts_base + 500_000_000,
    )
    tick_after = TradeTick(
        instrument_id=INSTRUMENT_ID, price=Price.from_str("101.0"),
        size=Quantity.from_str("1.000"), aggressor_side=AggressorSide.BUYER,
        trade_id=TradeId("G1-T1"), ts_event=ts_base + 1_000_000_000, ts_init=ts_base + 1_000_000_000,
    )

    engine.add_data([bar])
    engine.add_data([tick_before, tick_after])
    engine.sort_data()
    try:
        engine.run(streaming=True)
    finally:
        engine.clear_data()
        try:
            engine.end()
        except Exception:
            pass  # best-effort cleanup

    assert probe.submitted is True, "probe never received the bar / never submitted"
    assert probe.fill_price == 99.0, (
        f"MARKET entry filled at {probe.fill_price}, expected 99.0 (the last "
        "REAL trade tick known to the venue at submission time). A "
        "bar_execution=True regression would instead fill at the bar's own "
        "close price (100.0) — a price no real trade ever printed in this "
        "test — which is exactly the look-ahead divergence these kwargs "
        "(and this test) exist to close."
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


def test_min_notional_rejection_evidence_compat() -> None:
    cfg = BacktestConfig(strategy_file="", initial_capital=1_000.0, leverage=1)
    sim = TradeSimulator(cfg)
    sig = SimpleNamespace(type="LONG", strategy_name="s", position_size_pct=5.0, convergence_score=0, market_mode="")
    assert sim.on_signal(sig, 100_000.0, 1000) is None
    assert sim.trade_history == [] and sim.trade_counter == 0 and not sim.position_open
    assert sim.min_notional_rejections == {"count": 1, "min_notional_usdt": 100.0, "max_attempted_notional_usdt": 50.0}
    sig.position_size_pct = 4.0
    assert sim.on_signal(sig, 100_000.0, 2000) is None
    assert sim.min_notional_rejections == {"count": 2, "min_notional_usdt": 100.0, "max_attempted_notional_usdt": 50.0}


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


# ── G2 — refund a tentative-but-unfilled entry at on_stop (end of data) ───────

def test_g2_on_stop_refunds_unfilled_entry_without_phantom_close() -> None:
    """G2: the entry order was SUBMITTED (D1 counters consumed) but never
    confirmed FILLED before on_stop runs — the very last tick of the replay,
    or a data gap. There is NO real venue position (`_native_open_trade` is
    only populated on fill), so on_stop must refund the D1 counters + pop the
    orphan signal and must NOT issue a phantom close_all_positions."""
    strat = _build_strategy()
    _accept_native_entry(strat)
    # Simulate what the REAL _submit_native_entry would have set — the stub in
    # _prime_evaluate_strategy bypasses the real method body.
    strat._pending_native_entry = {"strategy_name": "s", "intended_quantity": 0.01}
    strat._native_open_trade = None  # never filled
    strat._instrument_id = INSTRUMENT_ID
    strat.close_all_positions = Mock()

    assert strat._daily_count.get("s", 0) == 1  # accepted, consumed
    assert len(strat.signals) == 1

    strat.on_stop()

    strat.close_all_positions.assert_not_called()
    assert strat._daily_count.get("s", 0) == 0  # refunded
    assert "s" not in strat._last_signal_time
    assert len(strat.signals) == 0
    assert strat._current_position is None
    assert strat._pending_native_entry is None


def test_g2_on_stop_still_phantom_closes_a_confirmed_open_position() -> None:
    """Regression guard: on_stop's EXISTING phantom-close branch (a genuinely
    open native position, no in-flight entry) is unchanged by the G2 fix."""
    strat = _build_strategy()
    _accept_native_entry(strat)
    # Entry has FILLED: _pending_native_entry cleared, _native_open_trade set —
    # this is NOT the G2 in-flight case.
    strat._pending_native_entry = None
    strat._native_open_trade = {"status": "OPEN"}
    strat._instrument_id = INSTRUMENT_ID
    strat.close_all_positions = Mock()

    strat.on_stop()

    strat.close_all_positions.assert_called_once_with(INSTRUMENT_ID)


# ── G3 — skip the exit poll while the entry is still in-flight ────────────────

def _prime_on_bar_exit_guard(strat: YAMLSignalStrategy) -> Any:
    """Stub just enough of on_bar's 5m branch to exercise the G3 exit guard
    without a real Nautilus kernel/Bar object."""
    strat._sim = None
    strat._bar_type_5m = "5M-SENTINEL"
    strat._bar_type_4h = "4H-SENTINEL"
    strat._config.registry = SimpleNamespace(get=lambda key: 100_000.0)
    strat._current_position = SimpleNamespace(current_sl=None, tp1_price=None)
    strat._check_exit_at_price = Mock(return_value=False)
    strat._evaluate = Mock()
    bar = SimpleNamespace(
        bar_type="5M-SENTINEL",
        ts_event=300_000 * 1_000_000,  # -> now_ms = 300_000
        low=99_000.0, high=101_000.0, close=100_000.0,
    )
    return bar


def test_g3_exit_poll_skipped_while_entry_in_flight() -> None:
    """G3: while `_pending_native_entry` is set and `_native_open_trade` is
    still None (entry submitted, not yet filled), the exit poll must be
    SKIPPED entirely — a condition exit must never act on a position that
    isn't actually open at the venue yet."""
    strat = _build_strategy()
    bar = _prime_on_bar_exit_guard(strat)
    strat._pending_native_entry = {"strategy_name": "s"}
    strat._native_open_trade = None  # not yet filled → entry in flight

    strat.on_bar(bar)

    strat._check_exit_at_price.assert_not_called()
    # _evaluate still runs (harmless no-op — its own position gate blocks it).
    strat._evaluate.assert_called_once()


def test_g3_exit_poll_runs_once_entry_has_filled() -> None:
    """Once the entry has FILLED (`_native_open_trade` set), the exit poll
    resumes normally — the G3 guard does not change post-fill behavior."""
    strat = _build_strategy()
    bar = _prime_on_bar_exit_guard(strat)
    strat._pending_native_entry = None
    strat._native_open_trade = {"status": "OPEN"}  # filled

    strat.on_bar(bar)

    assert strat._check_exit_at_price.called


def test_g3_exit_poll_runs_with_no_pending_entry_at_all() -> None:
    """A position opened with no in-flight entry bookkeeping at all (the
    common case, e.g. compat lane or after the entry snapshot was cleared)
    still runs the exit poll normally."""
    strat = _build_strategy()
    bar = _prime_on_bar_exit_guard(strat)
    strat._pending_native_entry = None
    strat._native_open_trade = None

    strat.on_bar(bar)

    assert strat._check_exit_at_price.called


# ── G4 — max_position_size_pct is a HARD ceiling over fixed_usd sizing ────────

def _strategy_with_equity_and_pct(fixed_usd_override: float, max_pct: float) -> YAMLSignalStrategy:
    strat = _build_strategy()
    strat._config.backtest_config = BacktestConfig(
        strategy_file="",
        initial_capital=1_000.0,
        leverage=1,
        sizing_mode_override="fixed_usd",
        fixed_usd_amount_override=fixed_usd_override,
        max_position_size_pct=max_pct,
    )
    strat._native_current_equity = 1_000.0
    return strat


def test_g4_fixed_usd_clamped_by_binding_max_position_size_pct() -> None:
    """A fixed_usd request larger than max_position_size_pct's share of
    capital must be clamped DOWN to that cap — previously only `capital`
    capped it, silently bypassing the intended risk ceiling."""
    # capital=1000, max_pct=20 -> cap=200 USDT, but fixed_usd asks for 500.
    strat = _strategy_with_equity_and_pct(fixed_usd_override=500.0, max_pct=20.0)
    qty = strat._native_entry_quantity(
        SimpleNamespace(position_size_pct=100.0, sizing_mode="convergence"),
        price=100.0,
    )
    # capital_used = min(500, 1000, 1000*0.20) = 200 -> qty = 200*1 / 100 = 2.0
    assert qty == 2.0


def test_g4_fixed_usd_unclamped_at_default_max_position_size_pct() -> None:
    """Backward-compat: at the BacktestConfig DEFAULT max_position_size_pct
    (100.0, a non-binding sentinel), the G4 clamp is a NO-OP — identical to
    pre-fix behavior (only capital capped fixed_usd)."""
    default_max_pct = BacktestConfig(strategy_file="").max_position_size_pct
    assert default_max_pct == 100.0
    strat = _strategy_with_equity_and_pct(fixed_usd_override=500.0, max_pct=default_max_pct)
    qty = strat._native_entry_quantity(
        SimpleNamespace(position_size_pct=100.0, sizing_mode="convergence"),
        price=100.0,
    )
    # capital_used = min(500, 1000, 1000*1.00) = 500 (unchanged from pre-fix:
    # min(fixed_usd, capital) also equals 500) -> qty = 500 / 100 = 5.0
    assert qty == 5.0


def test_g4_fixed_usd_still_capped_by_capital_when_below_pct_cap() -> None:
    """The pre-existing `capital` cap still applies when it is the tighter
    bound (capital < the max_pct share) — G4 only ADDS a ceiling, it does not
    relax the existing one."""
    # capital=1000, max_pct=90 -> cap=900, but fixed_usd asks for 2000 -> both
    # capital (1000) and the pct cap (900) are below the request; the TIGHTER
    # one (900) wins.
    strat = _strategy_with_equity_and_pct(fixed_usd_override=2_000.0, max_pct=90.0)
    qty = strat._native_entry_quantity(
        SimpleNamespace(position_size_pct=100.0, sizing_mode="convergence"),
        price=100.0,
    )
    assert qty == 9.0  # capital_used = min(2000, 1000, 900) = 900 -> 900/100


def test_g4_signal_level_fixed_usd_branch_also_clamped() -> None:
    """The OTHER fixed_usd path (per-signal `sizing_mode="fixed_usd"`, when
    `sizing_mode_override` is left at the default 'strategy') is clamped
    identically — G4 must apply to BOTH fixed_usd branches."""
    strat = _build_strategy()
    strat._config.backtest_config = BacktestConfig(
        strategy_file="",
        initial_capital=1_000.0,
        leverage=1,
        max_position_size_pct=20.0,  # binding
    )
    strat._native_current_equity = 1_000.0
    sig = SimpleNamespace(sizing_mode="fixed_usd", fixed_usd_amount=500.0)
    qty = strat._native_entry_quantity(sig, price=100.0)
    assert qty == 2.0  # min(500, 1000, 200) = 200 -> 200/100


# ── G5 — min_notional pre-submit buffer against next-tick fill divergence ────

def test_g5_entry_just_above_raw_min_notional_now_rejected_by_buffer() -> None:
    """An entry whose notional clears the RAW min_notional but not the
    buffered floor (min_notional * 1.001) must be rejected pre-submit — this
    is exactly the boundary case where an adverse next-tick fill could dip
    below the venue's real min_notional after the signal price."""
    strat = _build_strategy()
    strat._instrument_id = INSTRUMENT_ID
    strat.submit_order = Mock()
    inst = make_instrument()
    stub_cache = SimpleNamespace(instrument=lambda _id: inst)
    with patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as c:
        c.return_value = stub_cache
        min_notional = min_notional_usdt(inst)  # 100.0 (canonical floor)
        # qty * price sits between raw min_notional and the buffered floor.
        qty = min_notional / 100.0 * 1.0002  # -> notional ~100.02, < 100.10 buffer
        strat._native_entry_quantity = lambda sig, price: qty  # type: ignore[assignment]
        sig = Signal(
            type=SignalType.LONG, strategy_name="s", timestamp=0.0,
            price=100.0, position_size_pct=10.0,
        )
        result = strat._submit_native_entry(sig, price=100.0, now_ms=0.0)

    assert result is False
    strat.submit_order.assert_not_called()


def test_g5_entry_comfortably_above_buffer_still_accepted() -> None:
    """An entry well above the buffered floor is unaffected — the buffer must
    not meaningfully over-reject legitimate entries."""
    strat = _build_strategy()
    strat._instrument_id = INSTRUMENT_ID
    inst = make_instrument()
    stub_cache = SimpleNamespace(instrument=lambda _id: inst)
    order = SimpleNamespace(client_order_id="CID-G5", status=None)
    factory = Mock()
    factory.market.return_value = order
    strat.submit_order = Mock()
    with patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as c, \
         patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
        c.return_value = stub_cache
        of.return_value = factory
        # notional = 0.02 * 100_000 = 2000 USDT, comfortably above the 100
        # USDT floor plus its 0.1% buffer.
        strat._native_entry_quantity = lambda sig, price: 0.02  # type: ignore[assignment]
        sig = Signal(
            type=SignalType.LONG, strategy_name="s", timestamp=0.0,
            price=100_000.0, position_size_pct=10.0,
        )
        result = strat._submit_native_entry(sig, price=100_000.0, now_ms=0.0)

    assert result is True
    strat.submit_order.assert_called_once()
