"""WallActor — Nautilus port of legacy WALLS detector (Módulo 3.2, slice 2 PR1).

Single-stream actor: consume `BucketedDepthSnapshot` directly (no `BookTracker`,
no `TradeTick` subscription — same D3/D4 precedent as `DepthSnapshotActor`).
Wall membership/threshold are a PURE FUNCTION of the current snapshot (stateless
in the DOM sense) — the actor keeps `_bid_walls`/`_ask_walls` dicts across
snapshots ONLY to stamp `first_seen`/`last_seen`/`peak_qty` on wall entries,
never to feed membership itself (design ADR-1).

Threshold model is adaptive z-score-MAD (`sigma_eq = max(1.4826*mad, epsilon)`),
grounded in the live `PassiveLevelTracker` (`backend/indicators/depth/
passive_level_tracker.py`) — NOT the legacy static `WALL_THRESHOLD_ABS`
constant, which is statistically unsound on bucket-aggregated populations
(design ADR-3). Parity is against a fresh in-test z-MAD reference +
non-degeneracy, not exact equality to legacy (design ADR-5).

All timestamps are sim-time ns from `data.ts_event` — never `time.time()`/
`monotonic()`/`datetime.now()` (fidelity CORE rule, design §3.4). State (age
dicts, throttle ref) advances ONLY on post-throttle snapshots (design ADR-6).

ACCEPTED SCREENING-tier deviation (ADR-6, G10): the throttle `return` in
`on_data()` fires BEFORE any wall-age/membership bookkeeping runs, so a
snapshot arriving inside the 0.5s throttle window is skipped in full —
never seen by the age-tracking dicts, not merged, not partially applied.
Legacy live wall detection instead runs per-tick (~100ms cadence, no
0.5s gate), so `first_seen`/`last_seen`/`peak_qty` age tracking here has
coarser resolution than legacy live whenever the input feed arrives
faster than the throttle. This is a deliberate SCREENING-tier tradeoff
(Cribado, not VALIDATED/paper/real) — not a bug to silently patch.

Trust tier: SCREENING-only (Cribado). Not valid for VALIDATED/paper/testnet/
real promotion (inherits the DepthSnapshotActor P1.3 blocker).
"""
from __future__ import annotations

import logging
import math
import statistics
from dataclasses import dataclass
from typing import Any

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import DataType
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.data.depth_data import BucketedDepthSnapshot, record_depth_publication
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

# $100 bucket size — matches depth_actor.py GROUP_SIZE / legacy DOMProcessor.
GROUP_SIZE: int = 100

# Sim-time publish throttle (seconds) — same constant/idiom as depth_actor.py.
DEPTH_INDICATOR_THROTTLE_S: float = 0.5

# Adaptive z-score-MAD parameters (design §5 table) — grounded in
# PassiveLevelTracker, NOT legacy WALL_THRESHOLD_ABS/WALL_THRESHOLD_SIGMA.
WALL_MAD_EPSILON: float = 0.01
Z_WALL: float = 2.0
Z_THICK: float = 1.5
MIN_POPULATION: int = 2


@dataclass
class WallInfo:
    """Estado de un wall entre snapshots — timestamps en sim-time ns."""

    bucket_price: float
    qty: float
    side: str
    first_seen_ns: int
    last_seen_ns: int
    peak_qty: float


def _bucket(price: float, group_size: int = GROUP_SIZE) -> float:
    """Re-bucket un precio al piso de `$group_size` — reusa el idiom de
    `depth_actor.py` (design §2). Sobre datos ya bucketed a $100 es un no-op
    idempotente (probado en slice 1); acá defiende contra futuras fuentes de
    datos con granularidad más fina y da al parity harness un punto de
    mutación real (design §6 mutation test)."""
    return math.floor(price / group_size) * group_size


def _build_population(prices: list[float], qtys: list[float]) -> dict[float, float]:
    """Agrupa (price, qty) re-bucketing por `_bucket()` — suma qtys que caigan
    en el mismo bucket tras el re-bucketing."""
    population: dict[float, float] = {}
    for price, qty in zip(prices, qtys):
        bp = _bucket(price)
        population[bp] = population.get(bp, 0.0) + qty
    return population


def _stats(qtys: list[float]) -> tuple[float, float]:
    """Devuelve (median, sigma_eq) via z-score-MAD robusto (design §5)."""
    median = statistics.median(qtys)
    mad = statistics.median([abs(q - median) for q in qtys])
    sigma_eq = max(1.4826 * mad, WALL_MAD_EPSILON)
    return median, sigma_eq


def _zscores(population: dict[float, float]) -> dict[float, float]:
    """Z-score por bucket_price, o {} si la población no alcanza MIN_POPULATION."""
    if len(population) < MIN_POPULATION:
        return {}
    median, sigma_eq = _stats(list(population.values()))
    return {price: (qty - median) / sigma_eq for price, qty in population.items()}


def _detect_thick_wall(side: str, zscores: dict[float, float]) -> bool:
    """3+ buckets $100 CONSECUTIVOS (ordenados hacia afuera del mid) con z >= Z_THICK.

    "CONSECUTIVOS" exige adyacencia real de precio (`abs(price - prev_price)
    == GROUP_SIZE`), no solo posición consecutiva en la lista ordenada — un
    book bucketed real puede tener buckets faltantes (gaps, finding Engram
    #2300), y sin este guard 3 buckets calificados pero separados por un
    gap disparan un falso thick wall (B3)."""
    if not zscores:
        return False
    # bid: precios descendentes (más cerca del mid primero); ask: ascendentes.
    sorted_prices = sorted(zscores.keys(), reverse=(side == "bid"))
    consecutive = 0
    prev_price: float | None = None
    for price in sorted_prices:
        if zscores[price] >= Z_THICK:
            if prev_price is not None and abs(price - prev_price) != GROUP_SIZE:
                consecutive = 0
            consecutive += 1
            prev_price = price
            if consecutive >= 3:
                return True
        else:
            consecutive = 0
            prev_price = None
    return False


class WallActor(Actor):
    """Actor single-stream: consume `BucketedDepthSnapshot`, publica walls agregados.

    Extiende `Actor` directamente (mismo patrón que `DepthSnapshotActor`). Sin
    `BookTracker`, sin suscripción a `TradeTick`. Throttle de publicación por
    sim-time (`data.ts_event`), nunca wall-clock.
    """

    def __init__(self, registry: RegistryAdapter, instrument_id: InstrumentId | None = None) -> None:
        super().__init__()
        self._registry = registry
        self._instrument_id = instrument_id
        self._last_publish_s: float = float("-inf")
        self._bid_walls: dict[float, WallInfo] = {}
        self._ask_walls: dict[float, WallInfo] = {}

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        # `instrument_id` MUST be passed through (see depth_actor.py's
        # on_start docstring for the full explanation — same fix, same root
        # cause, PR1).
        self.subscribe_data(DataType(BucketedDepthSnapshot), instrument_id=self._instrument_id)

    def book_history_window_seconds(self) -> float:
        """Wall membership is per-snapshot; only age/peak history resets."""
        return 0.0

    def reset_book_history(self) -> None:
        """Drop warm-up wall age/peak memory; next snapshot starts fresh."""
        self._bid_walls = {}
        self._ask_walls = {}
        self._last_publish_s = float("-inf")

    # ------------------------------------------------------------------
    # Data handler
    # ------------------------------------------------------------------

    def on_data(self, data: Any) -> None:
        if not isinstance(data, BucketedDepthSnapshot):
            return

        # Sim-time throttle — nunca wall-clock (fidelity CORE, design §3.4).
        now_s = data.ts_event / 1e9
        if now_s - self._last_publish_s < DEPTH_INDICATOR_THROTTLE_S:
            return
        self._last_publish_s = now_s

        bid_pop = _build_population(list(data.bid_prices), list(data.bid_qtys))
        ask_pop = _build_population(list(data.ask_prices), list(data.ask_qtys))

        bid_z = _zscores(bid_pop)
        ask_z = _zscores(ask_pop)

        bid_wall_prices = {price for price, z in bid_z.items() if z >= Z_WALL}
        ask_wall_prices = {price for price, z in ask_z.items() if z >= Z_WALL}

        self._update_age_state(self._bid_walls, "bid", bid_pop, bid_wall_prices, data.ts_event)
        self._update_age_state(self._ask_walls, "ask", ask_pop, ask_wall_prices, data.ts_event)

        thick_wall_bid = _detect_thick_wall("bid", bid_z)
        thick_wall_ask = _detect_thick_wall("ask", ask_z)

        self._publish(thick_wall_bid, thick_wall_ask)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _update_age_state(
        self,
        walls: dict[float, WallInfo],
        side: str,
        population: dict[float, float],
        wall_prices: set[float],
        ts_event_ns: int,
    ) -> None:
        """Actualiza/crea/dropea `WallInfo` en sim-time (design §3.2 paso 4).

        No hay heurísticas de reappear-grace / stale-clean (ADR-1, deviation
        documentada) — un bucket que deja de calificar se dropea inmediatamente.
        """
        for price in wall_prices:
            qty = population[price]
            if price in walls:
                w = walls[price]
                w.qty = qty
                w.last_seen_ns = ts_event_ns
                w.peak_qty = max(w.peak_qty, qty)
            else:
                walls[price] = WallInfo(
                    bucket_price=price,
                    qty=qty,
                    side=side,
                    first_seen_ns=ts_event_ns,
                    last_seen_ns=ts_event_ns,
                    peak_qty=qty,
                )

        for price in list(walls.keys()):
            if price not in wall_prices:
                del walls[price]

    def _publish(self, thick_wall_bid: bool, thick_wall_ask: bool) -> None:
        # Legacy order: bids desc (closest-to-mid first among descending price),
        # asks asc — mirror backend/indicators/depth/walls.py._calculate_indicators.
        bid_walls_list = [
            self._wall_entry(w)
            for w in sorted(self._bid_walls.values(), key=lambda w: w.bucket_price, reverse=True)
        ]
        ask_walls_list = [
            self._wall_entry(w)
            for w in sorted(self._ask_walls.values(), key=lambda w: w.bucket_price)
        ]

        nearest_bid_wall = bid_walls_list[0] if bid_walls_list else None
        nearest_ask_wall = ask_walls_list[0] if ask_walls_list else None

        wall_total_bid_qty = sum(w.qty for w in self._bid_walls.values())
        wall_total_ask_qty = sum(w.qty for w in self._ask_walls.values())

        if wall_total_bid_qty > wall_total_ask_qty:
            wall_dominant = "BID"
        elif wall_total_ask_qty > wall_total_bid_qty:
            wall_dominant = "ASK"
        else:
            wall_dominant = "NEUTRAL"

        aggregate: dict[str, Any] = {
            "bid_walls": bid_walls_list,
            "ask_walls": ask_walls_list,
            "bid_wall_count": len(bid_walls_list),
            "ask_wall_count": len(ask_walls_list),
            "bid_wall_near_price": nearest_bid_wall["price"] if nearest_bid_wall else None,
            "ask_wall_near_price": nearest_ask_wall["price"] if nearest_ask_wall else None,
            "nearest_bid_wall": nearest_bid_wall,
            "nearest_ask_wall": nearest_ask_wall,
            "wall_dominant": wall_dominant,
            "thick_wall_bid": thick_wall_bid,
            "thick_wall_ask": thick_wall_ask,
            "wall_total_bid_qty": wall_total_bid_qty,
            "wall_total_ask_qty": wall_total_ask_qty,
        }
        for key, value in aggregate.items():
            self._registry.set(key, value)
        record_depth_publication(self._registry, "WallActor")

    @staticmethod
    def _wall_entry(w: WallInfo) -> dict[str, Any]:
        return {
            "price": w.bucket_price,
            "qty": w.qty,
            "first_seen": w.first_seen_ns,
            "last_seen": w.last_seen_ns,
            "peak_qty": w.peak_qty,
        }
