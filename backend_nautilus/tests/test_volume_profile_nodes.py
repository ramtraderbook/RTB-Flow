"""Unit tests for the P1a Volume Profile enrichment helpers.

Covers `_find_nearest_nodes` (HVN/LVN local-extrema detection) and
`_pct_diff` (distance-to-level percentage) in isolation, on synthetic
profile dicts — no calculator/actor wiring involved.
"""
from __future__ import annotations

import os

os.environ.setdefault("BINANCE_API_KEY", "test")
os.environ.setdefault("BINANCE_API_SECRET", "test")

from backend_nautilus.indicators.general.volume_profile import (  # noqa: E402
    HVN_MIN_VPOC_FRACTION,
    LVN_MAX_VPOC_FRACTION,
    _find_nearest_nodes,
    _pct_diff,
)


def _profile(vols: dict[float, float]) -> dict[float, dict]:
    """Build a minimal profile dict compatible with `_find_nearest_nodes`."""
    return {price: {"vol": vol} for price, vol in vols.items()}


# ─── _find_nearest_nodes ────────────────────────────────────────────────────


def test_clear_peak_returns_hvn_price() -> None:
    profile = _profile({100.0: 10.0, 110.0: 20.0, 120.0: 50.0, 130.0: 15.0, 140.0: 5.0})

    hvn, lvn = _find_nearest_nodes(profile, price=125.0)

    assert hvn == 120.0
    assert lvn is None


def test_clear_trough_returns_lvn_price() -> None:
    profile = _profile({100.0: 30.0, 110.0: 5.0, 120.0: 32.0, 130.0: 33.0, 140.0: 31.0})

    hvn, lvn = _find_nearest_nodes(profile, price=110.0)

    assert lvn == 110.0
    assert hvn == 130.0


def test_falsy_price_returns_none_none() -> None:
    # Defense-in-depth: a call before the first trade (price == 0.0) must not
    # emit a bogus node relative to phantom price 0 — mirrors _pct_diff's guard.
    profile = _profile({100.0: 10.0, 110.0: 20.0, 120.0: 50.0, 130.0: 15.0})

    assert _find_nearest_nodes(profile, price=0.0) == (None, None)


def test_flat_profile_returns_none_none() -> None:
    profile = _profile({100.0: 10.0, 110.0: 10.0, 120.0: 10.0, 130.0: 10.0, 140.0: 10.0})

    hvn, lvn = _find_nearest_nodes(profile, price=120.0)

    assert (hvn, lvn) == (None, None)


def test_monotonic_profile_returns_none_none() -> None:
    profile = _profile({100.0: 10.0, 110.0: 20.0, 120.0: 30.0, 130.0: 40.0, 140.0: 50.0})

    hvn, lvn = _find_nearest_nodes(profile, price=120.0)

    assert (hvn, lvn) == (None, None)


def test_fewer_than_three_bins_returns_none_none() -> None:
    profile = _profile({100.0: 10.0, 110.0: 50.0})

    hvn, lvn = _find_nearest_nodes(profile, price=105.0)

    assert (hvn, lvn) == (None, None)


def test_sub_gate_local_max_is_ignored() -> None:
    """A local maximum that clears neither neighbor by enough volume relative
    to the VPOC (HVN_MIN_VPOC_FRACTION) must NOT qualify as an HVN."""
    profile = _profile({100.0: 80.0, 110.0: 15.0, 120.0: 20.0, 130.0: 15.0, 140.0: 80.0})

    # Sanity: the interior local max at 120.0 (vol=20) is below the gate.
    assert 20.0 < HVN_MIN_VPOC_FRACTION * 80.0

    hvn, _ = _find_nearest_nodes(profile, price=120.0)

    assert hvn is None


def test_tie_resolves_to_lower_price() -> None:
    profile = _profile({100.0: 5.0, 110.0: 50.0, 120.0: 5.0, 130.0: 50.0, 140.0: 5.0})

    hvn, _ = _find_nearest_nodes(profile, price=120.0)  # equidistant from 110 and 130

    assert hvn == 110.0


# ─── _pct_diff ───────────────────────────────────────────────────────────────


def test_pct_diff_known_pair() -> None:
    assert _pct_diff(50_500.0, 50_000.0) == 1.0
    assert _pct_diff(49_500.0, 50_000.0) == -1.0


def test_pct_diff_level_zero_returns_none() -> None:
    assert _pct_diff(50_000.0, 0.0) is None


def test_pct_diff_level_none_returns_none() -> None:
    assert _pct_diff(50_000.0, None) is None


def test_pct_diff_price_falsy_returns_none() -> None:
    assert _pct_diff(0.0, 50_000.0) is None
    assert _pct_diff(None, 50_000.0) is None
