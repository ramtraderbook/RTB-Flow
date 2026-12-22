"""Exact-minute 1m klines loader for targets, context and forward evaluation."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow.parquet as pq


MINUTES_PER_DAY = 1440
MINUTE_MS = 60_000
HOUR_MS = 3_600_000
FOUR_HOURS_MS = 4 * HOUR_MS
FOUR_HOUR_MINUTES = 240
DAY_MS = 86_400_000
_EPOCH = date(1970, 1, 1)
_REQUIRED_COLUMNS = ("open_time", "open", "high", "low", "close", "volume")


def _day_start_ms(day: str) -> int:
    return (date.fromisoformat(day) - _EPOCH).days * DAY_MS


def _iter_dates(date_from: str, date_to: str) -> list[str]:
    start = date.fromisoformat(date_from)
    end = date.fromisoformat(date_to)
    out: list[str] = []
    cur = start
    while cur <= end:
        out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


@dataclass(frozen=True)
class KlineCoverage:
    requested_days: int
    primary_files: int
    days_with_any_data: int
    complete_days: int
    valid_minutes: int
    missing_minutes: int
    extra_filled_minutes: int
    invalid_rows: int
    duplicate_slots: int


@dataclass
class MinuteGrid:
    window_from: str
    window_to: str
    days: tuple[str, ...]
    start_ms: int
    n_minutes: int
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    valid: np.ndarray
    coverage: KlineCoverage

    def target_bar_prices(
        self, end_ts: np.ndarray, tf_minutes: int
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Return (open, close, complete) for exact [end-tf, end) UTC bars."""
        n = int(end_ts.shape[0])
        open_out = np.full(n, np.nan, dtype=np.float64)
        close_out = np.full(n, np.nan, dtype=np.float64)
        complete = np.zeros(n, dtype=bool)
        if n == 0 or self.n_minutes == 0:
            return open_out, close_out, complete
        width_ms = tf_minutes * MINUTE_MS
        start_ms = end_ts - width_ms
        end_ms = end_ts
        grid_end = self.start_ms + self.n_minutes * MINUTE_MS
        start_idx = (start_ms - self.start_ms) // MINUTE_MS
        end_idx = (end_ms - self.start_ms) // MINUTE_MS
        in_range = (
            (start_ms >= self.start_ms)
            & (end_ms <= grid_end)
            & (start_ms % MINUTE_MS == 0)
            & (end_ms % MINUTE_MS == 0)
            & (start_idx >= 0)
            & (end_idx <= self.n_minutes)
        )
        cum_valid = np.empty(self.n_minutes + 1, dtype=np.int64)
        cum_valid[0] = 0
        np.cumsum(self.valid, out=cum_valid[1:])
        si = np.clip(start_idx, 0, self.n_minutes).astype(np.int64)
        ei = np.clip(end_idx, 0, self.n_minutes).astype(np.int64)
        first = np.clip(start_idx, 0, self.n_minutes - 1).astype(np.int64)
        last = np.clip(end_idx - 1, 0, self.n_minutes - 1).astype(np.int64)
        o = self.open[first]
        c = self.close[last]
        ok = (
            in_range
            & (ei - si == tf_minutes)
            & ((cum_valid[ei] - cum_valid[si]) == tf_minutes)
            & np.isfinite(o)
            & (o > 0)
            & np.isfinite(c)
            & (c > 0)
        )
        open_out = np.where(ok, o, open_out)
        close_out = np.where(ok, c, close_out)
        complete = ok
        return open_out, close_out, complete

    def completed_4h_vwap(
        self, target_ts: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray]:
        """Last completed UTC-aligned 4h VWAP from exact 1m bars.

        Formula: sum(((high+low+close)/3) * volume) / sum(volume) over the
        240 exact 1m bars in [floor(T/4h)-4h, floor(T/4h)); all minutes must
        be valid and total volume > 0, otherwise NaN/False.
        """
        n = int(target_ts.shape[0])
        vwap = np.full(n, np.nan, dtype=np.float64)
        complete = np.zeros(n, dtype=bool)
        if n == 0 or self.n_minutes == 0:
            return vwap, complete
        boundary = (target_ts // FOUR_HOURS_MS) * FOUR_HOURS_MS
        start_ms = boundary - FOUR_HOURS_MS
        end_ms = boundary
        grid_end = self.start_ms + self.n_minutes * MINUTE_MS
        start_idx = (start_ms - self.start_ms) // MINUTE_MS
        end_idx = (end_ms - self.start_ms) // MINUTE_MS
        in_range = (
            (start_ms >= self.start_ms)
            & (end_ms <= grid_end)
            & (start_ms % MINUTE_MS == 0)
            & (end_ms % MINUTE_MS == 0)
            & (start_idx >= 0)
            & (end_idx <= self.n_minutes)
        )
        cum_valid = np.empty(self.n_minutes + 1, dtype=np.int64)
        cum_valid[0] = 0
        np.cumsum(self.valid, out=cum_valid[1:])
        typical = np.where(
            self.valid, (self.high + self.low + self.close) / 3.0, 0.0
        )
        pv = np.where(self.valid, typical * self.volume, 0.0)
        vol = np.where(self.valid, self.volume, 0.0)
        cum_pv = np.empty(self.n_minutes + 1, dtype=np.float64)
        cum_pv[0] = 0.0
        np.cumsum(pv, out=cum_pv[1:])
        cum_vol = np.empty(self.n_minutes + 1, dtype=np.float64)
        cum_vol[0] = 0.0
        np.cumsum(vol, out=cum_vol[1:])
        si = np.clip(start_idx, 0, self.n_minutes).astype(np.int64)
        ei = np.clip(end_idx, 0, self.n_minutes).astype(np.int64)
        pv_sum = cum_pv[ei] - cum_pv[si]
        vol_sum = cum_vol[ei] - cum_vol[si]
        ok = (
            in_range
            & (ei - si == FOUR_HOUR_MINUTES)
            & ((cum_valid[ei] - cum_valid[si]) == FOUR_HOUR_MINUTES)
            & np.isfinite(vol_sum)
            & (vol_sum > 0)
            & np.isfinite(pv_sum)
        )
        with np.errstate(divide="ignore", invalid="ignore"):
            values = pv_sum / vol_sum
        values = np.where(ok & np.isfinite(values), values, np.nan)
        vwap = values
        complete = ok & np.isfinite(vwap)
        return vwap, complete


def _read_day_parquet(path: Path, day: str) -> tuple[np.ndarray, int, int, bool]:
    """Return (1440x5 day array, invalid_rows, duplicate_slots, file_exists)."""
    result = np.full((MINUTES_PER_DAY, 5), np.nan, dtype=np.float64)
    if not path.is_file():
        return result, 0, 0, False
    try:
        with pq.ParquetFile(path) as reader:
            names = set(reader.schema_arrow.names)
            if not set(_REQUIRED_COLUMNS).issubset(names):
                raise ValueError(
                    f"expected columns {', '.join(_REQUIRED_COLUMNS)} in {path}"
                )
            table = reader.read(columns=list(_REQUIRED_COLUMNS), use_threads=False)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"invalid klines parquet {path}: {exc}") from exc
    start = _day_start_ms(day)
    open_time = np.asarray(
        table["open_time"].to_numpy(zero_copy_only=False), dtype=np.float64
    )
    values = np.column_stack(
        [
            np.asarray(table[name].to_numpy(zero_copy_only=False), dtype=np.float64)
            for name in ("open", "high", "low", "close", "volume")
        ]
    )
    rows = int(open_time.shape[0])
    if rows == 0:
        return result, 0, 0, True
    delta = open_time - start
    with np.errstate(invalid="ignore", over="ignore"):
        slots = delta // MINUTE_MS
    grid_ok = (
        np.isfinite(open_time)
        & np.isfinite(delta)
        & (delta % MINUTE_MS == 0)
        & (slots >= 0)
        & (slots < MINUTES_PER_DAY)
        & np.all(np.isfinite(values), axis=1)
    )
    o = values[:, 0]
    h = values[:, 1]
    h_low = values[:, 2]
    c = values[:, 3]
    vol = values[:, 4]
    price_ok = (
        (o > 0)
        & (h > 0)
        & (h_low > 0)
        & (c > 0)
        & (vol >= 0)
        & (h >= np.maximum(o, c))
        & (h_low <= np.minimum(o, c))
        & (h >= h_low)
    )
    valid_grid = grid_ok.copy()
    valid_grid[grid_ok] = price_ok
    positions = slots[valid_grid].astype(np.int64)
    v = values[valid_grid]
    counts = np.bincount(positions, minlength=MINUTES_PER_DAY)
    duplicate_mask = counts[positions] > 1
    duplicate_slots = int(np.unique(positions[duplicate_mask]).shape[0])
    use = ~duplicate_mask
    if bool(use.any()):
        result[positions[use]] = v[use]
    invalid_rows = int(rows - int(use.sum()))
    return result, invalid_rows, duplicate_slots, True


def load_klines_window(
    date_from: str,
    date_to: str,
    *,
    data_dir: str | Path,
    extra_klines_dir: str | Path | None = None,
    symbol: str = "btcusdt",
    safety_check: Any = lambda: None,
) -> MinuteGrid:
    """Load dense UTC minute slots for [date_from, date_to] inclusive."""
    extra_root = Path(extra_klines_dir) if extra_klines_dir is not None else None
    if extra_root is not None and not extra_root.is_dir():
        raise ValueError(
            f"--extra-klines-dir is not an existing directory: {extra_root}"
        )
    days = tuple(_iter_dates(date_from, date_to))
    n_minutes = len(days) * MINUTES_PER_DAY
    fields = {
        name: np.full(n_minutes, np.nan, dtype=np.float64)
        for name in ("open", "high", "low", "close", "volume")
    }
    primary_root = Path(data_dir) / symbol.lower() / "klines_1m"
    primary_files = 0
    days_with_any = 0
    complete_days = 0
    valid_minutes = 0
    extra_filled = 0
    invalid_rows = 0
    duplicate_slots = 0
    for day_idx, day in enumerate(days):
        safety_check()
        primary_path = primary_root / f"{day}.parquet"
        day_arr, inv, dup, exists = _read_day_parquet(primary_path, day)
        invalid_rows += inv
        duplicate_slots += dup
        if exists:
            primary_files += 1
        missing = ~np.isfinite(day_arr[:, 0])
        if extra_root is not None and bool(missing.any()):
            extra_path = extra_root / f"{day}.parquet"
            if extra_path.is_file():
                extra_arr, inv_extra, dup_extra, _ = _read_day_parquet(extra_path, day)
                invalid_rows += inv_extra
                duplicate_slots += dup_extra
                use = missing & np.isfinite(extra_arr[:, 0])
                day_arr[use] = extra_arr[use]
                extra_filled += int(use.sum())
        valid_day = np.isfinite(day_arr[:, 0])
        count = int(valid_day.sum())
        if count > 0:
            days_with_any += 1
        if count == MINUTES_PER_DAY:
            complete_days += 1
        valid_minutes += count
        offset = day_idx * MINUTES_PER_DAY
        for col_idx, name in enumerate(("open", "high", "low", "close", "volume")):
            fields[name][offset : offset + MINUTES_PER_DAY] = day_arr[:, col_idx]
    total = n_minutes
    coverage = KlineCoverage(
        requested_days=len(days),
        primary_files=primary_files,
        days_with_any_data=days_with_any,
        complete_days=complete_days,
        valid_minutes=valid_minutes,
        missing_minutes=total - valid_minutes,
        extra_filled_minutes=extra_filled,
        invalid_rows=invalid_rows,
        duplicate_slots=duplicate_slots,
    )
    valid = np.isfinite(fields["open"]) & np.isfinite(fields["high"]) & np.isfinite(fields["low"]) & np.isfinite(fields["close"]) & np.isfinite(fields["volume"])
    return MinuteGrid(
        window_from=date_from,
        window_to=date_to,
        days=days,
        start_ms=_day_start_ms(date_from),
        n_minutes=n_minutes,
        open=fields["open"],
        high=fields["high"],
        low=fields["low"],
        close=fields["close"],
        volume=fields["volume"],
        valid=valid,
        coverage=coverage,
    )
