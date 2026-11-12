from collections import Counter

import pandas as pd
import pytest
from nautilus_trader.model.data import Bar
from nautilus_trader.persistence.catalog import ParquetDataCatalog

from backend_nautilus.data.catalog_helpers import bars_from_df, make_instrument, trade_ticks_from_df
from scripts.run_backtest_nautilus import _filter_catalog_day_boundary


@pytest.mark.parametrize("old_catalog", [False, True])
def test_persisted_catalog_midnight_closes_once(tmp_path, old_catalog):
    base = 1_767_225_600_000
    day = 86_400_000
    instrument = make_instrument()
    df = pd.DataFrame({"timestamp": [base + day - 1, base + day, base + day + 1],
                       "price": [68000.0, 68001.0, 68002.0],
                       "quantity": [1.0, 7.0, 2.0], "is_buyer_maker": [False] * 3})
    bars = bars_from_df(df, instrument)
    if old_catalog:
        bars = [Bar(bar_type=b.bar_type, open=b.open, high=b.high, low=b.low, close=b.close,
                    volume=b.volume, ts_event=b.ts_event, ts_init=b.ts_event) for b in bars]
    ticks = trade_ticks_from_df(df, instrument)
    catalog = ParquetDataCatalog(str(tmp_path / "catalog"))
    catalog.write_data(ticks)
    catalog.write_data(bars)
    delivered = []
    delivered_ticks = []
    for i in range(2):
        start = (base + i * day) * 1_000_000
        end = start + day * 1_000_000
        queried_bars = catalog.bars(instrument_ids=[instrument.id.value], start=start, end=end)
        queried_ticks = catalog.trade_ticks(instrument_ids=[instrument.id.value], start=start, end=end)
        delivered.extend(_filter_catalog_day_boundary(queried_bars, end, i == 1, use_init_timestamp=True))
        delivered_ticks.extend(_filter_catalog_day_boundary(queried_ticks, end, i == 1, keep_final_day_boundary=False))
    midnight = (base + day) * 1_000_000
    actual = Counter(str(b.bar_type) for b in delivered if b.ts_event == midnight)
    expected = Counter(str(b.bar_type) for b in bars if b.ts_event == midnight)
    assert len(expected) == 5
    assert actual == expected
    assert Counter((str(b.bar_type), int(b.ts_event)) for b in delivered) == Counter(
        (str(b.bar_type), int(b.ts_event)) for b in bars)
    assert Counter(int(t.ts_event) for t in delivered_ticks) == Counter(int(t.ts_event) for t in ticks)
