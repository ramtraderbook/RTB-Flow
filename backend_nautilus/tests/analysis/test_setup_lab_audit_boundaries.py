from types import SimpleNamespace

import numpy as np
import pytest

from backend_nautilus.analysis.setup_lab.market_profile import mp_raw_signals
from backend_nautilus.analysis.setup_lab.simulation import ExitConfig, PositionBook


@pytest.mark.parametrize('session,end,minute', [('', 0, 1325), ('asia', 480, 480)])
def test_mp_non_ib_events_respect_session_end(session, end, minute):
    n = float('nan')
    f = SimpleNamespace(
        mp_session='asia', mp_session_end=480, minute=350,
        mp_ib_high=n, mp_ib_low=n, mp_ib_ext1_high=n, mp_ib_ext15_high=n,
        mp_ib_ext1_low=n, mp_ib_ext15_low=n,
        mp_prior_hvns=(60000.,), mp_prior_lvns=(), mp_prior_day_vah=60100.,
        mp_prior_day_val=59900., mp_prior_poor_high=n, mp_prior_poor_low=n,
        mp_weekly_vah=n, mp_weekly_val=n, mp_prior_session_vah=n, mp_prior_session_val=n,
        mp_daily_trend=n, mp_prior_day_type='', mp_va_migration='',
        bar_open=60010., high=60030., low=59990., close=60020., prev_close=60010., atr=20.,
    )
    assert any(event[0] == 'hvn_reject_none' for event in mp_raw_signals(f, None))
    f.mp_session, f.mp_session_end, f.minute = session, end, minute
    assert list(mp_raw_signals(f, None)) == []


def test_session_close_uses_next_utc_day_after_midnight_signal():
    bars = np.tile([60000., 60001., 59999., 60000.], (2160, 1))
    cfg = ExitConfig(1., 2., 480, False, 'session_close')
    trade = PositionBook((cfg,)).consume(bars, 1440, 1, 100.)[0]
    assert trade is not None
    assert (trade.exit_index, trade.reason, trade.net_bps) == (1919, 'session_close', -13.)
