"""Structural stacking parity test (hard-blocking) — T2.4.

Covers spec "Structural Parity on Real Data (Hard-Blocking)" (stacking
scenarios), design §6, ADR-5. Same parity model as walls (T1.3): the
threshold model changed by design (adaptive z-score-MAD on the current
snapshot's positive-delta population), so parity is against:

1. Port-preservation: the 11 recoverable keys == a FRESH in-test
   bucket-delta + z-MAD reference (design §4.1/§5). The reference's
   SIGNIFICANCE/WINDOW/AGGREGATION LOGIC (`_RefStackingState`) is
   reimplemented INDEPENDENTLY of `stacking_actor.py`'s `_significance()`
   and `StackingActor._publish()` — that is what this test can actually
   catch a bug in. HONESTY NOTE (was overstated before PR5/E1): the
   bucketing/population/delta PRIMITIVES (`_bucket`, `_build_population`,
   `BucketDeltaTracker`) ARE imported straight from `stacking_actor.py` and
   `bucket_delta_tracker.py` and shared with production — a bug in those
   shared primitives would be invisible to THIS comparison alone.
   `test_bucket_and_build_population_primitives_are_independently_correct`
   below closes that gap with hardcoded-expected-value unit checks that do
   NOT depend on the actor's own output. Producer check — asserts the actor
   WRITES the registry keys via `on_data()`
   (feedback_verify_producer_not_just_consumer).
2. None-degradation: the 3 `refreshing_*` keys are `None` at every
   timestamp, and the coverage warning fires at least once (mirrors DOM's
   `test_three_unrecoverable_keys`).
3. Loose legacy cross-check: legacy `StackingDetector` fed a minimal
   `BookChange` list synthesized from `BucketDeltaTracker` deltas
   (`delta > 0` -> STACKING-classified change; no EXECUTION changes are
   synthesized, so legacy's `refreshing_*` naturally stays empty — divergence
   documented as by-design, not a failure).
4. `BucketDeltaTracker` integration check: the actor's per-snapshot delta
   stream matches calling `BucketDeltaTracker.update()` directly on the same
   two consecutive snapshots.
5. Mutation test (`test_mutation_z_sig_threshold_change_fails_the_gate`):
   monkeypatches the actor-side `Z_SIG` threshold so significance
   classification diverges from the reference's own (unaffected) imported
   snapshot — proves the port-preservation comparison has teeth, mirroring
   the walls/exhaustion mutation-test idiom.
"""
from __future__ import annotations

import math
import statistics
from collections import deque

import pandas as pd
import pytest

from backend_nautilus.data.catalog_helpers import bucketed_depth_from_df, make_instrument
from backend_nautilus.indicators.depth import stacking_actor as stacking_actor_mod
from backend_nautilus.indicators.depth.bucket_delta_tracker import BucketDeltaTracker
from backend_nautilus.indicators.depth.stacking_actor import (
    DEPTH_INDICATOR_THROTTLE_S,
    MAD_EPSILON,
    MIN_POPULATION,
    NEAR_PRICE_RANGE,
    SAT_ON_RANGE,
    SAT_ON_THRESHOLD_BTC,
    SIG_FLOOR_BTC,
    WINDOW_SECONDS,
    Z_SIG,
    StackingActor,
    _bucket,
    _build_population,
)
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir

from backend.indicators.depth.book_tracker import BookChange
from backend.indicators.depth.stacking import StackingDetector

REQUIRED_DATA_FILES = ("btcusdt/depth_snapshots/2026-03-19.parquet",)
try:
    DATA_DIR = resolve_data_dir(REQUIRED_DATA_FILES)
    _DATA_AVAILABLE = True
except FileNotFoundError:
    DATA_DIR = None
    _DATA_AVAILABLE = False

_RECOVERABLE_KEYS = (
    "stacking_bid_volume_5m", "stacking_ask_volume_5m",
    "stacking_bid_count_5m", "stacking_ask_count_5m", "stacking_dominant",
    "stacking_significant_last", "stacking_near_price", "stacking_zones",
    "stacking_direction_signal", "sat_on_bid", "sat_on_offer",
)
_UNRECOVERABLE_KEYS = ("refreshing_levels", "refreshing_active", "refreshing_side")


def _load_real_window(n_rows: int = 300) -> pd.DataFrame:
    path = DATA_DIR / "btcusdt" / "depth_snapshots" / "2026-03-19.parquet"
    df = pd.read_parquet(path)
    return df.sort_values("timestamp").reset_index(drop=True).iloc[:n_rows]


def _row_to_bids_asks(row) -> tuple[dict[float, float], dict[float, float]]:
    bid_prices, bid_qtys, ask_prices, ask_qtys = [], [], [], []
    for i in range(20):
        bp = float(getattr(row, f"bid_price_{i}"))
        bq = float(getattr(row, f"bid_qty_{i}"))
        if bp > 0 and bq > 0:
            bid_prices.append(bp)
            bid_qtys.append(bq)
        ap = float(getattr(row, f"ask_price_{i}"))
        aq = float(getattr(row, f"ask_qty_{i}"))
        if ap > 0 and aq > 0:
            ask_prices.append(ap)
            ask_qtys.append(aq)
    return _build_population(bid_prices, bid_qtys), _build_population(ask_prices, ask_qtys)


# ── Fresh in-test bucket-delta + z-MAD reference (independent of stacking_actor.py) ──


class _RefStackingState:
    """Fresh reference — reimplements design §4.1-§4.3 independently."""

    def __init__(self) -> None:
        self._tracker = BucketDeltaTracker()
        # Unbounded, time-evicted — same as StackingActor._events (design
        # §4.2, T2.2): eviction is purely a sim-time cutoff, never a count
        # cap, so this must mirror popleft-while-stale, not maxlen.
        self._events: deque[dict] = deque()

    def update(self, bid_pop: dict[float, float], ask_pop: dict[float, float], ts_event_ns: int, mark_price: float) -> dict:
        deltas = self._tracker.update(bid_pop, ask_pop)
        significance = self._significance(deltas)
        for d in deltas:
            self._events.append({
                "bucket_price": d.bucket_price,
                "side": d.side,
                "qty_added": d.qty_delta,
                "ts_event_ns": ts_event_ns,
                "significant": significance[(d.bucket_price, d.side)],
            })

        cutoff_ns = ts_event_ns - int(WINDOW_SECONDS * 1e9)
        while self._events and self._events[0]["ts_event_ns"] < cutoff_ns:
            self._events.popleft()
        view = list(self._events)
        return self._compute(view, mark_price)

    @staticmethod
    def _significance(deltas) -> dict:
        result = {}
        for side in ("bid", "ask"):
            side_deltas = [d for d in deltas if d.side == side]
            if len(side_deltas) < MIN_POPULATION:
                for d in side_deltas:
                    result[(d.bucket_price, d.side)] = d.qty_delta >= SIG_FLOOR_BTC
                continue
            values = [d.qty_delta for d in side_deltas]
            median = statistics.median(values)
            mad = statistics.median([abs(v - median) for v in values])
            sigma_eq = max(1.4826 * mad, MAD_EPSILON)
            for d in side_deltas:
                z = (d.qty_delta - median) / sigma_eq
                result[(d.bucket_price, d.side)] = z >= Z_SIG
        return result

    @staticmethod
    def _compute(view: list[dict], mark_price: float) -> dict:
        bid_events = [e for e in view if e["side"] == "bid"]
        ask_events = [e for e in view if e["side"] == "ask"]

        bid_vol = sum(e["qty_added"] for e in bid_events)
        ask_vol = sum(e["qty_added"] for e in ask_events)

        if bid_vol > ask_vol:
            dominant = "BID"
        elif ask_vol > bid_vol:
            dominant = "ASK"
        else:
            dominant = "NEUTRAL"

        significant = [e for e in view if e["significant"]]
        sig_last = None
        if significant:
            # C3: break ts_event_ns ties by preferring the LAST-appended
            # event (mirrors stacking_actor.py's fix + Legacy's
            # `reversed(list(self._events))` tie-break — see
            # stacking_actor.py's `_publish` comment for the full
            # rationale). A plain `max(..., key=ts_event_ns)` would keep
            # the FIRST-appended event on a tie, diverging from the actor.
            _, last = max(
                enumerate(significant),
                key=lambda pair: (pair[1]["ts_event_ns"], pair[0]),
            )
            sig_last = {
                "price": last["bucket_price"], "side": last["side"],
                "qty": last["qty_added"], "timestamp": last["ts_event_ns"],
            }

        near_price = any(abs(e["bucket_price"] - mark_price) <= NEAR_PRICE_RANGE for e in view)

        zones: dict[float, dict] = {}
        for e in view:
            key = _bucket(e["bucket_price"])
            entry = zones.setdefault(key, {"price": key, "bid_qty": 0.0, "ask_qty": 0.0})
            entry["bid_qty" if e["side"] == "bid" else "ask_qty"] += e["qty_added"]
        stacking_zones = sorted(zones.values(), key=lambda z: z["price"], reverse=True)

        if bid_vol > ask_vol * 1.5:
            direction = "BULLISH"
        elif ask_vol > bid_vol * 1.5:
            direction = "BEARISH"
        else:
            direction = "NEUTRAL"

        sat_on_bid = sum(
            e["qty_added"] for e in bid_events if abs(e["bucket_price"] - mark_price) <= SAT_ON_RANGE
        ) >= SAT_ON_THRESHOLD_BTC
        sat_on_offer = sum(
            e["qty_added"] for e in ask_events if abs(e["bucket_price"] - mark_price) <= SAT_ON_RANGE
        ) >= SAT_ON_THRESHOLD_BTC

        return {
            "stacking_bid_volume_5m": bid_vol,
            "stacking_ask_volume_5m": ask_vol,
            "stacking_bid_count_5m": len(bid_events),
            "stacking_ask_count_5m": len(ask_events),
            "stacking_dominant": dominant,
            "stacking_significant_last": sig_last,
            "stacking_near_price": near_price,
            "stacking_zones": stacking_zones,
            "stacking_direction_signal": direction,
            "sat_on_bid": sat_on_bid,
            "sat_on_offer": sat_on_offer,
        }


def _dict_match(a, b) -> str | None:
    if a is None and b is None:
        return None
    if (a is None) != (b is None):
        return f"one is None: nautilus={a} ref={b}"
    for f in ("price", "side", "timestamp"):
        if a[f] != b[f]:
            return f"{f} mismatch: nautilus={a[f]} ref={b[f]}"
    if not math.isclose(a["qty"], b["qty"], rel_tol=1e-9, abs_tol=1e-9):
        return f"qty mismatch: nautilus={a['qty']} ref={b['qty']}"
    return None


def _zones_match(a: list[dict], b: list[dict]) -> str | None:
    if len(a) != len(b):
        return f"count mismatch: nautilus={len(a)} ref={len(b)}"
    for na, nb in zip(a, b):
        if na["price"] != nb["price"]:
            return f"price mismatch: nautilus={na['price']} ref={nb['price']}"
        if not math.isclose(na["bid_qty"], nb["bid_qty"], rel_tol=1e-9, abs_tol=1e-9):
            return f"bid_qty mismatch @ {na['price']}"
        if not math.isclose(na["ask_qty"], nb["ask_qty"], rel_tol=1e-9, abs_tol=1e-9):
            return f"ask_qty mismatch @ {na['price']}"
    return None


@pytest.mark.skipif(not _DATA_AVAILABLE, reason="real depth_snapshots fixture data absent")
class TestStructuralStackingParityRealData:
    def test_eleven_recoverable_keys_match_fresh_reference_at_every_throttled_snapshot(self):
        df = _load_real_window()
        instrument = make_instrument()
        registry = RegistryAdapter()
        actor = StackingActor(registry=registry)
        ref = _RefStackingState()

        last_publish_s = float("-inf")
        first_mismatch: str | None = None
        checked = 0

        for row in df.itertuples(index=False):
            snapshot = bucketed_depth_from_df(row, instrument)
            actor.on_data(snapshot)  # producer check: actor must WRITE keys via on_data

            now_s = snapshot.ts_event / 1e9
            if now_s - last_publish_s < DEPTH_INDICATOR_THROTTLE_S:
                continue
            last_publish_s = now_s

            bid_pop, ask_pop = _row_to_bids_asks(row)
            expected = ref.update(bid_pop, ask_pop, snapshot.ts_event, float(snapshot.mark_price))
            checked += 1

            mismatch = _dict_match(registry.get("stacking_significant_last"), expected["stacking_significant_last"])
            if mismatch:
                first_mismatch = f"ts={row.timestamp} stacking_significant_last: {mismatch}"
                break

            mismatch = _zones_match(registry.get("stacking_zones"), expected["stacking_zones"])
            if mismatch:
                first_mismatch = f"ts={row.timestamp} stacking_zones: {mismatch}"
                break

            for key in (
                "stacking_bid_count_5m", "stacking_ask_count_5m", "stacking_dominant",
                "stacking_near_price", "stacking_direction_signal", "sat_on_bid", "sat_on_offer",
            ):
                n_val = registry.get(key)
                e_val = expected[key]
                if n_val != e_val:
                    first_mismatch = f"ts={row.timestamp} {key}: nautilus={n_val} ref={e_val}"
                    break
            if first_mismatch:
                break

            for key in ("stacking_bid_volume_5m", "stacking_ask_volume_5m"):
                n_val = registry.get(key)
                e_val = expected[key]
                if not math.isclose(n_val, e_val, rel_tol=1e-9, abs_tol=1e-9):
                    first_mismatch = f"ts={row.timestamp} {key}: nautilus={n_val} ref={e_val}"
                    break
            if first_mismatch:
                break

        assert checked > 0, "no throttled snapshots processed from the real fixture window"
        assert first_mismatch is None, f"Structural stacking parity mismatch (first divergence): {first_mismatch}"

    def test_none_degradation_refreshing_keys_and_coverage_warning(self, caplog):
        import logging

        df = _load_real_window(n_rows=50)
        instrument = make_instrument()
        registry = RegistryAdapter()
        actor = StackingActor(registry=registry)

        with caplog.at_level(logging.WARNING, logger="backend_nautilus.indicators.depth.stacking_actor"):
            for row in df.itertuples(index=False):
                snapshot = bucketed_depth_from_df(row, instrument)
                actor.on_data(snapshot)

                for key in _UNRECOVERABLE_KEYS:
                    assert registry.get(key) is None, f"{key} should always be None"

        warnings = [r for r in caplog.records if "unavailable" in r.message]
        assert len(warnings) == 1, f"Expected exactly one coverage warning, got {len(warnings)}"

    def test_legacy_cross_check_loose_delta_derived_keys_only(self, monkeypatch):
        """Loose cross-check vs legacy StackingDetector (different threshold
        model, ADR-5). Feeds legacy a minimal BookChange list synthesized from
        BucketDeltaTracker deltas — no EXECUTION changes synthesized, so
        legacy's refreshing_* naturally stays empty (by-design divergence,
        NOT compared here)."""
        df = _load_real_window(n_rows=100)
        instrument = make_instrument()
        registry = RegistryAdapter()
        actor = StackingActor(registry=registry)
        legacy = StackingDetector()
        legacy_tracker = BucketDeltaTracker()

        for row in df.itertuples(index=False):
            snapshot = bucketed_depth_from_df(row, instrument)
            actor.on_data(snapshot)

            bid_pop, ask_pop = _row_to_bids_asks(row)
            fake_now = snapshot.ts_event / 1e9
            monkeypatch.setattr("backend.indicators.depth.stacking.time.time", lambda: fake_now)
            legacy.set_price(float(snapshot.mark_price))

            deltas = legacy_tracker.update(bid_pop, ask_pop)
            changes = [
                BookChange(
                    price=d.bucket_price, side=d.side,
                    qty_before=d.curr_qty - d.qty_delta, qty_after=d.curr_qty,
                    qty_delta=d.qty_delta, change_type="STACKING",
                    trade_volume=0.0, timestamp=fake_now,
                )
                for d in deltas
            ]
            legacy.on_book_changes(changes, dict(bid_pop), dict(ask_pop))

        n_bid_volume = registry.get("stacking_bid_volume_5m")
        legacy_indicators = legacy.get_indicators()
        l_bid_volume = legacy_indicators["stacking_bid_volume_5m"]

        assert n_bid_volume is not None
        # Tightened tolerance (PR5/E2 — was `* 2`, i.e. a 200% relative slack
        # that would pass even a 3x volume error and mask a real regression).
        # `stacking_bid_volume_5m` is a straight sum of BucketDeltaTracker
        # deltas inside the time window — both nautilus and legacy consume
        # the SAME delta stream here, so on THIS fixture (100 rows, well
        # under legacy's `_events` `deque(maxlen=2000)` count-cap) the two
        # sums are empirically EXACT (verified: ratio == 1.0). The only
        # documented divergence source is legacy's count-capped `_events`
        # deque (backend/indicators/depth/stacking.py:33) vs the actor's
        # unbounded time-evicted window (T2.2/E4) — that only bites once the
        # window holds >2000 deltas, which this 100-row fixture never
        # reaches. A 5% relative slack (not exact `math.isclose`) keeps
        # headroom for that theoretical count-cap divergence without masking
        # a real threshold-model bug (which would show up as a large
        # multiple, not a few percent).
        assert abs(n_bid_volume - l_bid_volume) <= max(n_bid_volume, l_bid_volume, 5.0) * 0.05, (
            f"wildly divergent stacking bid volume: nautilus={n_bid_volume} legacy={l_bid_volume}"
        )
        # refreshing_* divergence is by-design (no EXECUTION correlation synthesized) — not compared.
        assert legacy_indicators["refreshing_active"] is False

    def test_bucket_delta_tracker_integration_matches_direct_call(self):
        """Cross-check (not a duplicate of T2.1's unit tests): the actor's
        internal delta stream, inferred from published volume deltas, matches
        calling BucketDeltaTracker.update() directly on the same two
        consecutive snapshots."""
        df = _load_real_window(n_rows=10)
        instrument = make_instrument()
        rows = list(df.itertuples(index=False))

        snap_a = bucketed_depth_from_df(rows[0], instrument)
        snap_b = bucketed_depth_from_df(rows[1], instrument)

        bid_pop_a, ask_pop_a = _row_to_bids_asks(rows[0])
        bid_pop_b, ask_pop_b = _row_to_bids_asks(rows[1])

        direct_tracker = BucketDeltaTracker()
        direct_tracker.update(bid_pop_a, ask_pop_a)
        direct_deltas = direct_tracker.update(bid_pop_b, ask_pop_b)
        direct_bid_volume = sum(d.qty_delta for d in direct_deltas if d.side == "bid")
        direct_ask_volume = sum(d.qty_delta for d in direct_deltas if d.side == "ask")

        registry = RegistryAdapter()
        actor = StackingActor(registry=registry)
        actor.on_data(snap_a)
        # Real fixture rows are ~1s apart (well past the 0.5s throttle) — no
        # timestamp mutation needed.
        actor.on_data(snap_b)

        assert math.isclose(registry.get("stacking_bid_volume_5m"), direct_bid_volume, rel_tol=1e-9)
        assert math.isclose(registry.get("stacking_ask_volume_5m"), direct_ask_volume, rel_tol=1e-9)

    def test_window_is_time_evicted_not_count_capped_on_busy_real_data(self):
        """Regression for the count-cap bug: on the real busy fixture (300
        rows -> thousands of deltas well inside the 5-min sim-time window),
        the retained event window must be bounded by TIME (WINDOW_SECONDS),
        never by a fixed event count. If `StackingActor._events` were still
        `deque(maxlen=2000)`, the 2000-cap would bind before the 300s cutoff
        on this fixture and the oldest retained event would be much younger
        than the full window span -> this assertion would fail."""
        df = _load_real_window()
        instrument = make_instrument()
        registry = RegistryAdapter()
        actor = StackingActor(registry=registry)

        # Density precondition tracker (PR5/E4) — deliberately INDEPENDENT of
        # `actor._events`. Measuring density off `actor._events` itself is
        # circular: that is exactly the state a count-cap bug truncates, so
        # gating on `len(actor._events) > OLD_COUNT_CAP` would SKIP (not
        # fail) the moment the bug is reintroduced — the truncated deque
        # never exceeds its own cap. A FRESH `BucketDeltaTracker`, fed the
        # same population stream, counts total deltas produced regardless of
        # what the actor's window does with them afterwards.
        density_tracker = BucketDeltaTracker()
        total_deltas_produced = 0

        last_ts_event_ns = None
        for row in df.itertuples(index=False):
            snapshot = bucketed_depth_from_df(row, instrument)
            actor.on_data(snapshot)
            last_ts_event_ns = snapshot.ts_event

            bid_pop, ask_pop = _row_to_bids_asks(row)
            total_deltas_produced += len(density_tracker.update(bid_pop, ask_pop))

        # Precondition guard: this regression can only exercise the count-cap
        # bug if the fixture is dense enough to produce MORE deltas than the
        # old `deque(maxlen=2000)` cap within the 300s window. Without this
        # guard, a future fixture swap that thins the data out would make the
        # assertion below fail (or vacuously pass) for the WRONG reason —
        # fixture density, not an actual regression in the actor's
        # window-eviction logic. SKIP with an explicit reason instead, so a
        # red run always means "the actor regressed", not "the fixture
        # changed".
        OLD_COUNT_CAP = 2000
        if total_deltas_produced <= OLD_COUNT_CAP:
            pytest.skip(
                f"fixture not dense enough to exercise the count-cap regression: "
                f"{total_deltas_produced} deltas produced <= old cap ({OLD_COUNT_CAP}) — "
                "this run cannot distinguish time-eviction from count-capping"
            )

        events = actor._events
        assert len(events) > 0, "no events accumulated from the real fixture window"

        oldest_ts_ns = events[0].ts_event_ns
        span_s = (last_ts_event_ns - oldest_ts_ns) / 1e9

        # Teeth: with the old `deque(maxlen=2000)` bug, the fixture's dense
        # delta stream (>2000 deltas well inside 5 min) would cap `events` at
        # 2000 and the retained span would collapse to well under ~150s. A
        # genuine time-evicted window must be allowed to hold MORE than 2000
        # events and span close to the full WINDOW_SECONDS (300s).
        assert span_s > 150.0, (
            f"retained window span {span_s:.1f}s is truncated well below the "
            f"{WINDOW_SECONDS:.0f}s sim-time window — looks count-capped, not time-evicted"
        )

    def test_mutation_z_sig_threshold_change_fails_the_gate(self):
        """Mutation check: prove the significance gate has teeth (PR5/E1,
        walls/exhaustion idiom).

        Monkeypatches the actor-side `Z_SIG` threshold to a wildly different
        value, so its significance classification diverges from the
        reference's own `Z_SIG` (imported once at module load, unaffected by
        mutating `stacking_actor_mod.Z_SIG` — `_RefStackingState._significance`
        closes over the test module's global namespace, not
        `stacking_actor`'s), then confirms the same `stacking_significant_last`
        comparison used in the port-preservation test WOULD hard-fail before
        reverting the mutation.
        """
        df = _load_real_window(n_rows=50)
        instrument = make_instrument()
        registry = RegistryAdapter()
        actor = StackingActor(registry=registry)
        ref = _RefStackingState()

        original_z_sig = stacking_actor_mod.Z_SIG
        stacking_actor_mod.Z_SIG = 999.0  # actor now virtually never flags significance
        try:
            first_mismatch: str | None = None
            last_publish_s = float("-inf")
            for row in df.itertuples(index=False):
                snapshot = bucketed_depth_from_df(row, instrument)
                actor.on_data(snapshot)

                now_s = snapshot.ts_event / 1e9
                if now_s - last_publish_s < DEPTH_INDICATOR_THROTTLE_S:
                    continue
                last_publish_s = now_s

                bid_pop, ask_pop = _row_to_bids_asks(row)
                expected = ref.update(bid_pop, ask_pop, snapshot.ts_event, float(snapshot.mark_price))

                mismatch = _dict_match(
                    registry.get("stacking_significant_last"), expected["stacking_significant_last"]
                )
                if mismatch:
                    first_mismatch = f"ts={row.timestamp} stacking_significant_last: {mismatch}"
                    break
        finally:
            stacking_actor_mod.Z_SIG = original_z_sig

        assert first_mismatch is not None, (
            "Mutation (Z_SIG 2.0->999.0) should have produced a structural "
            "mismatch — if it didn't, the parity gate has no teeth."
        )

    def test_bucket_and_build_population_primitives_are_independently_correct(self):
        """Dedicated primitive-level check (PR5/E1 continued).

        `_bucket`/`_build_population` are imported straight from
        `stacking_actor.py` by BOTH the actor and this file's reference
        helpers — a bug in these shared primitives is invisible to the
        port-preservation comparison above (it would shift actor AND
        reference identically). This test asserts their behavior against
        HARDCODED expected values, independent of any actor/reference
        comparison, so a primitive-level regression fails here even when the
        parity comparison would stay silent.
        """
        assert _bucket(50123.7) == 50100.0
        assert _bucket(50100.0) == 50100.0
        assert _bucket(50199.99) == 50100.0
        assert _bucket(50200.0) == 50200.0
        assert _bucket(0.0) == 0.0

        population = _build_population(
            prices=[50123.7, 50150.2, 50199.9, 50201.0],
            qtys=[1.0, 2.0, 3.0, 4.0],
        )
        assert population == {50100.0: 6.0, 50200.0: 4.0}, (
            f"unexpected population bucketing/aggregation: {population}"
        )
