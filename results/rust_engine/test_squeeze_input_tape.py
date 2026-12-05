"""Deterministic synthetic input only; this does not assert signal parity."""
from collections import defaultdict
from datetime import datetime, timezone

import pandas as pd
import pytest
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.data import Bar, BarType, CustomData, DataType, TradeTick
from nautilus_trader.model.identifiers import TradeId
from backend_nautilus.data.depth_data import BucketedDepthSnapshot
from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.data.oi_lookup import OILookup


def make_squeeze_tape(data_dir, instrument, *, decision_variant=False, depth_quantities=(4.0, 1.0)):
    """Return sorted Nautilus feeds and write synthetic daily OI under data_dir.

    Pass ticks and bars separately to engine.add_data; pass depths with
    ClientId('BINANCE'), as in the real BacktestEngine reference test.
    """
    start = 1785542400000000000  # 2026-08-01 00:00 UTC
    step = 300 * 10**9
    end = start + 1200 * step
    ticks = []
    for i in range(1200):
        # One complete 4h period in a single $50 bin retains its seller volume.
        if 1056 <= i < 1104:
            sell_price, buy_price = 67000, 67010
        elif i < 1104:
            sell_price, buy_price = 68000, 68100
        else:
            sell_price, buy_price = 68000, 68010
        if decision_variant and start + (i + 1) * step == 1785888300000 * 10**6:
            sell_price, buy_price = buy_price - 12, sell_price - 12
        for j, (price, qty, side) in enumerate(((sell_price, 1, AggressorSide.SELLER), (buy_price, 2, AggressorSide.BUYER))):
            ts = start + i * step + (j + 1) * 10**9
            ticks.append(TradeTick(instrument.id, instrument.make_price(price), instrument.make_qty(qty), side, TradeId(str(2 * i + j)), ts, ts))
    bars = []
    for spec, count in [('5-MINUTE', 1), ('15-MINUTE', 3), ('1-HOUR', 12), ('4-HOUR', 48), ('1-DAY', 288)]:
        bar_type = BarType.from_str(f'{instrument.id}-{spec}-LAST-EXTERNAL')
        for i in range(0, 1200 - count + 1, count):
            group = ticks[i * 2:(i + count) * 2]
            prices = [float(t.price) for t in group]
            ts = start + (i + count) * step
            bars.append(Bar(bar_type, instrument.make_price(prices[0]), instrument.make_price(max(prices)), instrument.make_price(min(prices)), instrument.make_price(prices[-1]), instrument.make_qty(sum(float(t.size) for t in group)), ts, ts))
    bars.sort(key=lambda b: b.ts_event)  # stable: 5m, 15m, 1h, 4h at ties
    rows = defaultdict(list)
    for i in range(1201):
        ts_ms = (start + i * step) // 10**6
        day = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime('%Y-%m-%d')
        rows[day].append({'timestamp': ts_ms, 'sum_open_interest': 100000.0 - i})
    oi_dir = data_dir / 'btcusdt' / 'oi_history'
    oi_dir.mkdir(parents=True, exist_ok=True)
    for day, samples in rows.items():
        pd.DataFrame(samples).to_parquet(oi_dir / f'{day}.parquet', index=False)
    ts = 1785888300000 * 10**6 - 10**9 if decision_variant else end - 601 * 10**9
    depth = BucketedDepthSnapshot(instrument_id=instrument.id, bid_prices=[67900.0], bid_qtys=[depth_quantities[0]], ask_prices=[68100.0], ask_qtys=[depth_quantities[1]], mark_price=68000.0, ts_event=ts, ts_init=ts)
    return {'start_ns': start, 'end_ns': end, 'ticks': ticks, 'bars': bars, 'depths': [CustomData(DataType(BucketedDepthSnapshot), depth)]}


def test_squeeze_tape_inputs(tmp_path):
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.0002)
    tape = make_squeeze_tape(tmp_path, instrument)
    ticks, bars, depths = tape['ticks'], tape['bars'], tape['depths']
    start, end = tape['start_ns'], tape['end_ns']
    assert end - start == 25 * 4 * 3600 * 10**9
    assert len(ticks) == 2400
    assert all(start <= t.ts_event < end for t in ticks)
    assert all(b.ts_event <= end for b in bars)
    low_window = ticks[1056 * 2:1104 * 2]
    assert {int(float(t.price) // 50) for t in low_window} == {1340}
    assert sum(float(t.size) for t in low_window if t.aggressor_side == AggressorSide.SELLER) == 48
    assert float(ticks[1104 * 2].price) > 67000 * 1.006
    assert all(float(t.price) >= 68000 for t in ticks[1104 * 2:1200 * 2])
    assert any(b.ts_event == start + 1153 * 300 * 10**9 and str(b.bar_type).endswith('-5-MINUTE-LAST-EXTERNAL') for b in bars)
    assert sum(float(t.size) for t in ticks if t.aggressor_side == AggressorSide.BUYER) > sum(float(t.size) for t in ticks if t.aggressor_side == AggressorSide.SELLER)
    assert min(float(t.price) for t in ticks if t.aggressor_side == AggressorSide.SELLER) < float(ticks[-1].price) * (1 - 0.006)
    for spec, minutes, expected in [('5-MINUTE', 5, 1200), ('15-MINUTE', 15, 400), ('1-HOUR', 60, 100), ('4-HOUR', 240, 25)]:
        selected = [b for b in bars if str(b.bar_type).endswith(f'-{spec}-LAST-EXTERNAL')]
        assert len(selected) == expected
        grouped = defaultdict(list)
        duration = minutes * 60 * 10**9
        for t in ticks:
            grouped[(t.ts_event - start) // duration].append(t)
        for i, bar in enumerate(selected):
            group = grouped[i]
            prices = [float(t.price) for t in group]
            assert bar.ts_event == start + (i + 1) * duration
            assert [float(bar.open), float(bar.high), float(bar.low), float(bar.close)] == [prices[0], max(prices), min(prices), prices[-1]]
            assert float(bar.volume) == pytest.approx(sum(float(t.size) for t in group))
    hourly = [b for b in bars if str(b.bar_type).endswith('-1-HOUR-LAST-EXTERNAL')]
    assert max(float(b.high) for b in hourly[-4:]) - min(float(b.low) for b in hourly[-4:]) < 50
    ranges = [float(b.high) - float(b.low) for b in hourly]
    assert all(r < 0.5 * (sum(ranges[:-3]) / len(ranges[:-3])) for r in ranges[-3:])
    lookup = OILookup(tmp_path, 'btcusdt')
    readings = [lookup.get((end // 10**6) - i * 3600000) for i in (4, 3, 2, 1, 0)]
    assert all(v is not None for v in readings)
    assert all(a > b for a, b in zip(readings, readings[1:]))
    depth = depths[-1].data
    assert start + 1152 * 300 * 10**9 < depth.ts_event < end - 300 * 10**9
    bid, ask = sum(depth.bid_qtys), sum(depth.ask_qtys)
    assert 100 * (bid - ask) / (bid + ask) >= 15
