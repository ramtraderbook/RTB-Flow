"""AggTrade-only OrderFlow extras for Nautilus.

This module starts with VPIN (Volume-synchronized Probability of Informed
Trading). It is intentionally source-agnostic and deterministic: callers pass
already-normalized aggTrade dictionaries and state evolves from trade order,
quantities and exchange timestamps only. Legacy does not implement VPIN.
"""
from __future__ import annotations

import math
from collections import defaultdict, deque
from dataclasses import dataclass
from statistics import median

TIMEFRAMES: dict[str, int] = {
    "5m": 300,
    "15m": 900,
    "1h": 3600,
    "4h": 14400,
    "1D": 86400,
}

TICK_SIZE = 10.0
POI_K_MULTIPLIER = 2.0
POI_MAX_ZONES = 20
POI_MIN_VOL_THRESHOLD = 0.001
# Arbitrary finite sentinel for a fully one-sided POI zone (passive == 0),
# replacing float("inf") so zones stay JSON-serializable under
# allow_nan=False (ref forensic audit / Imbalance #150 fix).
#
# IMPORTANT: 999.0 is NOT an upper bound of real dominant/passive ratios.
# A near-(but not fully) one-sided zone with tiny dust volume on the
# passive side can produce a ratio far above 999. A truly-pure zone
# (sentinel 999.0) would therefore rank BELOW a near-pure zone if anything
# ever sorted or thresholded on `ratio`.
#
# Consequence: `ratio` is DISPLAY-ONLY (zone emission is gated purely by
# the volume threshold `2 * median(dominant_volumes)`, never by `ratio`).
# It MUST NOT be used for sorting/ranking/thresholding as if the sentinel
# meant "most one-sided".
#
# Bridge status (change: indicator-debt): the 8 SCALAR keys per TF —
# poi_buy_count/poi_sell_count/poi_nearest_buy/poi_nearest_sell and the four
# unfinished_auction_* keys — ARE now bridged to the LLM catalog
# (indicator_catalog.py + semantic_catalog.yaml). The zone LISTS
# (poi_buy_zones_{tf}/poi_sell_zones_{tf}) are DELIBERATELY NOT bridged: they
# carry this sentinel-bearing `ratio` field, and _should_skip_key already
# skips list/dict types by design. Never bridge the zone lists — doing so
# would let a strategy threshold/sort on the fabricated `ratio` value.
# The sentinel caveat above still stands. If the zone lists are ever wired
# into a ranking/threshold consumer, revisit this (e.g. use None for
# "infinitely one-sided", or clamp real ratios) — do not assume 999.0 dominates.
POI_PURE_SIDE_RATIO = 999.0

VPIN_BUCKET_VOLUME = 50.0
VPIN_ROLLING_WINDOW = 50
VPIN_PERCENTILE_WARMUP_BUCKETS = VPIN_ROLLING_WINDOW * 2
# Bounded trailing reference distribution for vpin_percentile. Backing the
# history with a deque(maxlen=VPIN_PERCENTILE_WINDOW) keeps memory constant AND
# makes a long backtest and a fresh live node CONVERGE: once both have seen this
# many closed buckets, the SAME vpin_value ranks against the SAME 500-bucket
# window -> identical percentile/toxicity (backtest<->live fidelity, finding #2).
# Warmup (VPIN_PERCENTILE_WARMUP_BUCKETS) still gates the first published value.
VPIN_PERCENTILE_WINDOW = 500


@dataclass(slots=True)
class _VpinBucket:
    buy_volume: float = 0.0
    sell_volume: float = 0.0

    @property
    def total_volume(self) -> float:
        return self.buy_volume + self.sell_volume

    @property
    def fill_ratio(self) -> float:
        return self.total_volume / VPIN_BUCKET_VOLUME

    def add(self, quantity: float, *, buyer_aggressive: bool) -> None:
        if buyer_aggressive:
            self.buy_volume += quantity
        else:
            self.sell_volume += quantity

    def reset(self) -> None:
        self.buy_volume = 0.0
        self.sell_volume = 0.0


class AggTradeOrderFlowExtrasCalculator:
    """Calculator for aggTrades-only OrderFlow extensions.

    Slice 1 implements VPIN base metrics only. POI, Unfinished Auctions, and the
    actor seam are added in later slices under the same public class.
    """

    def __init__(self) -> None:
        self._current_bucket = _VpinBucket()
        self._vpin_day: int | None = None
        self._completed_bucket_imbalances: deque[float] = deque(maxlen=VPIN_ROLLING_WINDOW)
        self._vpin_history: deque[float] = deque(maxlen=VPIN_PERCENTILE_WINDOW)
        self._bucket_count = 0
        self._last_bucket_imbalance: float | None = None
        self._vpin_value: float | None = None
        self._vpin_percentile: float | None = None
        self._vpin_toxicity_active: bool | None = None
        self._vpin_toxicity_level: str | None = None
        self._footprints: dict[str, defaultdict[float, dict[str, float]]] = {
            tf: defaultdict(lambda: {"buy_vol": 0.0, "sell_vol": 0.0})
            for tf in TIMEFRAMES
        }
        self._closed_footprint_snapshots: dict[str, dict] = {
            tf: _none_footprint_snapshot(tf) for tf in TIMEFRAMES
        }
        self._last_trade_price: float | None = None

    @property
    def current_bucket_buy_volume(self) -> float:
        """Buy volume accumulated in the currently open VPIN bucket."""
        return self._current_bucket.buy_volume

    @property
    def current_bucket_sell_volume(self) -> float:
        """Sell volume accumulated in the currently open VPIN bucket."""
        return self._current_bucket.sell_volume

    def add_trade(self, trade: dict) -> None:
        """Process one normalized aggTrade.

        `is_buyer_maker=False` means buyer-aggressive volume. If a trade crosses
        one or more fixed-volume bucket boundaries, its quantity is split across
        buckets while preserving the aggressor side.
        """
        remaining = float(trade["quantity"])
        if remaining <= 0.0:
            return

        # Discard the incomplete bucket at the first trade of a new UTC day:
        # closing it would inject a variable-volume imbalance into the history.
        # Closed bucket history remains continuous and converges after refill.
        # Missing timestamps retain the historical epoch-day behavior for callers
        # that supply no time; the actor always supplies exchange event time.
        day = int(trade.get("timestamp", 0)) // 86_400_000
        if self._vpin_day is not None and day != self._vpin_day:
            self._current_bucket.reset()
        self._vpin_day = day

        buyer_aggressive = not bool(trade["is_buyer_maker"])
        price = float(trade.get("price", 0.0))
        self._last_trade_price = price
        self._add_footprint_trade(price, remaining, buyer_aggressive=buyer_aggressive)

        while remaining > 0.0:
            capacity = VPIN_BUCKET_VOLUME - self._current_bucket.total_volume
            take = min(remaining, capacity)
            self._current_bucket.add(take, buyer_aggressive=buyer_aggressive)
            remaining -= take

            if self._is_current_bucket_full():
                self._close_current_bucket()

    def close_period(self, timeframe: str) -> dict:
        """Close one footprint period while preserving VPIN bucket state."""
        if timeframe not in TIMEFRAMES:
            raise ValueError(f"Unsupported timeframe: {timeframe}")
        footprint = dict(self._footprints[timeframe])
        snapshot = self._analyze_footprint(timeframe, footprint)
        self._closed_footprint_snapshots[timeframe] = snapshot
        self._footprints[timeframe] = defaultdict(lambda: {"buy_vol": 0.0, "sell_vol": 0.0})
        return self.get_all_indicators()

    def get_vpin_snapshot(self) -> dict:
        """Return current VPIN public keys."""
        return {
            "vpin_value": self._vpin_value,
            "vpin_bucket_count": self._bucket_count,
            "vpin_current_bucket_fill": round(self._current_bucket.fill_ratio, 12),
            "vpin_imbalance": self._last_bucket_imbalance,
            "vpin_percentile": self._vpin_percentile,
            "vpin_toxicity_active": self._vpin_toxicity_active,
            "vpin_toxicity_level": self._vpin_toxicity_level,
        }

    def get_all_indicators(self) -> dict:
        """Return all currently implemented public keys."""
        snapshot = self.get_vpin_snapshot()
        for tf in TIMEFRAMES:
            snapshot.update(self._closed_footprint_snapshots[tf])
        return snapshot

    def _add_footprint_trade(self, price: float, quantity: float, *, buyer_aggressive: bool) -> None:
        level = _price_level(price)
        for tf in TIMEFRAMES:
            if buyer_aggressive:
                self._footprints[tf][level]["buy_vol"] += quantity
            else:
                self._footprints[tf][level]["sell_vol"] += quantity

    def _analyze_footprint(self, timeframe: str, footprint: dict[float, dict[str, float]]) -> dict:
        if not footprint:
            return _empty_closed_footprint_snapshot(timeframe, empty_period=True)

        active_levels = {
            level: vols
            for level, vols in footprint.items()
            if vols["buy_vol"] + vols["sell_vol"] >= POI_MIN_VOL_THRESHOLD
        }
        if not active_levels:
            return _empty_closed_footprint_snapshot(timeframe, empty_period=True)

        buy_zones, sell_zones = _poi_zones(active_levels)
        high_level = max(active_levels)
        low_level = min(active_levels)
        high_unfinished = _is_two_sided(active_levels[high_level])
        low_unfinished = _is_two_sided(active_levels[low_level])

        return {
            f"poi_buy_count_{timeframe}": len(buy_zones),
            f"poi_sell_count_{timeframe}": len(sell_zones),
            f"poi_buy_zones_{timeframe}": buy_zones,
            f"poi_sell_zones_{timeframe}": sell_zones,
            f"poi_nearest_buy_{timeframe}": _nearest_zone_price(buy_zones, self._last_trade_price),
            f"poi_nearest_sell_{timeframe}": _nearest_zone_price(sell_zones, self._last_trade_price),
            f"unfinished_auction_high_{timeframe}": high_unfinished,
            f"unfinished_auction_low_{timeframe}": low_unfinished,
            f"unfinished_auction_high_price_{timeframe}": high_level if high_unfinished else None,
            f"unfinished_auction_low_price_{timeframe}": low_level if low_unfinished else None,
        }

    def _is_current_bucket_full(self) -> bool:
        return self._current_bucket.total_volume >= VPIN_BUCKET_VOLUME - 1e-12

    def _close_current_bucket(self) -> None:
        imbalance = abs(
            self._current_bucket.buy_volume - self._current_bucket.sell_volume
        ) / VPIN_BUCKET_VOLUME
        self._last_bucket_imbalance = imbalance
        self._bucket_count += 1
        self._completed_bucket_imbalances.append(imbalance)

        if self._bucket_count >= VPIN_ROLLING_WINDOW:
            self._vpin_value = sum(self._completed_bucket_imbalances) / VPIN_ROLLING_WINDOW
        else:
            self._vpin_value = None

        # D2(a) fix: rank the just-closed value against the PRIOR history only
        # (self-exclusion), THEN append it — same convention as CVD's
        # get_cvd_percentile (`hist[:-1]`). Appending before ranking would add
        # the current value to its own denominator/reference set, inflating
        # its own percentile by 1 slot. This changes VPIN percentile/toxicity
        # values — rebuild the Cribado cache.
        if self._bucket_count >= VPIN_PERCENTILE_WARMUP_BUCKETS and self._vpin_value is not None:
            self._vpin_percentile = _percentile_rank(self._vpin_value, self._vpin_history)
            self._vpin_toxicity_level = _toxicity_level(self._vpin_percentile)
            self._vpin_toxicity_active = self._vpin_toxicity_level in {"HIGH", "EXTREME"}
        else:
            self._vpin_percentile = None
            self._vpin_toxicity_level = None
            self._vpin_toxicity_active = None

        if self._vpin_value is not None:
            self._vpin_history.append(self._vpin_value)

        self._current_bucket.reset()


def _price_level(price: float) -> float:
    return math.floor(price / TICK_SIZE) * TICK_SIZE


def _none_footprint_snapshot(timeframe: str) -> dict:
    return {
        f"poi_buy_count_{timeframe}": None,
        f"poi_sell_count_{timeframe}": None,
        f"poi_buy_zones_{timeframe}": None,
        f"poi_sell_zones_{timeframe}": None,
        f"poi_nearest_buy_{timeframe}": None,
        f"poi_nearest_sell_{timeframe}": None,
        f"unfinished_auction_high_{timeframe}": None,
        f"unfinished_auction_low_{timeframe}": None,
        f"unfinished_auction_high_price_{timeframe}": None,
        f"unfinished_auction_low_price_{timeframe}": None,
    }


def _empty_closed_footprint_snapshot(timeframe: str, *, empty_period: bool) -> dict:
    if empty_period:
        return _none_footprint_snapshot(timeframe)
    return {
        f"poi_buy_count_{timeframe}": 0,
        f"poi_sell_count_{timeframe}": 0,
        f"poi_buy_zones_{timeframe}": [],
        f"poi_sell_zones_{timeframe}": [],
        f"poi_nearest_buy_{timeframe}": None,
        f"poi_nearest_sell_{timeframe}": None,
        f"unfinished_auction_high_{timeframe}": False,
        f"unfinished_auction_low_{timeframe}": False,
        f"unfinished_auction_high_price_{timeframe}": None,
        f"unfinished_auction_low_price_{timeframe}": None,
    }


def _poi_zones(footprint: dict[float, dict[str, float]]) -> tuple[list[dict], list[dict]]:
    dominant_volumes = [max(vols["buy_vol"], vols["sell_vol"]) for vols in footprint.values()]
    threshold = POI_K_MULTIPLIER * median(dominant_volumes)
    buy_zones: list[dict] = []
    sell_zones: list[dict] = []

    for level, vols in footprint.items():
        buy_vol = vols["buy_vol"]
        sell_vol = vols["sell_vol"]
        if buy_vol > sell_vol and buy_vol > threshold:
            buy_zones.append(_zone(level, buy_vol, sell_vol))
        elif sell_vol > buy_vol and sell_vol > threshold:
            sell_zones.append(_zone(level, buy_vol, sell_vol))

    buy_zones.sort(key=lambda z: (-z["buy_vol"], z["price"]))
    sell_zones.sort(key=lambda z: (-z["sell_vol"], z["price"]))
    return buy_zones[:POI_MAX_ZONES], sell_zones[:POI_MAX_ZONES]


def _zone(level: float, buy_vol: float, sell_vol: float) -> dict:
    dominant = max(buy_vol, sell_vol)
    passive = min(buy_vol, sell_vol)
    ratio = POI_PURE_SIDE_RATIO if passive == 0 else dominant / passive
    return {
        "price": level,
        "buy_vol": round(buy_vol, 8),
        "sell_vol": round(sell_vol, 8),
        "ratio": round(ratio, 8),
    }


def _nearest_zone_price(zones: list[dict], last_trade_price: float | None) -> float | None:
    if not zones or last_trade_price is None:
        return None
    return min(zones, key=lambda z: (abs(z["price"] - last_trade_price), z["price"]))["price"]


def _is_two_sided(vols: dict[str, float]) -> bool:
    return vols["buy_vol"] > 0.0 and vols["sell_vol"] > 0.0


def _percentile_rank(value: float, history: list[float]) -> float:
    """Return rank percentage using strict-below ranking (0..100)."""
    if not history:
        return 0.0
    count_below = sum(1 for item in history if item < value)
    return count_below / len(history) * 100.0


def _toxicity_level(percentile: float) -> str:
    if percentile >= 99.0:
        return "EXTREME"
    if percentile >= 90.0:
        return "HIGH"
    if percentile >= 50.0:
        return "NORMAL"
    return "LOW"
