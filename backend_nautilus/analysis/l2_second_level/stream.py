"""Bounded streaming driver for the DOM-imbalance + rolling-flow study.

Uses only the recorded bucketed depth archive (``depth_snapshots``, 1 s grid)
and aggTrades, never raw L2. Feeds the real Replay actors
(``DepthSnapshotActor`` and ``AggressiveOrderTrackerActor``) through their
public callbacks and mirrors the ``on_change`` watched-key comparison.
"""
from __future__ import annotations

from array import array
from datetime import date, datetime, timezone
import math
from pathlib import Path
from typing import Any, Iterator

import numpy as np
import pyarrow.parquet as pq
from pyarrow import types as arrow_types

from backend_nautilus.analysis.l2_second_level.core import (
    AdmissionState, IMBALANCE_THRESHOLDS, LONG_SIDE, SHORT_SIDE, TriggerEvent,
    WATCHED_KEYS, trigger_matches, values_equal,
)

AGG_COLUMNS = ("timestamp", "price", "quantity", "is_buyer_maker")
TRADE_BATCH_ROWS = 65_536
DEPTH_BATCH_ROWS = 8192
DEPTH_GAP_MS = 1500
TRADE_GAP_MS = 5000
BUCKET_LEVELS = 20


def _parse_day(day: str) -> date:
    try:
        parsed = date.fromisoformat(day)
    except ValueError as exc:
        raise ValueError(f"invalid day {day!r}; expected YYYY-MM-DD") from exc
    if parsed.isoformat() != day:
        raise ValueError(f"invalid day {day!r}; expected YYYY-MM-DD")
    return parsed


def day_bounds_ms(day: str) -> tuple[int, int]:
    parsed = _parse_day(day)
    start = int(datetime(parsed.year, parsed.month, parsed.day,
                         tzinfo=timezone.utc).timestamp() * 1000)
    return start, start + 86_400_000


def iter_agg_trades(data_dir: Path, day: str) -> Iterator[tuple[int, float, float, bool]]:
    """Yield validated aggTrades sorted by timestamp from bounded parquet batches."""
    path = Path(data_dir) / "btcusdt" / "aggTrades" / f"{day}.parquet"
    if not path.is_file():
        raise ValueError(f"aggTrades file not found: {path}")
    day_start, day_end = day_bounds_ms(day)
    with pq.ParquetFile(path) as reader:
        schema = reader.schema_arrow
        if not set(AGG_COLUMNS).issubset(schema.names):
            raise ValueError(f"{path}: missing aggTrades columns")
        for name in ("price", "quantity"):
            kind = schema.field(name).type
            if not (arrow_types.is_integer(kind) or arrow_types.is_floating(kind)):
                raise ValueError(f"{path}: invalid numeric aggTrades column {name}")
        if not arrow_types.is_integer(schema.field("timestamp").type):
            raise ValueError(f"{path}: invalid aggTrades timestamp column")
        if not arrow_types.is_boolean(schema.field("is_buyer_maker").type):
            raise ValueError(f"{path}: invalid aggTrades maker column")
        previous_ts: int | None = None
        for batch in reader.iter_batches(
            columns=list(AGG_COLUMNS), batch_size=TRADE_BATCH_ROWS, use_threads=False,
        ):
            if batch.num_rows == 0:
                continue
            columns = {name: batch.column(batch.schema.get_field_index(name))
                       for name in AGG_COLUMNS}
            if any(column.null_count for column in columns.values()):
                raise ValueError(f"{path}: null aggTrades value")
            ts = np.asarray(columns["timestamp"].to_numpy(zero_copy_only=False),
                            dtype=np.int64)
            price = np.asarray(columns["price"].to_numpy(zero_copy_only=False),
                               dtype=np.float64)
            qty = np.asarray(columns["quantity"].to_numpy(zero_copy_only=False),
                             dtype=np.float64)
            maker = np.asarray(columns["is_buyer_maker"].to_numpy(zero_copy_only=False),
                               dtype=bool)
            if not bool(np.all(np.isfinite(price) & (price > 0)
                               & np.isfinite(qty) & (qty > 0))):
                raise ValueError(f"{path}: invalid aggTrades price/quantity")
            if len(ts) and (int(ts.min()) < day_start or int(ts.max()) >= day_end):
                raise ValueError(f"{path}: aggTrades timestamp outside UTC day")
            if len(ts) > 1 and bool(np.any(np.diff(ts) < 0)):
                raise ValueError(f"{path}: aggTrades timestamps not sorted")
            if previous_ts is not None and len(ts) and int(ts[0]) < previous_ts:
                raise ValueError(f"{path}: aggTrades batches not globally sorted")
            if len(ts):
                previous_ts = int(ts[-1])
            for ts_i, price_i, qty_i, maker_i in zip(
                ts.tolist(), price.tolist(), qty.tolist(), maker.tolist(),
            ):
                yield int(ts_i), float(price_i), float(qty_i), bool(maker_i)


def iter_depth_snapshots(data_dir: Path, day: str, instrument) -> Iterator[Any]:
    """Yield BucketedDepthSnapshot rows from depth_snapshots/YYYY-MM-DD.parquet."""
    from backend_nautilus.data.depth_data import BucketedDepthSnapshot

    path = Path(data_dir) / "btcusdt" / "depth_snapshots" / f"{day}.parquet"
    if not path.is_file():
        raise ValueError(f"depth_snapshots file not found: {path}")
    day_start, day_end = day_bounds_ms(day)
    bid_price_cols = [f"bid_price_{i}" for i in range(BUCKET_LEVELS)]
    bid_qty_cols = [f"bid_qty_{i}" for i in range(BUCKET_LEVELS)]
    ask_price_cols = [f"ask_price_{i}" for i in range(BUCKET_LEVELS)]
    ask_qty_cols = [f"ask_qty_{i}" for i in range(BUCKET_LEVELS)]
    columns = ["timestamp", "mark_price", *bid_price_cols, *bid_qty_cols,
               *ask_price_cols, *ask_qty_cols]
    with pq.ParquetFile(path) as reader:
        names = set(reader.schema_arrow.names)
        missing = set(columns) - names
        if missing:
            raise ValueError(f"{path}: missing depth columns {sorted(missing)}")
        previous_ts: int | None = None
        for batch in reader.iter_batches(
            columns=columns, batch_size=DEPTH_BATCH_ROWS, use_threads=False,
        ):
            if batch.num_rows == 0:
                continue
            if any(batch.column(batch.schema.get_field_index(name)).null_count
                   for name in ("timestamp", "mark_price")):
                raise ValueError(f"{path}: null depth timestamp/mark_price")
            ts = np.asarray(
                batch.column(batch.schema.get_field_index("timestamp")).to_numpy(
                    zero_copy_only=False),
                dtype=np.int64,
            )
            mark = np.asarray(
                batch.column(batch.schema.get_field_index("mark_price")).to_numpy(
                    zero_copy_only=False),
                dtype=np.float64,
            )
            if not bool(np.all(np.isfinite(mark) & (mark > 0))):
                raise ValueError(f"{path}: invalid mark_price")
            if len(ts) and (int(ts.min()) < day_start or int(ts.max()) >= day_end):
                raise ValueError(f"{path}: depth timestamp outside UTC day")
            if len(ts) > 1 and bool(np.any(np.diff(ts) < 0)):
                raise ValueError(f"{path}: depth timestamps not sorted")
            if previous_ts is not None and len(ts) and int(ts[0]) < previous_ts:
                raise ValueError(f"{path}: depth batches not globally sorted")
            if len(ts):
                previous_ts = int(ts[-1])
            price_arrays = {
                name: np.asarray(
                    batch.column(batch.schema.get_field_index(name)).to_numpy(
                        zero_copy_only=False),
                    dtype=np.float64,
                )
                for name in (*bid_price_cols, *ask_price_cols)
            }
            qty_arrays = {
                name: np.asarray(
                    batch.column(batch.schema.get_field_index(name)).to_numpy(
                        zero_copy_only=False),
                    dtype=np.float64,
                )
                for name in (*bid_qty_cols, *ask_qty_cols)
            }
            for row in range(batch.num_rows):
                bid_prices: list[float] = []
                bid_qtys: list[float] = []
                ask_prices: list[float] = []
                ask_qtys: list[float] = []
                for j in range(BUCKET_LEVELS):
                    bp = float(price_arrays[bid_price_cols[j]][row])
                    bq = float(qty_arrays[bid_qty_cols[j]][row])
                    if bp > 0 and bq > 0:
                        bid_prices.append(bp)
                        bid_qtys.append(bq)
                    ap = float(price_arrays[ask_price_cols[j]][row])
                    aq = float(qty_arrays[ask_qty_cols[j]][row])
                    if ap > 0 and aq > 0:
                        ask_prices.append(ap)
                        ask_qtys.append(aq)
                ts_ns = int(ts[row]) * 1_000_000
                yield BucketedDepthSnapshot(
                    instrument_id=instrument.id,
                    bid_prices=bid_prices,
                    bid_qtys=bid_qtys,
                    ask_prices=ask_prices,
                    ask_qtys=ask_qtys,
                    mark_price=float(mark[row]),
                    ts_event=ts_ns,
                    ts_init=ts_ns,
                )


def stream_day(
    data_dir: Path,
    day: str,
    *,
    max_minutes: int | None = None,
    safety_check=lambda: None,
) -> dict[str, Any]:
    """Stream one UTC day through the real DOM and aggressive actors."""
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.identifiers import TradeId

    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.indicators.depth.depth_actor import DepthSnapshotActor
    from backend_nautilus.indicators.orderflow.aggressive_actor import (
        AggressiveOrderTrackerActor,
    )
    from backend_nautilus.registry.adapter import RegistryAdapter

    data_dir = Path(data_dir)
    day_start_ms, day_end_ms = day_bounds_ms(day)
    if max_minutes is not None:
        if type(max_minutes) is not int or max_minutes <= 0:
            raise ValueError("max_minutes must be a positive integer")
        cutoff_ms = day_start_ms + min(max_minutes, 1440) * 60_000
    else:
        cutoff_ms = None

    instrument = make_instrument()
    registry = RegistryAdapter()
    depth_actor = DepthSnapshotActor(registry=registry, instrument_id=instrument.id)
    aggressive_actor = AggressiveOrderTrackerActor(registry=registry)

    snapshots = iter_depth_snapshots(data_dir, day, instrument)
    trades = iter_agg_trades(data_dir, day)

    trade_ts = array("q")
    trade_prices = array("d")
    gap_intervals: list[tuple[int, int]] = []
    admission = AdmissionState()
    raw_hits = {
        (side, threshold): 0
        for side in (LONG_SIDE, SHORT_SIDE) for threshold in IMBALANCE_THRESHOLDS
    }
    admitted_lists: dict[tuple[str, float], list[TriggerEvent]] = {
        (side, threshold): []
        for side in (LONG_SIDE, SHORT_SIDE) for threshold in IMBALANCE_THRESHOLDS
    }
    previous_values: tuple[Any, ...] | None = None
    last_trade_price: float | None = None
    depth_rows = 0
    trade_rows = 0
    counter = 0
    previous_depth_ts: int | None = None
    previous_trade_ts: int | None = None
    agg_last_publish_ms = -250
    depth_last_publish_s = float("-inf")

    def evaluate(now_ms: int, price: float | None) -> None:
        nonlocal previous_values
        current = tuple(registry.get(key) for key in WATCHED_KEYS)
        changed = previous_values is None or any(
            not values_equal(old, new)
            for old, new in zip(previous_values, current)
        )
        if not changed:
            return
        if price is None:
            return  # pending until first trade; do not remember the comparison
        values = dict(zip(WATCHED_KEYS, current))
        for side in (LONG_SIDE, SHORT_SIDE):
            for threshold in IMBALANCE_THRESHOLDS:
                if trigger_matches(side, values, threshold):
                    key = (side, float(threshold))
                    raw_hits[key] += 1
                    event = TriggerEvent(
                        int(now_ms), side, float(price), "change", float(threshold),
                    )
                    if admission.admit(event):
                        admitted_lists[key].append(event)
        previous_values = current

    def tick_limit() -> None:
        nonlocal counter
        counter += 1
        if counter % 256 == 0:
            safety_check()

    next_trade = next(trades, None)
    next_snapshot = next(snapshots, None)
    safety_check()
    while next_trade is not None or next_snapshot is not None:
        trade_ts_ms = next_trade[0] if next_trade is not None else None
        snap_ts_ms = (
            int(next_snapshot.ts_event // 1_000_000)
            if next_snapshot is not None else None
        )
        if cutoff_ms is not None:
            if trade_ts_ms is not None and trade_ts_ms > cutoff_ms:
                next_trade = None
                trade_ts_ms = None
            if snap_ts_ms is not None and snap_ts_ms > cutoff_ms:
                next_snapshot = None
                snap_ts_ms = None
            if trade_ts_ms is None and snap_ts_ms is None:
                break
        take_trade = (
            trade_ts_ms is not None
            and (snap_ts_ms is None or trade_ts_ms <= snap_ts_ms)
        )
        if take_trade:
            ts_ms, price, qty, buyer_maker = next_trade
            if previous_trade_ts is not None and ts_ms - previous_trade_ts > TRADE_GAP_MS:
                gap_intervals.append((previous_trade_ts, ts_ms))
            previous_trade_ts = ts_ms
            ts_ns = int(ts_ms) * 1_000_000
            tick = TradeTick(
                instrument_id=instrument.id,
                price=instrument.make_price(price),
                size=instrument.make_qty(qty),
                aggressor_side=(
                    AggressorSide.SELLER if buyer_maker else AggressorSide.BUYER
                ),
                trade_id=TradeId(f"L2S-{ts_ms}-{trade_rows}"),
                ts_event=ts_ns,
                ts_init=ts_ns,
            )
            publishes = ts_ms - agg_last_publish_ms >= 250
            if publishes:
                agg_last_publish_ms = int(ts_ms)
            aggressive_actor.on_trade_tick(tick)
            trade_ts.append(int(ts_ms))
            trade_prices.append(float(price))
            trade_rows += 1
            last_trade_price = float(price)
            if publishes:
                evaluate(int(ts_ms), last_trade_price)
            next_trade = next(trades, None)
        else:
            snapshot = next_snapshot
            ts_ms = int(snapshot.ts_event // 1_000_000)
            if previous_depth_ts is not None and ts_ms - previous_depth_ts > DEPTH_GAP_MS:
                gap_intervals.append((previous_depth_ts, ts_ms))
            previous_depth_ts = ts_ms
            publishes = snapshot.ts_event / 1e9 - depth_last_publish_s >= 0.5
            if publishes:
                depth_last_publish_s = snapshot.ts_event / 1e9
            depth_actor.on_data(snapshot)
            depth_rows += 1
            if publishes:
                evaluate(ts_ms, last_trade_price)
            next_snapshot = next(snapshots, None)
        tick_limit()

    trade_ts_np = np.asarray(trade_ts, dtype=np.int64)
    trade_prices_np = np.asarray(trade_prices, dtype=np.float64)
    gap_np = (
        np.asarray(gap_intervals, dtype=np.int64)
        if gap_intervals else np.empty((0, 2), dtype=np.int64)
    )
    return {
        "day": day,
        "day_start_ms": day_start_ms,
        "day_end_ms": day_end_ms,
        "admitted_by_key": admitted_lists,
        "raw_trigger_hits": {
            f"{side}|{threshold:g}": int(count)
            for (side, threshold), count in raw_hits.items()
        },
        "admitted_counts": {
            f"{side}|{threshold:g}": len(events)
            for (side, threshold), events in admitted_lists.items()
        },
        "trade_ts_ms": trade_ts_np,
        "trade_prices": trade_prices_np,
        "gap_intervals": gap_np,
        "depth_rows": depth_rows,
        "trade_rows": trade_rows,
        "cutoff_ms": cutoff_ms,
    }


__all__ = [
    "day_bounds_ms", "iter_agg_trades", "iter_depth_snapshots", "stream_day",
]
