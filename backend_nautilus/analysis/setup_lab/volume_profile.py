"""Causal daily Volume Profile levels, events and predeclared variants."""
from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np

NAN = float('nan')
BUCKET_WIDTH = 10.0
VALUE_FRACTION = .7
NAKED_DAYS = 5
REL_VOLUME_DAYS = 20
REL_VOLUME_MIN = 1.5
MAGNET_MIN_ATR = 1.0
VWAP_CONFLUENCE_ATR = 0.5


def levels_from_bucket_volumes(volumes: dict[int, float], width: float = BUCKET_WIDTH
                               ) -> tuple[float, float, float]:
    """70% value-area boundaries and POC center from bucket volumes."""
    positive = {int(k): float(v) for k, v in volumes.items()
                if math.isfinite(v) and v > 0}
    if not positive:
        return NAN, NAN, NAN
    total = sum(positive.values())
    poc = min(positive, key=lambda k: (-positive[k], k))
    low = high = poc
    current = positive[poc]
    goal = VALUE_FRACTION * total
    keys = sorted(positive)
    center = keys.index(poc)
    left, right = center - 1, center + 1
    while current < goal:
        l = positive[keys[left]] if left >= 0 and keys[left] == low - 1 else 0.
        r = positive[keys[right]] if right < len(keys) and keys[right] == high + 1 else 0.
        if l > 0 and l >= r:
            low = keys[left]
            current += l
            left -= 1
        elif r > 0:
            high = keys[right]
            current += r
            right += 1
        elif left >= 0:
            low = keys[left]
            current += positive[low]
            left -= 1
        elif right < len(keys):
            high = keys[right]
            current += positive[high]
            right += 1
        else:
            break
    return (high + 1) * width, low * width, (poc + .5) * width


def profile_levels(bars: np.ndarray, width: float = BUCKET_WIDTH) -> tuple[float, float, float]:
    """Approximate a $10-bucket VP on 1m HLC/3; invalid rows make the profile unknown."""
    arr = np.asarray(bars, dtype=float)
    if arr.ndim != 2 or arr.shape[0] == 0 or arr.shape[1] < 5:
        return NAN, NAN, NAN
    if not np.isfinite(arr[:, :5]).all():
        return NAN, NAN, NAN
    volume = arr[:, 4]
    if np.any(volume < 0) or not np.isfinite(volume.sum()) or volume.sum() <= 0:
        return NAN, NAN, NAN
    typical = arr[:, 1:4].mean(axis=1)
    indexes = np.floor(typical / width).astype(np.int64)
    volumes: dict[int, float] = {}
    for index, value in zip(indexes, volume):
        key = int(index)
        volumes[key] = volumes.get(key, 0.) + float(value)
    return levels_from_bucket_volumes(volumes, width)


def complete_bars(bars: np.ndarray, minutes: int) -> bool:
    """A prior-day profile exists only with all complete valid OHLCV minutes."""
    bars = np.asarray(bars)
    return (len(bars) == minutes and bool(np.isfinite(bars[:, :5]).all())
            and bool((bars[:, 4] >= 0).all()) and float(np.nansum(bars[:, 4])) > 0)


def first_touch_index(lows: np.ndarray, highs: np.ndarray, level: float) -> int | None:
    if not math.isfinite(level):
        return None
    hits = np.flatnonzero(np.isfinite(lows) & np.isfinite(highs) &
                          (lows <= level) & (level <= highs))
    return int(hits[0]) if len(hits) else None


def taker_delta(volume: np.ndarray, taker_buy: np.ndarray | None) -> np.ndarray:
    """Per-minute taker delta; missing or invalid taker buy stays unknown."""
    volume = np.asarray(volume, dtype=float)
    if taker_buy is None:
        return np.full(len(volume), NAN)
    taker = np.asarray(taker_buy, dtype=float)
    valid = (np.isfinite(volume) & np.isfinite(taker) & (volume >= 0) &
             (taker >= 0) & (taker <= volume))
    result = np.full(len(volume), NAN)
    result[valid] = 2. * taker[valid] - volume[valid]
    return result


@dataclass(frozen=True, slots=True)
class VPVariant:
    name: str
    level: str
    event: str
    confirm: str
    structural: str


VP_VARIANTS = (
    VPVariant('reject_prior_va_none', 'prior_va', 'reject', 'none', 'opposite_boundary'),
    VPVariant('reject_prior_va_delta_favor', 'prior_va', 'reject', 'delta_favor', 'opposite_boundary'),
    VPVariant('reject_prior_va_delta_against', 'prior_va', 'reject', 'delta_against', 'opposite_boundary'),
    VPVariant('reject_prior_va_cvd_div', 'prior_va', 'reject', 'cvd_divergence', 'opposite_boundary'),
    VPVariant('reject_prior_va_rel_vol', 'prior_va', 'reject', 'rel_volume', 'opposite_boundary'),
    VPVariant('reject_prior_va_vwap_side', 'prior_va', 'reject', 'vwap_side', 'opposite_boundary'),
    VPVariant('reject_prior_va_vwap_conf', 'prior_va', 'reject', 'vwap_confluence', 'opposite_boundary'),
    VPVariant('reject_prior_vpoc', 'prior_vpoc', 'reject', 'none', 'opposite_boundary'),
    VPVariant('reject_naked_vpoc', 'naked_vpoc', 'reject', 'none', 'opposite_boundary'),
    VPVariant('accept_prior_va_n1', 'prior_va', 'accept_n1', 'none', 'grid'),
    VPVariant('accept_dev_va_n2', 'dev_va', 'accept_n2', 'none', 'grid'),
    VPVariant('fail_prior_va_n1', 'prior_va', 'fail_n1', 'none', 'opposite_boundary'),
    VPVariant('fail_prior_va_n2', 'prior_va', 'fail_n2', 'none', 'opposite_boundary'),
    VPVariant('magnet_dev_vpoc', 'dev_vpoc', 'magnet', 'none', 'vpoc'),
)
VP_BY_NAME = {variant.name: variant for variant in VP_VARIANTS}
FAMILY = 'vp_levels'


class VPState:
    """Bounded state across UTC days: last 20 daily volumes and active naked VPOCs."""
    __slots__ = ('volume_days', 'candidates')

    def __init__(self, volume_days: list[np.ndarray], candidates: list[list]):
        self.volume_days = volume_days
        self.candidates = candidates
