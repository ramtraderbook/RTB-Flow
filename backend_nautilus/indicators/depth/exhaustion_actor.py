"""ExhaustionActor — Nautilus port of legacy EXHAUSTION detector (Módulo 3.2, slice 2 PR3).

Single-stream actor: consumes `BucketedDepthSnapshot` directly (same D3/D4
precedent as `DepthSnapshotActor`/`WallActor`) — no `BookTracker`, no
`TradeTick` subscription (exhaustion needs no trades).

STATELESS: unlike `WallActor`, exhaustion zones are a PURE FUNCTION of the
CURRENT snapshot only — no age tracking across snapshots is needed (there is
no `first_seen`/`last_seen`/`peak_qty` concept in the legacy detector, so no
age layer is kept here).

Threshold model is the legacy static `mean(qtys) * EXHAUSTION_RATIO` — kept
VERBATIM (NOT switched to z-MAD like `WallActor`) because it is
scale-invariant: the mean of the population scales with the bucket size, so
it works unmodified on $100-bucketed data with no re-tuning needed.

All timestamps are sim-time ns from `data.ts_event` — never `time.time()`/
`monotonic()`/`datetime.now()` (fidelity CORE rule, CLAUDE.md).

Trust tier: SCREENING-only (Cribado). Not valid for VALIDATED/paper/testnet/
real promotion (inherits the DepthSnapshotActor/WallActor precedent).
"""
from __future__ import annotations

import logging
import statistics
from typing import Any

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import DataType
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.data.depth_data import BucketedDepthSnapshot, record_depth_publication
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

# Sim-time publish throttle (seconds) — same constant/idiom as wall_actor.py.
DEPTH_INDICATOR_THROTTLE_S: float = 0.5

# Verbatim legacy constants (backend/indicators/depth/exhaustion.py) — kept
# unchanged by design. The mean*ratio threshold is scale-invariant, so it is
# bucket-safe as-is (no re-tuning needed for $100-bucketed data).
CONSECUTIVE_LEVELS: int = 3
EXHAUSTION_RATIO: float = 0.2
ZONE_MERGE_DISTANCE: float = 200.0  # $200 zone-merge, verbatim legacy behaviour


def _build_levels(prices: list[float], qtys: list[float]) -> dict[float, float]:
    """Reconstruye dict price->qty desde arrays paralelos, saltando padding
    price<=0/qty<=0 (mismo criterio que `catalog_helpers._valid_buckets`).
    Suma qtys si el mismo precio aparece más de una vez."""
    levels: dict[float, float] = {}
    for price, qty in zip(prices, qtys):
        if price is None or qty is None or price <= 0 or qty <= 0:
            continue
        levels[price] = levels.get(price, 0.0) + qty
    return levels


def _find_exhaustion(sorted_levels: list[tuple[float, float]]) -> tuple[bool, list[dict], float | None]:
    """Puerto verbatim de `ExhaustionDetector._find_exhaustion` (legacy,
    `backend/indicators/depth/exhaustion.py`)."""
    if len(sorted_levels) < CONSECUTIVE_LEVELS:
        return False, [], None

    qtys = [q for _, q in sorted_levels if q > 0]
    if not qtys:
        return False, [], None

    avg_qty = statistics.mean(qtys)
    threshold = avg_qty * EXHAUSTION_RATIO

    zones: list[dict] = []
    nearest: float | None = None
    consecutive = 0
    zone_start: float | None = None

    for price, qty in sorted_levels:
        if qty < threshold:
            consecutive += 1
            if zone_start is None:
                zone_start = price
            if consecutive >= CONSECUTIVE_LEVELS:
                if nearest is None:
                    nearest = zone_start
                if zones and abs(zones[-1]["end"] - price) <= ZONE_MERGE_DISTANCE:
                    zones[-1]["end"] = price
                    zones[-1]["count"] += 1
                else:
                    zones.append({
                        "start": zone_start,
                        "end": price,
                        "count": consecutive,
                        "avg_qty": avg_qty,
                    })
        else:
            consecutive = 0
            zone_start = None

    return len(zones) > 0, zones, nearest


class ExhaustionActor(Actor):
    """Actor single-stream: consume `BucketedDepthSnapshot`, publica exhaustion agregado.

    Extiende `Actor` directamente (mismo patrón que `WallActor`). Sin
    `BookTracker`, sin suscripción a `TradeTick`. Throttle de publicación por
    sim-time (`data.ts_event`), nunca wall-clock. STATELESS entre snapshots —
    a diferencia de `WallActor` no mantiene dicts de estado (no hay age
    layer, el detector legacy tampoco lo tiene).
    """

    def __init__(self, registry: RegistryAdapter, instrument_id: InstrumentId | None = None) -> None:
        super().__init__()
        self._registry = registry
        self._instrument_id = instrument_id
        self._last_publish_s: float = float("-inf")

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        # `instrument_id` MUST be passed through (see depth_actor.py's
        # on_start docstring for the full explanation — same fix, same root
        # cause, PR1).
        self.subscribe_data(DataType(BucketedDepthSnapshot), instrument_id=self._instrument_id)

    def book_history_window_seconds(self) -> float:
        """Exhaustion is stateless per snapshot."""
        return 0.0

    def reset_book_history(self) -> None:
        """Stateless; reset publish throttle so the release snapshot is read."""
        self._last_publish_s = float("-inf")

    # ------------------------------------------------------------------
    # Data handler
    # ------------------------------------------------------------------

    def on_data(self, data: Any) -> None:
        if not isinstance(data, BucketedDepthSnapshot):
            return

        # Sim-time throttle — nunca wall-clock (fidelity CORE, CLAUDE.md).
        now_s = data.ts_event / 1e9
        if now_s - self._last_publish_s < DEPTH_INDICATOR_THROTTLE_S:
            return
        self._last_publish_s = now_s

        mid_price = data.mark_price
        bids = _build_levels(list(data.bid_prices), list(data.bid_qtys))
        asks = _build_levels(list(data.ask_prices), list(data.ask_qtys))

        if not mid_price or not bids or not asks:
            self._publish(False, False, [], [], None, None, "NONE")
            return

        ask_sorted = sorted((p, q) for p, q in asks.items() if p >= mid_price)
        exhaustion_above, above_zones, nearest_above = _find_exhaustion(ask_sorted)

        bid_sorted = sorted(((p, q) for p, q in bids.items() if p <= mid_price), reverse=True)
        exhaustion_below, below_zones, nearest_below = _find_exhaustion(bid_sorted)

        if exhaustion_above and exhaustion_below:
            signal = "BOTH"
        elif exhaustion_above:
            signal = "FAST_MOVE_UP_POSSIBLE"
        elif exhaustion_below:
            signal = "FAST_MOVE_DOWN_POSSIBLE"
        else:
            signal = "NONE"

        self._publish(
            exhaustion_above, exhaustion_below,
            above_zones, below_zones,
            nearest_above, nearest_below,
            signal,
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _publish(
        self,
        exhaustion_above: bool,
        exhaustion_below: bool,
        above_zones: list[dict],
        below_zones: list[dict],
        nearest_above: float | None,
        nearest_below: float | None,
        signal: str,
    ) -> None:
        aggregate: dict[str, Any] = {
            "exhaustion_above": exhaustion_above,
            "exhaustion_below": exhaustion_below,
            "exhaustion_above_zones": above_zones,
            "exhaustion_below_zones": below_zones,
            "exhaustion_nearest_above": nearest_above,
            "exhaustion_nearest_below": nearest_below,
            "exhaustion_signal": signal,
        }
        for key, value in aggregate.items():
            self._registry.set(key, value)
        record_depth_publication(self._registry, "ExhaustionActor")
