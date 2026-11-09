"""Inclusive VPOC bounds must not let infinite levels through (placebo shift of study I)."""
import math

import pytest

from backend.probability.events.session_null import placebo_levels


@pytest.mark.parametrize('levels', [(90., math.inf, math.inf), (90., 100., math.inf), (math.nan, 100., 110.)])
def test_placebo_rejects_nonfinite_levels(levels):
    with pytest.raises(ValueError, match='^invalid levels$'):
        placebo_levels(levels, '2024-01-02', 3)
