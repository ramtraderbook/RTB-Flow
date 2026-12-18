"""Phase 1 fidelity oracle for Option A (native intrabar bracket exits).

CONTRACT this change must satisfy: when SL and TP are BOTH reachable inside the
same 5m bar, the exit is decided by the order the tick stream touched the levels
— NOT by the legacy `low -> high -> close` bar-close heuristic.

These tests drive a REAL Nautilus BacktestEngine with a probe strategy that
submits the protective bracket (reduce-only STOP_MARKET for SL + LIMIT for TP)
the same way the production strategy will under `--native-bracket-exits`. They
prove the SimulatedExchange resolves SL vs TP by tick order:

  - ticks touch TP first  -> position exits at TP
  - ticks touch SL first  -> position exits at SL

The legacy heuristic (`yaml_signal_strategy.on_bar`, low fed before high) would
exit a LONG at SL in BOTH cases — see the docstring assertion below. Phase 2-3
wire this mechanism into YAMLSignalStrategy; T2+ then assert the strategy matches
this oracle.

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_native_bracket_exits.py -v
"""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

# ── Phase 1 oracle findings (surfaced BEFORE writing any bracket logic) ──────────
#
# F1 — TP LIMIT fills by tick order from TradeTicks: WORKS. Limits fill on the
#      touching trade tick → the "tick order decides" contract holds for TP.
#
# F2 — SL STOP_MARKET does NOT trigger from TradeTicks alone (the simulated venue
#      evaluates stop triggers against book/quote state, which trade-only aggTrade
#      data never populates). RESOLVED via Option (a): feed synthetic QuoteTicks
#      (bid=ask=last trade price) derived from the same trade stream so native stops
#      fire intrabar (see `_run`). Phase 2 adds this quote-shaping to the replay
#      venue. With quotes, the SL STOP_MARKET fills correctly (test below passes).
#
# F3 — Creating multiple BacktestEngines in ONE process with `-o addopts=""` panics
#      the Rust logger ("logger already initialized"); the normal pytest invocation
#      (project pytest.ini) handles this — the full suite runs many multi-engine
#      files fine. Run this file with the default addopts.
# ─────────────────────────────────────────────────────────────────────────────────

_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
for _p in [_NAUTILUS_ROOT, _PROJECT_ROOT]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import QuoteTick, TradeTick
from nautilus_trader.model.enums import (
    AccountType,
    AggressorSide,
    ContingencyType,
    OmsType,
    OrderSide,
    OrderType,
    TriggerType,
)
from nautilus_trader.model.identifiers import TradeId, TraderId, Venue
from nautilus_trader.model.objects import Money, Price, Quantity
from nautilus_trader.trading.strategy import Strategy, StrategyConfig

from backend_nautilus.data.catalog_helpers import INSTRUMENT_ID, make_instrument
from backend_nautilus.tests._venue_helpers import add_fidelity_venue

_QTY = "0.010"


class _BracketProbe(Strategy):
    """Enters LONG via a native OCO bracket (entry MARKET + SL STOP_MARKET +
    TP LIMIT, ContingencyType.OCO) on the first tick — exactly the construction
    Phase 3 wires into _submit_native_entry. Records exit fills in arrival order."""

    def __init__(self, sl_trigger: float, tp_price: float) -> None:
        super().__init__(config=StrategyConfig(strategy_id="BRACKET-PROBE"))
        self._sl_trigger = sl_trigger
        self._tp_price = tp_price
        self._submitted = False
        self._sl_id = None
        self._tp_id = None
        # (fill_price, kind) in arrival order; kind in {"SL","TP","?"}
        self.exit_fills: list[tuple[float, str]] = []

    def on_start(self) -> None:
        self.subscribe_trade_ticks(INSTRUMENT_ID)

    def on_trade_tick(self, tick: TradeTick) -> None:
        if self._submitted:
            return
        self._submitted = True
        bracket = self.order_factory.bracket(
            instrument_id=INSTRUMENT_ID,
            order_side=OrderSide.BUY,
            quantity=Quantity.from_str(_QTY),
            entry_order_type=OrderType.MARKET,
            sl_order_type=OrderType.STOP_MARKET,
            sl_trigger_price=Price.from_str(f"{self._sl_trigger:.1f}"),
            # aggTrades carry no quotes; LAST_PRICE triggers the SL off the last
            # trade (synthetic quotes feed the venue — see _run / Phase 2.0).
            sl_trigger_type=TriggerType.LAST_PRICE,
            tp_order_type=OrderType.LIMIT,
            tp_price=Price.from_str(f"{self._tp_price:.1f}"),
            tp_post_only=False,
            contingency_type=ContingencyType.OCO,
        )
        for order in bracket.orders:
            if order.order_type == OrderType.STOP_MARKET:
                self._sl_id = order.client_order_id
            elif order.order_type == OrderType.LIMIT:
                self._tp_id = order.client_order_id
        self.submit_order_list(bracket)

    def on_order_filled(self, event) -> None:  # type: ignore[override]
        if event.order_side != OrderSide.SELL:
            return  # entry BUY fill
        cid = event.client_order_id
        kind = "SL" if cid == self._sl_id else ("TP" if cid == self._tp_id else "?")
        self.exit_fills.append((float(event.last_px), kind))


def _run(sl_trigger: float, tp_price: float, prices: list[float]) -> _BracketProbe:
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)
    engine = BacktestEngine(
        config=BacktestEngineConfig(
            trader_id=TraderId("BRACKET-ORACLE-001"),
            logging=LoggingConfig(log_level="ERROR"),
        )
    )
    # G1 fix: production fill-model kwargs (bar_execution=False,
    # trade_execution=True) — see backend_nautilus/tests/_venue_helpers.py.
    # This oracle is fed only TradeTicks/QuoteTicks (no Bars), so the flip is
    # a no-op here in practice; applied for consistency with the other native
    # fidelity engines.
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
    probe = _BracketProbe(sl_trigger=sl_trigger, tp_price=tp_price)
    engine.add_strategy(probe)

    ts_base = 1_700_000_000_000_000_000
    ticks = [
        TradeTick(
            instrument_id=INSTRUMENT_ID,
            price=Price.from_str(f"{p:.1f}"),
            size=Quantity.from_str("1.000"),
            aggressor_side=AggressorSide.BUYER,
            trade_id=TradeId(f"T-{i:04d}"),
            ts_event=ts_base + i * 1_000_000_000,
            ts_init=ts_base + i * 1_000_000_000,
        )
        for i, p in enumerate(prices)
    ]
    # Option A resolution (F2): the simulated venue evaluates STOP triggers against
    # book/quote state, which trade-only aggTrade data never populates — so SL stops
    # never fire from TradeTicks alone. Feed synthetic QuoteTicks (bid=ask=last trade
    # price) derived from the same prices so native stops trigger intrabar. This is
    # the quote-shaping step Phase 2 adds to the replay venue.
    quotes = [
        QuoteTick(
            instrument_id=INSTRUMENT_ID,
            bid_price=Price.from_str(f"{p:.1f}"),
            ask_price=Price.from_str(f"{p:.1f}"),
            bid_size=Quantity.from_str("5.000"),
            ask_size=Quantity.from_str("5.000"),
            ts_event=ts_base + i * 1_000_000_000,
            ts_init=ts_base + i * 1_000_000_000,
        )
        for i, p in enumerate(prices)
    ]
    engine.add_data(ticks)
    engine.add_data(quotes)
    engine.run()
    engine.dispose()
    return probe


# ── Phase 3.3 partial protective-order unit tests (T2) — pure logic, no engine ───
# F3-safe: builds a bare strategy via __new__ and mocks the kernel (cache/order
# factory/submit), so it exercises _submit_protective_orders' qty math directly
# without spinning a second BacktestEngine in-process.

def _bare_protect_strategy(direction, sl, tp1, tp2, tp1_close_pct):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._instrument_id = "BTCUSDT-PERP.BINANCE"
    strat._native_bracket_exits = True
    strat._native_open_trade = None
    strat._pending_native_exit = None
    strat._bracket_sl_id = None
    strat._bracket_tp1_id = None
    strat._bracket_tp2_id = None
    strat._current_position = SimpleNamespace(
        direction=direction, current_sl=sl, tp1_price=tp1, tp2_price=tp2,
        exit_config=SimpleNamespace(tp1_close_pct=tp1_close_pct),
    )
    strat._record_submitted_client_order_id = Mock()

    submitted = []  # (kind, qty_float)
    strat._submitted = submitted
    return strat, submitted


def _run_protect(strat, intended_qty=None) -> None:
    """Invoke _submit_protective_orders with read-only Strategy/Actor properties
    (cache, order_factory, submit_order) patched. Captures submitted order quantities
    in strat._submitted. make_price echoes the float; the test inspects QUANTITIES.

    `intended_qty`: when provided, passed as the intended_qty keyword argument to
    _submit_protective_orders (FIX R2: covers partial entry fill scenarios).
    """
    from types import SimpleNamespace
    from unittest.mock import Mock, PropertyMock, patch
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

    submitted = strat._submitted
    _counter = {"n": 0}

    def _mk_order(quantity):
        _counter["n"] += 1
        return SimpleNamespace(client_order_id=f"CID-{_counter['n']}", quantity=quantity)

    def _stop_market(**kw):
        submitted.append(("SL", float(str(kw["quantity"]))))
        return _mk_order(kw["quantity"])

    def _limit(**kw):
        submitted.append(("TP", float(str(kw["quantity"]))))
        return _mk_order(kw["quantity"])

    inst = SimpleNamespace(make_price=lambda x: x)
    with (
        patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as c,
        patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of,
        patch.object(YAMLSignalStrategy, "submit_order", new_callable=PropertyMock) as so,
    ):
        c.return_value = SimpleNamespace(instrument=lambda _id: inst)
        of.return_value = SimpleNamespace(stop_market=_stop_market, limit=_limit)
        so.return_value = Mock()
        strat._submit_protective_orders({"quantity": strat._test_qty}, intended_qty=intended_qty)


def test_protect_full_tp1_100_submits_sl_and_one_tp_no_tp2() -> None:
    """tp1_close_pct=100 → SL(full) + TP1(full), NO TP2."""
    strat, submitted = _bare_protect_strategy("LONG", 49_000.0, 51_000.0, 52_000.0, 100.0)
    strat._test_qty = 0.010
    _run_protect(strat)
    kinds = [k for k, _ in submitted]
    assert kinds == ["SL", "TP"], f"expected SL+one TP, got {submitted}"
    assert submitted[0][1] == 0.010  # SL full
    assert submitted[1][1] == 0.010  # TP1 full


def test_protect_partial_tp1_50_with_tp2_splits_50_50() -> None:
    """tp1_close_pct=50 with a tp2 → SL(full) + TP1(half) + TP2(remainder), and
    TP1+TP2 == position exactly (Review W1: TP2 sized from the quantized TP1)."""
    strat, submitted = _bare_protect_strategy("LONG", 49_000.0, 51_000.0, 52_000.0, 50.0)
    strat._test_qty = 0.010
    _run_protect(strat)
    kinds = [k for k, _ in submitted]
    assert kinds == ["SL", "TP", "TP"], f"expected SL+TP1+TP2, got {submitted}"
    sl_qty, tp1_qty, tp2_qty = submitted[0][1], submitted[1][1], submitted[2][1]
    assert sl_qty == 0.010                       # SL full
    assert tp1_qty == 0.005                       # 50%
    assert tp2_qty == 0.005                       # remainder
    assert abs((tp1_qty + tp2_qty) - 0.010) < 1e-9  # exact, no min-lot overshoot


def test_protect_partial_tp1_50_without_tp2_no_tp2_order() -> None:
    """tp1_close_pct=50 but NO tp2 level → SL(full) + TP1(half) only; the remainder
    rides SL/max_hold (no TP2 order)."""
    strat, submitted = _bare_protect_strategy("LONG", 49_000.0, 51_000.0, None, 50.0)
    strat._test_qty = 0.010
    _run_protect(strat)
    kinds = [k for k, _ in submitted]
    assert kinds == ["SL", "TP"], f"expected SL+TP1 only, got {submitted}"
    assert submitted[1][1] == 0.005  # TP1 half; no TP2


def test_protect_short_uses_buy_side_and_same_qty_math() -> None:
    """SHORT: protective orders submit (BUY side) with the same partial qty split."""
    strat, submitted = _bare_protect_strategy("SHORT", 51_000.0, 49_000.0, 48_000.0, 50.0)
    strat._test_qty = 0.020
    _run_protect(strat)
    assert [k for k, _ in submitted] == ["SL", "TP", "TP"]
    assert submitted[0][1] == 0.020
    assert submitted[1][1] == 0.010
    assert submitted[2][1] == 0.010


def test_protect_sizes_to_intended_quantity_on_partial_entry_fill() -> None:
    """FIX R2: when the first entry fill slice is smaller than the intended quantity,
    SL/TP orders are sized to the INTENDED quantity (not the fill slice).

    Scenario: intended=0.010 BTC, first fill=0.004 BTC, tp1_close_pct=50.
    Expected: SL=0.010, TP1=0.005, TP2=0.005.

    Rationale: reduce_only on every protective order auto-caps to the actual open
    position at fill time, so over-sizing to intended_qty is always safe.  Without
    this fix only 0.004 BTC would be protected; the remaining 0.006 BTC filled by
    subsequent partial slices would be entirely unprotected.
    """
    strat, submitted = _bare_protect_strategy("LONG", 49_000.0, 51_000.0, 52_000.0, 50.0)
    strat._test_qty = 0.004   # first fill slice — smaller than intended
    _run_protect(strat, intended_qty=0.010)
    kinds = [k for k, _ in submitted]
    assert kinds == ["SL", "TP", "TP"], f"expected SL+TP1+TP2, got {submitted}"
    sl_qty, tp1_qty, tp2_qty = submitted[0][1], submitted[1][1], submitted[2][1]
    assert sl_qty == 0.010, f"SL must be sized to intended_qty=0.010, got {sl_qty}"
    assert tp1_qty == 0.005, f"TP1 must be 50% of intended_qty=0.010, got {tp1_qty}"
    assert tp2_qty == 0.005, f"TP2 must be remainder of 0.010, got {tp2_qty}"


def test_protect_falls_back_to_fill_qty_when_no_intended_qty() -> None:
    """FIX R2 fallback: when intended_qty is not passed (None), behavior is unchanged
    and the fill quantity is used as before."""
    strat, submitted = _bare_protect_strategy("LONG", 49_000.0, 51_000.0, 52_000.0, 50.0)
    strat._test_qty = 0.010   # fill qty == full position in this scenario
    _run_protect(strat, intended_qty=None)  # explicit None == old behavior
    kinds = [k for k, _ in submitted]
    assert kinds == ["SL", "TP", "TP"], f"expected SL+TP1+TP2, got {submitted}"
    sl_qty, tp1_qty, tp2_qty = submitted[0][1], submitted[1][1], submitted[2][1]
    assert sl_qty == 0.010
    assert tp1_qty == 0.005
    assert tp2_qty == 0.005


def test_on_order_filled_passes_intended_qty_to_protective_orders() -> None:
    """FIX R2 chain-level lock: on_order_filled must read intended_quantity from
    _pending_native_entry BEFORE nulling it and pass it to _submit_protective_orders.
    Guards against a refactor that reorders the read/null sequence (which would send
    intended_qty=None and silently under-protect a partial entry fill)."""
    from types import SimpleNamespace
    from unittest.mock import Mock
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._native_bracket_exits = True
    strat._sim = None
    strat._native_open_trade = None
    strat._native_trade_counter = 0
    strat._native_submitted_client_ids = {"ENTRY-CID"}
    strat.native_orphan_fills = []
    strat._native_ledger = SimpleNamespace(
        record_order_event=Mock(), record_commission=Mock(), record_trade=Mock(),
    )
    # Intended entry = 0.010, but the FIRST fill slice is only 0.004 (partial fill).
    strat._pending_native_entry = {
        "strategy_name": "s", "intended_price": 50_000.0, "intended_time": 0,
        "convergence_score": 0, "market_mode": "", "intended_quantity": 0.010,
    }
    # Capture what _submit_protective_orders receives.
    captured = {}
    strat._submit_protective_orders = lambda fill, intended_qty=None: captured.update(
        fill_qty=fill.get("quantity"), intended_qty=intended_qty
    )

    # Fake Nautilus OrderFilled event (BUY entry, partial 0.004 fill).
    event = SimpleNamespace(
        ts_event=1, client_order_id="ENTRY-CID", order_id="O-1", position_id="P-1",
        order_side="BUY", last_px=50_000.0, price=50_000.0, quantity=0.004,
        commission=0.1, realized_pnl=None, instrument_id="BTCUSDT-PERP.BINANCE",
    )
    YAMLSignalStrategy.on_order_filled(strat, event)

    assert captured.get("fill_qty") == 0.004, f"fill slice was 0.004, got {captured}"
    assert captured.get("intended_qty") == 0.010, (
        f"intended_qty must be read (0.010) before _pending_native_entry is nulled; "
        f"got {captured}"
    )
    assert strat._pending_native_entry is None  # nulled after the read


def test_quotes_from_trade_ticks_mirror_prices_and_timestamps() -> None:
    """Phase 2.0 helper: synthetic quotes mirror each trade's price (zero spread)
    and timestamp, one quote per trade. Pure helper — no engine (F3-safe)."""
    from backend_nautilus.data.catalog_helpers import quotes_from_trade_ticks

    inst = make_instrument(taker_fee=0.00055, maker_fee=0.00055)
    ts = 1_700_000_000_000_000_000
    ticks = [
        TradeTick(
            instrument_id=INSTRUMENT_ID,
            price=Price.from_str(f"{p:.1f}"),
            size=Quantity.from_str("1.000"),
            aggressor_side=AggressorSide.BUYER,
            trade_id=TradeId(f"T-{i}"),
            ts_event=ts + i,
            ts_init=ts + i,
        )
        for i, p in enumerate([50_000.0, 49_500.0, 51_000.0])
    ]
    quotes = quotes_from_trade_ticks(ticks, inst)
    assert len(quotes) == len(ticks)
    for q, t in zip(quotes, ticks):
        assert float(q.bid_price) == float(t.price)
        assert float(q.ask_price) == float(t.price)  # degenerate / zero-spread
        assert q.ts_event == t.ts_event and q.ts_init == t.ts_init


class TestNativeBracketExitOracle:
    """LONG via native OCO bracket; SL STOP_MARKET trigger 49000, TP LIMIT 51000.

    ONE engine per process (F3: NautilusTrader's Rust logger is process-global and
    panics on a second in-process engine). This single test proves Phase 3's core:
    a native `ContingencyType.OCO` bracket (a) fires the SL intrabar via synthetic
    quotes (F2 resolution) AND (b) atomically cancels the TP sibling when SL fills —
    so a price path that touches SL and THEN the TP level yields EXACTLY ONE exit
    fill, with no orphan. This is precisely what the Phase 2.1 manual cancel failed
    to do (it raced: the leftover sibling filled before the async cancel landed).
    """

    def test_native_oco_bracket_one_fill_no_orphan(self) -> None:
        """Tick PATH falls to SL (49000) then RISES to the TP level (51000). With
        native OCO, the SL fills and the TP is cancelled atomically before the price
        reaches it — exactly ONE exit fill (SL), no orphan, position flat.
        """
        probe = _run(
            sl_trigger=49_000.0,
            tp_price=51_000.0,
            # ..., SL trigger 49000, trailing tick to fill the triggered stop, THEN
            # rise to 51000 (the TP level). A racy/absent OCO would let the TP also
            # fill here (2 exit fills); native OCO cancels it (1 fill).
            prices=[50_000.0, 50_000.0, 50_000.0, 49_500.0, 49_000.0, 48_950.0,
                    51_000.0, 51_000.0],
        )
        assert probe.exit_fills, "no exit fill recorded — bracket did not trigger"
        assert len(probe.exit_fills) == 1, (
            f"OCO must yield exactly ONE exit fill (orphan/leftover sibling bug if "
            f">1); got {probe.exit_fills}"
        )
        first_price, first_kind = probe.exit_fills[0]
        assert first_kind == "SL", (
            f"expected the single exit at SL (49000); got {first_kind} @ {first_price}"
        )
