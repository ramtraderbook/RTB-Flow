"""StackingActor — Nautilus port of legacy STACKING detector (Módulo 3.2, slice 2 PR2).

Single-stream actor: consume `BucketedDepthSnapshot` directly (no raw-trade
subscription — same D3/D4 precedent as `DepthSnapshotActor`/`WallActor`).
Delegates the per-snapshot delta computation to the standalone
`BucketDeltaTracker` (`bucket_delta_tracker.py`) — the actor owns
significance scoring (adaptive z-score-MAD, grounded in
`PassiveLevelTracker`, design §5) and the 5-minute sim-time window.

Legacy `StackingDetector` (`backend/indicators/depth/stacking.py`) correlates
`STACKING` events against `EXECUTION`/`REMOVED_LEVEL` book changes (fed by
`BookTracker` off the raw trade stream) to detect `refreshing_*` (level being
refilled after being taken). This actor has NO raw-trade subscription, so
`refreshing_levels`/`refreshing_active`/`refreshing_side` are NOT
recoverable — published as `None` via the `_UNRECOVERABLE_KEYS` idiom
(docs/ADR/ADR-0011-refreshing-keys-none.md), same pattern as
`depth_actor.py`'s 3 top-of-book keys. This remains the default standalone
fallback; the shared builder suppresses it when RefreshingActor owns those keys.

All timestamps are sim-time ns from `data.ts_event` — never wall-clock
(fidelity CORE rule). The 5-minute stacking window is evicted purely by
sim-time cutoff. State (tracker, events deque, throttle ref) advances ONLY
on post-throttle snapshots (design ADR-6).

ACCEPTED SCREENING-tier deviation (ADR-6, G10): the throttle `return` in
`on_data()` fires BEFORE `BucketDeltaTracker.update()` is called, so a
snapshot arriving inside the 0.5s throttle window is skipped in full —
`update()` never sees it, its book state is never diffed. The tracker's
`prev` baseline only advances on post-throttle (published) snapshots, so
any deltas that happened between two skipped snapshots get COLLAPSED
into a single lump delta at the next publish, instead of being resolved
snapshot-by-snapshot. Legacy live STACKING detection runs per-tick
(~100ms cadence, no 0.5s gate) off the raw trade stream, so this
actor's screening-tier delta resolution is coarser whenever the input
feed arrives faster than the throttle. This is a deliberate tradeoff
(Cribado, not VALIDATED/paper/real) — not a bug to silently patch.

Trust tier: SCREENING-only (Cribado). Not valid for VALIDATED/paper/testnet/
real promotion (inherits the DepthSnapshotActor P1.3 blocker).
"""
from __future__ import annotations

import logging
import math
import statistics
from collections import deque
from dataclasses import dataclass
from typing import Any

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import DataType
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.data.depth_data import BucketedDepthSnapshot
from backend_nautilus.indicators.depth.bucket_delta_tracker import (
    BucketDelta,
    BucketDeltaTracker,
)
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

# $100 bucket size — matches depth_actor.py/wall_actor.py GROUP_SIZE.
GROUP_SIZE: int = 100

# Sim-time publish throttle (seconds) — same constant/idiom as depth_actor.py/wall_actor.py.
DEPTH_INDICATOR_THROTTLE_S: float = 0.5

# Adaptive z-score-MAD significance parameters (design §5), grounded in
# PassiveLevelTracker — mirror wall_actor.py's Z_WALL/MIN_POPULATION shape,
# redefined locally per design ("do not silently diverge" — same values).
MAD_EPSILON: float = 0.01
Z_SIG: float = 2.0
SIG_FLOOR_BTC: float = 0.5
MIN_POPULATION: int = 2

# 5-minute stacking window, sim-time.
WINDOW_SECONDS: float = 300.0

# Legacy magic numbers (backend/indicators/depth/stacking.py), kept as named
# constants — "near price" band for stacking_near_price and the narrower
# "sat on" band used for sat_on_bid/sat_on_offer.
NEAR_PRICE_RANGE: float = 200.0
SAT_ON_RANGE: float = 50.0
SAT_ON_THRESHOLD_BTC: float = 2.0

# The 3 refreshing_* keys need EXECUTION/REMOVED_LEVEL correlation against a
# per-price trade stream — NOT recoverable from a $100 bucket, and a raw-trade
# subscription would only manufacture a bucket-level heuristic. Adding it is
# rejected. Legacy now uses event time but still hardcodes bid. The strict
# raw actor is a separate owner; this actor's default fallback stays None.
# See docs/ADR/ADR-0011-refreshing-keys-none.md and the integration guide.
_UNRECOVERABLE_KEYS: tuple[str, ...] = (
    "refreshing_levels",
    "refreshing_active",
    "refreshing_side",
)

_COVERAGE_WARNING: str = (
    "depth(backtest): refreshing_levels/refreshing_active/refreshing_side unavailable "
    "-> None (no raw-trade subscription, no EXECUTION correlation)"
)

_NO_MARK_PRICE_WARNING: str = (
    "depth(backtest): stacking_near_price/sat_on_bid/sat_on_offer computed as "
    "no-data (False) -> mark_price<=0, never distance-gating against a "
    "phantom 0.0 mid (G7, consistency with ExhaustionActor/DepthSnapshotActor)"
)


@dataclass(frozen=True)
class StackingEvent:
    """Evento de stacking — timestamp en sim-time ns."""

    bucket_price: float
    side: str
    qty_added: float
    ts_event_ns: int
    significant: bool


def _bucket(price: float, group_size: int = GROUP_SIZE) -> float:
    """Re-bucket idempotente — mismo idiom que depth_actor.py/wall_actor.py."""
    return math.floor(price / group_size) * group_size


def _build_population(prices: list[float], qtys: list[float]) -> dict[float, float]:
    population: dict[float, float] = {}
    for price, qty in zip(prices, qtys):
        bp = _bucket(price)
        population[bp] = population.get(bp, 0.0) + qty
    return population


def _significance(deltas: list[BucketDelta]) -> dict[BucketDelta, bool]:
    """Adaptive z-MAD significance sobre la población de deltas positivos del
    snapshot actual, por lado (design §5/T2.2). Fallback a `SIG_FLOOR_BTC`
    cuando la población de ese lado no alcanza `MIN_POPULATION`."""
    result: dict[BucketDelta, bool] = {}
    for side in ("bid", "ask"):
        side_deltas = [d for d in deltas if d.side == side]
        if len(side_deltas) < MIN_POPULATION:
            for d in side_deltas:
                result[d] = d.qty_delta >= SIG_FLOOR_BTC
            continue
        values = [d.qty_delta for d in side_deltas]
        median = statistics.median(values)
        mad = statistics.median([abs(v - median) for v in values])
        sigma_eq = max(1.4826 * mad, MAD_EPSILON)
        for d in side_deltas:
            z = (d.qty_delta - median) / sigma_eq
            result[d] = z >= Z_SIG
    return result


class StackingActor(Actor):
    """Actor single-stream: consume `BucketedDepthSnapshot`, publica stacking agregado.

    Extiende `Actor` directamente (mismo patrón que `DepthSnapshotActor`/
    `WallActor`). Delega el cálculo de deltas al `BucketDeltaTracker`, sin
    suscripción al stream de trades crudos. Throttle de publicación por
    sim-time (`data.ts_event`), nunca wall-clock.
    """

    def __init__(self, registry: RegistryAdapter, instrument_id: InstrumentId | None = None, *,
                 publish_unavailable_refreshing: bool = True) -> None:
        super().__init__()
        self._registry = registry
        self._publish_unavailable_refreshing = publish_unavailable_refreshing
        self._instrument_id = instrument_id
        self._last_publish_s: float = float("-inf")
        self._tracker = BucketDeltaTracker()
        # Unbounded container — time-evicted below (never count-capped).
        self._events: deque[StackingEvent] = deque()
        self._warned: bool = False
        self._warned_no_mark_price: bool = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        # `instrument_id` MUST be passed through (see depth_actor.py's
        # on_start docstring for the full explanation — same fix, same root
        # cause, PR1).
        self.subscribe_data(DataType(BucketedDepthSnapshot), instrument_id=self._instrument_id)

    # ------------------------------------------------------------------
    # Data handler
    # ------------------------------------------------------------------

    def on_data(self, data: Any) -> None:
        if not isinstance(data, BucketedDepthSnapshot):
            return

        # Sim-time throttle — nunca wall-clock (fidelity CORE).
        now_s = data.ts_event / 1e9
        if now_s - self._last_publish_s < DEPTH_INDICATOR_THROTTLE_S:
            return
        self._last_publish_s = now_s

        bid_pop = _build_population(list(data.bid_prices), list(data.bid_qtys))
        ask_pop = _build_population(list(data.ask_prices), list(data.ask_qtys))

        deltas = self._tracker.update(bid_pop, ask_pop)
        significance = _significance(deltas)

        for d in deltas:
            self._events.append(
                StackingEvent(
                    bucket_price=d.bucket_price,
                    side=d.side,
                    qty_added=d.qty_delta,
                    ts_event_ns=data.ts_event,
                    significant=significance[d],
                )
            )

        cutoff_ns = data.ts_event - int(WINDOW_SECONDS * 1e9)
        while self._events and self._events[0].ts_event_ns < cutoff_ns:
            self._events.popleft()
        view = list(self._events)

        self._publish(view, float(data.mark_price))

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _publish(self, view: list[StackingEvent], mark_price: float) -> None:
        bid_events = [e for e in view if e.side == "bid"]
        ask_events = [e for e in view if e.side == "ask"]

        stacking_bid_volume_5m = sum(e.qty_added for e in bid_events)
        stacking_ask_volume_5m = sum(e.qty_added for e in ask_events)
        stacking_bid_count_5m = len(bid_events)
        stacking_ask_count_5m = len(ask_events)

        if stacking_bid_volume_5m > stacking_ask_volume_5m:
            stacking_dominant = "BID"
        elif stacking_ask_volume_5m > stacking_bid_volume_5m:
            stacking_dominant = "ASK"
        else:
            stacking_dominant = "NEUTRAL"

        significant_events = [e for e in view if e.significant]
        stacking_significant_last: dict[str, Any] | None = None
        if significant_events:
            # C3: pick the LAST-appended event on a ts_event_ns tie (matches
            # Legacy `_calculate_indicators` — backend/indicators/depth/
            # stacking.py — which does `reversed(list(self._events))` and
            # takes the first match, i.e. most-recently-appended). Plain
            # `max(..., key=ts_event_ns)` returns the FIRST-appended event on
            # a tie (Python's max keeps the first maximal element), which
            # diverges from Legacy ordering whenever two events share a
            # timestamp. Break ties by list index (secondary key) to prefer
            # the later-appended event.
            _, last = max(
                enumerate(significant_events),
                key=lambda pair: (pair[1].ts_event_ns, pair[0]),
            )
            stacking_significant_last = {
                "price": last.bucket_price,
                "side": last.side,
                "qty": last.qty_added,
                "timestamp": last.ts_event_ns,
            }

        # G7: mark_price<=0 (no-data, ej. snapshot anterior al primer tick de
        # mark price) NUNCA se usa como referencia de distancia — se trata
        # como "sin dato" (False), no como un mid fantasma en $0 (consistencia
        # con ExhaustionActor/DepthSnapshotActor).
        has_mark_price = mark_price > 0
        stacking_near_price = has_mark_price and any(
            abs(e.bucket_price - mark_price) <= NEAR_PRICE_RANGE for e in view
        )

        zones: dict[float, dict[str, Any]] = {}
        for e in view:
            key = _bucket(e.bucket_price)
            entry = zones.setdefault(key, {"price": key, "bid_qty": 0.0, "ask_qty": 0.0})
            if e.side == "bid":
                entry["bid_qty"] += e.qty_added
            else:
                entry["ask_qty"] += e.qty_added
        stacking_zones = sorted(zones.values(), key=lambda z: z["price"], reverse=True)

        if stacking_bid_volume_5m > stacking_ask_volume_5m * 1.5:
            stacking_direction_signal = "BULLISH"
        elif stacking_ask_volume_5m > stacking_bid_volume_5m * 1.5:
            stacking_direction_signal = "BEARISH"
        else:
            stacking_direction_signal = "NEUTRAL"

        # C1 reconciliation note (coverage_matrix.py): sat_on_bid/sat_on_offer
        # here are STACKING-volume-derived (near-mark-price aggregate of this
        # actor's own bucket deltas), NOT the Legacy canonical meaning. Legacy
        # publishes sat_on_bid/sat_on_offer TWICE per cycle in
        # `_publish_indicators` (backend/indicators/depth/module.py): first
        # from `StackingDetector.get_indicators()` (same stacking-volume
        # semantics as below), then from
        # `PassiveAbsorptionDetector.get_indicators()`, which OVERWRITES it
        # with passive-absorption semantics (persistent resting liquidity
        # that repeatedly absorbs aggressive flow without breaking, tracked
        # separately from stacking deltas) — Legacy's registry therefore ends
        # up holding the PassiveAbsorptionDetector value, not this one.
        # `PassiveAbsorptionDetector` has NOT been ported to Nautilus, so
        # this actor's sat_on_bid/sat_on_offer is the ONLY producer here and
        # never carries the passive-absorption meaning. Do not conflate the
        # two when reasoning about strategy YAMLs referencing these keys.
        sat_on_bid = has_mark_price and (
            sum(
                e.qty_added
                for e in bid_events
                if abs(e.bucket_price - mark_price) <= SAT_ON_RANGE
            )
            >= SAT_ON_THRESHOLD_BTC
        )
        sat_on_offer = has_mark_price and (
            sum(
                e.qty_added
                for e in ask_events
                if abs(e.bucket_price - mark_price) <= SAT_ON_RANGE
            )
            >= SAT_ON_THRESHOLD_BTC
        )

        aggregate: dict[str, Any] = {
            "stacking_bid_volume_5m": stacking_bid_volume_5m,
            "stacking_ask_volume_5m": stacking_ask_volume_5m,
            "stacking_bid_count_5m": stacking_bid_count_5m,
            "stacking_ask_count_5m": stacking_ask_count_5m,
            "stacking_dominant": stacking_dominant,
            "stacking_significant_last": stacking_significant_last,
            "stacking_near_price": stacking_near_price,
            "stacking_zones": stacking_zones,
            "stacking_direction_signal": stacking_direction_signal,
            "sat_on_bid": sat_on_bid,
            "sat_on_offer": sat_on_offer,
        }
        for key, value in aggregate.items():
            self._registry.set(key, value)

        # Default keeps the existing standalone contract. A coordinated
        # builder transfers only these keys to RefreshingActor when selected.
        if self._publish_unavailable_refreshing:
            for key in _UNRECOVERABLE_KEYS:
                self._registry.set(key, None)
            if not self._warned:
                logger.warning(_COVERAGE_WARNING)
                self._warned = True

        if not has_mark_price and not self._warned_no_mark_price:
            logger.warning(_NO_MARK_PRICE_WARNING)
            self._warned_no_mark_price = True
