"""Real-engine, bit-identical proof for the CHUNKED sub-window day-loop on
the MOTIVATING case: a raw-L2/LayeringActor scenario, driven by a REAL
`nautilus_trader.backtest.engine.BacktestEngine` (not `MagicMock`).

JD round2 fix W4(a). The round-1 OLD-vs-NEW byte-identical proof
(`sdd/nautilus-l2-depth-feed-layering-pilot/jd-fix-round1-dayloop`) was run
only for `momentum_long` — a `depth_active` strategy (DepthSnapshotActor/
WallActor/StackingActor), NOT `raw_l2_active` (no `layering_*` reference).
The RAW_L2/LayeringActor chunked path — the whole reason for this redesign
(the ~28GB/day OOM measured for a ~1000-level/side book) — had only
`MagicMock` accounting tests
(`test_dayloop_subwindow_chunking.py::TestMockedEngineSideRAMBound`), never
a real `BacktestEngine` comparison. This file closes that gap.

Scenario: a hand-built `RawL2Snapshot` sequence spaced so the LAST of 4
static-layering blocks (the one that crosses `DYNAMIC_MIN_MOVES=3` and
activates `layering_dynamic_active`/`layering_signal="BULLISH"`) lands in the
sub-window AFTER a `<=20min` sub-window boundary, while the first 3 blocks
land BEFORE it. If `LayeringActor._block_history` (in-actor state) did not
survive the `run(streaming=True)`+`clear_data()` cycle boundary, the 4th
block's `_detect_dynamic_layering()` lookback (120s window) would find only
itself in `_block_history` (moves=0) and NEVER activate — a real, teeth-y
divergence between the CHUNKED run and a SINGLE-SHOT run over the identical
data. A probe `Strategy` (mirrors `test_native_bracket_exits.py`'s
`_BracketProbe`) submits a native OCO bracket (MARKET entry + STOP_MARKET SL
+ LIMIT TP) the instant it observes `layering_signal == "BULLISH"` via the
SAME `RegistryAdapter` the `LayeringActor` publishes to — so the entry and
its bracket orders open in one sub-window and must survive into a LATER
sub-window (a second boundary) for the TP fill, proving open-position/
working-order continuity across `run()`/`clear_data()` cycles for a REAL
trade, not just actor-internal state.

Both the CHUNKED run (`_run_day_chunked_by_subwindow`, production function)
and a SINGLE-SHOT run (manual `add_data()` once + one `run()`) are driven
over the IDENTICAL tick/raw-L2 data; every published `LayeringActor` snapshot
and every entry/exit fill is asserted BIT-IDENTICAL between the two. Per the
task's own instruction: if this test ever reveals a genuine divergence, that
is a real bug to report, not to paper over with a weaker assertion.

Run via .venv-nautilus ONLY:
    C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_dayloop_real_engine_raw_l2_layering.py -v
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pandas as pd

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import CustomData, DataType
from nautilus_trader.model.enums import AccountType, ContingencyType, OmsType, OrderSide, OrderType, TriggerType
from nautilus_trader.model.identifiers import ClientId, TraderId, Venue
from nautilus_trader.model.objects import Money, Price, Quantity
from nautilus_trader.trading.strategy import Strategy, StrategyConfig

from backend_nautilus.backtest.engine_runner import _RAW_L2_ENGINE_BATCH_MS
from backend_nautilus.data.catalog_helpers import (
    bars_from_df,
    make_instrument,
    quotes_from_trade_ticks,
    trade_ticks_from_df,
)
from backend_nautilus.data.depth_data import RawL2Snapshot
from backend_nautilus.indicators.depth.layering_actor import LayeringActor
from backend_nautilus.tests._venue_helpers import add_fidelity_venue
from backend_nautilus.tests.test_layering_determinism import _BG_BID_PRICES, _book
from backend_nautilus.tests.test_layering_parity import _SpyRegistryAdapter
from scripts.run_backtest_nautilus import _run_day_chunked_by_subwindow

_DAY_STR = "2026-07-09"
_DAY_START_MS = int(datetime(2026, 7, 9, tzinfo=timezone.utc).timestamp() * 1000)
_DAY_MS = 86_400_000
_N_WINDOWS = _DAY_MS // _RAW_L2_ENGINE_BATCH_MS  # 72 at the default 20min grid

# Sub-window 0/1 boundary — the crossing this test's teeth depend on.
_BOUNDARY_MS = _DAY_START_MS + _RAW_L2_ENGINE_BATCH_MS
# Sub-window 1/2 boundary — the SECOND crossing the open position/bracket
# orders must survive for the TP fill (proves order continuity, not just
# actor-state continuity).
_BOUNDARY_2_MS = _DAY_START_MS + 2 * _RAW_L2_ENGINE_BATCH_MS

_SL_TRIGGER = 60_000.0   # far below every fed price — must never fire
_TP_PRICE = 70_150.0     # crossed only by the final tick (70_200.0)
_QTY = "0.010"


def _raw_l2_blocks(instrument) -> dict[int, list[RawL2Snapshot]]:
    """4 static-bid-layering blocks (same book construction as
    `test_layering_determinism._build_fixed_sequence`) spaced so blocks 1-3
    land in sub-window 0 and the ACTIVATING 4th block lands in sub-window 1
    — i.e. `LayeringActor._block_history` (populated in window 0) MUST
    survive the chunked run's window-0->window-1 `run()`/`clear_data()`
    cycle for `_detect_dynamic_layering` to see all 4 blocks and activate."""
    block1_bid = _book([69998.0, 69999.0, 70000.0], 1.0, _BG_BID_PRICES)
    block2_bid = _book([70100.0, 70101.0, 70102.0], 1.05, _BG_BID_PRICES)
    block3_bid = _book([70200.0, 70201.0, 70202.0], 1.0, _BG_BID_PRICES)
    block4_bid = _book([70300.0, 70301.0, 70302.0], 1.0, _BG_BID_PRICES)

    offsets_and_books = [
        (_BOUNDARY_MS - 90_000, block1_bid),  # window 0
        (_BOUNDARY_MS - 60_000, block2_bid),  # window 0
        (_BOUNDARY_MS - 30_000, block3_bid),  # window 0
        (_BOUNDARY_MS + 30_000, block4_bid),  # window 1 — crosses the boundary
    ]

    by_window: dict[int, list[RawL2Snapshot]] = {}
    for ts_ms, book in offsets_and_books:
        ts_ns = ts_ms * 1_000_000
        snap = RawL2Snapshot(
            instrument_id=instrument.id,
            bid_prices=list(book.keys()),
            bid_qtys=list(book.values()),
            ask_prices=[],
            ask_qtys=[],
            gap=False,
            no_data=False,
            ts_event=ts_ns,
            ts_init=ts_ns,
        )
        window_idx = (ts_ms - _DAY_START_MS) // _RAW_L2_ENGINE_BATCH_MS
        by_window.setdefault(window_idx, []).append(snap)
    return by_window


def _tick_df() -> pd.DataFrame:
    """3 ticks: a bootstrap price (window 0), a price right before the
    activating raw-L2 block (window 1, so the MARKET entry has a fresh quote
    to fill against), and a final price crossing TP — placed in sub-window 2
    (past the SECOND boundary) so the bracket's TP order must survive that
    crossing to fill."""
    rows = [
        {"timestamp": _DAY_START_MS + 1_000, "price": 70_000.0, "quantity": 0.01, "is_buyer_maker": False},
        {"timestamp": _BOUNDARY_MS + 30_000 - 1, "price": 70_000.0, "quantity": 0.01, "is_buyer_maker": False},
        {"timestamp": _BOUNDARY_2_MS + 10_000, "price": 70_200.0, "quantity": 0.01, "is_buyer_maker": False},
    ]
    df = pd.DataFrame(rows)
    return df.sort_values("timestamp", kind="mergesort").reset_index(drop=True)


def _fake_iter_raw_l2_engine_batches_factory(by_window: dict[int, list[RawL2Snapshot]]):
    """Replaces `engine_runner.iter_raw_l2_engine_batches` with a generator
    that yields exactly one batch per sub-window index (0..71), matching the
    chunked day-loop's own 1:1 batch-per-window contract — but under OUR
    control, so the 4 hand-built snapshots land in the EXACT sub-windows this
    test's teeth require, without materializing hundreds of thousands of
    filler samples (`iter_raw_l2_engine_batches`'s real count-based batching
    at 100ms/batch would need 12,000 fillers per window)."""

    def _fake(data_dir, symbol, date_from, date_to, sample_interval_ms=100):
        for idx in range(_N_WINDOWS):
            snaps = by_window.get(idx, [])
            if not snaps:
                yield []
                continue
            data_type = DataType(RawL2Snapshot)
            yield [CustomData(data_type=data_type, data=s) for s in snaps]

    return _fake


class _RawL2LayeringBracketProbe(Strategy):
    """Enters LONG via a native OCO bracket the instant it observes
    `layering_signal == "BULLISH"` in the SAME registry `LayeringActor`
    publishes to (subscribes to the identical `RawL2Snapshot` topic, added to
    the engine AFTER the actor so the actor's `on_data` handler — and its
    registry write — runs first for a given snapshot, same ordering
    production's `build_raw_actors_and_strategy` call site guarantees:
    actors added before the strategy)."""

    def __init__(self, registry, instrument_id) -> None:
        super().__init__(config=StrategyConfig(strategy_id="RAWL2-LAYERING-BRACKET-PROBE"))
        self._registry = registry
        self._probe_instrument_id = instrument_id
        self._submitted = False
        self._sl_id = None
        self._tp_id = None
        self.entry_fills: list[tuple[float, int]] = []
        self.exit_fills: list[tuple[float, str, int]] = []

    def on_start(self) -> None:
        self.subscribe_data(DataType(RawL2Snapshot), instrument_id=self._probe_instrument_id)

    def on_data(self, data) -> None:  # type: ignore[override]
        if self._submitted or not isinstance(data, RawL2Snapshot):
            return
        if self._registry.get("layering_signal") != "BULLISH":
            return
        self._submitted = True
        bracket = self.order_factory.bracket(
            instrument_id=self._probe_instrument_id,
            order_side=OrderSide.BUY,
            quantity=Quantity.from_str(_QTY),
            entry_order_type=OrderType.MARKET,
            sl_order_type=OrderType.STOP_MARKET,
            sl_trigger_price=Price.from_str(f"{_SL_TRIGGER:.1f}"),
            sl_trigger_type=TriggerType.LAST_PRICE,
            tp_order_type=OrderType.LIMIT,
            tp_price=Price.from_str(f"{_TP_PRICE:.1f}"),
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
        if event.order_side == OrderSide.BUY:
            self.entry_fills.append((float(event.last_px), int(event.ts_event)))
            return
        cid = event.client_order_id
        kind = "SL" if cid == self._sl_id else ("TP" if cid == self._tp_id else "?")
        self.exit_fills.append((float(event.last_px), kind, int(event.ts_event)))


def _build_engine():
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)
    engine = BacktestEngine(
        config=BacktestEngineConfig(
            trader_id=TraderId("RAWL2-DAYLOOP-BOUNDARY-001"),
            logging=LoggingConfig(log_level="ERROR"),
        )
    )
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
    return engine, instrument


def _run_scenario(*, chunked: bool, monkeypatch) -> tuple[list[dict], _RawL2LayeringBracketProbe]:
    engine, instrument = _build_engine()

    registry = _SpyRegistryAdapter()
    actor = LayeringActor(registry=registry, instrument_id=instrument.id)
    engine.add_actor(actor)  # actor BEFORE strategy — same order production uses

    probe = _RawL2LayeringBracketProbe(registry=registry, instrument_id=instrument.id)
    engine.add_strategy(probe)

    df = _tick_df()
    raw_l2_by_window = _raw_l2_blocks(instrument)

    if chunked:
        monkeypatch.setattr(
            "backend_nautilus.backtest.engine_runner.iter_raw_l2_engine_batches",
            _fake_iter_raw_l2_engine_batches_factory(raw_l2_by_window),
        )
        _run_day_chunked_by_subwindow(
            engine=engine,
            instrument=instrument,
            df=df,
            day_str=_DAY_STR,
            day_start_ms=_DAY_START_MS,
            feed_bracket_quotes=True,
            depth_active=False,
            raw_l2_active=True,
            data_dir="unused",
            symbol="btcusdt",
            last_tick_price=None,
            last_tick_ts_ns=None,
        )
    else:
        ticks = trade_ticks_from_df(df, instrument)
        quotes = quotes_from_trade_ticks(ticks, instrument)
        bars = bars_from_df(df, instrument)
        engine.add_data(ticks, sort=False)
        engine.add_data(quotes, sort=False)
        engine.add_data(bars, sort=False)
        all_snaps = [s for snaps in raw_l2_by_window.values() for s in snaps]
        data_type = DataType(RawL2Snapshot)
        wrapped = [CustomData(data_type=data_type, data=s) for s in all_snaps]
        engine.add_data(wrapped, client_id=ClientId("BINANCE"), sort=False)
        engine.sort_data()
        engine.run()

    engine.dispose()
    return registry.publish_sequence(), probe


class TestRealEngineChunkedVsSingleShotRawL2Layering:
    """THE TEETH CHECK (JD round2 fix W4(a)) — a REAL BacktestEngine, not
    MagicMock. Proves the chunked sub-window day-loop is bit-identical to a
    single-shot run for the raw-L2/LayeringActor path specifically, and that
    both actor state AND an open position/working bracket orders survive
    `run()`/`clear_data()` cycle boundaries."""

    def test_chunked_layering_publish_sequence_is_bit_identical_to_single_shot(self, monkeypatch):
        chunked_sequence, _chunked_probe = _run_scenario(chunked=True, monkeypatch=monkeypatch)
        single_sequence, _single_probe = _run_scenario(chunked=False, monkeypatch=monkeypatch)

        assert len(chunked_sequence) == 4, (
            "all 4 crafted RawL2Snapshots are >=30s apart (well above the "
            "0.5s throttle) -> every one must publish"
        )
        assert len(single_sequence) == len(chunked_sequence)
        for i, (chunked_snap, single_snap) in enumerate(zip(chunked_sequence, single_sequence)):
            assert chunked_snap == single_snap, (
                f"DETERMINISM DIVERGENCE at publish #{i}: chunked run published "
                f"{chunked_snap!r} but single-shot published {single_snap!r} for "
                "the IDENTICAL RawL2Snapshot sequence — the sub-window "
                "run()/clear_data() cycling changed LayeringActor's output, "
                "which must NEVER happen for strictly-ascending, "
                "non-overlapping sub-windows."
            )

    def test_dynamic_layering_activates_only_after_crossing_the_subwindow_boundary(self, monkeypatch):
        """Sanity precondition for the teeth check above: activation must
        genuinely depend on state surviving the boundary — not a false
        positive that would activate even without the 4th (post-boundary)
        block. Publishes 0-2 (all in window 0, pre-boundary) must NOT be
        active; publish 3 (window 1, the boundary-crossing block) MUST be."""
        chunked_sequence, _probe = _run_scenario(chunked=True, monkeypatch=monkeypatch)

        assert len(chunked_sequence) == 4
        for i in range(3):
            assert chunked_sequence[i]["layering_dynamic_active"] is False, (
                f"publish #{i} activated dynamic layering before the 4th "
                "(boundary-crossing) block arrived — the fixture no longer "
                "isolates the boundary-crossing behavior this test exists to prove"
            )
        assert chunked_sequence[3]["layering_dynamic_active"] is True
        assert chunked_sequence[3]["layering_dynamic_moves"] == 3
        assert chunked_sequence[3]["layering_signal"] == "BULLISH"

    def test_open_position_and_bracket_orders_survive_the_subwindow_boundary(self, monkeypatch):
        """THE POSITION-CONTINUITY TEETH CHECK: the probe's bracket entry
        opens in sub-window 1 (triggered by the boundary-crossing raw-L2
        block) and its TP LIMIT order must survive INTO sub-window 2 (a
        SECOND run()/clear_data() cycle) to fill against the final tick.
        Compares against the single-shot baseline — an orphaned/lost
        protective order in the chunked run would either produce ZERO exit
        fills or a divergent fill vs. the baseline, either of which this
        assertion catches."""
        chunked_sequence, chunked_probe = _run_scenario(chunked=True, monkeypatch=monkeypatch)
        _single_sequence, single_probe = _run_scenario(chunked=False, monkeypatch=monkeypatch)

        assert len(chunked_probe.entry_fills) == 1, (
            f"expected exactly one entry fill in the chunked run, got "
            f"{chunked_probe.entry_fills!r} — the bracket entry (gated on "
            "layering_signal=='BULLISH') never fired, meaning the "
            "boundary-crossing dynamic-layering activation this test depends "
            "on did not happen in the chunked run"
        )
        assert chunked_probe.entry_fills == single_probe.entry_fills, (
            "entry fill diverged between chunked and single-shot runs for "
            "IDENTICAL input data — a real fidelity bug"
        )

        assert len(chunked_probe.exit_fills) == 1, (
            f"expected exactly one exit fill (the TP, in sub-window 2) in the "
            f"chunked run, got {chunked_probe.exit_fills!r} — the bracket's "
            "protective TP order did not survive the run()/clear_data() cycle "
            "boundary from sub-window 1 into sub-window 2"
        )
        assert chunked_probe.exit_fills == single_probe.exit_fills, (
            "exit fill diverged between chunked and single-shot runs for "
            "IDENTICAL input data — a real fidelity bug"
        )
        assert chunked_probe.exit_fills[0][1] == "TP", (
            f"expected the surviving order to fill as TP, got "
            f"{chunked_probe.exit_fills[0]!r} (SL is priced far out of reach "
            "by construction — it must never fire)"
        )
