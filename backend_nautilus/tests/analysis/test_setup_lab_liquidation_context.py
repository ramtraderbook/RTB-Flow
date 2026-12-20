"""Synthetic causal fixtures for the liquidation context research family."""
from datetime import timedelta

import numpy as np
import pytest

from test_setup_lab import DAY, MS, day_bars, run_cli, save_day
from test_setup_lab_liquidations import save_liquidations


def test_context_features_are_causal():
    from backend_nautilus.analysis.setup_lab.features import session_moments
    from backend_nautilus.analysis.setup_lab.liquidations import (
        context_displacement, context_oi_change, context_trend_return,
        context_vwap_features, rolling_notionals,
    )

    previous = day_bars()
    bars = day_bars()
    # Price falls across minutes 5..10 so a SELL cascade has positive forced-flow displacement.
    for i in range(4, 10):
        bars[i, :4] = [100. - i, 101. - i, 99. - i, 100. - i]
    minute, tf, atr, forced = 10, 5, 2., -1
    prev_oi, oi = np.full(288, 1000.), np.full(288, 1000.)
    oi[0], oi[1] = 1000., 900.
    liquidations = np.zeros((1440, 2))
    liquidations[9, 0] = 5000.

    def extract(b, o_cur, liq, prev_oi_arr=prev_oi):
        moments, _ = session_moments(b)
        return (
            context_displacement(previous, b, minute, tf, atr, forced),
            context_trend_return(previous, b, minute),
            context_vwap_features(moments, b, minute, atr),
            context_oi_change(prev_oi_arr, o_cur, minute, tf),
            rolling_notionals(None, liq)[5][minute-1].tolist(),
        )

    baseline = extract(bars, oi, liquidations)
    assert np.isfinite(baseline[0]) and baseline[0] > 0
    assert np.isfinite(baseline[1])
    assert np.isfinite(baseline[2][1])
    assert baseline[3] == pytest.approx(-.1)
    assert baseline[4] == [5000., 0.]

    future_bars = bars.copy()
    future_bars[minute:] = future_bars[minute:] * 3
    future_oi = oi.copy()
    # Minute 10 close knows OI slots through (minute-1)//5 == 1; slot 2 is future.
    future_oi[2:] = 1.
    future_liquidations = liquidations.copy()
    future_liquidations[minute:] = 1e12
    assert extract(future_bars, future_oi, future_liquidations) == baseline


def test_context_oi_missing_is_unknown_not_zero():
    from backend_nautilus.analysis.setup_lab.liquidations import context_oi_change

    previous_oi = np.full(288, 1000.)
    current_oi = np.full(288, 1000.)
    current_oi[1] = 900.
    assert context_oi_change(previous_oi, current_oi, 10, 5) == pytest.approx(-.1)
    current_oi[0] = np.nan
    assert np.isnan(context_oi_change(previous_oi, current_oi, 10, 5))
    previous_oi[-1] = np.nan
    current_oi = np.full(288, 1000.)
    current_oi[0] = 900.
    assert np.isnan(context_oi_change(previous_oi, current_oi, 5, 5))


def test_context_fit_median_uses_positive_active_minutes(tmp_path):
    from backend_nautilus.analysis.setup_lab.liquidations import fit_context
    from backend_nautilus.analysis.setup_lab.source import MarketSource

    save_day(tmp_path, DAY, day_bars())
    save_liquidations(tmp_path, DAY, [(0, 1., 'SELL'), (10*MS, 2., 'SELL'),
                                      (20*MS, 3., 'SELL'), (30*MS, 4., 'SELL')])
    fit = fit_context(MarketSource(tmp_path), DAY, DAY, safety_check=lambda: None)
    assert fit.median['SELL'][0] == 4
    assert fit.median['SELL'][1] == pytest.approx(250.)
    assert np.isnan(fit.median['BUY'][1])


def test_exhaustion_entry_timing_max_wait_and_cross_midnight():
    from backend_nautilus.analysis.setup_lab.liquidations import exhaustion_entry

    median = 50.
    current = np.full(1440, 100.)
    # Minute 100 is the cascade close itself; below-median minutes before it do not count.
    current[99] = 0.
    current[100] = 40.  # minute 101
    assert exhaustion_entry(current, None, 100, 1, median) == (101, 'ok')
    assert exhaustion_entry(current, None, 100, 3, median) == (None, 'max_wait')
    current[100:103] = 40.  # minutes 101, 102, 103
    assert exhaustion_entry(current, None, 100, 3, median) == (103, 'ok')
    current[102] = 60.  # minute 103 breaks the run
    current[103:106] = 40.  # minutes 104, 105, 106
    assert exhaustion_entry(current, None, 100, 3, median) == (106, 'ok')

    flat = np.full(1440, 60.)
    assert exhaustion_entry(flat, None, 100, 1, median) == (None, 'max_wait')
    flat[129] = 40.  # minute 130, exactly at the 30-minute wait boundary
    assert exhaustion_entry(flat, None, 100, 1, median) == (130, 'ok')
    flat[129] = 60.
    flat[130] = 40.  # minute 131, beyond the 30-minute wait
    assert exhaustion_entry(flat, None, 100, 1, median, max_wait=30) == (None, 'max_wait')

    late = np.full(1440, 60.)
    next_day = np.full(1440, 60.)
    next_day[2] = 40.
    assert exhaustion_entry(late, next_day, 1435, 1, median) == (1443, 'ok')
    assert exhaustion_entry(late, None, 1435, 1, median) == (None, 'unknown')
    assert exhaustion_entry(next_day * 0 + 60., next_day, 1435, 1, median,
                            close_known=lambda minute: minute != 1443) == (None, 'unknown')
    assert exhaustion_entry(late, next_day, 1435, 1, float('nan')) == (None, 'unknown')


def test_context_grid_and_family_size_preserved(tmp_path):
    from backend_nautilus.analysis.setup_lab.liquidations import CONTEXT_VARIANTS
    from backend_nautilus.analysis.setup_lab.setups import keys

    names = [variant.name for variant in CONTEXT_VARIANTS]
    assert len(names) == len(set(names)) == 13
    assert sum(1 for _ in keys({'prior_breakout'})) == 6
    assert sum(1 for _ in keys({'liquidation_cascade'})) == 36
    assert sum(1 for _ in keys({'liquidation_context'})) == 78
    assert len(list(keys({'liquidation_context'}))) * 72 == 5616


def test_cli_context_family_deterministic_reports_and_counts_missing_oi(tmp_path):
    data = tmp_path / 'input'
    holdout = DAY + timedelta(days=1)
    for day in (DAY - timedelta(days=1), DAY):
        save_day(data, day, day_bars())
    holdout_bars = day_bars()
    for i in range(114, 122):
        px = 100. - (i - 114) * 1.2
        holdout_bars[i, :4] = [px + .1, px + .2, px - .2, px]
    save_day(data, holdout, holdout_bars)
    save_liquidations(data, DAY, [(i*MS, (i+1)*multiplier, side) for i in range(1440)
                                  for multiplier, side in ((1., 'SELL'), (2., 'BUY'))])
    save_liquidations(data, holdout, [(120*MS, 1e5, 'SELL')])

    outputs = []
    for run in ('first', 'repeat'):
        output = tmp_path / run
        result = run_cli(data, output, '--setups', 'liquidation_context',
                         '--design-from', str(DAY-timedelta(days=1)),
                         '--holdout-to', str(holdout+timedelta(days=1)),
                         '--bootstrap-resamples', '2')
        assert (result.returncode, result.stderr) == (0, '')
        assert 'family_size: 5616\n' in result.stdout
        outputs.append(output)
    for name in ('SUMMARY.md', 'trades_summary.csv'):
        assert (outputs[0]/name).read_bytes() == (outputs[1]/name).read_bytes()
    summary = (outputs[0]/'SUMMARY.md').read_text(encoding='utf-8')
    assert '## Liquidation context dimension summaries' in summary
    assert '| entry | next |' in summary
    assert '| entry | exh1 |' in summary
    assert '| filter | oi |' in summary
    assert 'liquidation_context_oi_unknown:' in summary
    assert 'liquidation_context_oi_unknown: 0' not in summary
    assert 'Liquidation context relative-intensity thresholds' in summary
    assert 'Liquidation notional per-minute medians' in summary
