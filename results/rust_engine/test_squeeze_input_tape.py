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


def make_squeeze_tape(data_dir, instrument):
    """Return sorted Nautilus feeds and write synthetic daily OI under data_dir.

    Pass ticks and bars separately to engine.add_data; pass depths with
    ClientId('BINANCE'), as in the real BacktestEngine reference test.
    """
    start = 1785542400000000000  # 2026-08-01 00:00 UTC
    step = 300 * 10**9
    end = start + 1200 * step
    ticks = []
    for i in range(1200):
        # A substantial historical seller cluster, followed by recovery.
        sell_price = 67000 if i == 1150 else 68000 + (i % 3)
        for j, (price, qty, side) in enumerate(((sell_price, 1, AggressorSide.SELLER), (68010 + i % 3, 2, AggressorSide.BUYER))):
            ts = start + i * step + (j + 1) * 10**9
            ticks.append(TradeTick(instrument.id, instrument.make_price(price), instrument.make_qty(qty), side, TradeId(str(2 * i + j)), ts, ts))
    bars = []
    for spec, count in [('5-MINUTE', 1), ('15-MINUTE', 3), ('1-HOUR', 12), ('4-HOUR', 48)]:
        bar_type = BarType.from_str(f'{instrument.id}-{spec}-LAST-EXTERNAL')
        for i in range(0, 1200, count):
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
    oi_dir = data_dir / str(instrument.id.symbol).lower() / 'oi_history'
    oi_dir.mkdir(parents=True, exist_ok=True)
    for day, samples in rows.items():
        pd.DataFrame(samples).to_parquet(oi_dir / f'{day}.parquet', index=False)
    ts = end - 10**9
    depth = BucketedDepthSnapshot(instrument_id=instrument.id, bid_prices=[67900.0], bid_qtys=[4.0], ask_prices=[68100.0], ask_qtys=[1.0], mark_price=68000.0, ts_event=ts, ts_init=ts)
    return {'start_ns': start, 'end_ns': end, 'ticks': ticks, 'bars': bars, 'depths': [CustomData(DataType(BucketedDepthSnapshot), depth)]}


def test_squeeze_tape_inputs(tmp_path):
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.0002)
    tape = make_squeeze_tape(tmp_path, instrument)
    ticks, bars, depths = tape['ticks'], tape['bars'], tape['depths']
    start, end = tape['start_ns'], tape['end_ns']
    assert end - start == 25 * 4 * 3600 * 10**9
    assert len(ticks) == 2400
    assert all(start <= t.ts_event < end for t in ticks)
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
    lookup = OILookup(tmp_path, str(instrument.id.symbol))
    readings = [lookup.get((end // 10**6) - i * 3600000) for i in (4, 3, 2, 1, 0)]
    assert all(v is not None for v in readings)
    assert all(a > b for a, b in zip(readings, readings[1:]))
    depth = depths[-1].data
    bid, ask = sum(depth.bid_qtys), sum(depth.ask_qtys)
    assert 100 * (bid - ask) / (bid + ask) >= 15
