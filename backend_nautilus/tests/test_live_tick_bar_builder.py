import pandas as pd

from backend_nautilus.data.catalog_helpers import BarCarry, bar_types_for, bars_from_df, canonical_sort_bars, make_instrument
from backend_nautilus.live.tick_bar_builder import TickBarBuilder


def test_incremental_bars_match_full_and_midbar_carry():
    instrument = make_instrument()
    types = bar_types_for(instrument)
    start = 1_728_000_000_000  # UTC day boundary
    rows = [
        (start + 1000, 50000.0, 0.1),
        (start + 2000, 50001.0, 0.2),
        (start + 301000, 49999.0, 0.3),
        (start + 901000, 50003.0, 0.4),
        (start + 14401000, 50002.0, 0.5),
        (start + 86399000, 50004.0, 0.6),
    ]
    end = start + 86400000
    frame = pd.DataFrame(rows, columns=['timestamp', 'price', 'quantity'])
    expected = canonical_sort_bars(bars_from_df(frame, instrument, carry=BarCarry(), window_end_ms=end))

    def run(split):
        builder = TickBarBuilder(instrument, types)
        result = []
        for i, (ts, price, qty) in enumerate(rows):
            result.extend(builder.on_tick(ts * 1000000, price, qty, False))
            if split and i == 0:
                builder = TickBarBuilder(instrument, types, carry=builder.carry())
        result.extend(builder.on_tick(end * 1000000, 50005.0, 0.1, False))
        return result

    assert run(False) == expected
    assert run(True) == expected
