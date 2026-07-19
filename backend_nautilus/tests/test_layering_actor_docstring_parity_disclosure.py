"""RED->GREEN regression — JD round1 LIVE-RAIL fix #7.

The module docstring used to claim the port was "VERBATIM (same
thresholds/constants), only the time source changed" — inaccurate, since
the port ADDITIONALLY gates `on_data()` behind `DEPTH_INDICATOR_THROTTLE_S`
(0.5s), a throttle legacy's per-tick `LayeringDetector` never had. This
pins the corrected docstring: it must disclose the throttle deviation
(ADR-6/G10 idiom, same as `StackingActor`) and must NOT claim the whole
port (cadence included) is verbatim.
"""
from __future__ import annotations

import backend_nautilus.indicators.depth.layering_actor as mod


def test_docstring_discloses_screening_tier_throttle_deviation():
    doc = mod.__doc__ or ""
    assert "ACCEPTED SCREENING-tier deviation" in doc
    assert "DEPTH_INDICATOR_THROTTLE_S" in doc


def test_docstring_no_longer_claims_whole_port_is_verbatim():
    doc = mod.__doc__ or ""
    # The old, inaccurate claim implied EVERYTHING (including cadence) was
    # ported unchanged. It must not appear verbatim anymore.
    assert "VERBATIM (same thresholds/constants), only the time source changed" not in doc
