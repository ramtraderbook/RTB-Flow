"""Unit tests for `_classify_shape` (p2c — profile-shape-regime).

Pure-function tests on synthetic `$10`-bucketed histograms: no calculator,
no trades, no sim-time. `_classify_shape(profile, vpoc_price)` is tested
directly per spec `specs/profile-shape-regime/spec.md` and
`design.md` "Classifier Algorithm".

CANONICAL polarity (locked, user-confirmed): VPOC in the UPPER portion of
the price range (`vpoc_position >= 0.65`) -> P_SHAPE/LONG (bulge at top,
short-covering rally). VPOC in the LOWER portion
(`vpoc_position <= 0.35`) -> B_SHAPE/SHORT (bulge at bottom,
long-liquidation).
"""
from __future__ import annotations

from backend_nautilus.indicators.general.volume_profile import (
    PROFILE_SHAPE_LOWER_THRESHOLD,
    PROFILE_SHAPE_UPPER_THRESHOLD,
    _classify_shape,
)


def _profile(vols: dict[float, float]) -> dict:
    """Builds a minimal profile dict `{price: {"vol": v, "buy": 0, "sell": 0}}`."""
    return {price: {"vol": vol, "buy": 0.0, "sell": 0.0} for price, vol in vols.items()}


# ─── P_SHAPE / B_SHAPE / D_SHAPE ────────────────────────────────────────────

def test_poc_high_upper_bins_classifies_p_shape_long() -> None:
    """VPOC concentrated in the UPPER portion of the range -> P_SHAPE/LONG."""
    vols = {
        100.0: 50.0, 110.0: 60.0, 120.0: 70.0, 130.0: 80.0, 140.0: 90.0,
        150.0: 100.0, 160.0: 110.0, 170.0: 120.0, 180.0: 140.0,
        190.0: 500.0,  # VPOC — interior local max, near top of range
        200.0: 50.0,
    }
    profile = _profile(vols)
    vpoc_price = 190.0  # max(vols) -> matches calculator's tie-break selection

    shape, bias = _classify_shape(profile, vpoc_price)

    vpoc_position = (190.0 - 100.0) / (200.0 - 100.0)
    assert vpoc_position >= PROFILE_SHAPE_UPPER_THRESHOLD
    assert (shape, bias) == ("P_SHAPE", "LONG")


def test_poc_low_lower_bins_classifies_b_shape_short() -> None:
    """VPOC concentrated in the LOWER portion of the range -> B_SHAPE/SHORT."""
    vols = {
        100.0: 50.0,
        110.0: 500.0,  # VPOC — interior local max, near bottom of range
        120.0: 140.0, 130.0: 120.0, 140.0: 110.0, 150.0: 100.0,
        160.0: 90.0, 170.0: 80.0, 180.0: 70.0, 190.0: 60.0, 200.0: 50.0,
    }
    profile = _profile(vols)
    vpoc_price = 110.0

    shape, bias = _classify_shape(profile, vpoc_price)

    vpoc_position = (110.0 - 100.0) / (200.0 - 100.0)
    assert vpoc_position <= PROFILE_SHAPE_LOWER_THRESHOLD
    assert (shape, bias) == ("B_SHAPE", "SHORT")


def test_symmetric_middle_classifies_d_shape_neutral() -> None:
    """VPOC near the midpoint, no secondary cluster -> D_SHAPE/NEUTRAL."""
    vols = {
        100.0: 50.0, 110.0: 70.0, 120.0: 90.0, 130.0: 110.0, 140.0: 130.0,
        150.0: 500.0,  # VPOC — dead center
        160.0: 130.0, 170.0: 110.0, 180.0: 90.0, 190.0: 70.0, 200.0: 50.0,
    }
    profile = _profile(vols)
    vpoc_price = 150.0

    shape, bias = _classify_shape(profile, vpoc_price)

    vpoc_position = (150.0 - 100.0) / (200.0 - 100.0)
    assert PROFILE_SHAPE_LOWER_THRESHOLD < vpoc_position < PROFILE_SHAPE_UPPER_THRESHOLD
    assert (shape, bias) == ("D_SHAPE", "NEUTRAL")


# ─── DOUBLE_DISTRIBUTION override ───────────────────────────────────────────

def test_two_clusters_with_valley_classifies_double_distribution() -> None:
    """Two HVN peaks separated by >= min-separation bins with an LVN valley
    between them overrides the single-mode position test."""
    vols = {
        100.0: 30.0,
        110.0: 80.0,
        120.0: 400.0,  # peak 1 (VPOC — global max)
        130.0: 80.0,
        140.0: 40.0,
        150.0: 15.0,   # valley (LVN)
        160.0: 40.0,
        170.0: 80.0,
        180.0: 350.0,  # peak 2
        190.0: 80.0,
        200.0: 40.0,
        210.0: 20.0,
        220.0: 10.0,
    }
    profile = _profile(vols)
    vpoc_price = 120.0  # max(vols)

    # Sanity: without the bimodality override, position alone would land in
    # the lower/middle region — confirming the override actually fires.
    vpoc_position = (120.0 - 100.0) / (220.0 - 100.0)
    assert vpoc_position <= PROFILE_SHAPE_UPPER_THRESHOLD

    shape, bias = _classify_shape(profile, vpoc_price)

    assert (shape, bias) == ("DOUBLE_DISTRIBUTION", "NEUTRAL")


# ─── Degenerate / warmup inputs -> (None, None), never a default shape ─────

def test_fewer_than_3_buckets_returns_none() -> None:
    """n < 3 populated buckets -> (None, None), not a bogus shape."""
    profile = _profile({100.0: 50.0, 200.0: 60.0})

    shape, bias = _classify_shape(profile, 200.0)

    assert (shape, bias) == (None, None)


def test_all_equal_volumes_flat_profile_returns_none() -> None:
    """Flat profile (min(vols) == max(vols)) -> (None, None), even with
    n >= 3 distinct prices and a non-zero price range."""
    profile = _profile({100.0: 100.0, 150.0: 100.0, 200.0: 100.0})

    shape, bias = _classify_shape(profile, 100.0)

    assert (shape, bias) == (None, None)


def test_zero_price_range_single_bucket_returns_none() -> None:
    """A single populated bucket has both n < 3 AND a zero price range
    (max_price == min_price) — both guards agree on (None, None). A real
    profile dict cannot hold >=3 entries with an identical price key (dict
    keys are unique), so the max_price == min_price guard is unreachable
    with n >= 3 via real input; it exists as defense-in-depth per design.md.
    """
    profile = _profile({100.0: 500.0})

    shape, bias = _classify_shape(profile, 100.0)

    assert (shape, bias) == (None, None)


def test_falsy_vpoc_price_returns_none() -> None:
    """`vpoc_price` falsy (None or 0) -> (None, None) regardless of profile."""
    profile = _profile({100.0: 50.0, 150.0: 500.0, 200.0: 60.0})

    assert _classify_shape(profile, None) == (None, None)
    assert _classify_shape(profile, 0.0) == (None, None)


def test_vpoc_volume_zero_returns_none() -> None:
    """VPOC volume <= 0 (degenerate/empty accumulation) -> (None, None)."""
    profile = _profile({100.0: 0.0, 150.0: 0.0, 200.0: 0.0})

    shape, bias = _classify_shape(profile, 150.0)

    assert (shape, bias) == (None, None)


# ─── Price-range normalization (not index-normalization) ──────────────────

def test_vpoc_position_is_price_range_normalized_not_index_normalized() -> None:
    """Uneven bucket price gaps must not shift the region boundary test.

    Index-based normalization (`idx / (n - 1)`) would place the VPOC (at
    index 3 of 5, position = 3/4 = 0.75) in the UPPER region -> P_SHAPE.
    Price-range normalization (per design.md) uses the actual price gap to
    the last bucket at 500.0 (a wide gap vs. the tight 100-115 cluster),
    landing the VPOC at position ~0.0375 -> LOWER region -> B_SHAPE. This
    confirms the classifier is gap-aware and matches the documented
    contract, not an off-by-index approximation.
    """
    vols = {
        100.0: 40.0,
        105.0: 60.0,
        110.0: 80.0,
        115.0: 500.0,  # VPOC — index 3 of 5 (naive index position = 0.75)
        500.0: 30.0,   # wide gap after the VPOC bucket
    }
    profile = _profile(vols)
    vpoc_price = 115.0

    # Sanity: naive index-based position would misclassify as UPPER region.
    naive_index_position = 3 / (len(vols) - 1)
    assert naive_index_position >= PROFILE_SHAPE_UPPER_THRESHOLD

    # Actual price-range-normalized position lands in the LOWER region.
    price_position = (115.0 - 100.0) / (500.0 - 100.0)
    assert price_position <= PROFILE_SHAPE_LOWER_THRESHOLD

    shape, bias = _classify_shape(profile, vpoc_price)

    assert (shape, bias) == ("B_SHAPE", "SHORT")
