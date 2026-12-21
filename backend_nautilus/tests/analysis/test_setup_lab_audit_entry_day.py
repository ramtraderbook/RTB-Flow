from dataclasses import replace
from datetime import date, timedelta

import numpy as np

from backend_nautilus.analysis.setup_lab import engine
from backend_nautilus.analysis.setup_lab.liquidations import CascadeThreshold
from backend_nautilus.analysis.setup_lab.source import MarketDay


def test_day_block_uses_actual_maker_fill_utc_day(monkeypatch):
    first = date(2026, 3, 2)
    second = first + timedelta(days=1)

    class Tape:
        funding = {}

        def day(self, day):
            candles = np.tile([60000., 60001., 59999., 60000., 2.], (1440, 1))
            if day == second:
                candles[0, 2] = 59987.5
            unknown = np.full(288, np.nan)
            return MarketDay(candles, np.full(1440, 120000.), unknown, unknown, 0)

        def liquidations(self, day):
            flows = np.zeros((1440, 2))
            if day == first:
                flows[1437, engine.LIQUIDATION_SIDES.index('SELL')] = 100000.
            return flows

    stamped = []
    original_record = engine.TradeStats.record

    def record(self, day, trade):
        stamped.append(day)
        return original_record(self, day, trade)

    monkeypatch.setattr(engine.TradeStats, 'record', record)
    selected = {'liquidation_cascade'}
    config = engine.Config((first, second), (second + timedelta(days=1),)*2,
                           selected, entry_model='maker', resamples=16)
    thresholds = replace(engine.fit_thresholds(()),
                         cascades={(5, 'SELL'): CascadeThreshold(100, (5000.,)*3)})
    engine._window(Tape(), config, config.design, tuple(engine.keys(selected)),
                   thresholds, lambda: None, engine._maker_config(config))
    assert stamped and set(stamped) == {1}, (len(stamped), set(stamped))
