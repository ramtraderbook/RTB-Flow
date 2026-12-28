"""T1 — real entry-path tests for position exposure and open-loss price.

Drives the strategy's real entry path (`on_bar` / `on_trade_tick` ->
`_evaluate` -> `_submit_native_entry` / `_flush_deferred_native_entry`) for
market, LIMIT GTX, FOK and IOC, bar-close and interval evaluation, LONG and
SHORT.  No network, no orders, no credentials.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.registry.bridge import RegistryBridge
from backend_nautilus.signals.context_evaluator import ContextEvaluator
from backend_nautilus.signals.market_mode import MarketModeClassifier
from backend_nautilus.signals.strategy_loader import load_strategies
from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
    _4H_AGG,
    _4H_STEP,
    _5M_AGG,
    _5M_STEP,
)
from backend_nautilus.tests.test_intrabar_evaluation import (
    _BASE_MS,
    _make_5m_bar,
    _make_trade_tick,
)
from backend_nautilus.tests.test_on_change_evaluation import (
    _valid_context,
    _write_yaml,
)

INSTRUMENT_ID = "BTCUSDT-PERP.BINANCE"


class _FakeOrder:
    def __init__(self, *, client_order_id, quantity=None, price=None, tags=None,
                 order_type="MARKET", side=None):
        self.client_order_id = client_order_id
        self.quantity = quantity
        self.leaves_qty = quantity
        self.filled_qty = 0.0
        self.price = price
        self.tags = tags or []
        self.is_closed = False
        self.is_reduce_only = False
        self.status = None
        self.order_type = order_type
        self.side = side
        self.venue_order_id = "V-1"


class _FakeClock:
    timer_names: list[str] = []

    def timestamp_ns(self):
        return _BASE_MS * 1_000_000

    def set_time_alert_ns(self, *_a, **_k):
        return None

    def cancel_timer(self, *_a, **_k):
        return None


class _FakeCache:
    def __init__(self, instrument):
        self._instrument = instrument
        self.open_orders = []
        self.raise_on_orders_open = False

    def instrument(self, _iid=None):
        return self._instrument

    def orders_open(self, instrument_id=None, **_kw):
        if self.raise_on_orders_open:
            raise RuntimeError("cache unavailable")
        return list(self.open_orders)

    def order(self, _cid):
        return None


class _ProbeFactory:
    def __init__(self):
        self.orders = []
        self.market_calls = []
        self.limit_calls = []

    def _new(self, *, quantity, price=None, tags=None, order_type="MARKET", side=None, **kw):
        cid = f"CID-{len(self.orders) + 1}"
        order = _FakeOrder(
            client_order_id=cid, quantity=quantity, price=price, tags=tags,
            order_type=order_type, side=side,
        )
        self.orders.append(order)
        return order

    def market(self, instrument_id=None, order_side=None, quantity=None, tags=None, **kw):
        self.market_calls.append({"side": order_side, "quantity": quantity, "tags": tags, **kw})
        return self._new(quantity=quantity, tags=tags, order_type="MARKET", side=order_side)

    def limit(self, instrument_id=None, order_side=None, quantity=None, price=None,
              post_only=False, time_in_force=None, tags=None, **kw):
        self.limit_calls.append({
            "side": order_side, "quantity": quantity, "price": price,
            "post_only": post_only, "tif": time_in_force, "tags": tags, **kw,
        })
        return self._new(
            quantity=quantity, price=price, tags=tags, order_type="LIMIT", side=order_side,
        )


class _ProbeStrategy(YAMLSignalStrategy):
    @property
    def clock(self):
        return self._probe_clock

    @property
    def cache(self):
        return self._probe_cache

    @property
    def order_factory(self):
        return self._probe_factory

    @property
    def portfolio(self):
        return SimpleNamespace(net_position=lambda _iid: 0.0)


def _build_probe(
    tmp_path, name, *, mode, direction, entry_order, gate, qty,
):
    from nautilus_trader.model.identifiers import InstrumentId
    from nautilus_trader.test_kit.providers import TestInstrumentProvider

    evaluation = (
        {"mode": "interval", "interval_seconds": 1}
        if mode == "interval"
        else {"mode": "bar_close"}
    )
    extra = {
        "cooldown_seconds": 0,
        "max_daily_trades": 100,
        "exit_config": {
            "trailing": {"enabled": False},
            "tp1_close_pct": 50.0,
            "context_invalidation": False,
            "max_hold_seconds": 0,
        },
    }
    if entry_order == "limit":
        extra["execution"] = {
            "entry_order": "limit",
            "entry_offset_bps": 0,
            "entry_timeout_seconds": 30,
        }
    elif entry_order in ("limit_fok", "limit_ioc"):
        extra["execution"] = {
            "entry_order": entry_order,
            "max_slippage_bps": 10,
        }
    _write_yaml(
        tmp_path,
        name,
        evaluation=evaluation,
        direction=direction,
        required=[{
            "module": "general",
            "indicator": "ohlcv_close",
            "operator": ">",
            "value": 0,
            "description": "always true probe condition",
        }],
        extra=extra,
    )
    adapter = RegistryAdapter()
    cfg = YAMLSignalStrategyConfig(
        strategies_dir=str(tmp_path),
        registry=adapter,
        backtest_mode="precise",
        backtest_config=BacktestConfig(
            strategy_file=str(tmp_path),
            strategy_name=name,
            execution_mode="nautilus_trade_fill",
            initial_capital=10_000.0,
            leverage=5,
            native_bracket_exits=True,
            liquidation_halt_enabled=False,
            funding_settlement_enabled=False,
        ),
        strategy_name=name,
        execution_mode="nautilus_trade_fill",
        live_mode=False,
    )
    strat = _ProbeStrategy(cfg)
    instrument = TestInstrumentProvider.btcusdt_perp_binance()
    factory = _ProbeFactory()
    strat._probe_clock = _FakeClock()
    strat._probe_cache = _FakeCache(instrument)
    strat._probe_factory = factory
    strat._sim = None
    strat._native_bracket_exits = True
    strat._instrument_id = InstrumentId.from_str(INSTRUMENT_ID)
    strat._intrabar_replay_quotes_loaded = True
    strat._maker_replay_quotes_loaded = True
    strat._evaluation_scope_validated = True
    strat._strategies = load_strategies(str(tmp_path), strategy_name=name, strict=True)
    strat._evaluation_config_cache = None
    strat._bridge = RegistryBridge(adapter, mode="precise")
    mm = MarketModeClassifier(strat._bridge)
    mm._backtest_mode = True
    strat._market_mode = mm
    ce = ContextEvaluator(strat._bridge, mm)
    ce._backtest_mode = True
    strat._context_evaluator = ce
    te = TriggerEvaluator(strat._bridge, freshness_tracker=None)
    te._backtest_mode = True
    te._backtest_mode_str = "precise"
    strat._trigger_evaluator = te
    strat._freshness_tracker = None
    from nautilus_trader.model.data import BarSpecification, BarType
    from nautilus_trader.model.enums import BarAggregation, PriceType
    iid = InstrumentId.from_str(INSTRUMENT_ID)
    strat._bar_type_5m = BarType(iid, BarSpecification(_5M_STEP, _5M_AGG, PriceType.LAST))
    strat._bar_type_4h = BarType(iid, BarSpecification(_4H_STEP, _4H_AGG, PriceType.LAST))
    strat._context = _valid_context(_BASE_MS)
    strat._config.execution_gate = gate
    strat._native_entry_quantity = lambda sig, price: float(qty)
    submitted = []
    strat.submit_order = lambda order: submitted.append(order)
    adapter.set("ohlcv_close", 50_000.0)
    return strat, submitted, factory


def _drive_entry(strat, mode, entry_order, *, price=50_000.0, ts_ms=_BASE_MS):
    if mode == "bar_close":
        strat.on_bar(_make_5m_bar(ts_ms * 1_000_000, price))
        return
    strat.on_trade_tick(_make_trade_tick(ts_ms * 1_000_000, price))
    if strat._deferred_native_entry is None:
        return
    if entry_order in ("limit_fok", "limit_ioc"):
        strat.on_quote_tick(SimpleNamespace(
            ts_event=(ts_ms + 10) * 1_000_000,
            bid_price=price, ask_price=price,
            bid_size=1.0, ask_size=1.0,
        ))
    elif mode == "interval":
        strat.on_trade_tick(_make_trade_tick((ts_ms + 10) * 1_000_000, price))


def _gate(*, max_position=500.0, max_daily_loss=1_000.0, ledger=None):
    from backend_nautilus.live.execution_gate import ExecutionGate

    return ExecutionGate(
        enabled=True,
        dry_run=False,
        max_position_usdt=max_position,
        max_daily_loss_usdt=max_daily_loss,
        max_leverage=5,
        session_start_equity=10_000.0,
        daily_loss_ledger=ledger,
    )


# ── Point 1: the order being judged is never part of existing exposure ─────

_COMBOS = [
    ("bar_close", "market"),
    ("bar_close", "limit"),
    ("interval", "market"),
    ("interval", "limit"),
    ("interval", "limit_fok"),
    ("interval", "limit_ioc"),
]


@pytest.mark.parametrize("mode,entry_order", _COMBOS)
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_entry_being_judged_not_counted_as_existing_exposure(
    tmp_path, mode, entry_order, direction,
):
    name = f"self_{mode}_{entry_order}_{direction}"
    gate = _gate(max_position=500.0)
    strat, submitted, factory = _build_probe(
        tmp_path, name, mode=mode, direction=direction,
        entry_order=entry_order, gate=gate, qty=0.008,  # 400 USDT @ 50k
    )
    _drive_entry(strat, mode, entry_order)
    assert gate.last_block_reason is None, gate.last_block_reason
    assert len(submitted) == 1, (gate.last_block_reason, strat._entry_refusals_by_reason)
    expected_side = "BUY" if direction == "LONG" else "SELL"
    side_name = getattr(submitted[0].side, "name", str(submitted[0].side))
    assert str(side_name).upper() == expected_side


@pytest.mark.parametrize("entry_order", ["market", "limit"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_two_real_entries_still_add_up_against_position_cap(
    tmp_path, entry_order, direction,
):
    name = f"add_{entry_order}_{direction}"
    gate = _gate(max_position=500.0)
    strat, submitted, _ = _build_probe(
        tmp_path, name, mode="bar_close", direction=direction,
        entry_order=entry_order, gate=gate, qty=0.006,  # 300 USDT @ 50k
    )
    # Existing open position worth 300 USDT.
    strat._native_open_trade = {
        "status": "OPEN",
        "entry_quantity": 0.006,
        "entry_price": 50_000.0,
        "entry_side": "BUY" if direction == "LONG" else "SELL",
    }
    _drive_entry(strat, "bar_close", entry_order)
    assert submitted == []
    assert gate.last_block_reason == "over_position_cap"


@pytest.mark.parametrize("entry_order", ["market", "limit"])
def test_two_real_entries_add_up_allows_under_cap(tmp_path, entry_order):
    name = f"under_{entry_order}"
    gate = _gate(max_position=500.0)
    strat, submitted, _ = _build_probe(
        tmp_path, name, mode="bar_close", direction="LONG",
        entry_order=entry_order, gate=gate, qty=0.006,  # 300 USDT
    )
    # Existing open position worth 200 USDT.
    strat._native_open_trade = {
        "status": "OPEN",
        "entry_quantity": 0.004,
        "entry_price": 50_000.0,
        "entry_side": "BUY",
    }
    _drive_entry(strat, "bar_close", entry_order)
    assert gate.last_block_reason is None
    assert len(submitted) == 1


def test_partial_fill_working_entry_and_filled_part_do_not_double_count(tmp_path):
    name = "partial_overlap"
    gate = _gate(max_position=500.0)
    strat, _, _ = _build_probe(
        tmp_path, name, mode="bar_close", direction="LONG",
        entry_order="limit", gate=gate, qty=0.008,
    )
    # Opened filled half (200 USDT) plus a working entry whose own quantity
    # already shows zero remaining leaves (full fill just landed, pointer not
    # yet cleared): existing exposure must be the 400 USDT total, never 800.
    strat._native_open_trade = {
        "status": "OPEN",
        "entry_quantity": 0.008,
        "entry_price": 50_000.0,
        "entry_side": "BUY",
    }
    strat._limit_entry = SimpleNamespace(
        order=SimpleNamespace(
            client_order_id="CID-PARTIAL",
            is_closed=False,
            quantity=0.008,
            leaves_qty=0.0,
            price=50_000.0,
        ),
    )
    exposure = strat._native_gate_existing_exposure_usdt(50_000.0)
    assert exposure == pytest.approx(400.0)


# ── Point 4: open loss uses the newest of trade, quote and book by time ───

def _ledger_for(tmp_path):
    from backend_nautilus.live.daily_loss_ledger import (
        DailyLossLedger, default_ledger_path,
    )
    path = default_ledger_path(tmp_path, "testnet", "price-acct")
    return DailyLossLedger(path, lane="testnet", account="price-acct")


@pytest.mark.parametrize("newest_source", ["trade", "quote", "book"])
def test_open_loss_uses_newest_price_by_time(tmp_path, newest_source):
    name = f"newest_{newest_source}"
    ledger = _ledger_for(tmp_path)
    try:
        gate = _gate(max_position=1_000_000.0, max_daily_loss=2_800.0, ledger=ledger)
        strat, submitted, _ = _build_probe(
            tmp_path, name, mode="bar_close", direction="LONG",
            entry_order="market", gate=gate, qty=0.008,
        )
        strat._native_open_trade = {
            "status": "OPEN",
            "entry_quantity": 1.0,
            "entry_price": 52_000.0,
            "entry_side": "BUY",
        }
        # The newest observation is safe (51k -> loss 1000 < 2800); older
        # observations breach (49k -> loss 3000 >= 2800). Only picking the newest
        # by time allows the entry; picking trade first refuses it.
        base_ns = _BASE_MS * 1_000_000
        observations = {
            "trade": (49_000.0, base_ns + 1_000_000),
            "quote": (49_000.0, base_ns + 2_000_000),
            "book": (49_000.0, base_ns + 3_000_000),
        }
        observations[newest_source] = (51_000.0, base_ns + 10_000_000)
        strat._last_trade_price, strat._last_trade_ts_ns = observations["trade"]
        strat._last_quote_price, strat._last_quote_ts_ns = observations["quote"]
        strat._last_book_price, strat._last_book_ts_ns = observations["book"]
        strat._bridge._adapter.set("ohlcv_close", 51_000.0)
        _drive_entry(strat, "bar_close", "market")
        assert gate.last_block_reason is None, gate.last_block_reason
        assert len(submitted) == 1
    finally:
        ledger.close()


def test_open_loss_refuses_when_newest_observation_breaches_even_if_oldest_safe(tmp_path):
    name = "newest_breach"
    ledger = _ledger_for(tmp_path)
    try:
        gate = _gate(max_position=1_000_000.0, max_daily_loss=2_800.0, ledger=ledger)
        strat, submitted, _ = _build_probe(
            tmp_path, name, mode="bar_close", direction="LONG",
            entry_order="market", gate=gate, qty=0.008,
        )
        strat._native_open_trade = {
            "status": "OPEN",
            "entry_quantity": 1.0,
            "entry_price": 52_000.0,
            "entry_side": "BUY",
        }
        base_ns = _BASE_MS * 1_000_000
        strat._last_trade_price = 51_000.0
        strat._last_trade_ts_ns = base_ns + 1_000_000
        strat._last_quote_price = 51_000.0
        strat._last_quote_ts_ns = base_ns + 2_000_000
        strat._last_book_price = 49_000.0
        strat._last_book_ts_ns = base_ns + 10_000_000
        strat._bridge._adapter.set("ohlcv_close", 49_000.0)
        _drive_entry(strat, "bar_close", "market")
        assert submitted == []
        assert gate.last_block_reason == "kill_switch_triggered"
    finally:
        ledger.close()


def test_quote_tick_records_quote_price_for_gate(tmp_path):
    name = "quote_price_recorded"
    strat, _, _ = _build_probe(
        tmp_path, name, mode="bar_close", direction="LONG",
        entry_order="market", gate=_gate(), qty=0.008,
    )
    strat._native_open_trade = {
        "status": "OPEN", "entry_quantity": 1.0, "entry_price": 52_000.0,
        "entry_side": "BUY",
    }
    base_ns = _BASE_MS * 1_000_000
    strat._last_trade_price = 51_000.0
    strat._last_trade_ts_ns = base_ns + 1_000_000
    strat._bridge._adapter.set("ohlcv_close", None)
    strat.on_quote_tick(SimpleNamespace(
        ts_event=base_ns + 3_000_000, bid_price=49_000.0, ask_price=49_002.0,
        bid_size=1.0, ask_size=1.0,
    ))
    # Newest observation is the quote (49,001 mid) -> loss 2,999 > 1000 loss
    # at the older trade price (51k loss 1,000) would give.
    assert strat._native_open_loss_usdt() == pytest.approx(2_999.0)
