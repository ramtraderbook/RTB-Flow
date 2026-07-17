"""JD-R3 FIX A (redesign of JD-R3-001 FIX 1) — POST-boundary HTF capture into
a SEPARATE ``values_post_htf`` dict, never overlaid into the main snapshot.

Root cause of the original bug (still present at commit 4ace0c10, BEFORE this
redesign): ``BarSnapshotActor`` only subscribed to the 5m bar and captured its
registry snapshot inside ``on_bar(5m)``. At a 4h-boundary-coincident 5m bar
close, the fixed dispatch order (``on_bar(5m)`` always fires BEFORE
``on_bar(4h)`` for every actor, per the shared ``_ALL_TFS`` stable-sort
ordering) meant the persisted snapshot for that ONE boundary bar carried the
PRE-boundary values for any registry key only republished inside a
higher-TF actor's own ``on_bar(4h)``/``on_bar(1D)``.

FIX 1 (2577c525) OVERLAID the fresh post-boundary values directly into
``snapshot["values"]`` — the SAME dict the cache lane's FLAT-position entry
path reads. That traded the original (position-open) staleness bug for a NEW
one: a fresh replay's flat-case entry evaluation at the boundary bar ALWAYS
sees PRE-boundary registry state (``on_bar(4h)`` strictly follows
``on_bar(5m)``), but the overlaid snapshot now fed it POST-boundary data
instead — confirmed by two independent Judgment-Day judges.

FIX A (this file): ``BarSnapshotActor`` still subscribes to the 4h and 1D
bars, but when ``on_bar(4h)``/``on_bar(1D)`` fires it captures the fresh
HTF-influenced keys into a SEPARATE sibling dict,
``snapshot["values_post_htf"]`` — NEVER into ``snapshot["values"]``. The main
``values`` dict stays PRE-boundary always; the cache evaluator's deferred,
position-open-only context refresh (mirroring ``on_bar(4h)``) is the only
reader of ``values_post_htf`` — see ``nautilus_cache_evaluator.py``.
"""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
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
            trader_id=TraderId("R3-FIXA-POSTHTF-001"),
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


class TestPostHtfCaptureNeverTouchesMainValues:
    def test_boundary_5m_snapshot_main_values_stay_pre_boundary(self) -> None:
        """FIX A: the main `values` dict of the 5m snapshot exactly AT a 4h
        boundary must stay PRE-boundary — matching what a fresh replay's
        on_bar(5m)->_evaluate() sees at that same instant (strictly BEFORE
        on_bar(4h) fires)."""
        engine, registry, fake_actor, snapshot_actor = _build_engine()
        engine.run()
        engine.dispose()

        assert len(snapshot_actor.snapshots) == 96

        boundary_snap_1 = snapshot_actor.snapshots[47]  # ts = 4h exactly
        boundary_snap_2 = snapshot_actor.snapshots[95]  # ts = 8h exactly

        assert boundary_snap_1["values"]["fake_indicator_4h"] == "STALE_INITIAL", (
            "the main values dict must NEVER be overlaid with post-boundary "
            "data — it must stay exactly what on_bar(5m) saw, PRE-boundary"
        )
        assert boundary_snap_2["values"]["fake_indicator_4h"] == "FRESH_1"

    def test_boundary_5m_snapshot_carries_the_fresh_value_in_the_sibling_dict(self) -> None:
        """The fresh post-boundary value IS captured, but only into the
        separate `values_post_htf` dict — never into `values`."""
        engine, registry, fake_actor, snapshot_actor = _build_engine()
        engine.run()
        engine.dispose()

        boundary_snap_1 = snapshot_actor.snapshots[47]
        boundary_snap_2 = snapshot_actor.snapshots[95]

        assert boundary_snap_1["values_post_htf"]["fake_indicator_4h"] == "FRESH_1"
        assert boundary_snap_2["values_post_htf"]["fake_indicator_4h"] == "FRESH_2"

    def test_non_boundary_snapshots_have_no_post_htf_dict(self) -> None:
        """5m snapshots strictly BETWEEN two 4h boundaries must carry no
        `values_post_htf` key at all — the sibling dict only ever appears on
        a coincident boundary snapshot."""
        engine, registry, fake_actor, snapshot_actor = _build_engine()
        engine.run()
        engine.dispose()

        assert "values_post_htf" not in snapshot_actor.snapshots[0]
        assert "values_post_htf" not in snapshot_actor.snapshots[60]
        assert snapshot_actor.snapshots[0]["values"]["fake_indicator_4h"] == "STALE_INITIAL"
        assert snapshot_actor.snapshots[60]["values"]["fake_indicator_4h"] == "FRESH_1"


class TestPostHtfCaptureHelperIsANoOpWithoutACoincidentSnapshot:
    def test_no_snapshots_yet_is_a_safe_no_op(self, caplog) -> None:
        """If a 4h bar somehow closes before any 5m snapshot has ever been
        captured, the capture must not raise or fabricate a snapshot."""
        import logging

        registry = RegistryAdapter()
        actor = BarSnapshotActor(registry=registry, instrument_id=INSTRUMENT_ID)
        instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)
        bar = _make_4h_bars(actor._bar_type_4h, instrument, n_periods=1)[0]

        with caplog.at_level(logging.DEBUG, logger="backend_nautilus.backtest.bar_snapshot_actor"):
            actor._capture_post_htf_keys(bar, "4h")  # must not raise

        assert actor.snapshots == []
        # JD-R4 FIX 5: this gap is now observable, not a bare silent no-op.
        assert any("no 5m" in r.message for r in caplog.records)

    def test_mismatched_timestamp_does_not_corrupt_the_last_snapshot(self, caplog) -> None:
        """A 4h bar whose ts_event does NOT match the last captured 5m
        snapshot (should not happen with real, aligned data) must leave the
        last snapshot untouched rather than silently attaching a
        `values_post_htf` dict onto the wrong bar."""
        import logging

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

        with caplog.at_level(logging.DEBUG, logger="backend_nautilus.backtest.bar_snapshot_actor"):
            actor._capture_post_htf_keys(mismatched_bar, "4h")

        assert actor.snapshots[-1]["values"] == {"fake_indicator_4h": "ORIGINAL"}
        assert "values_post_htf" not in actor.snapshots[-1]
        # JD-R4 FIX 5: this gap is now observable, not a bare silent no-op.
        assert any("no exact match" in r.message for r in caplog.records)


class TestHtfKeyMatchingCoversInfixTokensAndConfluenceKeys:
    """JD-A-002: `endswith("_4h")` misses infix keys like
    `cvd_divergence_4h_strength` and the no-suffix confluence keys. These
    unit tests exercise `_is_htf_key` directly (no engine needed)."""

    def test_suffix_key_matches(self) -> None:
        from backend_nautilus.backtest.bar_snapshot_actor import _is_htf_key

        assert _is_htf_key("vah_4h", "4h")
        # JD-A-R5-011 (contract change): the "1D" leg is now excluded from the
        # POST overlay UNCONDITIONALLY — the strategy's context-refresh call
        # fires from the 4h dispatch, strictly BEFORE 1D in `_ALL_TFS` order,
        # so the fresh replay always reads PRE-1D there. A `_1D`-token key
        # that the regex alone would still match (like this one) must no
        # longer be considered an HTF-overlay key at all. See
        # backend_nautilus/tests/test_cache_r4_fix5_htf_extra_keys_enumeration.py
        # for the dedicated coverage of this contract.
        assert not _is_htf_key("val_1D", "1D")

    def test_infix_key_matches(self) -> None:
        from backend_nautilus.backtest.bar_snapshot_actor import _is_htf_key

        assert _is_htf_key("cvd_divergence_4h_strength", "4h")
        assert _is_htf_key("cvd_divergence_4h_bars_ago", "4h")
        assert _is_htf_key("oi_squeeze_4h_bars", "4h")
        assert _is_htf_key("ohlcv_4h_close", "4h")

    def test_confluence_keys_match_only_for_4h_token(self) -> None:
        from backend_nautilus.backtest.bar_snapshot_actor import _is_htf_key

        assert _is_htf_key("cvd_divergence_bullish_confluence", "4h")
        assert _is_htf_key("cvd_divergence_bearish_confluence", "4h")
        # These keys have no dependency on the daily close; must not match "1D".
        assert not _is_htf_key("cvd_divergence_bullish_confluence", "1D")

    def test_unrelated_key_does_not_match(self) -> None:
        from backend_nautilus.backtest.bar_snapshot_actor import _is_htf_key

        assert not _is_htf_key("ohlcv_5m_close", "4h")
        assert not _is_htf_key("cvd_divergence_15m", "4h")
        # Substring-but-not-token collisions must not false-positive.
        assert not _is_htf_key("something4hlike", "4h")
