"""JD-R3-001 FIX 1 — dual-capture overlay closes the stale-4h-snapshot gap.

Root cause: BarSnapshotActor only subscribed to the 5m bar and captured its
registry snapshot inside on_bar(5m). At a 4h-boundary-coincident 5m bar close,
the fixed dispatch order (on_bar(5m) always fires BEFORE on_bar(4h) for every
actor, per the shared `_ALL_TFS` stable-sort ordering) meant the persisted
snapshot for that ONE boundary bar carried the PRE-boundary values for any
registry key only republished inside a higher-TF actor's own on_bar(4h)/
on_bar(1D) — e.g. cvd_divergence_4h, oi_squeeze_4h, vah_4h/val_4h. The Cribado
cache lane's deferred `_update_context` call
(nautilus_cache_evaluator.py::_feed_snapshot) reads exactly that persisted
snapshot, so a position held open across a 4h boundary could classify
MarketMode from one-period-stale context data — diverging from a fresh
replay, whose on_bar(4h) always sees the FRESH post-boundary values.

Fix: BarSnapshotActor now also subscribes to the 4h and 1D bars. When
on_bar(4h)/on_bar(1D) fires (registered LAST in the actor plan, so it runs
strictly after every indicator actor's own on_bar for that TF), it overlays
the freshly-published `_4h`/`_1D`-suffixed registry keys onto the coincident
5m snapshot captured moments earlier — replacing the stale pre-boundary
values with the correct post-boundary ones, exactly mirroring what a fresh
replay's on_bar(4h) sees at that same instant.

These tests drive BarSnapshotActor through a REAL Nautilus BacktestEngine
(mirrors test_exit_price_bar_event_fix.py's harness) with a synthetic
indicator actor that republishes a `_4h`-suffixed registry key only inside
its own on_bar(4h) — isolating the overlay mechanism from any real indicator
actor's internals.
"""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
_NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-v1.0"
for _p in [_NAUTILUS_ROOT, _PROJECT_ROOT]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.common.actor import Actor
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import Bar, BarSpecification, BarType
from nautilus_trader.model.enums import AccountType, BarAggregation, OmsType, PriceType
from nautilus_trader.model.identifiers import TraderId, Venue
from nautilus_trader.model.objects import Money

from backend_nautilus.backtest.bar_snapshot_actor import BarSnapshotActor
from backend_nautilus.data.catalog_helpers import INSTRUMENT_ID, make_instrument
from backend_nautilus.registry.adapter import RegistryAdapter

_5M_MS = 5 * 60 * 1_000
_4H_MS = 4 * 3600 * 1_000


class _Fake4hIndicatorActor(Actor):
    """Mirrors any real orderflow/general actor's on_bar(4h): republishes a
    `_4h`-suffixed registry key with a NEW value only when the 4h bar closes.
    Registered BEFORE BarSnapshotActor, mirroring production actor-plan order
    (see nautilus_cache.py::build_nautilus_cache / cache_verify.py — all
    indicator actors are added, then BarSnapshotActor last)."""

    def __init__(self, registry: RegistryAdapter, instrument_id) -> None:
        super().__init__()
        self._registry = registry
        spec = BarSpecification(4, BarAggregation.HOUR, PriceType.LAST)
        self._bar_type_4h = BarType(instrument_id, spec)
        self._n = 0
        # Pre-boundary value present from the start — mirrors a real
        # indicator that already has a value before the first 4h close.
        self._registry.set("fake_indicator_4h", "STALE_INITIAL")

    def on_start(self) -> None:
        self.subscribe_bars(self._bar_type_4h)

    def on_bar(self, bar: Bar) -> None:
        if bar.bar_type != self._bar_type_4h:
            return
        self._n += 1
        self._registry.set("fake_indicator_4h", f"FRESH_{self._n}")


def _make_5m_bars(bar_type_5m: BarType, instrument, n_bars: int, base_price: float = 68_000.0) -> list[Bar]:
    bars = []
    for i in range(n_bars):
        ts_ns = (i + 1) * _5M_MS * 1_000_000  # bar N covers [N*5m, (N+1)*5m), ts_event at close
        price = base_price + i
        bars.append(
            Bar(
                bar_type=bar_type_5m,
                open=instrument.make_price(price),
                high=instrument.make_price(price + 1),
                low=instrument.make_price(price - 1),
                close=instrument.make_price(price),
                volume=instrument.make_qty(1.0),
                ts_event=ts_ns,
                ts_init=ts_ns,
            )
        )
    return bars


def _make_4h_bars(bar_type_4h: BarType, instrument, n_periods: int, base_price: float = 68_000.0) -> list[Bar]:
    bars = []
    for i in range(n_periods):
        ts_ns = (i + 1) * _4H_MS * 1_000_000
        price = base_price + i * 100
        bars.append(
            Bar(
                bar_type=bar_type_4h,
                open=instrument.make_price(price),
                high=instrument.make_price(price + 10),
                low=instrument.make_price(price - 10),
                close=instrument.make_price(price),
                volume=instrument.make_qty(10.0),
                ts_event=ts_ns,
                ts_init=ts_ns,
            )
        )
    return bars


def _build_engine():
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)
    engine = BacktestEngine(
        config=BacktestEngineConfig(
            trader_id=TraderId("R3-FIX1-OVERLAY-001"),
            logging=LoggingConfig(log_level="ERROR"),
        )
    )
    engine.add_venue(
        venue=Venue("BINANCE"),
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(10_000.0, USDT)],
        default_leverage=Decimal("5"),
    )
    engine.add_instrument(instrument)

    registry = RegistryAdapter()
    fake_actor = _Fake4hIndicatorActor(registry=registry, instrument_id=INSTRUMENT_ID)
    snapshot_actor = BarSnapshotActor(registry=registry, instrument_id=INSTRUMENT_ID)

    # Registration order matters (mirrors production): indicator actor first,
    # BarSnapshotActor last.
    engine.add_actor(fake_actor)
    engine.add_actor(snapshot_actor)

    spec_5m = BarSpecification(5, BarAggregation.MINUTE, PriceType.LAST)
    bar_type_5m = BarType(INSTRUMENT_ID, spec_5m)
    spec_4h = BarSpecification(4, BarAggregation.HOUR, PriceType.LAST)
    bar_type_4h = BarType(INSTRUMENT_ID, spec_4h)

    # 4h == 48 * 5m bars. Two full 4h periods -> 96 5m bars, with boundaries
    # at bar index 47 (ts=48*5m=4h) and bar index 95 (ts=96*5m=8h).
    n_5m_bars = 96
    bars_5m = _make_5m_bars(bar_type_5m, instrument, n_5m_bars)
    bars_4h = _make_4h_bars(bar_type_4h, instrument, n_periods=2)

    engine.add_data(bars_5m, sort=False)
    engine.add_data(bars_4h, sort=False)
    engine.sort_data()

    return engine, registry, fake_actor, snapshot_actor


class TestDualCaptureOverlayClosesStaleness:
    def test_boundary_5m_snapshot_carries_the_fresh_post_4h_value(self) -> None:
        """THE FIX: the 5m snapshot exactly AT a 4h boundary must carry the
        FRESH `_4h`-suffixed value (published inside on_bar(4h), which fires
        AFTER on_bar(5m) for the same instant) — not the stale pre-boundary
        value that would have been captured if BarSnapshotActor only ever
        looked at the 5m bar in isolation."""
        engine, registry, fake_actor, snapshot_actor = _build_engine()
        engine.run()
        engine.dispose()

        # 96 5m bars -> 96 captured 5m snapshots (boundaries at index 47 and 95).
        assert len(snapshot_actor.snapshots) == 96

        boundary_snap_1 = snapshot_actor.snapshots[47]  # ts = 4h exactly
        boundary_snap_2 = snapshot_actor.snapshots[95]  # ts = 8h exactly

        assert boundary_snap_1["values"]["fake_indicator_4h"] == "FRESH_1", (
            "the boundary snapshot must carry the value on_bar(4h) just "
            "published for this SAME instant, not the stale pre-boundary one"
        )
        assert boundary_snap_2["values"]["fake_indicator_4h"] == "FRESH_2"

    def test_non_boundary_snapshots_are_unaffected(self) -> None:
        """5m snapshots strictly BETWEEN two 4h boundaries must be untouched
        by the overlay — they already reflect whatever `_4h` value was
        current at capture time (normal capture, no overlay applies)."""
        engine, registry, fake_actor, snapshot_actor = _build_engine()
        engine.run()
        engine.dispose()

        # Snapshot 0 (first 5m bar, well before the first 4h close) must still
        # carry the INITIAL pre-boundary value — proves the overlay only
        # touches the coincident boundary snapshot, not everything retroactively.
        assert snapshot_actor.snapshots[0]["values"]["fake_indicator_4h"] == "STALE_INITIAL"

        # A mid-period snapshot AFTER the first boundary but before the second
        # must carry FRESH_1 (captured normally, not via overlay).
        mid_period_snap = snapshot_actor.snapshots[60]
        assert mid_period_snap["values"]["fake_indicator_4h"] == "FRESH_1"


class TestOverlayHelperIsANoOpWithoutACoincidentSnapshot:
    def test_no_snapshots_yet_is_a_safe_no_op(self) -> None:
        """If a 4h bar somehow closes before any 5m snapshot has ever been
        captured, the overlay must not raise or fabricate a snapshot."""
        registry = RegistryAdapter()
        actor = BarSnapshotActor(registry=registry, instrument_id=INSTRUMENT_ID)
        instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)
        bar = _make_4h_bars(actor._bar_type_4h, instrument, n_periods=1)[0]

        actor._overlay_htf_keys(bar, "_4h")  # must not raise

        assert actor.snapshots == []

    def test_mismatched_timestamp_does_not_corrupt_the_last_snapshot(self) -> None:
        """A 4h bar whose ts_event does NOT match the last captured 5m
        snapshot (should not happen with real, aligned data) must leave the
        last snapshot untouched rather than silently overlaying onto the
        wrong bar."""
        registry = RegistryAdapter()
        actor = BarSnapshotActor(registry=registry, instrument_id=INSTRUMENT_ID)
        actor.snapshots.append({
            "ts_event_ns": 123,
            "ts_event_ms": 0,
            "values": {"fake_indicator_4h": "ORIGINAL"},
        })
        instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)
        registry.set("fake_indicator_4h", "SHOULD_NOT_LEAK_IN")
        mismatched_bar = _make_4h_bars(actor._bar_type_4h, instrument, n_periods=1)[0]
        assert mismatched_bar.ts_event != 123

        actor._overlay_htf_keys(mismatched_bar, "_4h")

        assert actor.snapshots[-1]["values"]["fake_indicator_4h"] == "ORIGINAL"
