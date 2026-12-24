"""DepthSnapshotActor — Nautilus port of legacy DOM aggregate (Módulo 3.2, slice 1).

Single-stream actor: consume `BucketedDepthSnapshot` directly (no
`BookTracker`, no `TradeTick` subscription — design D3/D4). The parquet
source is $100-bucketed DOM aggregate data (not raw L2, finding Engram
#2300), so this actor publishes 8 recoverable DOM keys + 3 `None` keys
(top-of-book, unrecoverable from bucketed data) with a one-time coverage
warning — never a phantom bucket-floor value (design D2).

Live vs backtest — same actor class, same handler, same key names. Only the
upstream source differs: live is fed by the raw WS book (all 11 keys real);
backtest is fed by `BucketedDepthSnapshot` (8 real + 3 `None`). This file has
no `if backtest_mode:` branch — the achievable coverage is purely a function
of what the input data carries (fidelity "same code path, source-dependent
coverage").

Trust tier: SCREENING-only (Cribado). Not valid for VALIDATED/paper/testnet/
real promotion until raw L2 book capture exists (D7, program-level).
"""
from __future__ import annotations

import logging
import math
from typing import Any

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import DataType
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.data.depth_data import BucketedDepthSnapshot, record_depth_publication
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

# $100 bucket size — matches legacy DOMProcessor.GROUP_SIZE (backend/indicators/depth/dom.py).
GROUP_SIZE: int = 100

# Sim-time publish throttle (seconds) — matches backend/config.py DEPTH_INDICATOR_THROTTLE_S.
DEPTH_INDICATOR_THROTTLE_S: float = 0.5

# The 3 top-of-book keys that need raw best-bid/best-ask — NOT recoverable from
# $100-bucketed snapshots (design D2). Published as None, never fabricated.
_UNRECOVERABLE_KEYS: tuple[str, ...] = ("dom_best_bid", "dom_spread", "dom_spread_ticks")

_COVERAGE_WARNING: str = (
    "depth(backtest): dom_best_bid/dom_spread/dom_spread_ticks unavailable from "
    "bucketed source -> None (raw L2 not recorded)"
)

_EMPTY_ASK_WARNING: str = (
    "depth(backtest): dom_best_ask unavailable -> None (empty ask book in "
    "snapshot, no fabricated bucket-floor value)"
)

_NO_MARK_PRICE_WARNING: str = (
    "depth(backtest): dom_mid_price unavailable -> None (mark_price<=0, "
    "no-data before first mark tick — never publishing a phantom 0.0 mid)"
)


def _bucket(price: float, group_size: int = GROUP_SIZE) -> float:
    return math.floor(price / group_size) * group_size


def _build_dom_aggregate(
    bid_prices: list[float],
    bid_qtys: list[float],
    ask_prices: list[float],
    ask_qtys: list[float],
    mark_price: float,
) -> dict[str, Any]:
    """Calcula los 8 keys DOM recuperables desde buckets $100.

    Puerto de `DOMProcessor.update()`/`_build_levels()` (backend/indicators/
    depth/dom.py) — solo la parte de agregados de bucket. `dom_best_bid`/
    `dom_spread`/`dom_spread_ticks` NO se calculan acá (no recuperables desde
    datos bucketed, ver design D2 / finding Engram #2300); el caller los
    publica como `None`.

    Rebucketing idempotente (verificado en design): los precios de entrada ya
    son múltiplos exactos de $100 (`floor(price/100)*100 == price`), así que
    re-agrupar es un no-op — reproduce exactamente los agregados que
    `DOMProcessor` calcularía sobre los mismos bytes (base de la parity test,
    Group 6 / PR3).
    """
    # C4: sum duplicate prices instead of last-wins (dict(zip(...)) semantics)
    # — consistency with sibling actors (wall_actor.py/stacking_actor.py's
    # _build_population), which SUM qty for repeated prices via a loop.
    # Immaterial today (input prices are unique $100-bucket floors from
    # BucketedDepthSnapshot) but latent: a duplicate-price input would
    # silently drop volume under the old dict(zip(...)) idiom instead of
    # aggregating it.
    bids: dict[float, float] = {}
    for price, qty in zip(bid_prices, bid_qtys):
        bids[price] = bids.get(price, 0.0) + qty
    asks: dict[float, float] = {}
    for price, qty in zip(ask_prices, ask_qtys):
        asks[price] = asks.get(price, 0.0) + qty

    # dom_best_ask — bucket-granular (design D2 asymmetry note): el precio es
    # el piso del bucket ask más cercano al mid (NO un best-ask crudo), la qty
    # es un agregado real de ese bucket. Si el book de asks viene vacío (ej.
    # snapshot degenerado de inicio de sesión), NO se fabrica un piso $0.0 —
    # se publica `None` explícito (design D2 idiom extendido, finding B2).
    if asks:
        dom_best_ask_price = min(asks.keys())
        dom_best_ask_qty = asks.get(dom_best_ask_price, 0.0)
        dom_best_ask: dict[str, float] | None = {"price": dom_best_ask_price, "qty": dom_best_ask_qty}
    else:
        dom_best_ask = None

    grouped: dict[float, dict[str, float]] = {}
    for price, qty in bids.items():
        key = _bucket(price)
        entry = grouped.setdefault(key, {"bid_qty": 0.0, "ask_qty": 0.0})
        entry["bid_qty"] += qty
    for price, qty in asks.items():
        key = _bucket(price)
        entry = grouped.setdefault(key, {"bid_qty": 0.0, "ask_qty": 0.0})
        entry["ask_qty"] += qty

    levels = [
        {"price": k, "bid_qty": v["bid_qty"], "ask_qty": v["ask_qty"]}
        for k, v in sorted(grouped.items(), reverse=True)
    ]

    dom_bid_total = sum(lvl["bid_qty"] for lvl in levels)
    dom_ask_total = sum(lvl["ask_qty"] for lvl in levels)
    dom_ratio = dom_bid_total / dom_ask_total if dom_ask_total > 0 else 0.0

    total = dom_bid_total + dom_ask_total
    dom_imbalance_pct = (dom_bid_total - dom_ask_total) / total * 100.0 if total > 0 else 0.0

    if dom_imbalance_pct > 30:
        dom_pressure = "STRONG_BID"
    elif dom_imbalance_pct > 10:
        dom_pressure = "BID"
    elif dom_imbalance_pct < -30:
        dom_pressure = "STRONG_ASK"
    elif dom_imbalance_pct < -10:
        dom_pressure = "ASK"
    else:
        dom_pressure = "NEUTRAL"

    return {
        "dom_levels": levels,
        "dom_bid_total": dom_bid_total,
        "dom_ask_total": dom_ask_total,
        "dom_ratio": dom_ratio,
        "dom_imbalance_pct": dom_imbalance_pct,
        "dom_pressure": dom_pressure,
        # dom_mid_price viene del mark_price grabado (real, no fabricado) — NO
        # del piso de bucket colapsado que daría bid_price_0==ask_price_0 en
        # el bucket mid (design D2 "dom_mid_price from mark_price"). Si
        # mark_price<=0 (no-data, ej. snapshot anterior al primer tick de
        # mark price) se publica `None` explícito — NUNCA un mid fantasma de
        # 0.0 (G7, consistencia con ExhaustionActor que ya suprime en este
        # caso via `if not mid_price`).
        "dom_mid_price": mark_price if mark_price > 0 else None,
        "dom_best_ask": dom_best_ask,
    }


class DepthSnapshotActor(Actor):
    """Actor single-stream: consume `BucketedDepthSnapshot`, publica DOM agregado.

    Extiende `Actor` directamente (NO `BaseAccumulatorActor` — no hay warmup
    desde klines). Sin `BookTracker`, sin suscripción a `TradeTick` (design
    D3/D4). Throttle de publicación por sim-time (`data.ts_event`), nunca
    wall-clock.
    """

    def __init__(self, registry: RegistryAdapter, instrument_id: InstrumentId | None = None) -> None:
        super().__init__()
        self._registry = registry
        self._instrument_id = instrument_id
        self._last_publish_s: float = float("-inf")
        self._warned: bool = False
        self._warned_empty_ask: bool = False
        self._warned_no_mark_price: bool = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        # `instrument_id` MUST be passed through to `subscribe_data` (PR1 fix):
        # `DataEngine._handle_custom_data` derives the publish topic from
        # `getattr(data.data, "instrument_id", None)` (BucketedDepthSnapshot
        # carries one), so a subscription with `instrument_id=None` lands on a
        # DIFFERENT topic and silently never receives anything — confirmed
        # empirically (subscribe_data logs "client_id or instrument_id need
        # to be specified" and on_data is never called). No `client_id` is
        # needed for locally-fed backtest data (only for live data clients).
        self.subscribe_data(DataType(BucketedDepthSnapshot), instrument_id=self._instrument_id)

    def book_history_window_seconds(self) -> float:
        """DOM aggregate is stateless per snapshot."""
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

        # Sim-time throttle — nunca wall-clock (ver no-wall-clock guard test).
        now_s = data.ts_event / 1e9
        if now_s - self._last_publish_s < DEPTH_INDICATOR_THROTTLE_S:
            return
        self._last_publish_s = now_s

        aggregate = _build_dom_aggregate(
            list(data.bid_prices),
            list(data.bid_qtys),
            list(data.ask_prices),
            list(data.ask_qtys),
            float(data.mark_price),
        )
        for key, value in aggregate.items():
            self._registry.set(key, value)

        for key in _UNRECOVERABLE_KEYS:
            self._registry.set(key, None)
        record_depth_publication(self._registry, "DepthSnapshotActor")

        if not self._warned:
            logger.warning(_COVERAGE_WARNING)
            self._warned = True

        if aggregate["dom_best_ask"] is None and not self._warned_empty_ask:
            logger.warning(_EMPTY_ASK_WARNING)
            self._warned_empty_ask = True

        if aggregate["dom_mid_price"] is None and not self._warned_no_mark_price:
            logger.warning(_NO_MARK_PRICE_WARNING)
            self._warned_no_mark_price = True
