"""REDESIGN (JD final round, owner-approved — mem #2679): the prior fix
round's baseline mechanism (`exit_fill_baseline` + row-cumulative
`exit_fill_quantity` subtraction) was a TIME-WINDOW heuristic AND its
creation-site lookup was dead code in production:

  `on_order_filled` called `self.cache.order(_cid)` where `_cid` is a plain
  ``str`` (`_event_value` unwraps `.value`). `Cache.order` is Cython-typed
  (`cpdef Order order(self, ClientOrderId client_order_id)`,
  cache.pyx:4632) -> raises TypeError for a str. The broad
  `except Exception` swallowed it -> `_bracket_leg_quantity` was ALWAYS None
  in any real kernel run -> every retry fell into the pre-fix
  `live_remaining * close_pct/100` over-close semantic. The ONLY reason the
  old tests passed was this file's OLD `_FakeCache.order()`, which coerced
  any type via `str()` — MORE PERMISSIVE than the real Cache, hiding the
  bug for two full JD rounds.

This file's `_FakeCache` now ENFORCES the real Cache contract (raises
TypeError unless given a real `ClientOrderId`) — see the class docstring
below. Reverting this tightening silently re-opens the same lying-green
hole.

THE REDESIGN replaces the baseline heuristic with the EXACT per-order value
Nautilus already tracks: `order.quantity - order.filled_qty` (both readonly
on every real `Order`, `base.pxd:99-103`). Both pending-dict shapes
(`_submit_native_exit`'s strategy-submitted shape and `on_order_filled`'s
bracket-fill shape) now stamp `"exit_client_order_id"` instead of
`"exit_fill_baseline"`; `_resubmit_pending_partial_exit`'s ELSE-branch looks
that order up in the cache (wrapped in `ClientOrderId`, mirroring the
existing correct pattern at lines 2497/3518) and computes the remainder
directly — no baseline bookkeeping needed. Each retry re-stamps
`exit_client_order_id` to the NEWLY submitted order, so a second/third
retry's own lookup is against the latest (correctly-sized) order and
self-corrects without carrying forward any cumulative arithmetic.

MUST run under .venv-nautilus:
    ./.venv-nautilus/Scripts/python.exe -m pytest \\
        backend_nautilus/tests/test_native_partial_exit_resubmit_bracket_baseline.py -v

Collection isolation: pytest.ini sets testpaths = backend/tests, so this file
(under backend_nautilus/tests/) is NOT collected by a bare `pytest` run.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

import pytest

from nautilus_trader.model.identifiers import ClientOrderId, InstrumentId

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.exit_manager import OpenPosition
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)


def _build_strategy(initial_capital: float = 1_000.0, leverage: int = 5) -> YAMLSignalStrategy:
    """Kernel-free strategy builder (mirrors test_native_exit_rejection._build_strategy)."""
    cfg = BacktestConfig(strategy_file="", initial_capital=initial_capital, leverage=leverage)
    return YAMLSignalStrategy(
        YAMLSignalStrategyConfig(
            strategies_dir="backend/signals/strategies",
            registry=RegistryAdapter(),
            backtest_config=cfg,
            execution_mode="nautilus_trade_fill",
        )
    )


def _open_position(direction: str = "LONG") -> OpenPosition:
    return OpenPosition(
        strategy_name="test_strategy",
        direction=direction,
        entry_price=100.0,
        entry_time_ms=1_000.0,
        initial_sl=95.0,
        current_sl=95.0,
        tp1_price=110.0,
        tp2_price=120.0,
        position_size_pct=100.0,
        convergence_score=80,
    )


class _FakeRejectedEvent:
    def __init__(self, reason: str = "MARGIN_INSUFFICIENT") -> None:
        self.reason = reason


class _FakeSubmittedOrder(dict):
    """Dict-like fake order (existing tests index it like `order["quantity"]`)
    that ALSO exposes `.client_order_id` as a real attribute, mirroring the
    real Nautilus `Order`. Needed so the redesigned retry logic (which reads
    `order.client_order_id` to re-stamp `pending["exit_client_order_id"]`
    after each resubmit) can be exercised end-to-end across MULTIPLE
    retries of the same leg."""

    def __init__(self, data: dict, client_order_id: str) -> None:
        super().__init__(data)
        self.client_order_id = client_order_id


class _FakeOrderFactory:
    def __init__(self) -> None:
        self.orders: list[dict] = []
        self._counter = 0

    def market(self, **kwargs) -> _FakeSubmittedOrder:
        self._counter += 1
        cid = f"RETRY{self._counter}-CID"
        order = _FakeSubmittedOrder(kwargs, cid)
        self.orders.append(order)
        return order


# ═══════════════════════════════════════════════════════════════════════
# Part A — creation-site integration: on_order_filled must stamp BOTH
# "quantity" (the leg's own total submitted intent) and
# "exit_client_order_id" (the leg's own order id) on the bracket-fill
# pending dict, using a CORRECTLY-WRAPPED cache.order() lookup. Drives the
# REAL YAMLSignalStrategy.on_order_filled, not a hand-rolled mirror probe
# (matches test_native_bracket_stale_pending_intended_price.py convention).
# ═══════════════════════════════════════════════════════════════════════


class _FakeOrder:
    def __init__(
        self, cid: str, quantity: float, filled_qty: float = 0.0, is_closed: bool = False,
    ) -> None:
        self.client_order_id = cid
        self.is_closed = is_closed
        self.quantity = quantity
        self.filled_qty = filled_qty


class _FakeCache:
    """Enforces the REAL ``Cache.order()`` contract. ``Cache.order`` is
    Cython-typed (``cpdef Order order(self, ClientOrderId client_order_id)``,
    ``cache.pyx:4632``) — passing a bare ``str`` raises ``TypeError`` there.
    The PRIOR fake in this file coerced any type via ``str()``, which is
    MORE PERMISSIVE than the real dependency and hid a production bug (the
    unwrapped-str lookup at the old ``on_order_filled`` call site) for two
    full JD rounds (mem #2679). This fake must NEVER be more lenient than
    the real Cache — that is the entire point of this file's redesign."""

    def __init__(self, orders: dict[str, "_FakeOrder"]) -> None:
        self._orders = orders

    def order(self, cid):
        if not isinstance(cid, ClientOrderId):
            raise TypeError(
                f"Cache.order() requires a ClientOrderId, got {type(cid).__name__} "
                f"({cid!r}) — mirrors the real Cython-typed cpdef signature."
            )
        return self._orders.get(str(cid))


def _build_bracket_strategy(tp1_order_qty: float = 1.0, tp1_filled_qty: float = 0.0) -> YAMLSignalStrategy:
    """Kernel-free (`__new__`) harness positioned at the exit-fill branch of
    `on_order_filled`, TP1 partial (tp1_close_pct=50 -> 50% of entry 2.0 =
    1.0, matching the worked-proof numbers in this file's docstring)."""
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._native_bracket_exits = True
    strat._sim = None
    strat._native_submitted_client_ids = {"TP1-CID", "SL-CID", "TP2-CID"}
    strat.native_orphan_fills = []
    strat._native_ledger = SimpleNamespace(
        record_order_event=Mock(), record_commission=Mock(), record_trade=Mock(),
    )
    strat._native_last_realized_pnl = 0.0
    strat._native_trade_counter = 1
    strat._native_exit_rejection_count = 0
    strat._native_partial_close_no_cache_warned_positions = set()
    strat._bracket_sl_id = "SL-CID"
    strat._bracket_tp1_id = "TP1-CID"
    strat._bracket_tp2_id = "TP2-CID"
    strat._pending_native_exit = None
    strat._pending_native_exit_reason = None
    strat._current_position = SimpleNamespace(
        direction="LONG",
        current_sl=95_000.0, tp1_price=110_000.0, tp2_price=120_000.0,
        exit_config=SimpleNamespace(tp1_close_pct=50.0),
    )
    strat._native_open_trade = {
        "id": 1,
        "entry_side": "BUY",
        "position_id": "P-1",
        "entry_position_id": "P-1",
        "entry_quantity": 2.0,
        "status": "OPEN",
    }
    orders = {
        "SL-CID": _FakeOrder("SL-CID", quantity=2.0),
        "TP1-CID": _FakeOrder("TP1-CID", quantity=tp1_order_qty, filled_qty=tp1_filled_qty),
        "TP2-CID": _FakeOrder("TP2-CID", quantity=1.0),
    }
    strat._fake_cache = _FakeCache(orders)
    strat.cancel_order = Mock()
    return strat


def _fill_event(*, cid: str, qty: float, price: float, ts: int):
    return SimpleNamespace(
        ts_event=ts, client_order_id=cid, order_id=f"O-{cid}",
        position_id="P-1", order_side="SELL", last_px=price, price=price,
        last_qty=qty, commission=0.05, realized_pnl=None,
        instrument_id="BTCUSDT-PERP.BINANCE",
    )


def _run_on_order_filled(strat, event):
    with patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as c:
        c.return_value = strat._fake_cache
        YAMLSignalStrategy.on_order_filled(strat, event)


def test_bracket_fill_creation_stamps_quantity_and_exit_client_order_id():
    """First TP1 slice fills 0.4 of the leg's 1.0 total order intent. The
    freshly-created pending dict must carry the leg's OWN total intent (1.0,
    from `order.quantity`, looked up via a CORRECTLY-WRAPPED
    `cache.order(ClientOrderId(...))`) as "quantity", AND this leg's own
    client_order_id ("TP1-CID") as "exit_client_order_id" — the field that
    replaces the deleted `exit_fill_baseline` heuristic. Against the OLD
    (unwrapped) `self.cache.order(_cid)` call site, the TIGHTENED
    `_FakeCache` now raises TypeError, so this is also the RED-proof test
    for the dead-code bug (see the fix-round evidence in the PR/commit)."""
    strat = _build_bracket_strategy(tp1_order_qty=1.0, tp1_filled_qty=0.4)

    _run_on_order_filled(
        strat, _fill_event(cid="TP1-CID", qty=0.4, price=110_000.0, ts=1_000)
    )

    assert strat._pending_native_exit is not None
    assert strat._pending_native_exit["source"] == "bracket_fill"
    assert strat._pending_native_exit["reason"] == "take_profit_1"
    assert strat._pending_native_exit["quantity"] == pytest.approx(1.0), (
        "must be the TP1 order's own total intent (order.quantity), not the "
        "partial fill quantity (0.4) nor the live remaining exposure"
    )
    assert strat._pending_native_exit["exit_client_order_id"] == "TP1-CID"
    # And the trade's cumulative exit_fill_quantity DOES fold in this fill.
    assert strat._native_open_trade["exit_fill_quantity"] == pytest.approx(0.4)


def test_bracket_fill_creation_exit_client_order_id_independent_of_prior_sibling_leg_fills():
    """The stamped "exit_client_order_id" is THIS leg's own order id — it
    must be correct regardless of whether the trade's cumulative
    `exit_fill_quantity` already carries a PRIOR (different) leg's fills.
    Unlike the deleted baseline mechanism, the redesign never reads the
    cumulative row value at all for this field, so a sibling leg's prior
    fills cannot contaminate it."""
    strat = _build_bracket_strategy(tp1_order_qty=1.0, tp1_filled_qty=0.4)
    strat._native_open_trade["exit_fill_quantity"] = 0.15  # a prior leg's fill

    _run_on_order_filled(
        strat, _fill_event(cid="TP1-CID", qty=0.4, price=110_000.0, ts=1_000)
    )

    assert strat._pending_native_exit["exit_client_order_id"] == "TP1-CID"
    assert strat._native_open_trade["exit_fill_quantity"] == pytest.approx(0.55)


# ═══════════════════════════════════════════════════════════════════════
# Part B — single reject after a partial fill of the SAME leg order. The
# ELSE-branch of `_resubmit_pending_partial_exit` must look up the order via
# `exit_client_order_id` and compute `quantity - filled_qty` directly.
# ═══════════════════════════════════════════════════════════════════════


def test_bracket_shape_single_reject_after_partial_fill_resubmits_remainder_not_08(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Worked proof: leg intent 1.0 (50% of 2.0), 0.4 already filled of the
    SAME order (order.filled_qty=0.4), live remaining 1.6 -> exact per-order
    remainder = 1.0 - 0.4 = 0.6, clamped to the 1.6 live remaining (no-op).
    The old (pre-redesign, and pre-that dead-code-buggy) paths could send
    0.8 (IF-branch: 1.6*0.5) or the untouched 1.0 (no fill-awareness at
    all) — never 0.6."""
    strategy = _build_strategy()
    strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    strategy._current_position = _open_position("LONG")
    strategy._native_open_trade = {
        "entry_quantity": 2.0,
        "exit_fill_quantity": 0.4,
        "remaining_quantity": 1.6,
    }
    strategy._pending_native_exit = {
        "reason": "take_profit_1",
        "close_pct": 50.0,
        "source": "bracket_fill",
        "intended_price": 110.0,
        "exit_price": 110.0,
        "quantity": 1.0,
        "exit_client_order_id": "TP1-CID",
        "intended_time": 1_000.0,
    }
    fake_cache = _FakeCache({"TP1-CID": _FakeOrder("TP1-CID", quantity=1.0, filled_qty=0.4)})
    monkeypatch.setattr(YAMLSignalStrategy, "cache", property(lambda self: fake_cache), raising=False)
    factory = _FakeOrderFactory()
    monkeypatch.setattr(YAMLSignalStrategy, "order_factory", property(lambda self: factory), raising=False)
    submitted: list[dict] = []
    monkeypatch.setattr(YAMLSignalStrategy, "submit_order", lambda self, order: submitted.append(order), raising=True)
    strategy.close_all_positions = lambda iid: pytest.fail("partial retry must not flatten")

    strategy.on_order_rejected(_FakeRejectedEvent("REDUCE_ONLY_REJECT"))

    assert len(submitted) == 1
    assert submitted[0]["reduce_only"] is True
    assert str(submitted[0]["quantity"]) == "0.600", (
        f"expected 0.6 (1.0 leg intent - 0.4 order.filled_qty), got "
        f"{submitted[0]['quantity']}"
    )
    assert strategy._pending_native_exit is not None
    # The retry re-stamps exit_client_order_id to the NEWLY submitted order
    # so a SECOND retry looks up the correct (latest) order's fill state.
    assert strategy._pending_native_exit["exit_client_order_id"] != "TP1-CID"


# ═══════════════════════════════════════════════════════════════════════
# Part C — two rejects with a fill in between. Each retry re-stamps
# "exit_client_order_id" to the newest submitted order, so the SECOND
# retry's lookup is against that order's OWN quantity/filled_qty — no
# cumulative bookkeeping required.
# ═══════════════════════════════════════════════════════════════════════


def test_bracket_shape_two_rejects_with_fill_between_resubmits_05(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """entry 2.0, tp1 50% -> leg intent 1.0. TP1-CID already filled 0.2
    (exit_fill_quantity=0.2, remaining=1.8). Reject #1: lookup TP1-CID
    (quantity=1.0, filled=0.2) -> remainder 0.8, clamped to 1.8 -> sends
    0.8; pending re-stamped to the new order (RETRY1-CID). That retry order
    itself then fills 0.3 more (exit_fill_quantity=0.5, remaining=1.5;
    RETRY1-CID now has filled_qty=0.3 of its own 0.8 quantity). Reject #2:
    lookup RETRY1-CID -> remainder 0.8-0.3=0.5, clamped to 1.5 -> sends 0.5.
    0.5 is the TRUE total remainder (1.0 - 0.2 - 0.3), reached with NO
    baseline arithmetic at all — each retry order's own remainder already
    IS the leg's true remainder, since every retry resizes down to exactly
    what was left."""
    strategy = _build_strategy()
    strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    strategy._current_position = _open_position("LONG")
    strategy._native_open_trade = {
        "entry_quantity": 2.0,
        "exit_fill_quantity": 0.2,
        "remaining_quantity": 1.8,
    }
    strategy._pending_native_exit = {
        "reason": "take_profit_1",
        "close_pct": 50.0,
        "source": "bracket_fill",
        "intended_price": 110.0,
        "exit_price": 110.0,
        "quantity": 1.0,
        "exit_client_order_id": "TP1-CID",
        "intended_time": 1_000.0,
    }
    fake_orders = {"TP1-CID": _FakeOrder("TP1-CID", quantity=1.0, filled_qty=0.2)}
    fake_cache = _FakeCache(fake_orders)
    monkeypatch.setattr(YAMLSignalStrategy, "cache", property(lambda self: fake_cache), raising=False)
    factory = _FakeOrderFactory()
    monkeypatch.setattr(YAMLSignalStrategy, "order_factory", property(lambda self: factory), raising=False)
    submitted: list[dict] = []
    monkeypatch.setattr(YAMLSignalStrategy, "submit_order", lambda self, order: submitted.append(order), raising=True)
    strategy.close_all_positions = lambda iid: pytest.fail("partial retry must not flatten")

    # Reject #1.
    strategy.on_order_rejected(_FakeRejectedEvent("REDUCE_ONLY_REJECT"))
    assert len(submitted) == 1
    assert str(submitted[0]["quantity"]) == "0.800"
    retry1_cid = strategy._pending_native_exit["exit_client_order_id"]
    assert retry1_cid != "TP1-CID"

    # That 0.8 retry order fills 0.3 more (partial slice of the retried order).
    fake_orders[retry1_cid] = _FakeOrder(retry1_cid, quantity=0.8, filled_qty=0.3)
    strategy._native_open_trade["exit_fill_quantity"] = 0.5
    strategy._native_open_trade["remaining_quantity"] = 1.5

    # Reject #2.
    strategy.on_order_rejected(_FakeRejectedEvent("REDUCE_ONLY_REJECT"))
    assert len(submitted) == 2
    assert str(submitted[1]["quantity"]) == "0.500", (
        f"expected 0.5 (0.8 retry-order intent - 0.3 filled of THAT order), "
        f"got {submitted[1]['quantity']}"
    )


# ═══════════════════════════════════════════════════════════════════════
# Part D — fallback when the order lookup fails at retry time (evicted /
# not found in cache). Must not stay silent: logs a WARNING and degrades to
# the conservative original-intent-clamped-to-live-remaining path.
# ═══════════════════════════════════════════════════════════════════════


def test_bracket_shape_retry_lookup_miss_falls_back_with_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """If the stamped `exit_client_order_id` is not resolvable in the cache
    at retry time, the retry must NOT silently degrade — it logs a WARNING
    and falls back to the original leg intent (1.0) clamped to live
    remaining (1.6) -> 1.0. This is LESS PRECISE than the per-order lookup
    (it does not discount the 0.4 already filled of this leg), and that
    imprecision is disclosed via the WARNING, not hidden."""
    strategy = _build_strategy()
    strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    strategy._current_position = _open_position("LONG")
    strategy._native_open_trade = {
        "entry_quantity": 2.0,
        "exit_fill_quantity": 0.4,
        "remaining_quantity": 1.6,
    }
    strategy._pending_native_exit = {
        "reason": "take_profit_1",
        "close_pct": 50.0,
        "source": "bracket_fill",
        "intended_price": 110.0,
        "exit_price": 110.0,
        "quantity": 1.0,
        "exit_client_order_id": "MISSING-CID",
        "intended_time": 1_000.0,
    }
    fake_cache = _FakeCache({})  # MISSING-CID is not present -> lookup miss
    monkeypatch.setattr(YAMLSignalStrategy, "cache", property(lambda self: fake_cache), raising=False)
    factory = _FakeOrderFactory()
    monkeypatch.setattr(YAMLSignalStrategy, "order_factory", property(lambda self: factory), raising=False)
    submitted: list[dict] = []
    monkeypatch.setattr(YAMLSignalStrategy, "submit_order", lambda self, order: submitted.append(order), raising=True)
    strategy.close_all_positions = lambda iid: pytest.fail("partial retry must not flatten")

    with caplog.at_level("WARNING"):
        strategy.on_order_rejected(_FakeRejectedEvent("REDUCE_ONLY_REJECT"))

    assert len(submitted) == 1
    assert str(submitted[0]["quantity"]) == "1.000"
    assert any(
        "MISSING-CID" in rec.message for rec in caplog.records
    ), "a cache-lookup-miss fallback must be logged at WARNING with the reason, not silent"


def test_bracket_shape_normal_path_no_fills_before_retry_is_bit_identical(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Determinism guard: with NO fill of this leg before the retry AND no
    resolvable "quantity"/order at all (creation-time lookup failed, e.g.
    kernel-less harness -> IF-branch fallback), the fallback must resubmit
    the bit-identical original intent — matches today's behavior exactly.
    No cache is configured (self.cache stays the default None on this
    unregistered strategy), so this never reaches the ELSE-branch lookup."""
    strategy = _build_strategy()
    strategy._instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    strategy._current_position = _open_position("LONG")
    strategy._native_open_trade = {
        "entry_quantity": 2.0,
        "remaining_quantity": 2.0,
    }
    strategy._pending_native_exit = {
        "reason": "take_profit_1",
        "close_pct": 50.0,
        "source": "bracket_fill",
        "intended_price": 110.0,
        "exit_price": 110.0,
        "intended_time": 1_000.0,
    }
    factory = _FakeOrderFactory()
    monkeypatch.setattr(YAMLSignalStrategy, "order_factory", property(lambda self: factory), raising=False)
    submitted: list[dict] = []
    monkeypatch.setattr(YAMLSignalStrategy, "submit_order", lambda self, order: submitted.append(order), raising=True)
    strategy.close_all_positions = lambda iid: pytest.fail("partial retry must not flatten")

    strategy.on_order_rejected(_FakeRejectedEvent("REDUCE_ONLY_REJECT"))

    assert len(submitted) == 1
    assert str(submitted[0]["quantity"]) == "1.000"
