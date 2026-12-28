"""Live paper L2 depth delivery — STAGE-compatible, SCREENING-only.

Paper-only opt-in behind ``--allow-screening-depth-live``.  One live book is
turned into two products on the owner loop:

* the 100 ms ``RawL2Snapshot`` for the eight exact-price raw actors, and
* a 1 s ``BucketedDepthSnapshot`` built with the recorder's exact $100
  bucketing, top-20 range/order and mark-price semantics for the four bucketed
  actors.

The session never evaluates orders itself.  It only calls depth actors and the
strategy on the owner loop in deterministic order (all actors first, then the
strategy) and exposes a health status used by the strategy guards, the live
snapshot and the API listing.  Depth remains SCREENING-only, non-promotable and
offline-testable (no network here).
"""
from __future__ import annotations

import logging
import math
import threading
from collections import deque
from typing import Any, Mapping

from backend_nautilus.data.depth_data import (
    BucketedDepthSnapshot,
    RawL2Snapshot,
    depth_actor_publication_sequences,
    depth_publication_checkpoint,
)
from backend_nautilus.indicators.depth.book_view import (
    BUCKETED_DEPTH_INDEPENDENT_KEYS,
    BUCKETED_WARMUP_MIN_SECONDS,
    BUCKETED_WARMUP_REQUIRED_BUCKETS,
    DEFAULT_BOOK_VIEW_LEVELS,
    apply_book_view,
    live_book_view_status,
    validate_book_view_levels,
)

logger = logging.getLogger("live.depth")

BUCKETED_DEPTH_ACTOR_NAMES: tuple[str, ...] = (
    "DepthSnapshotActor", "WallActor", "StackingActor", "ExhaustionActor",
)
RAW_DEPTH_ACTOR_NAMES: tuple[str, ...] = (
    "LayeringActor", "PullingActor", "SpoofingActor", "FlippingActor",
    "LTHTActor", "PassiveAbsorptionActor", "PayMovementActor", "RefreshingActor",
)
ALL_DEPTH_ACTOR_NAMES: tuple[str, ...] = (
    *BUCKETED_DEPTH_ACTOR_NAMES, *RAW_DEPTH_ACTOR_NAMES,
)

# Exact keys each actor may publish (used to clear held keys to None on an
# invalid/disconnected book without touching unrelated producers).
ACTOR_KEYS: dict[str, tuple[str, ...]] = {
    "DepthSnapshotActor": (
        "dom_levels", "dom_bid_total", "dom_ask_total", "dom_ratio",
        "dom_imbalance_pct", "dom_pressure", "dom_mid_price", "dom_best_ask",
        "dom_best_bid", "dom_spread", "dom_spread_ticks",
    ),
    "WallActor": (
        "bid_walls", "ask_walls", "bid_wall_count", "ask_wall_count",
        "bid_wall_near_price", "ask_wall_near_price", "nearest_bid_wall",
        "nearest_ask_wall", "wall_dominant", "thick_wall_bid", "thick_wall_ask",
        "wall_total_bid_qty", "wall_total_ask_qty",
    ),
    "StackingActor": (
        "stacking_bid_volume_5m", "stacking_ask_volume_5m",
        "stacking_bid_count_5m", "stacking_ask_count_5m", "stacking_dominant",
        "stacking_significant_last", "stacking_near_price", "stacking_zones",
        "stacking_direction_signal", "sat_on_bid", "sat_on_offer",
        "refreshing_levels", "refreshing_active", "refreshing_side",
    ),
    "ExhaustionActor": (
        "exhaustion_above", "exhaustion_below", "exhaustion_above_zones",
        "exhaustion_below_zones", "exhaustion_nearest_above",
        "exhaustion_nearest_below", "exhaustion_signal",
    ),
    "LayeringActor": (
        "layering_static_bid", "layering_static_ask",
        "layering_static_bid_levels", "layering_static_ask_levels",
        "layering_static_bid_qty", "layering_static_ask_qty",
        "layering_dynamic_active", "layering_dynamic_side",
        "layering_dynamic_direction", "layering_dynamic_moves", "layering_signal",
    ),
    "PullingActor": (
        "pulling_bid_volume_5m", "pulling_ask_volume_5m", "pulling_bid_count_5m",
        "pulling_ask_count_5m", "pulling_dominant", "pulling_significant_last",
        "pulling_near_price", "pulling_zones", "pulling_direction_signal",
    ),
    "SpoofingActor": (
        "spoofing_detected", "spoofing_last", "spoofing_count_5m",
        "spoofing_bid_count_5m", "spoofing_ask_count_5m", "spoofing_direction",
        "spoofing_zones", "spoofing_recent",
    ),
    "FlippingActor": (
        "flipping_detected", "flipping_last", "flipping_count_30m",
        "flipping_to_support_count", "flipping_to_resistance_count",
        "flipping_direction", "flipping_zones",
    ),
    "LTHTActor": (
        "ltht_bid_levels", "ltht_ask_levels", "stht_bid_levels", "stht_ask_levels",
        "ltht_count_bid", "ltht_count_ask", "ltht_nearest_bid", "ltht_nearest_ask",
        "channeling_active", "channeling_high", "channeling_low", "channeling_range",
    ),
    "PassiveAbsorptionActor": (
        "passive_absorption_active", "passive_absorption_levels",
        "passive_absorption_volume_bid", "passive_absorption_volume_ask",
        "passive_absorption_direction",
    ),
    "PayMovementActor": (
        "pay_up_detected", "pay_up_last", "pay_up_count_5m",
        "pay_down_detected", "pay_down_last", "pay_down_count_5m",
        "pay_movement_direction",
    ),
    "RefreshingActor": (
        "refreshing_levels", "refreshing_active", "refreshing_side",
    ),
}

# Keys an actor's exact published key set includes but which this feed can
# never fill (published as explicit None).  Coverage must not treat them as
# fed merely because their actor is built.  StackingActor's refreshing_* keys
# are only real when RefreshingActor (which owns them) is also built.
ACTOR_NEVER_FILLED_KEYS: dict[str, frozenset[str]] = {
    "DepthSnapshotActor": frozenset({"dom_best_bid", "dom_spread", "dom_spread_ticks"}),
    "StackingActor": frozenset({
        "refreshing_levels", "refreshing_active", "refreshing_side",
    }),
}


def fed_depth_keys_for_actors(actor_names: Any) -> frozenset[str]:
    """Keys actually fillable by the built/feed depth actors in this lane."""
    keys: set[str] = set()
    for name in actor_names or ():
        actor_name = str(name)
        keys.update(ACTOR_KEYS.get(actor_name, ()))
        keys.difference_update(ACTOR_NEVER_FILLED_KEYS.get(actor_name, ()))
    return frozenset(keys)


# Stated freshness limit on the exchange-event-time clock.
DEPTH_STALE_MS = 15_000
# A bucketed snapshot needs a present and fresh exchange mark price. Recorder
# semantics: DepthHFRecorder samples one bucketed snapshot per exchange second
# and stores the latest markPrice@1s value; the live lane keeps the same 10 s
# markPrice freshness bound used by FreshnessConfig (signals/freshness.py).
MARK_PRICE_MAX_AGE_MS = 10_000
# One WARNING when a required feed has not delivered after this delay.
REQUIRED_FEED_WARN_DELAY_MS = 15_000
# T43: a live depth snapshot T must not be delivered before the trade stream
# has passed T (all trades with ts_event <= T delivered), otherwise a late
# trade is dropped by RawBookTracker and its volume is classified PULLING
# instead of EXECUTION.  Quiet markets have no trade: a quote whose exchange
# timestamp is this much past T proves time has passed, and a hard hold limit
# bounds the added delay.
LIVE_DEPTH_TRADE_LAG_MS = 200
LIVE_DEPTH_MAX_HOLD_S = 0.250

# A5: windowed bucketed actors must start their history from the complete
# book when coverage completes, then wait until that history window is full.
# DOM/walls/exhaustion have no rolling history window (walls reset their
# age/peak memory at release); stacking carries the 5-minute rolling window.
BUCKETED_HISTORY_WINDOW_DEFAULT_S: dict[str, float] = {
    "StackingActor": 300.0,
}
BUCKETED_KEY_FAMILY_WAITS_S: dict[str, float] = {
    "dom": 300.0,
    "walls": 300.0,
    "exhaustion": 300.0,
    "stacking": 300.0 + BUCKETED_HISTORY_WINDOW_DEFAULT_S["StackingActor"],
}
BUCKETED_ACTOR_KEY_FAMILY: dict[str, str] = {
    "DepthSnapshotActor": "dom",
    "WallActor": "walls",
    "ExhaustionActor": "exhaustion",
    "StackingActor": "stacking",
}
BUCKETED_WINDOWED_KEYS: dict[str, frozenset[str]] = {
    "StackingActor": frozenset({
        "stacking_bid_volume_5m", "stacking_ask_volume_5m",
        "stacking_bid_count_5m", "stacking_ask_count_5m",
        "stacking_dominant", "stacking_significant_last",
        "stacking_near_price", "stacking_zones",
        "stacking_direction_signal", "sat_on_bid", "sat_on_offer",
    }),
}


def required_depth_actors(loaded_strategy: Any) -> tuple[str, ...]:
    """Return ordered depth actor names required by the loaded strategy(s)."""
    from backend_nautilus.backtest.actor_planner import DEPTH_ACTORS
    from backend_nautilus.signals.planning import plan_with_indicator_operands

    if hasattr(loaded_strategy, "strategies"):
        strategies = list(loaded_strategy.strategies.values())
    elif isinstance(loaded_strategy, Mapping):
        strategies = list(loaded_strategy.values())
    else:
        strategies = list(loaded_strategy)
    if not strategies:
        return ()
    plan = plan_with_indicator_operands(strategies, mode="precise")
    return tuple(actor for actor in plan.actors if actor in DEPTH_ACTORS)


def build_live_depth_actors(
    names: Any, registry: Any, instrument_id: Any,
) -> dict[str, Any]:
    """Instantiate only the requested depth actors, in canonical order."""
    requested = set(names)
    from backend_nautilus.indicators.depth.depth_actor import DepthSnapshotActor
    from backend_nautilus.indicators.depth.exhaustion_actor import ExhaustionActor
    from backend_nautilus.indicators.depth.flipping_actor import FlippingActor
    from backend_nautilus.indicators.depth.layering_actor import LayeringActor
    from backend_nautilus.indicators.depth.ltht_actor import LTHTActor
    from backend_nautilus.indicators.depth.passive_absorption_actor import PassiveAbsorptionActor
    from backend_nautilus.indicators.depth.pay_movement_actor import PayMovementActor
    from backend_nautilus.indicators.depth.pulling_actor import PullingActor
    from backend_nautilus.indicators.depth.refreshing_actor import RefreshingActor
    from backend_nautilus.indicators.depth.spoofing_actor import SpoofingActor
    from backend_nautilus.indicators.depth.stacking_actor import StackingActor
    from backend_nautilus.indicators.depth.wall_actor import WallActor

    refreshing_wanted = "RefreshingActor" in requested
    out: dict[str, Any] = {}
    if "LayeringActor" in requested:
        out["LayeringActor"] = LayeringActor(registry=registry, instrument_id=instrument_id)
    if "PullingActor" in requested:
        out["PullingActor"] = PullingActor(registry=registry, instrument_id=instrument_id)
    if "SpoofingActor" in requested:
        out["SpoofingActor"] = SpoofingActor(registry=registry, instrument_id=instrument_id)
    if "FlippingActor" in requested:
        out["FlippingActor"] = FlippingActor(registry=registry, instrument_id=instrument_id)
    if "LTHTActor" in requested:
        out["LTHTActor"] = LTHTActor(registry=registry, instrument_id=instrument_id)
    if "PassiveAbsorptionActor" in requested:
        out["PassiveAbsorptionActor"] = PassiveAbsorptionActor(
            registry=registry, instrument_id=instrument_id,
        )
    if "PayMovementActor" in requested:
        out["PayMovementActor"] = PayMovementActor(
            registry=registry, instrument_id=instrument_id,
        )
    if "RefreshingActor" in requested:
        out["RefreshingActor"] = RefreshingActor(
            registry=registry, instrument_id=instrument_id,
        )
    if "DepthSnapshotActor" in requested:
        out["DepthSnapshotActor"] = DepthSnapshotActor(
            registry=registry, instrument_id=instrument_id,
        )
    if "WallActor" in requested:
        out["WallActor"] = WallActor(registry=registry, instrument_id=instrument_id)
    if "StackingActor" in requested:
        out["StackingActor"] = StackingActor(
            registry=registry, instrument_id=instrument_id,
            publish_unavailable_refreshing=not refreshing_wanted,
        )
    if "ExhaustionActor" in requested:
        out["ExhaustionActor"] = ExhaustionActor(
            registry=registry, instrument_id=instrument_id,
        )
    ordered_names = [n for n in (*RAW_DEPTH_ACTOR_NAMES, *BUCKETED_DEPTH_ACTOR_NAMES) if n in out]
    return {name: out[name] for name in ordered_names}


def _as_positive_book(prices: Any, qtys: Any) -> dict[float, float]:
    book: dict[float, float] = {}
    for price, qty in zip(prices, qtys):
        if price is None or qty is None:
            continue
        p, q = float(price), float(qty)
        if not (math.isfinite(p) and math.isfinite(q)) or p <= 0.0 or q <= 0.0:
            continue
        book[p] = book.get(p, 0.0) + q
    return book


def _bucket_qty_sums(
    prices: Any, qtys: Any, floor: Any, inf: float,
) -> dict[float, float]:
    out: dict[float, float] = {}
    get = out.get
    try:
        for price, qty in zip(prices, qtys):
            if 0.0 < price < inf and 0.0 < qty < inf:
                key = floor(price / 100.0) * 100.0
                prev = get(key)
                out[key] = qty if prev is None else prev + qty
            elif price is not None and qty is not None:
                pf = float(price)
                qf = float(qty)
                if 0.0 < pf < inf and 0.0 < qf < inf:
                    key = floor(pf / 100.0) * 100.0
                    prev = get(key)
                    out[key] = qf if prev is None else prev + qf
    except TypeError:
        # Non-numeric comparable inputs (e.g. numeric strings/Decimals):
        # fall back to the conversion path over the whole side.
        out = {}
        get = out.get
        for price, qty in zip(prices, qtys):
            if price is None or qty is None:
                continue
            pf = float(price)
            qf = float(qty)
            if 0.0 < pf < inf and 0.0 < qf < inf:
                key = floor(pf / 100.0) * 100.0
                prev = get(key)
                out[key] = qf if prev is None else prev + qf
    return out


def bucket_live_book(
    raw: RawL2Snapshot, mark_price: float, instrument_id: Any,
) -> BucketedDepthSnapshot:
    """Build the recorder-identical $100 bucketed product from one raw book.

    Matches ``DOMProcessor._build_levels`` + ``DepthHFRecorder._capture_snapshot``:
    all raw levels are bucketed by ``floor(price / 100) * 100`` (both sides
    share bucket prices, additive qty per bucket), buckets are sorted
    descending for bids/ascending for asks, then the recorder keeps up to 20 bid
    buckets with bid_qty > 0 (descending) and 20 ask buckets with ask_qty > 0
    (ascending), without padding or phantom buckets.

    Single-pass grouping directly into per-side bucket sums (no intermediate
    per-price dict or combined two-pass copy): with 25,000 levels/side stored
    this stays well under the 20 ms owner-loop budget per once-per-second
    bucketed snapshot and is parity-identical to the full-sort reference.
    """
    floor = math.floor
    inf = math.inf
    bid_buckets = _bucket_qty_sums(raw.bid_prices, raw.bid_qtys, floor, inf)
    ask_buckets = _bucket_qty_sums(raw.ask_prices, raw.ask_qtys, floor, inf)
    bid_levels = sorted(
        ((key, value) for key, value in bid_buckets.items() if value > 0.0),
        key=lambda item: item[0], reverse=True,
    )[:20]
    ask_levels = sorted(
        ((key, value) for key, value in ask_buckets.items() if value > 0.0),
        key=lambda item: item[0],
    )[:20]
    mark = float(mark_price) if mark_price is not None else 0.0
    if not math.isfinite(mark):
        mark = 0.0
    return BucketedDepthSnapshot(
        instrument_id=instrument_id,
        bid_prices=[float(p) for p, _ in bid_levels],
        bid_qtys=[float(q) for _, q in bid_levels],
        ask_prices=[float(p) for p, _ in ask_levels],
        ask_qtys=[float(q) for _, q in ask_levels],
        mark_price=mark,
        ts_event=raw.ts_event,
        ts_init=raw.ts_event,
    )


class LiveDepthSession:
    """Owner-loop coordinator for live paper depth actors and the strategy."""

    def __init__(
        self,
        *,
        instrument_id: Any,
        registry: Any,
        raw_actors: Mapping[str, Any] | None = None,
        bucketed_actors: Mapping[str, Any] | None = None,
        strategy: Any = None,
        stale_ms: int = DEPTH_STALE_MS,
        book_view_levels: int = DEFAULT_BOOK_VIEW_LEVELS,
        feed_stats_provider: Any = None,
    ) -> None:
        self.instrument_id = instrument_id
        self.registry = registry
        self.raw_actors = dict(raw_actors or {})
        self.bucketed_actors = dict(bucketed_actors or {})
        self.strategy = strategy
        self.stale_ms = int(stale_ms)
        self._book_view_levels = validate_book_view_levels(book_view_levels)
        self._feed_stats_provider = feed_stats_provider
        self._lock = threading.RLock()
        self._block_reason: str | None = "depth_no_data"
        self._feed_state = "connecting"
        self._state = "no_data"
        self._invalid = True
        self._last_valid_ts_ms: int | None = None
        self._last_snapshot_ts_ms: int | None = None
        self._last_second: int | None = None
        self._mark_price = 0.0
        self._mark_price_ts_ms: int | None = None
        self._mark_block_reason: str | None = None
        self._feed_missing_since_ms: dict[str, float] = {}
        self._warned_missing_feeds: set[str] = set()
        self._raw_snapshots = 0
        self._bucketed_snapshots = 0
        self._gap_snapshots = 0
        self._recovery_events = 0
        self._recovery_checkpoint: int | None = None
        self._last_flag: str | None = None
        self._dispatcher_stats: dict[str, Any] = {}
        self._dispatcher: Any = None
        self._trade_gate_enabled = False
        self._trade_gate_pending: deque = deque()
        self._latest_trade_ts_ms: int | None = None
        self._latest_quote_ts_ms: int | None = None
        self._trade_gate_timer: Any = None
        self._trade_gate_release_scheduled = False
        self._held_keys: list[str] = []
        self._logged_lagging = False
        self._next_skip_log = 10
        self._bucketed_warmup_start_ts_ms: int | None = None
        self._bucketed_warmup_bid_buckets = 0
        self._bucketed_warmup_ask_buckets = 0
        self._bucketed_warmup_complete = False
        self._bucketed_warmup_completed_ts_ms: int | None = None
        if strategy is not None:
            try:
                cfg = getattr(strategy, "_config", None)
                if cfg is not None:
                    cfg.depth_active = True
            except Exception:
                pass
            try:
                strategy._live_depth_session = self
                strategy._live_depth_status_provider = self.status
            except Exception:
                pass

    # ── public lifecycle hooks ───────────────────────────────────────────────

    def attach_dispatcher(self, dispatcher: Any) -> None:
        self._dispatcher = dispatcher

    def set_feed_stats_provider(self, provider: Any) -> None:
        self._feed_stats_provider = provider

    def _strategy_hold(self, *, only_bucketed: bool = False) -> None:
        holder = None
        if only_bucketed:
            holder = getattr(self.strategy, "hold_live_bucketed_depth_keys", None)
        if not callable(holder):
            holder = getattr(self.strategy, "hold_live_depth_keys", None)
        if callable(holder):
            try:
                holder()
            except Exception:
                logger.exception("LiveDepthSession: strategy hold failed")
        self._held_keys = self._current_held_keys()

    def _clear_actor_keys(self, actor_names: Any = None) -> None:
        names = (
            tuple(actor_names)
            if actor_names is not None
            else (*self.raw_actors.keys(), *self.bucketed_actors.keys())
        )
        for name in names:
            for key in ACTOR_KEYS.get(name, ()):
                if key in ("refreshing_levels", "refreshing_active", "refreshing_side") \
                        and name == "StackingActor" and "RefreshingActor" in self.raw_actors:
                    continue
                self.registry.set(key, None)

    def _registry_get(self, key: str) -> Any:
        try:
            return self.registry.get(key)
        except Exception:
            return None

    def _current_held_keys(self) -> list[str]:
        strategy = self.strategy
        getter = getattr(strategy, "live_depth_held_keys", None)
        if callable(getter):
            try:
                value = getter()
                return sorted(str(k) for k in value)
            except Exception:
                pass
        holds = getattr(strategy, "_on_change_depth_holds", None) or {}
        try:
            return sorted(str(k) for k in holds.keys())
        except Exception:
            return []

    def _depth_key_actors(self) -> dict[str, frozenset[str]]:
        strategy = self.strategy
        getter = getattr(strategy, "_on_change_depth_key_actors", None)
        if callable(getter):
            try:
                mapping = getter()
                if isinstance(mapping, dict):
                    return {
                        str(key): frozenset(actors)
                        for key, actors in mapping.items()
                    }
            except Exception:
                pass
        mapping: dict[str, set[str]] = {}
        for name in (*self.raw_actors.keys(), *self.bucketed_actors.keys()):
            for key in ACTOR_KEYS.get(name, ()):
                mapping.setdefault(key, set()).add(name)
        return {key: frozenset(actors) for key, actors in mapping.items()}

    def _bucketed_keys(self) -> set[str]:
        bucketed_actor_names = set(BUCKETED_DEPTH_ACTOR_NAMES)
        keys = {
            key for key, actors in self._depth_key_actors().items()
            if set(actors) & bucketed_actor_names
        }
        for name in self.bucketed_actors:
            keys.update(ACTOR_KEYS.get(name, ()))
        return keys

    def _bucketed_depth_keys(self) -> set[str]:
        return self._bucketed_keys() - BUCKETED_DEPTH_INDEPENDENT_KEYS

    def _strategy_needs_bucketed_warmup(
        self, strategy_name: str | None = None,
    ) -> bool:
        depth_keys = self._bucketed_depth_keys()
        if not depth_keys:
            return False
        watched = self._watched_keys_by_strategy()
        required = self._required_keys_by_strategy()
        if strategy_name is not None:
            keys = watched.get(strategy_name, frozenset()) | required.get(
                strategy_name, frozenset(),
            )
            return bool(keys & depth_keys)
        names = set(watched) | set(required)
        if names:
            for name in names:
                keys = watched.get(name, frozenset()) | required.get(
                    name, frozenset(),
                )
                if keys & depth_keys:
                    return True
            return False
        return bool(self.bucketed_actors)

    def _reset_bucketed_warmup(self) -> None:
        self._bucketed_warmup_start_ts_ms = None
        self._bucketed_warmup_bid_buckets = 0
        self._bucketed_warmup_ask_buckets = 0
        self._bucketed_warmup_complete = False
        self._bucketed_warmup_completed_ts_ms = None
        self._reset_bucketed_actor_history()

    def _reset_bucketed_actor_history(self) -> None:
        """Reset per-actor book history before a new complete-book window."""
        for actor in self.bucketed_actors.values():
            reset = getattr(actor, "reset_book_history", None)
            if not callable(reset):
                continue
            try:
                reset()
            except Exception:
                logger.exception("LiveDepthSession: actor history reset failed")

    def _actor_history_window_ms(self, name: str, actor: Any) -> int:
        getter = getattr(actor, "book_history_window_seconds", None)
        seconds = BUCKETED_HISTORY_WINDOW_DEFAULT_S.get(name, 0.0)
        if callable(getter):
            try:
                seconds = float(getter())
            except Exception:
                pass
        try:
            return max(0, int(float(seconds) * 1000))
        except (TypeError, ValueError):
            return 0

    def _windowed_actor_families(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for name, actor in self.bucketed_actors.items():
            window_ms = self._actor_history_window_ms(name, actor)
            if window_ms <= 0:
                continue
            keys = BUCKETED_WINDOWED_KEYS.get(
                name, frozenset(ACTOR_KEYS.get(name, ())),
            )
            out[name] = {
                "keys": keys,
                "required_ms": window_ms,
                "family": BUCKETED_ACTOR_KEY_FAMILY.get(name, name),
            }
        return out

    def _bucketed_warmup_progress_at(
        self, now_ms: float | None,
    ) -> dict[str, Any]:
        """Pure view of warm-up/window progress (never mutates state).

        Completion is recorded only from a valid book snapshot's exchange
        event time in `process_snapshot`; `status()` may pass wall-clock or
        stale time and must not advance or complete anything.
        """
        required_ms = max(1, int(BUCKETED_WARMUP_MIN_SECONDS * 1000))
        required_buckets = int(BUCKETED_WARMUP_REQUIRED_BUCKETS)
        start = self._bucketed_warmup_start_ts_ms
        bid_buckets = int(self._bucketed_warmup_bid_buckets)
        ask_buckets = int(self._bucketed_warmup_ask_buckets)
        now_value: float | None
        if now_ms is not None:
            try:
                now_value = float(now_ms)
            except (TypeError, ValueError):
                now_value = None
        else:
            now_value = None
        if now_value is None and self._last_snapshot_ts_ms is not None:
            now_value = float(self._last_snapshot_ts_ms)
        if start is not None and now_value is not None:
            elapsed_ms = max(0, int(now_value - float(start)))
        else:
            elapsed_ms = 0
        bucket_fraction = min(
            1.0,
            bid_buckets / required_buckets if required_buckets else 1.0,
            ask_buckets / required_buckets if required_buckets else 1.0,
        )
        time_fraction = (
            min(1.0, elapsed_ms / required_ms)
            if start is not None and now_value is not None else 0.0
        )
        covered = bool(self._bucketed_warmup_complete)
        progress = 1.0 if covered else min(bucket_fraction, time_fraction)
        if not covered and progress >= 1.0:
            # Wall-clock callers must never observe a completed progress bar
            # before a valid exchange-time snapshot completes the warm-up.
            progress = 0.999999
        remaining_ms = (
            max(0, required_ms - elapsed_ms) if start is not None else required_ms
        )

        completed_ts = self._bucketed_warmup_completed_ts_ms
        window_holds: dict[str, dict[str, Any]] = {}
        window_remaining_ms = 0
        window_complete = True
        for name, family in self._windowed_actor_families().items():
            required_window = int(family["required_ms"])
            if covered and completed_ts is not None and now_value is not None:
                window_elapsed = max(0, int(now_value - float(completed_ts)))
            else:
                window_elapsed = 0
            remaining_window = max(0, required_window - window_elapsed)
            actor_complete = bool(covered and remaining_window == 0)
            if not actor_complete:
                window_complete = False
            window_remaining_ms = max(window_remaining_ms, remaining_window)
            window_holds[name] = {
                "family": family["family"],
                "keys": sorted(family["keys"]),
                "required_ms": required_window,
                "elapsed_ms": window_elapsed,
                "remaining_ms": remaining_window,
                "complete": actor_complete,
            }
        if not window_holds:
            window_complete = True
        return {
            "active": bool(self.bucketed_actors) and not (covered and window_complete),
            "covered": covered,
            "progress": progress,
            "required_seconds": BUCKETED_WARMUP_MIN_SECONDS,
            "required_ms": required_ms,
            "elapsed_ms": elapsed_ms,
            "remaining_ms": remaining_ms,
            "bid_buckets": bid_buckets,
            "ask_buckets": ask_buckets,
            "required_buckets": required_buckets,
            "started_ts_ms": start,
            "completed_ts_ms": completed_ts,
            "window_required_ms": max(
                (info["required_ms"] for info in window_holds.values()),
                default=0,
            ),
            "window_remaining_ms": window_remaining_ms,
            "window_complete": window_complete,
            "window_holds": window_holds,
            "total_wait_seconds_by_key_family": dict(BUCKETED_KEY_FAMILY_WAITS_S),
        }

    def _complete_bucketed_warmup(self, ts_ms: int) -> None:
        """Record coverage completion from a valid exchange-time snapshot."""
        self._bucketed_warmup_complete = True
        self._bucketed_warmup_completed_ts_ms = int(ts_ms)
        # Start windowed history from the complete book: reset before feeding
        # this same complete snapshot to the actors.
        self._reset_bucketed_actor_history()

    def _bucketed_warmup_block_reason(
        self, now_ms: float | None, strategy_name: str | None = None,
    ) -> str | None:
        if not self._strategy_needs_bucketed_warmup(strategy_name):
            return None
        warmup = self._bucketed_warmup_progress_at(now_ms)
        if not warmup["covered"]:
            return "bucketed_warming_up"
        watched = self._watched_keys_by_strategy()
        required = self._required_keys_by_strategy()
        if strategy_name is not None:
            relevant = watched.get(strategy_name, frozenset()) | required.get(
                strategy_name, frozenset(),
            )
        else:
            names = set(watched) | set(required)
            if names:
                relevant = frozenset().union(*(
                    watched.get(name, frozenset()) | required.get(name, frozenset())
                    for name in names
                ))
            else:
                relevant = self._bucketed_keys()
        for name, info in warmup["window_holds"].items():
            if not (set(info["keys"]) & set(relevant)):
                continue
            if not info["complete"]:
                return "bucketed_window_warming_up"
        return None

    def _watched_keys_by_strategy(self) -> dict[str, frozenset[str]]:
        strategy = self.strategy
        getter = getattr(strategy, "live_depth_watched_keys_by_strategy", None)
        if not callable(getter):
            getter = getattr(strategy, "_on_change_strategy_watched_keys_map", None)
        if callable(getter):
            try:
                mapping = getter()
                if isinstance(mapping, dict):
                    return {
                        str(name): frozenset(keys)
                        for name, keys in mapping.items()
                    }
            except Exception:
                pass
        keys: set[str] = set()
        for name in (*self.raw_actors.keys(), *self.bucketed_actors.keys()):
            keys.update(ACTOR_KEYS.get(name, ()))
        return {"": frozenset(keys)} if keys else {}

    def _required_keys_by_strategy(self) -> dict[str, frozenset[str]]:
        strategy = self.strategy
        getter = getattr(strategy, "live_depth_required_keys_by_strategy", None)
        if callable(getter):
            try:
                mapping = getter()
                if isinstance(mapping, dict):
                    return {
                        str(name): frozenset(keys)
                        for name, keys in mapping.items()
                    }
            except Exception:
                pass
        return {}

    def _strategy_reads_bucketed(self, strategy_name: str | None = None) -> bool:
        watched = self._watched_keys_by_strategy()
        bucketed = self._bucketed_keys()
        if not bucketed:
            return False
        if strategy_name is not None:
            return bool(watched.get(strategy_name, frozenset()) & bucketed)
        if watched:
            return any(keys & bucketed for keys in watched.values())
        return bool(self.bucketed_actors)

    def _any_strategy_reads_bucketed(self) -> bool:
        return self._strategy_reads_bucketed(None)

    def _mark_state_at(self, now_ms: float | None) -> str:
        try:
            mark = float(self._mark_price)
        except (TypeError, ValueError):
            return "missing"
        if not math.isfinite(mark) or mark <= 0.0:
            return "missing"
        ts = self._mark_price_ts_ms
        if ts is None or int(ts) <= 0:
            return "missing"
        if now_ms is None:
            return "ok"
        try:
            age = float(now_ms) - float(ts)
        except (TypeError, ValueError):
            return "missing"
        if not math.isfinite(age) or age > MARK_PRICE_MAX_AGE_MS:
            return "stale"
        return "ok"

    def _required_block_reason(
        self, now_ms: float | None, strategy_name: str | None = None,
    ) -> str | None:
        watched = self._watched_keys_by_strategy()
        required = self._required_keys_by_strategy()
        names = sorted(set(watched) | set(required))
        if strategy_name is not None:
            names = [strategy_name]
        bucketed = self._bucketed_keys()
        held = set(self._current_held_keys())
        mark_state = self._mark_state_at(now_ms)
        for name in names:
            wkeys = watched.get(name, frozenset())
            if mark_state != "ok" and self._strategy_reads_bucketed(name):
                return f"mark_price_{mark_state}"
            warmup_reason = self._bucketed_warmup_block_reason(now_ms, name)
            if warmup_reason is not None:
                return warmup_reason
            if held & wkeys:
                return "depth_hold"
            for key in sorted(required.get(name, frozenset())):
                if self._registry_get(key) is None:
                    if key in bucketed and mark_state != "ok":
                        return f"mark_price_{mark_state}"
                    return f"{key}_missing"
        if not names and bucketed and self._any_strategy_reads_bucketed() and mark_state != "ok":
            return f"mark_price_{mark_state}"
        if not names:
            warmup_reason = self._bucketed_warmup_block_reason(now_ms, None)
            if warmup_reason is not None:
                return warmup_reason
        return None

    def _required_feed_names(self) -> tuple[str, ...]:
        feeds: list[str] = []
        if self._any_strategy_reads_bucketed():
            feeds.append("mark_price")
        if self.raw_actors or self.bucketed_actors or self._watched_keys_by_strategy():
            feeds.append("depth")
        return tuple(feeds)

    def _maybe_warn_required_feeds(self, now_ms: float | None) -> None:
        if now_ms is None:
            return
        try:
            now = float(now_ms)
        except (TypeError, ValueError):
            return
        if not math.isfinite(now):
            return
        with self._lock:
            for feed in self._required_feed_names():
                if feed == "mark_price":
                    available = self._mark_state_at(now) == "ok"
                else:
                    available = self._last_snapshot_ts_ms is not None
                if available:
                    self._feed_missing_since_ms.pop(feed, None)
                    self._warned_missing_feeds.discard(feed)
                    continue
                since = self._feed_missing_since_ms.get(feed)
                if since is None or now < since:
                    self._feed_missing_since_ms[feed] = now
                    continue
                if (
                    now - since >= REQUIRED_FEED_WARN_DELAY_MS
                    and feed not in self._warned_missing_feeds
                ):
                    self._warned_missing_feeds.add(feed)
                    logger.warning(
                        "Live depth: required feed '%s' has not delivered for "
                        "%.0fs — entries depending on it stay blocked",
                        feed, REQUIRED_FEED_WARN_DELAY_MS / 1000.0,
                    )

    def _block(self, reason: str, *, clear_keys: bool, state: str | None = None) -> None:
        with self._lock:
            self._block_reason = reason
            self._invalid = True
            self._state = state or reason.removeprefix("depth_")
            if clear_keys:
                self._clear_actor_keys()
            self._strategy_hold()

    def on_feed_state(self, kind: str, detail: str = "") -> None:
        """Feed-thread status callback (must run on the owner loop)."""
        with self._lock:
            if kind in ("disconnected", "rest_failure", "failure"):
                self._feed_state = kind
                reason = f"depth_{kind}"
                self._block_reason = reason
                self._invalid = True
                self._state = kind
                self._recovery_checkpoint = depth_publication_checkpoint(self.registry)
                self._reset_bucketed_warmup()
                self._clear_actor_keys()
                self._strategy_hold()
            elif kind == "connected":
                self._feed_state = "connected"
            elif kind == "lag_cleared":
                logger.info("Live depth caught up — depth decisions released (state ok)")
                if self._block_reason == "depth_lag":
                    self._block_reason = None
                    self._invalid = False
                    self._state = "ok"
            else:
                # Unknown status is retained for visibility, never clears a hold.
                self._dispatcher_stats["last_feed_detail"] = f"{kind}: {detail}"

    def entry_block_reason(self, now_ms: float, strategy_name: str | None = None) -> str | None:
        """Entry guard on the exchange-event-time clock (owner loop)."""
        with self._lock:
            self._maybe_warn_required_feeds(now_ms)
            if self._block_reason is not None:
                return self._block_reason
            if self._last_valid_ts_ms is None:
                return "depth_no_data"
            try:
                if float(now_ms) - float(self._last_valid_ts_ms) > self.stale_ms:
                    self._block_reason = "depth_stale"
                    self._invalid = True
                    self._state = "stale"
                    self._recovery_checkpoint = depth_publication_checkpoint(self.registry)
                    self._clear_actor_keys()
                    self._strategy_hold()
                    return "depth_stale"
            except (TypeError, ValueError):
                return "depth_stale"
            return self._required_block_reason(now_ms, strategy_name)

    # ── snapshot processing (owner loop only) ────────────────────────────────

    def enable_trade_gate(self) -> None:
        """Enable T43 ordering: hold depth snapshots until trades pass T."""
        self._trade_gate_enabled = True

    def note_trade_ts(self, ts_ms: Any) -> None:
        """Record the latest TradeTick exchange timestamp (owner loop)."""
        try:
            ts = int(ts_ms)
        except (TypeError, ValueError):
            return
        if self._latest_trade_ts_ms is None or ts > self._latest_trade_ts_ms:
            self._latest_trade_ts_ms = ts
        self._request_trade_gate_release()

    def note_quote_ts(self, ts_ms: Any) -> None:
        """Record the latest QuoteTick exchange timestamp (owner loop)."""
        try:
            ts = int(ts_ms)
        except (TypeError, ValueError):
            return
        if self._latest_quote_ts_ms is None or ts > self._latest_quote_ts_ms:
            self._latest_quote_ts_ms = ts
        self._request_trade_gate_release()

    def _owner_loop(self) -> Any:
        dispatcher = self._dispatcher
        return getattr(dispatcher, "_loop", None) if dispatcher is not None else None

    def _request_trade_gate_release(self) -> None:
        if not self._trade_gate_enabled or not self._trade_gate_pending:
            return
        loop = self._owner_loop()
        if loop is not None and not loop.is_closed() and loop.is_running():
            if not self._trade_gate_release_scheduled:
                self._trade_gate_release_scheduled = True
                try:
                    loop.call_soon(self._run_scheduled_trade_gate_release)
                except RuntimeError:
                    self._trade_gate_release_scheduled = False
                    self._release_trade_gate_due()
        else:
            self._release_trade_gate_due()

    def _run_scheduled_trade_gate_release(self) -> None:
        self._trade_gate_release_scheduled = False
        self._release_trade_gate_due()

    def _trade_gate_can_release(self, item: Any, now: float | None) -> bool:
        ts_ms = item[6]
        deadline = item[7]
        if now is not None and deadline is not None and now >= deadline:
            return True
        if (self._latest_trade_ts_ms is not None
                and self._latest_trade_ts_ms > ts_ms):
            return True
        if (self._latest_quote_ts_ms is not None
                and self._latest_quote_ts_ms >= ts_ms + LIVE_DEPTH_TRADE_LAG_MS):
            return True
        return False

    def _release_trade_gate_due(self, *, force: bool = False) -> None:
        if not self._trade_gate_enabled or not self._trade_gate_pending:
            return
        loop = self._owner_loop()
        try:
            now = loop.time() if loop is not None and not loop.is_closed() else None
        except Exception:
            now = None
        while self._trade_gate_pending:
            item = self._trade_gate_pending[0]
            if not (force or self._trade_gate_can_release(item, now)):
                break
            self._trade_gate_pending.popleft()
            (raw_snapshot, mark_price, mark_price_ts_ms, lagging,
             superseded, stats, _ts_ms, _deadline) = item
            # Gate releases every held sample to the strategy at its own time;
            # queued samples are never turned into superseded strategy skips.
            self._process_snapshot_now(
                raw_snapshot, mark_price,
                mark_price_ts_ms=mark_price_ts_ms,
                lagging=False, superseded=None, stats=stats,
            )
        if self._trade_gate_pending:
            self._schedule_trade_gate_timer()

    def _schedule_trade_gate_timer(self) -> None:
        if self._trade_gate_timer is not None or not self._trade_gate_pending:
            return
        loop = self._owner_loop()
        if loop is None or loop.is_closed():
            return
        deadlines = [it[7] for it in self._trade_gate_pending if it[7] is not None]
        if not deadlines:
            return
        try:
            delay = max(0.0, min(deadlines) - loop.time())
            self._trade_gate_timer = loop.call_later(
                delay, self._on_trade_gate_timer,
            )
        except Exception:
            self._trade_gate_timer = None

    def _on_trade_gate_timer(self) -> None:
        self._trade_gate_timer = None
        self._release_trade_gate_due()
        if self._trade_gate_pending:
            self._schedule_trade_gate_timer()

    def flush_trade_gate(self) -> None:
        """Deliver any held depth snapshots now (shutdown/end of feed)."""
        if self._trade_gate_enabled:
            self._release_trade_gate_due(force=True)

    def stop_trade_gate(self) -> int:
        """Drop held snapshots and cancel the timer at session stop.

        A held depth sample never calls actors after they have stopped; the
        drop is silent because the session is ending.  Idempotent.
        """
        dropped = len(self._trade_gate_pending)
        self._trade_gate_pending.clear()
        timer = self._trade_gate_timer
        self._trade_gate_timer = None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass
        self._trade_gate_enabled = False
        return dropped

    def process_snapshot(
        self,
        raw_snapshot: Any,
        mark_price: float = 0.0,
        *,
        mark_price_ts_ms: int | None = None,
        lagging: bool = False,
        superseded: Any = None,
        stats: Mapping[str, Any] | None = None,
    ) -> None:
        if not isinstance(raw_snapshot, RawL2Snapshot):
            return
        if not self._trade_gate_enabled:
            self._process_snapshot_now(
                raw_snapshot, mark_price,
                mark_price_ts_ms=mark_price_ts_ms,
                lagging=lagging, superseded=superseded, stats=stats,
            )
            return
        ts_ms = int(raw_snapshot.ts_event // 1_000_000)
        loop = self._owner_loop()
        deadline = None
        if loop is not None and not loop.is_closed():
            try:
                deadline = float(loop.time()) + LIVE_DEPTH_MAX_HOLD_S
            except Exception:
                deadline = None
        self._trade_gate_pending.append((
            raw_snapshot, mark_price, mark_price_ts_ms, lagging,
            superseded, stats, ts_ms, deadline,
        ))
        self._release_trade_gate_due()

    def _process_snapshot_now(
        self,
        raw_snapshot: Any,
        mark_price: float = 0.0,
        *,
        mark_price_ts_ms: int | None = None,
        lagging: bool = False,
        superseded: Any = None,
        stats: Mapping[str, Any] | None = None,
    ) -> None:
        if not isinstance(raw_snapshot, RawL2Snapshot):
            return
        view_snapshot = apply_book_view(
            raw_snapshot, self._book_view_levels, assume_ordered=True,
        )
        ts_ms = int(raw_snapshot.ts_event // 1_000_000)
        try:
            mark = float(mark_price)
        except (TypeError, ValueError):
            mark = 0.0
        with self._lock:
            self._raw_snapshots += 1
            self._last_snapshot_ts_ms = ts_ms
            if math.isfinite(mark) and mark > 0.0:
                self._mark_price = mark
                if mark_price_ts_ms is None:
                    self._mark_price_ts_ms = ts_ms
                else:
                    try:
                        mark_ts = int(mark_price_ts_ms)
                    except (TypeError, ValueError):
                        mark_ts = 0
                    self._mark_price_ts_ms = mark_ts if mark_ts > 0 else None
            else:
                self._mark_price = 0.0
                self._mark_price_ts_ms = None
            if stats is not None:
                self._dispatcher_stats = dict(stats)
                self._report_lag(dict(stats))

        flagged = bool(raw_snapshot.gap or raw_snapshot.no_data or raw_snapshot.reseed)
        if flagged:
            flag = "gap" if raw_snapshot.gap else "reseed" if raw_snapshot.reseed else "no_data"
            reason = f"depth_{flag}"
            with self._lock:
                self._gap_snapshots += 1
                self._last_flag = flag
                self._block_reason = reason
                self._invalid = True
                self._state = flag
                self._last_second = None
                self._mark_block_reason = None
                self._recovery_checkpoint = depth_publication_checkpoint(self.registry)
                self._reset_bucketed_warmup()
            self._strategy_hold()
            for actor in self.raw_actors.values():
                actor.on_data(view_snapshot)
            # Bucketed product is not produced from a suspect book.
            with self._lock:
                self._clear_actor_keys()
                self._strategy_hold()
            self._deliver_strategy(view_snapshot)
            self._maybe_warn_required_feeds(ts_ms)
            return

        second = ts_ms // 1000
        with self._lock:
            mark_state = self._mark_state_at(ts_ms)
            mark_reason = None if mark_state == "ok" else f"mark_price_{mark_state}"
            mark_needed = self._any_strategy_reads_bucketed()
            mark_blocked = bool(mark_needed and mark_reason)
            was_mark_blocked = self._mark_block_reason is not None
            # Superseded snapshots only hold strategy evaluation; they are not
            # a gap/resync recovery, so they must not force an extra bucketed
            # sample inside the same exchange second (T40 fidelity).
            _prior_block = self._block_reason
            recovery = (
                (self._invalid and _prior_block != "depth_lag")
                or (_prior_block is not None and _prior_block != "depth_lag")
                or was_mark_blocked
            )
            emit_bucketed = (
                (recovery or self._last_second != second)
                and not mark_blocked
                and bool(self.bucketed_actors)
            )
            self._mark_block_reason = mark_reason if mark_blocked else None
            self._feed_state = "connected"
            self._last_flag = None
            if (
                self.bucketed_actors
                and self._bucketed_warmup_start_ts_ms is None
            ):
                self._bucketed_warmup_start_ts_ms = ts_ms
        bucketed = None
        for actor in self.raw_actors.values():
            actor.on_data(view_snapshot)
        if mark_blocked:
            with self._lock:
                self._clear_actor_keys(self.bucketed_actors.keys())
            self._strategy_hold(only_bucketed=True)
        elif emit_bucketed:
            bucketed = bucket_live_book(raw_snapshot, self._mark_price, self.instrument_id)
            bid_buckets = len(bucketed.bid_prices)
            ask_buckets = len(bucketed.ask_prices)
            with self._lock:
                self._bucketed_warmup_bid_buckets = bid_buckets
                self._bucketed_warmup_ask_buckets = ask_buckets
                start = self._bucketed_warmup_start_ts_ms
                required_ms = max(
                    1, int(BUCKETED_WARMUP_MIN_SECONDS * 1000),
                )
                required_buckets = int(BUCKETED_WARMUP_REQUIRED_BUCKETS)
                if (
                    not self._bucketed_warmup_complete
                    and start is not None
                    and int(ts_ms) - int(start) >= required_ms
                    and bid_buckets >= required_buckets
                    and ask_buckets >= required_buckets
                ):
                    self._complete_bucketed_warmup(int(ts_ms))
            for actor in self.bucketed_actors.values():
                actor.on_data(bucketed)
            with self._lock:
                self._bucketed_snapshots += 1
                self._last_second = second
        else:
            with self._lock:
                self._last_second = self._last_second if self._last_second is not None else second

        publication_pending = False
        with self._lock:
            checkpoint = self._recovery_checkpoint
            if checkpoint is not None and not mark_blocked:
                sequences = depth_actor_publication_sequences(self.registry)
                actor_names = (*self.raw_actors.keys(), *self.bucketed_actors.keys())
                publication_pending = any(
                    sequences.get(name, 0) <= checkpoint for name in actor_names
                )
                if not publication_pending:
                    self._recovery_checkpoint = None
            if not publication_pending:
                self._last_valid_ts_ms = ts_ms
                self._invalid = False
                if recovery:
                    self._recovery_events += 1
            else:
                self._recovery_checkpoint = checkpoint
                self._block_reason = "depth_publication"
                self._invalid = True
                self._state = "recovery"
                self._strategy_hold()
            if stats is not None:
                self._dispatcher_stats = dict(stats)
                self._report_lag(dict(stats))

        hold_decision = bool(lagging)
        if callable(superseded):
            try:
                hold_decision = hold_decision or bool(superseded())
            except Exception:
                pass
        if hold_decision:
            with self._lock:
                self._block_reason = "depth_lag"
                self._invalid = True
                self._state = "lag"
            self._strategy_hold()
            self._maybe_warn_required_feeds(ts_ms)
            return

        if publication_pending:
            self._deliver_strategy(view_snapshot)
            if bucketed is not None:
                self._deliver_strategy(bucketed)
            self._maybe_warn_required_feeds(ts_ms)
            return

        with self._lock:
            self._block_reason = None
            self._invalid = False
            self._state = "ok"
            self._feed_state = "connected"
        self._deliver_strategy(view_snapshot)
        if bucketed is not None:
            self._deliver_strategy(bucketed)
        self._maybe_warn_required_feeds(ts_ms)

    def _report_lag(self, stats: dict[str, Any]) -> None:
        skipped = int(stats.get("skipped_total", 0) or 0)
        lagging = bool(stats.get("lagging", False))
        if lagging and not self._logged_lagging:
            logger.warning(
                "Live depth processing lag: skipping to newest book "
                "(skipped_total=%d, processed=%s) — holding depth decisions",
                skipped, stats.get("processed"),
            )
        elif skipped >= self._next_skip_log:
            logger.warning(
                "Live depth held %d superseded strategy evaluation(s) "
                "(lagging=%s, processed=%s)",
                skipped, lagging, stats.get("processed"),
            )
            self._next_skip_log = skipped + 10
        if self._logged_lagging and not lagging:
            logger.info(
                "Live depth caught up after %d superseded strategy evaluation(s)",
                skipped,
            )
        self._logged_lagging = lagging

    def _deliver_strategy(self, snapshot: Any) -> None:
        strategy = self.strategy
        if strategy is None:
            return
        callback = getattr(strategy, "on_data", None)
        if callable(callback):
            callback(snapshot)

    # ── status ───────────────────────────────────────────────────────────────

    def status(self, now_ms: float | None = None) -> dict[str, Any]:
        """Read-only status view (safe to call from the publisher thread)."""
        with self._lock:
            last_valid = self._last_valid_ts_ms
            stale = False
            if now_ms is not None and last_valid is not None:
                try:
                    stale = float(now_ms) - float(last_valid) > self.stale_ms
                except (TypeError, ValueError):
                    stale = True
            state = self._state
            if state == "ok" and stale:
                state = "stale"
            required_reason = self._required_block_reason(now_ms)
            reason = self._block_reason or ("depth_stale" if stale else required_reason)
            if reason is None and required_reason is not None:
                reason = required_reason
            if state == "ok" and reason is not None:
                state = reason
            book_valid = bool(
                not self._invalid
                and self._block_reason is None
                and last_valid is not None
                and not stale
                and required_reason is None
            )
            held_keys = self._current_held_keys()
            required_keys = sorted({
                key
                for keys in self._required_keys_by_strategy().values()
                for key in keys
            })
            out = {
                "state": state,
                "entry_block_reason": reason,
                "book_valid": book_valid,
                "feed_state": self._feed_state,
                "last_flag": self._last_flag,
                "last_snapshot_ts_ms": self._last_snapshot_ts_ms,
                "last_valid_ts_ms": last_valid,
                "mark_price": self._mark_price,
                "mark_price_ts_ms": self._mark_price_ts_ms,
                "mark_price_state": self._mark_state_at(now_ms),
                "required_keys": required_keys,
                "raw_snapshots": self._raw_snapshots,
                "bucketed_snapshots": self._bucketed_snapshots,
                "gap_snapshots": self._gap_snapshots,
                "recovery_events": self._recovery_events,
                "held_keys": held_keys,
                "raw_actors": list(self.raw_actors),
                "bucketed_actors": list(self.bucketed_actors),
                "stale": stale,
            }
            feed_stats = None
            provider = self._feed_stats_provider
            if callable(provider):
                try:
                    feed_stats = provider()
                except Exception:
                    feed_stats = None
            warmup = self._bucketed_warmup_progress_at(now_ms)
            out["bucketed_warmup"] = warmup
            out["bucketed_warmup_progress"] = warmup["progress"]
            out["book_view"] = live_book_view_status(
                self._book_view_levels, feed_stats,
            )
            out.update(self._dispatcher_stats)
            dispatcher = self._dispatcher
            stats_fn = getattr(dispatcher, "stats", None)
            if callable(stats_fn):
                try:
                    live = stats_fn()
                    for key in (
                        "processed", "skipped_total", "consecutive_skips",
                        "pending", "lagging", "closed", "failure",
                    ):
                        if key in live:
                            out["skipped_total" if key == "skipped_total" else key] = live[key]
                except Exception:
                    pass
            return out


def attach_live_depth_session(
    strategy: Any,
    *,
    instrument_id: Any = None,
    registry: Any = None,
    raw_actors: Mapping[str, Any] | None = None,
    bucketed_actors: Mapping[str, Any] | None = None,
) -> LiveDepthSession:
    """Create and attach a LiveDepthSession to an existing strategy."""
    if registry is None:
        registry = getattr(getattr(strategy, "_config", None), "registry", None)
    if instrument_id is None:
        instrument_id = getattr(strategy, "_instrument_id", None)
    session = LiveDepthSession(
        instrument_id=instrument_id,
        registry=registry,
        raw_actors=raw_actors,
        bucketed_actors=bucketed_actors,
        strategy=strategy,
    )
    try:
        strategy._live_depth_session = session
        strategy._live_depth_status_provider = session.status
    except Exception:
        pass
    return session

def build_depth_trade_gate_actor(session: LiveDepthSession) -> Any:
    """Nautilus observer that feeds the T43 trade/quote watermarks to session."""
    from nautilus_trader.common.actor import Actor

    class _DepthTradeGateActor(Actor):
        def __init__(self) -> None:
            super().__init__()
            self._session = session

        def on_start(self) -> None:
            self.subscribe_trade_ticks(self._session.instrument_id)
            self.subscribe_quote_ticks(self._session.instrument_id)

        def on_trade_tick(self, tick: Any) -> None:
            if getattr(tick, "instrument_id", None) == self._session.instrument_id:
                self._session.note_trade_ts(int(tick.ts_event) // 1_000_000)

        def on_quote_tick(self, tick: Any) -> None:
            if getattr(tick, "instrument_id", None) == self._session.instrument_id:
                self._session.note_quote_ts(int(tick.ts_event) // 1_000_000)

        def on_stop(self) -> None:
            # At session stop held depth samples are dropped without actor
            # calls, so a stopped raw actor is never invoked by a late timer.
            self._session.stop_trade_gate()

    return _DepthTradeGateActor()
