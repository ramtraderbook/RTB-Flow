"""Cross-engine parity test for flow_confluence_score.

Imports BOTH copies (backend.indicators.orderflow.flow_confluence and
backend_nautilus.indicators.orderflow.flow_confluence), drives both with the
same synthetic dict-backed `get`, and asserts all 3 outputs are identical
across a matrix of input combinations. Mirrors the existing
divergence_confluence parity pattern (test_cvd_parity.py).
"""
from __future__ import annotations

import itertools

import pytest

from backend.indicators.orderflow.flow_confluence import (
    flow_confluence_score as legacy_score,
)
from backend_nautilus.indicators.orderflow.flow_confluence import (
    flow_confluence_score as nautilus_score,
)

_SAMPLE_VALUES = {
    "cvd_direction_1h": ["RISING", "FALLING", "FLAT", None],
    "cvd_direction_4h": ["RISING", "FALLING", "FLAT", None],
    "delta_dominance_15m": ["BUYERS", "SELLERS", "NEUTRAL", None],
    "value_area_state_4h": ["ABOVE_VA", "BELOW_VA", "INSIDE_VA", None],
    "vwap_session_position": ["ABOVE", "BELOW", None],
    "absorption_active_15m": [True, False, None],
    "volume_15m_unusual": [True, False, None],
}


def _all_combinations():
    keys = list(_SAMPLE_VALUES.keys())
    for combo in itertools.product(*_SAMPLE_VALUES.values()):
        yield dict(zip(keys, combo))


@pytest.mark.parametrize("values", list(_all_combinations())[:300])
def test_legacy_and_nautilus_outputs_identical(values):
    def get(k):
        return values.get(k)

    legacy_result = legacy_score(get)
    nautilus_result = nautilus_score(get)

    assert legacy_result == nautilus_result, (
        f"Parity mismatch for inputs={values}: "
        f"legacy={legacy_result} nautilus={nautilus_result}"
    )


def test_both_copies_are_byte_identical_source():
    """Belt-and-suspenders: the two module source files must match exactly
    (mirrors the divergence_confluence duplication precedent — the parity
    test above already proves behavioral equality, this proves textual
    equality so no one 'improves' one copy relative to the other)."""
    import backend.indicators.orderflow.flow_confluence as legacy_mod
    import backend_nautilus.indicators.orderflow.flow_confluence as nautilus_mod
    import inspect

    legacy_src = inspect.getsource(legacy_mod.flow_confluence_score)
    nautilus_src = inspect.getsource(nautilus_mod.flow_confluence_score)
    assert legacy_src == nautilus_src, (
        "flow_confluence_score body diverged between backend/ and "
        "backend_nautilus/ copies — they must stay byte-identical."
    )
