"""Study I must use exactly the same later-bar outcome semantics as H."""
from backend.probability.events.session_states import evaluate_outcomes


def test_outcomes_use_closes_for_locations_and_ranges_for_vpoc():
    bars = [
        (1, {'ohlcv_5m_close': 110, 'ohlcv_5m_low': 95, 'ohlcv_5m_high': 111}),
        (2, {'ohlcv_5m_close': 90, 'ohlcv_5m_low': 89, 'ohlcv_5m_high': 91}),
    ]
    assert evaluate_outcomes(bars, 95, 100, 105) == {
        'reach_above': True, 'reach_inside': False, 'reach_below': True,
        'reach_vpoc': True, 'close_above': False, 'close_inside': False,
        'close_below': True,
    }
