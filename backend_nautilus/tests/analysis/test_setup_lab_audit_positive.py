from datetime import date, timedelta

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from backend_nautilus.analysis.setup_lab.engine import Config, run
from backend_nautilus.analysis.setup_lab.source import MarketSource, start_ms


def test_planted_prior_breakout_survives_taker_bh_and_holdout(tmp_path):
    first = date(2026, 1, 1)
    folder = tmp_path / 'btcusdt' / 'klines_1m'
    folder.mkdir(parents=True)
    rng = np.random.default_rng(42)
    prior_high, previous_close = 60015., 60000.
    for i in range(6):
        day = first + timedelta(days=i)
        center = prior_high - 20.
        minute = np.arange(60)
        closes = np.concatenate([
            np.interp(minute, [0, 3, 4, 10, 15, 55, 59],
                      [center, center, prior_high+8., prior_high+255.+15*i,
                       center, center, center]) for _ in range(24)])
        if i == 0:
            closes[:] = 60000.
        closes += rng.normal(0., .7, len(closes))
        opens = np.r_[previous_close, closes[:-1]]
        highs = np.maximum(opens, closes) + rng.uniform(1, 3, len(closes))
        lows = np.minimum(opens, closes) - rng.uniform(1, 3, len(closes))
        vol = np.full(len(closes), 2.)
        stamps = start_ms(day) + np.arange(len(closes)) * 60000
        pq.write_table(pa.table(dict(open_time=stamps, close_time=stamps+59999,
            open=opens, high=highs, low=lows, close=closes, volume=vol,
            quote_volume=vol*closes, taker_buy_volume=.55*vol)), folder/f'{day}.parquet')
        prior_high, previous_close = max(highs), closes[-1]
    result = run(MarketSource(tmp_path), Config(
        (first+timedelta(days=1), first+timedelta(days=3)),
        (first+timedelta(days=4), first+timedelta(days=5)), {'prior_breakout'}))
    row = next(r for r in result.rows
               if (r['tf_minutes'],r['side'],r['stop_atr'],r['target_r'],r['timeout_minutes'],r['partial'])
               == (5,'LONG',1.5,2.,60,False))
    assert row['design_n'] >= 60 and row['holdout_n'] >= 30, row
    assert row['design_mean_gross_bps'] > 13 and row['holdout_mean_net_bps'] > 0, row
    assert row['design_q'] <= .05 and row['survivor'], row
