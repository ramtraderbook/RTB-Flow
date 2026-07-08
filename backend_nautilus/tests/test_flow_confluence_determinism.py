"""Determinism test for flow_confluence_score.

Satisfies spec "Determinism and Sim-Time Purity" scenario "Re-running with
identical inputs is bit-exact": a fixed registry snapshot replayed twice
through the score computation must produce identical output. The function
must not read wall-clock time or retain state across calls.
"""
from __future__ import annotations

from backend_nautilus.indicators.orderflow.flow_confluence import flow_confluence_score

_FROZEN_SNAPSHOT = {
    "cvd_direction_1h": "RISING",
    "cvd_direction_4h": "RISING",
    "delta_dominance_15m": "BUYERS",
    "value_area_state_4h": "ABOVE_VA",
    "vwap_session_position": "ABOVE",
    "absorption_active_15m": True,
    "volume_15m_unusual": None,
}


def test_repeated_calls_on_frozen_snapshot_are_byte_identical():
    def get(k):
        return _FROZEN_SNAPSHOT.get(k)

    first = flow_confluence_score(get)
    second = flow_confluence_score(get)
    third = flow_confluence_score(get)

    assert first == second == third
    assert first == (5, 0, "LONG")


def test_repeated_calls_on_all_missing_snapshot_are_byte_identical():
    def get(_k):
        return None

    first = flow_confluence_score(get)
    second = flow_confluence_score(get)

    assert first == second == (0, 0, "NEUTRAL")
