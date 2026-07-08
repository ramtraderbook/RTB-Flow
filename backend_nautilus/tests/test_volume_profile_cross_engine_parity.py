"""Cross-engine parity for the Volume Profile calculator (Module 3.0 audit, finding #1).

test_volume_profile_parity.py compares the Nautilus ACTOR vs the Nautilus
CALCULATOR — never Legacy vs Nautilus. The two `volume_profile.py` files are
hand-maintained ~1000-line duplicates that had already drifted (a Legacy
`datetime.now()` fallback where Nautilus raises). This feeds identical trades to
BOTH engines' `VolumeProfileCalculator` and asserts the deterministic
volume-profile keys (VPOC/VAH/VAL + position) are byte-identical, locking the
core invariant. Tap / naked / age keys are excluded — they depend on publish
cadence and (in Legacy) a wall-clock age fallback, so they are not part of the
byte-identity contract.
"""
from __future__ import annotations

import os

os.environ.setdefault("BINANCE_API_KEY", "test")
os.environ.setdefault("BINANCE_API_SECRET", "test")

from backend.indicators.general.volume_profile import VolumeProfileCalculator as LegacyVP  # noqa: E402
from backend_nautilus.indicators.general.volume_profile import VolumeProfileCalculator as NautilusVP  # noqa: E402

# 2026-02-26 12:00:00 UTC — a 4h boundary (12:00 = 3×4h from UTC midnight).
_BASE_MS = 1_772_107_200_000
_MINUTE_MS = 60_000

# Deterministic core keys that must be byte-identical across engines.
_CORE_KEYS = [
    f"{metric}_{tf}"
    for tf in ("4h", "1D")
    for metric in ("vpoc", "vah", "val")
] + [
    f"{metric}_{tf}_position"
    for tf in ("4h", "1D")
    for metric in ("vpoc", "vah", "val")
] + [
    f"value_area_state_{tf}"
    for tf in ("4h", "1D")
] + [
    f"price_vs_vpoc_{tf}_pct"
    for tf in ("4h", "1D")
] + [
    f"price_vs_vah_{tf}_pct"
    for tf in ("4h", "1D")
] + [
    f"hvn_nearest_{tf}"
    for tf in ("4h", "1D")
] + [
    f"lvn_nearest_{tf}"
    for tf in ("4h", "1D")
] + [
    f"profile_shape_{tf}"
    for tf in ("4h", "1D")
] + [
    f"profile_bias_{tf}"
    for tf in ("4h", "1D")
]


def _trade(i: int) -> dict:
    # ~5h20m of 1-per-minute trades so at least one 4h bar closes; prices vary
    # over a wide range so VPOC/VAH/VAL are non-degenerate.
    return {
        "timestamp": _BASE_MS + i * _MINUTE_MS,
        "price": 68_000.0 + (i % 23) * 15.0 - (i % 11) * 8.0,
        "quantity": round(0.05 + (i % 5) * 0.031, 8),
        "is_buyer_maker": i % 2 == 0,
    }


def test_volume_profile_core_keys_byte_identical_across_engines() -> None:
    legacy = LegacyVP()
    nautilus = NautilusVP()

    for i in range(320):  # 320 min > 4h → a 4h bar closes
        t = _trade(i)
        legacy.update_trade(t)
        nautilus.update_trade(t)

    leg = legacy.get_indicators()
    nau = nautilus.get_indicators()

    for key in _CORE_KEYS:
        assert key in leg and key in nau, f"missing core key {key}: legacy={key in leg}, nautilus={key in nau}"
        assert leg[key] == nau[key], (
            f"Legacy↔Nautilus volume-profile divergence on {key}: {leg[key]!r} != {nau[key]!r}"
        )

    # Sanity: a real 4h profile was built (VPOC computed, value area ordered).
    assert nau["vpoc_4h"] > 0.0
    assert nau["vah_4h"] >= nau["val_4h"] > 0.0
