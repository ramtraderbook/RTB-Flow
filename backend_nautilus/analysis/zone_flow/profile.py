"""Causal footprint volume-profile zones (70% value area, tie includes both)."""
from __future__ import annotations

import math
from typing import Mapping

BUCKET_WIDTH = 10.0
VALUE_FRACTION = 0.7


def value_area_levels(volumes: Mapping[int, float], width: float = BUCKET_WIDTH,
                      fraction: float = VALUE_FRACTION
                      ) -> tuple[float | None, float | None, float | None]:
    """Return (VAL, VAH, VPOC) from bucket-index -> buy+sell volume.

    Keys are integer bucket indexes (floor(price / width)); bucket i covers
    [i*width, (i+1)*width). The value area starts at the VPOC (maximum volume,
    lowest bucket on a tie) and repeatedly includes the larger immediate
    neighbouring bucket volume until at least `fraction` of total volume is
    covered; equal positive neighbour volumes include both sides in that step.
    Empty buckets inside the occupied range count as zero and both available
    sides are stepped when both immediate neighbours are zero.
    """
    if not isinstance(width, (int, float)) or not math.isfinite(width) or width <= 0:
        return None, None, None
    if not isinstance(fraction, (int, float)) or not math.isfinite(fraction) or not (0 < fraction <= 1):
        return None, None, None
    positive: dict[int, float] = {}
    for raw_key, raw_value in volumes.items():
        try:
            key = int(raw_key)
            value = float(raw_value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(value) and value > 0.0:
            positive[key] = positive.get(key, 0.0) + value
    if not positive:
        return None, None, None
    total = float(math.fsum(positive.values()))
    if not math.isfinite(total) or total <= 0.0:
        return None, None, None
    poc = min(positive, key=lambda key: (-positive[key], key))
    low = high = poc
    current = positive[poc]
    goal = fraction * total
    min_key, max_key = min(positive), max(positive)
    # Guard against pathological iteration; each step strictly widens the range
    # unless both sides are already exhausted.
    while current < goal and (low > min_key or high < max_key):
        left = low - 1
        right = high + 1
        lv = positive.get(left, 0.0) if left >= min_key else 0.0
        rv = positive.get(right, 0.0) if right <= max_key else 0.0
        if lv > rv:
            low = left
            current += lv
        elif rv > lv:
            high = right
            current += rv
        elif lv > 0.0:
            low = left
            high = right
            current += lv + rv
        else:
            moved = False
            if low > min_key:
                low = left
                moved = True
            if high < max_key:
                high = right
                moved = True
            if not moved:
                break
    val = float(low) * width
    vah = float(high + 1) * width
    vpoc = (float(poc) + 0.5) * width
    if not all(math.isfinite(v) for v in (val, vah, vpoc)):
        return None, None, None
    return val, vah, vpoc
