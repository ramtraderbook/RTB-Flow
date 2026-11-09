from datetime import datetime, timezone

import pytest

from backend.probability.events.session_va import classify_open_zone, daily_evidence
from backend.probability.studies.session_va import build_direction_study


DAY = '2025-01-02'
START = int(datetime(2025, 1, 2, tzinfo=timezone.utc).timestamp() * 1000)
STEP = 300_000
PRIOR = [(START, {'val_1D': 90, 'vpoc_1D': 100, 'vah_1D': 120})]


def bars(high=110, low=95):
    return [(START + i * STEP, {'ohlcv_5m_open': 100, 'ohlcv_5m_high': high,
                                'ohlcv_5m_low': low, 'ohlcv_5m_close': 100})
            for i in range(1, 289)]


def evidence(day_bars, prior=PRIOR):
    return daily_evidence(date=DAY, prior_snapshots=prior, snapshots=day_bars)


@pytest.mark.parametrize(('price', 'zone'), [(89, 'below'), (90, 'val'), (94, 'val'),
    (95, 'vpoc'), (110, 'vpoc'), (111, 'vah'), (120, 'vah'), (121, 'above')])
def test_zones_and_midpoint_ties(price, zone):
    assert classify_open_zone(price, val=90, vpoc=100, vah=120) == zone


@pytest.mark.parametrize('values', [(0, 100, 120), (90, 90, 90), (90, 89, 120), (90, 121, 120),
                                    (float('nan'), 100, 120), (90, 100, float('inf'))])
def test_invalid_prior_levels(values):
    assert evidence(bars(), [(START, dict(zip(('val_1D', 'vpoc_1D', 'vah_1D'), values)))]) is None


def test_real_open_required_and_boundary_is_close_stamped():
    data = bars()
    del data[0][1]['ohlcv_5m_open']
    assert evidence(data) is None
    assert evidence(bars()[1:]) is None
    data = bars()
    data[0][1]['ohlcv_5m_open'] = float('nan')
    assert evidence(data) is None


def test_order_and_ambiguity_are_not_invented():
    data = bars()
    data[1][1]['ohlcv_5m_high'] = 120
    data[2][1]['ohlcv_5m_low'] = 90
    assert evidence(list(reversed(data))).first_extreme == 'vah'
    data[1][1]['ohlcv_5m_low'] = 90
    assert evidence(data).first_extreme == 'ambiguous'
    data[1][1]['ohlcv_5m_high'] = 110
    assert evidence(data).first_extreme == 'val'


def test_missing_coverage_never_produces_negative_or_first_order():
    assert evidence(bars()).first_extreme == 'none'
    assert evidence(bars()[:-1]).first_extreme == 'missing'
    data = bars()
    del data[2]
    data[4][1]['ohlcv_5m_high'] = 120
    assert evidence(data).first_extreme == 'missing'
    data = bars()
    data[1][1]['ohlcv_5m_high'] = None
    data[2][1]['ohlcv_5m_high'] = 120
    assert evidence(data).first_extreme == 'missing'


def test_yearly_evidence_denominators_and_wilson():
    first = bars()
    first[1][1]['ohlcv_5m_high'] = 120
    ambiguous = bars()
    ambiguous[1][1].update(ohlcv_5m_high=120, ohlcv_5m_low=90)
    incomplete = bars()[:-1]
    result = build_direction_study([evidence(first), evidence(ambiguous), evidence(incomplete), None], min_n=1)
    assert result['counts'] == {'requested': 4, 'missing_context': 1, 'eligible': 3,
                                'identifiable': 1, 'ambiguous': 1, 'missing': 1, 'none': 0}
    zone = result['zones']['vpoc']
    assert zone['counts']['eligible'] == 3
    assert zone['years']['2025']['counts']['ambiguous'] == 1
    assert zone['cells']['vah']['n'] == 1
    assert zone['cells']['vah']['outcomes']['p_hat'] == 1
    assert zone['cells']['vah']['outcomes']['method'] == 'wilson'
    insufficient = build_direction_study([evidence(first)], min_n=2)['zones']['vpoc']['cells']['vah']
    assert insufficient['status'] == 'INSUFFICIENT_DATA'
    assert insufficient['outcomes']['p_hat'] is None
