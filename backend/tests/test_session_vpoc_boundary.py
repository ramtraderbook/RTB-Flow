"""A value area can expand from the POC in one direction only, leaving VPOC on VAL or VAH.

Studies G, H and I accept VAL <= VPOC <= VAH with VAL < VAH (2026-11-09: VAL = VPOC = 73,990).
"""
import pytest

from backend.probability.events.session_null import placebo_levels
from backend.probability.events.session_states import parse_levels, samples_for_day
from backend.probability.events.session_va import classify_open_zone
from backend.tests.test_session_states_contract import DAY, frame
from backend.tests.test_session_va_direction import START, bars, evidence

BOUNDARY = [(90, 90, 120), (90, 120, 120)]
INVALID = [(90, 90, 90), (90, 89, 120), (90, 121, 120), (120, 100, 90)]


def levels(values):
    return dict(zip(('val_1D', 'vpoc_1D', 'vah_1D'), values))


@pytest.mark.parametrize('values', BOUNDARY)
def test_study_h_counts_boundary_days_as_complete(values):
    assert parse_levels(levels(values)) == tuple(float(v) for v in values)
    classification, samples = samples_for_day(DAY, frame(), levels(values))
    assert classification == 'complete' and samples


@pytest.mark.parametrize('values', INVALID)
def test_study_h_still_rejects_degenerate_or_crossed_levels(values):
    assert parse_levels(levels(values)) is None
    assert samples_for_day(DAY, frame(), levels(values)) == ('missing_context', [])


@pytest.mark.parametrize('values', BOUNDARY)
def test_study_g_keeps_boundary_days(values):
    day = evidence(bars(), [(START, levels(values))])
    assert day is not None and (day.val, day.vpoc, day.vah) == values


def test_study_g_zones_give_a_shared_val_vpoc_anchor_to_vpoc():
    assert classify_open_zone(90, val=90, vpoc=90, vah=120) == 'vpoc'
    assert classify_open_zone(105, val=90, vpoc=90, vah=120) == 'vpoc'
    assert classify_open_zone(106, val=90, vpoc=90, vah=120) == 'vah'
    assert classify_open_zone(120, val=90, vpoc=120, vah=120) == 'vpoc'
    assert classify_open_zone(100, val=90, vpoc=120, vah=120) == 'val'
    with pytest.raises(ValueError):
        classify_open_zone(100, val=90, vpoc=90, vah=90)


@pytest.mark.parametrize('values', BOUNDARY)
def test_study_i_placebo_shifts_boundary_levels_together(values):
    shifted = placebo_levels(tuple(map(float, values)), DAY, 3)
    offsets = {round(s - v, 9) for s, v in zip(shifted, values)}
    assert len(offsets) == 1 and 15 <= abs(offsets.pop()) <= 60
    with pytest.raises(ValueError):
        placebo_levels((90.0, 90.0, 90.0), DAY, 3)
