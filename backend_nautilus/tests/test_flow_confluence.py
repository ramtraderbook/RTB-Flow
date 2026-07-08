"""Unit tests for flow_confluence_score — pure function scenario coverage.

Drives backend_nautilus.indicators.orderflow.flow_confluence.flow_confluence_score
with a dict-backed `get` stub, one test per scenario in
specs/flow-context-score/spec.md. Cross-engine equality is covered separately
by test_flow_confluence_parity.py.
"""
from __future__ import annotations

import itertools

import pytest

from backend_nautilus.indicators.orderflow.flow_confluence import (
    FLOW_CONFLUENCE_THRESHOLD,
    flow_confluence_score,
)


def _get_from(values: dict):
    """Build a `get(key)` closure over a plain dict, defaulting to None."""
    return lambda k: values.get(k)


# ---------------------------------------------------------------------------
# All-missing degrades gracefully
# ---------------------------------------------------------------------------

def test_all_inputs_none_returns_zero_neutral():
    get = _get_from({})
    long, short, signal = flow_confluence_score(get)
    assert (long, short, signal) == (0, 0, "NEUTRAL")


def test_all_inputs_none_raises_no_exception():
    get = _get_from({
        "cvd_direction_1h": None, "cvd_direction_4h": None,
        "delta_dominance_15m": None, "value_area_state_4h": None,
        "vwap_session_position": None, "absorption_active_15m": None,
        "volume_15m_unusual": None,
    })
    flow_confluence_score(get)  # must not raise


# ---------------------------------------------------------------------------
# Component 1 — CVD direction agreement
# ---------------------------------------------------------------------------

def test_component1_both_rising_gives_long_point():
    get = _get_from({"cvd_direction_1h": "RISING", "cvd_direction_4h": "RISING"})
    long, short, _ = flow_confluence_score(get)
    assert long == 1
    assert short == 0


def test_component1_both_falling_gives_short_point():
    get = _get_from({"cvd_direction_1h": "FALLING", "cvd_direction_4h": "FALLING"})
    long, short, _ = flow_confluence_score(get)
    assert long == 0
    assert short == 1


def test_component1_disagreement_contributes_nothing():
    get = _get_from({"cvd_direction_1h": "RISING", "cvd_direction_4h": "FALLING"})
    long, short, _ = flow_confluence_score(get)
    assert (long, short) == (0, 0)


def test_component1_missing_contributes_nothing():
    get = _get_from({"cvd_direction_1h": "RISING", "cvd_direction_4h": None})
    long, short, _ = flow_confluence_score(get)
    assert (long, short) == (0, 0)


# ---------------------------------------------------------------------------
# Components 2-4 — single-key directional reads
# ---------------------------------------------------------------------------

def test_component2_delta_dominance_buyers_gives_long_point():
    get = _get_from({"delta_dominance_15m": "BUYERS"})
    long, short, _ = flow_confluence_score(get)
    assert (long, short) == (1, 0)


def test_component2_delta_dominance_sellers_gives_short_point():
    get = _get_from({"delta_dominance_15m": "SELLERS"})
    long, short, _ = flow_confluence_score(get)
    assert (long, short) == (0, 1)


def test_component2_delta_dominance_missing_contributes_nothing():
    get = _get_from({"delta_dominance_15m": None})
    long, short, _ = flow_confluence_score(get)
    assert (long, short) == (0, 0)


def test_component2_delta_dominance_unrecognized_contributes_nothing():
    get = _get_from({"delta_dominance_15m": "NEUTRAL"})
    long, short, _ = flow_confluence_score(get)
    assert (long, short) == (0, 0)


def test_component3_value_area_above_gives_long_point():
    get = _get_from({"value_area_state_4h": "ABOVE_VA"})
    long, short, _ = flow_confluence_score(get)
    assert (long, short) == (1, 0)


def test_component3_value_area_below_gives_short_point():
    get = _get_from({"value_area_state_4h": "BELOW_VA"})
    long, short, _ = flow_confluence_score(get)
    assert (long, short) == (0, 1)


def test_component3_value_area_inside_or_missing_contributes_nothing():
    for val in (None, "INSIDE_VA"):
        get = _get_from({"value_area_state_4h": val})
        long, short, _ = flow_confluence_score(get)
        assert (long, short) == (0, 0), f"value_area_state_4h={val!r}"


def test_component4_vwap_above_gives_long_point():
    get = _get_from({"vwap_session_position": "ABOVE"})
    long, short, _ = flow_confluence_score(get)
    assert (long, short) == (1, 0)


def test_component4_vwap_below_gives_short_point():
    get = _get_from({"vwap_session_position": "BELOW"})
    long, short, _ = flow_confluence_score(get)
    assert (long, short) == (0, 1)


def test_component4_vwap_missing_contributes_nothing():
    get = _get_from({"vwap_session_position": None})
    long, short, _ = flow_confluence_score(get)
    assert (long, short) == (0, 0)


# ---------------------------------------------------------------------------
# Component 5 — activity confirms prevailing side
# ---------------------------------------------------------------------------

def test_component5_confirms_long_leaning_majority():
    # components 1-4 -> long=2, short=1 via delta+cvd (long) and vwap (short)
    get = _get_from({
        "cvd_direction_1h": "RISING", "cvd_direction_4h": "RISING",  # +1 long
        "delta_dominance_15m": "BUYERS",                              # +1 long
        "vwap_session_position": "BELOW",                             # +1 short
        "absorption_active_15m": True,
    })
    long, short, _ = flow_confluence_score(get)
    assert (long, short) == (3, 1)


def test_component5_confirms_short_leaning_majority():
    get = _get_from({
        "cvd_direction_1h": "FALLING", "cvd_direction_4h": "FALLING",  # +1 short
        "delta_dominance_15m": "SELLERS",                               # +1 short
        "vwap_session_position": "ABOVE",                               # +1 long
        "absorption_active_15m": True,
    })
    long, short, _ = flow_confluence_score(get)
    assert (long, short) == (1, 3)


def test_component5_noop_on_tie_including_zero_zero():
    get = _get_from({"absorption_active_15m": True})
    long, short, _ = flow_confluence_score(get)
    assert (long, short) == (0, 0)


def test_component5_noop_on_nonzero_tie():
    get = _get_from({
        "delta_dominance_15m": "BUYERS",     # +1 long
        "vwap_session_position": "BELOW",    # +1 short -> tied 1-1
        "absorption_active_15m": True,
    })
    long, short, _ = flow_confluence_score(get)
    assert (long, short) == (1, 1)


def test_component5_falls_back_to_volume_unusual_when_absorption_none():
    get = _get_from({
        "delta_dominance_15m": "BUYERS",
        "absorption_active_15m": None,
        "volume_15m_unusual": True,
    })
    long, short, _ = flow_confluence_score(get)
    assert (long, short) == (2, 0)


def test_component5_absorption_false_does_not_fall_back():
    """absorption_active_15m explicitly False (not None) must NOT fall back
    to volume_15m_unusual — the fallback is for MISSING (None) data only."""
    get = _get_from({
        "delta_dominance_15m": "BUYERS",
        "absorption_active_15m": False,
        "volume_15m_unusual": True,
    })
    long, short, _ = flow_confluence_score(get)
    assert (long, short) == (1, 0)


# ---------------------------------------------------------------------------
# Signal thresholding
# ---------------------------------------------------------------------------

def test_signal_exactly_three_long_wins_long():
    get = _get_from({
        "cvd_direction_1h": "RISING", "cvd_direction_4h": "RISING",  # +1 long
        "value_area_state_4h": "ABOVE_VA",                            # +1 long
        "absorption_active_15m": True,                                # confirms +1 long -> 3
    })
    long, short, signal = flow_confluence_score(get)
    assert (long, short, signal) == (3, 0, "LONG")


def test_signal_exactly_three_short_wins_short():
    get = _get_from({
        "cvd_direction_1h": "FALLING", "cvd_direction_4h": "FALLING",
        "value_area_state_4h": "BELOW_VA",
        "absorption_active_15m": True,
    })
    long, short, signal = flow_confluence_score(get)
    assert (long, short, signal) == (0, 3, "SHORT")


def test_signal_tie_below_threshold_is_neutral_via_component5_noop():
    """A 2-2 tie pre/post component 5 (no-op on ties) stays NEUTRAL.

    NOTE (spec/design edge case): the spec's literal "Both sides reach the
    threshold" scenario posits long==3 AND short==3. That exact state is
    mathematically UNREACHABLE via flow_confluence_score's real inputs:
    components 1-4 each contribute to at most one side (max 4 points total
    across both sides), and component 5 adds at most +1 more to a single
    side (max 5 total) — so long+short can never reach 6, which a genuine
    3-3 tie would require. The tie-guard branch (`short >= THRESHOLD and
    short > long` failing due to equality) is still real code protecting
    against future weight/threshold changes; this test exercises the
    closest reachable equivalent (a below-threshold tie) end-to-end.
    """
    assert FLOW_CONFLUENCE_THRESHOLD == 3
    get = _get_from({
        "delta_dominance_15m": "BUYERS",       # +1 long
        "value_area_state_4h": "BELOW_VA",     # +1 short
        "vwap_session_position": "ABOVE",      # +1 long -> long=2
        "cvd_direction_1h": "FALLING", "cvd_direction_4h": "FALLING",  # +1 short -> short=2
        "absorption_active_15m": True,          # tie 2-2 -> no-op
    })
    long, short, signal = flow_confluence_score(get)
    assert (long, short, signal) == (2, 2, "NEUTRAL")


def test_signal_below_threshold_both_sides_is_neutral():
    get = _get_from({
        "delta_dominance_15m": "BUYERS",   # +1 long
        "vwap_session_position": "BELOW",  # +1 short
    })
    long, short, signal = flow_confluence_score(get)
    assert (long, short, signal) == (1, 1, "NEUTRAL")


# ---------------------------------------------------------------------------
# Never-None invariant (property-style spot check)
# ---------------------------------------------------------------------------

_SAMPLE_VALUES = {
    "cvd_direction_1h": ["RISING", "FALLING", "FLAT", None],
    "cvd_direction_4h": ["RISING", "FALLING", "FLAT", None],
    "delta_dominance_15m": ["BUYERS", "SELLERS", "NEUTRAL", None],
    "value_area_state_4h": ["ABOVE_VA", "BELOW_VA", "INSIDE_VA", None],
    "vwap_session_position": ["ABOVE", "BELOW", None],
    "absorption_active_15m": [True, False, None],
    "volume_15m_unusual": [True, False, None],
}


@pytest.mark.parametrize(
    "combo",
    list(itertools.product(*_SAMPLE_VALUES.values()))[:200],  # bounded spot check
)
def test_long_short_always_int_never_none(combo):
    keys = list(_SAMPLE_VALUES.keys())
    values = dict(zip(keys, combo))
    get = _get_from(values)
    long, short, signal = flow_confluence_score(get)
    assert isinstance(long, int) and long is not None
    assert isinstance(short, int) and short is not None
    assert 0 <= long <= 5
    assert 0 <= short <= 5
    assert signal in ("LONG", "SHORT", "NEUTRAL")
