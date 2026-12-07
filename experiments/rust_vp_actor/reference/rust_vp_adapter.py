"""Experimental adapter: _VPCalculator.compute backed by the Rust core.

Only used by experiments/rust_poc scripts; never imported by production code.
`rust_compute` is a drop-in for `_VPCalculator.compute` (same signature,
same side effects: calls self._sorted_levels() before the total check).
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "build"))
import rtb_rust_poc  # noqa: E402

from backend_nautilus.indicators.general import volume_profile as _vp  # noqa: E402

_core = rtb_rust_poc.vp_compute_core
_ORIGINAL_COMPUTE = _vp._VPCalculator.compute
FALLBACKS = [0]


def rust_compute(self, include_profile: bool = True) -> dict:
    if not self._profile:
        return {}
    sorted_levels = self._sorted_levels()
    try:
        r = _core(self._profile, sorted_levels, _vp.VALUE_AREA_PCT)
    except TypeError:
        FALLBACKS[0] += 1
        return _ORIGINAL_COMPUTE(self, include_profile)
    if r is None:
        return {}
    vpoc, vah, val, total = r
    result = {"vpoc": vpoc, "vah": vah, "val": val, "total_volume": round(total, 4)}
    if include_profile:
        result["profile"] = [
            {
                "price": p,
                "volume": round(v["vol"], 4),
                "buy_vol": round(v["buy"], 4),
                "sell_vol": round(v["sell"], 4),
            }
            for p, v in sorted_levels
        ]
    return result


def install() -> None:
    _vp._VPCalculator.compute = rust_compute
