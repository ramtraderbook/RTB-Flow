"""Compact columnar bar storage, conversion and condition helpers.

The streamed cache path keeps only per-bar timestamp/OHLC plus scalar numeric,
boolean and string values. Container values and excluded families are dropped
immediately, and each raw cache day is released before the next day loads.
"""
from __future__ import annotations

import math
import numbers
from collections import Counter
from collections.abc import Sequence
from typing import Any

import numpy as np

from backend_nautilus.analysis.edge_scan.conditions import (
    DEFAULT_QUANTILES,
    EXCLUDED_PREFIXES,
    _is_container,
    _is_finite_numeric,
    _is_present,
    _value_sort_key,
    condition_sort_key,
)
from backend_nautilus.analysis.edge_scan.models import Bar, ColumnarBars, Condition


def finite_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def extract_ohlc(values: dict[str, Any]) -> tuple[float | None, float | None, float | None]:
    close = finite_float(values.get("ohlcv_5m_close"))
    high = finite_float(values.get("ohlcv_5m_high"))
    low = finite_float(values.get("ohlcv_5m_low"))
    current = values.get("ohlcv_5m_current")
    if isinstance(current, dict):
        if close is None:
            close = finite_float(current.get("close"))
        if high is None:
            high = finite_float(current.get("high"))
        if low is None:
            low = finite_float(current.get("low"))
    return close, high, low


def _float_array(values: Sequence[float | None]) -> np.ndarray:
    return np.array([np.nan if v is None else float(v) for v in values], dtype=np.float64)


def _missing_array(kind: str, n: int) -> np.ndarray:
    if kind == "numeric":
        return np.full(n, np.nan, dtype=np.float64)
    if kind == "boolean":
        return np.full(n, -1, dtype=np.int8)
    return np.full(n, -1, dtype=np.int32)


def _classify_values(values: Sequence[Any]) -> str | None:
    present = [v for v in values if _is_present(v)]
    if not present:
        return None
    if any(_is_container(v) for v in present):
        return None
    if all(isinstance(v, bool) for v in present):
        return "boolean"
    if all(isinstance(v, str) for v in present):
        return "categorical"
    if all(_is_finite_numeric(v) for v in present):
        return "numeric"
    return None


def columnar_from_bars(
    bars: Sequence[Bar],
    *,
    design_from: str | None = None,
    design_to: str | None = None,
) -> ColumnarBars:
    """Convert in-memory ``Bar`` objects to the compact columnar form.

    Key kinds are decided from the design window only (when provided), matching
    ``build_conditions``: a key that is numeric in design stays numeric even if
    a holdout value is a container (that value is treated as missing).
    """
    ordered = sorted(bars, key=lambda b: b.timestamp_ms)
    n = len(ordered)
    timestamps = np.array([b.timestamp_ms for b in ordered], dtype=np.int64)
    if n > 1 and np.any(np.diff(timestamps) == 0):
        raise ValueError("duplicate bar timestamp")
    day_names = tuple(sorted({b.day for b in ordered}))
    day_index = {day: i for i, day in enumerate(day_names)}
    day_codes = np.array([day_index[b.day] for b in ordered], dtype=np.int32)
    close = _float_array([b.close for b in ordered])
    high = _float_array([b.high for b in ordered])
    low = _float_array([b.low for b in ordered])

    if design_from is None or design_to is None:
        design_mask = np.ones(n, dtype=bool)
    else:
        design_mask = np.array(
            [design_from <= b.day <= design_to for b in ordered], dtype=bool
        )

    keys: set[str] = set()
    for bar in ordered:
        keys.update(bar.values.keys())

    numeric: dict[str, np.ndarray] = {}
    boolean: dict[str, np.ndarray] = {}
    categorical: dict[str, tuple[np.ndarray, tuple[str, ...]]] = {}
    key_kinds: dict[str, str] = {}

    for key in sorted(keys):
        if key.startswith(EXCLUDED_PREFIXES):
            continue
        design_values = [
            ordered[i].values.get(key)
            for i in np.flatnonzero(design_mask).tolist()
        ]
        if any(_is_container(v) for v in design_values):
            continue
        kind = _classify_values(design_values)
        if kind is None:
            continue
        key_kinds[key] = kind
        if kind == "numeric":
            arr = np.full(n, np.nan, dtype=np.float64)
            for i, bar in enumerate(ordered):
                v = bar.values.get(key)
                if _is_finite_numeric(v):
                    arr[i] = float(v)
            numeric[key] = arr
        elif kind == "boolean":
            arr = np.full(n, -1, dtype=np.int8)
            for i, bar in enumerate(ordered):
                v = bar.values.get(key)
                if isinstance(v, bool):
                    arr[i] = 1 if v else 0
            boolean[key] = arr
        else:
            design_categories = tuple(
                sorted(
                    {v for v in design_values if isinstance(v, str)},
                    key=_value_sort_key,
                )
            )
            code_by_value = {v: i for i, v in enumerate(design_categories)}
            arr = np.full(n, -1, dtype=np.int32)
            for i, bar in enumerate(ordered):
                v = bar.values.get(key)
                if isinstance(v, str):
                    arr[i] = code_by_value.get(v, -1)
            categorical[key] = (arr, design_categories)

    return ColumnarBars(
        timestamps=timestamps,
        day_codes=day_codes,
        day_names=day_names,
        close=close,
        high=high,
        low=low,
        numeric=numeric,
        boolean=boolean,
        categorical=categorical,
        key_kinds=key_kinds,
    )


def window_indices(
    columns: ColumnarBars, window_from: str, window_to: str
) -> np.ndarray:
    day_names = columns.day_names
    code_from = None
    code_to = None
    for i, day in enumerate(day_names):
        if day >= window_from and code_from is None:
            code_from = i
        if day <= window_to:
            code_to = i
    if code_from is None or code_to is None or code_from > code_to:
        return np.empty(0, dtype=np.int64)
    return np.flatnonzero(
        (columns.day_codes >= code_from) & (columns.day_codes <= code_to)
    ).astype(np.int64)


def build_conditions_from_columns(
    columns: ColumnarBars,
    *,
    design_from: str,
    design_to: str,
    min_n: int,
    safety_check=lambda: None,
) -> list[Condition]:
    """Build design-window conditions from compact columns."""
    if min_n < 1:
        raise ValueError(f"build_conditions: min_n must be >= 1, got {min_n}")
    design_idx = window_indices(columns, design_from, design_to)
    total = int(design_idx.shape[0])
    if total == 0:
        return []
    conditions: list[Condition] = []
    for key in sorted(columns.key_kinds):
        safety_check()
        if key.startswith(EXCLUDED_PREFIXES):
            continue
        kind = columns.key_kinds[key]
        if kind == "numeric":
            arr = columns.numeric[key][design_idx].astype(np.float64, copy=False)
            present = arr[np.isfinite(arr)]
            missing = total - int(present.shape[0])
            if present.shape[0] == 0 or missing / total > 0.5:
                continue
            if float(np.min(present)) == float(np.max(present)):
                continue
            seen: set[tuple[str, float]] = set()
            for q in DEFAULT_QUANTILES:
                threshold = float(np.quantile(present, q))
                op = "<=" if q <= 0.5 else ">="
                marker = (op, threshold)
                if marker in seen:
                    continue
                seen.add(marker)
                conditions.append(
                    Condition(key=key, kind="numeric", op=op, threshold=threshold)
                )
        elif kind == "boolean":
            codes = columns.boolean[key][design_idx]
            present = codes[codes >= 0]
            missing = total - int(present.shape[0])
            if present.shape[0] == 0 or missing / total > 0.5:
                continue
            counts = Counter(int(v) for v in present)
            for value in (False, True):
                code = 1 if value else 0
                if counts.get(code, 0) >= min_n:
                    conditions.append(
                        Condition(key=key, kind="boolean", op="==", threshold=value)
                    )
        else:
            codes, categories = columns.categorical[key]
            design_codes = codes[design_idx]
            present = design_codes[design_codes >= 0]
            missing = total - int(present.shape[0])
            if present.shape[0] == 0 or missing / total > 0.5:
                continue
            counts = Counter(int(v) for v in present)
            for idx, value in sorted(
                enumerate(categories), key=lambda item: _value_sort_key(item[1])
            ):
                if counts.get(idx, 0) >= min_n:
                    conditions.append(
                        Condition(key=key, kind="categorical", op="==", threshold=value)
                    )
    conditions.sort(key=condition_sort_key)
    return conditions


def condition_mask(columns: ColumnarBars, condition: Condition) -> np.ndarray:
    """Vectorized condition evaluation over all bars."""
    n = len(columns)
    key = condition.key
    if condition.kind == "numeric":
        arr = columns.numeric.get(key)
        if arr is None:
            return np.zeros(n, dtype=bool)
        # NumPy may round a Python scalar to the array dtype for comparisons.
        arr = arr.astype(np.float64, copy=False)
        finite = np.isfinite(arr)
        if condition.op == "<=":
            return finite & (arr <= float(condition.threshold))
        if condition.op == ">=":
            return finite & (arr >= float(condition.threshold))
        raise ValueError(f"unsupported numeric operator: {condition.op!r}")
    if condition.kind == "boolean":
        arr = columns.boolean.get(key)
        if arr is None or not isinstance(condition.threshold, bool):
            return np.zeros(n, dtype=bool)
        return arr == (1 if condition.threshold else 0)
    if condition.op != "==":
        raise ValueError(f"unsupported categorical operator: {condition.op!r}")
    entry = columns.categorical.get(key)
    if entry is None:
        return np.zeros(n, dtype=bool)
    codes, categories = entry
    threshold = condition.threshold
    if not isinstance(threshold, str):
        return np.zeros(n, dtype=bool)
    try:
        idx = categories.index(threshold)
    except ValueError:
        return np.zeros(n, dtype=bool)
    return codes == idx


def merge_columnar(design: ColumnarBars, holdout: ColumnarBars, *, safety_check=lambda: None) -> ColumnarBars:
    """Merge two columnar sets and sort all rows chronologically."""
    if len(holdout) == 0:
        return design
    if len(design) == 0:
        return holdout
    day_names = tuple(sorted(set(design.day_names) | set(holdout.day_names)))
    day_index = {day: i for i, day in enumerate(day_names)}
    design_day_map = np.array([day_index[d] for d in design.day_names], dtype=np.int32)
    holdout_day_map = np.array([day_index[d] for d in holdout.day_names], dtype=np.int32)

    timestamps = np.concatenate((design.timestamps, holdout.timestamps))
    day_codes = np.concatenate(
        (design_day_map[design.day_codes], holdout_day_map[holdout.day_codes])
    )
    close = np.concatenate((design.close, holdout.close))
    high = np.concatenate((design.high, holdout.high))
    low = np.concatenate((design.low, holdout.low))

    numeric: dict[str, np.ndarray] = {}
    boolean: dict[str, np.ndarray] = {}
    categorical: dict[str, tuple[np.ndarray, tuple[str, ...]]] = {}
    key_kinds = dict(design.key_kinds)
    for key, kind in design.key_kinds.items():
        safety_check()
        if kind == "numeric":
            left = design.numeric[key]
            right = holdout.numeric.get(key)
            if right is None:
                right = np.full(len(holdout), np.nan, dtype=left.dtype)
            numeric[key] = np.concatenate((left, right))
        elif kind == "boolean":
            left = design.boolean[key]
            right = holdout.boolean.get(key)
            if right is None:
                right = _missing_array("boolean", len(holdout))
            boolean[key] = np.concatenate((left, right))
        else:
            left, categories = design.categorical[key]
            right_entry = holdout.categorical.get(key)
            right = right_entry[0] if right_entry is not None else _missing_array("categorical", len(holdout))
            categorical[key] = (np.concatenate((left, right)), categories)

    order = np.argsort(timestamps, kind="stable")
    timestamps = timestamps[order]
    day_codes = day_codes[order]
    close = close[order]
    high = high[order]
    low = low[order]
    for key in numeric:
        safety_check()
        numeric[key] = numeric[key][order]
    for key in list(boolean):
        boolean[key] = boolean[key][order]
    for key in list(categorical):
        codes, categories = categorical[key]
        categorical[key] = (codes[order], categories)

    return ColumnarBars(
        timestamps=timestamps,
        day_codes=day_codes,
        day_names=day_names,
        close=close,
        high=high,
        low=low,
        numeric=numeric,
        boolean=boolean,
        categorical=categorical,
        key_kinds=key_kinds,
    )


class CompactBuilder:
    """Accumulate compact per-day columns and release raw days as they arrive."""

    def __init__(
        self,
        *,
        discover: bool,
        known_kinds: dict[str, str] | None = None,
        category_maps: dict[str, dict[str, int]] | None = None,
        allow_new_categories: bool = True,
    ) -> None:
        self.discover = discover
        self.known_kinds: dict[str, str] = dict(known_kinds or {})
        self.category_maps: dict[str, dict[str, int]] = {
            k: dict(v) for k, v in (category_maps or {}).items()
        }
        self.allow_new_categories = allow_new_categories
        self._categories: dict[str, list[str]] = {
            k: list(sorted(m, key=lambda v: m[v])) for k, m in self.category_maps.items()
        }
        self._key_days: dict[str, dict[int, np.ndarray]] = {}
        self._records: list[tuple[str, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []
        self._dropped: set[str] = set()

    def _drop_key(self, key: str) -> None:
        self._dropped.add(key)
        self.known_kinds.pop(key, None)
        self._key_days.pop(key, None)
        self.category_maps.pop(key, None)
        self._categories.pop(key, None)

    def add_day(self, day: str, snapshots: Sequence[Any], *, safety_check=lambda: None) -> None:
        n = len(snapshots)
        if n == 0:
            return
        timestamps = np.array([int(s.timestamp_ms) for s in snapshots], dtype=np.int64)
        ohlc = [extract_ohlc(s.values or {}) for s in snapshots]
        close = _float_array([v[0] for v in ohlc])
        high = _float_array([v[1] for v in ohlc])
        low = _float_array([v[2] for v in ohlc])

        if self.discover:
            keys_present: set[str] = set()
            containers: set[str] = set()
            for snap in snapshots:
                for key, value in (snap.values or {}).items():
                    if key.startswith(EXCLUDED_PREFIXES) or key in self._dropped:
                        continue
                    if _is_container(value):
                        containers.add(key)
                    else:
                        keys_present.add(key)
            for key in containers:
                self._drop_key(key)
            keys = sorted(keys_present - self._dropped)
        else:
            keys = sorted(self.known_kinds)

        day_idx = len(self._records)
        for i, key in enumerate(keys):
            if i % 64 == 0:
                safety_check()
            values = [snap.values.get(key) for snap in snapshots]
            if self.discover:
                # An all-missing day (e.g. a 1D key that publishes None on
                # some days) is not a type change: keep the key and emit a
                # missing column for this day only.
                if not any(_is_present(v) for v in values):
                    continue
                kind = _classify_values(values)
                if kind is None:
                    self._drop_key(key)
                    continue
                existing = self.known_kinds.get(key)
                if existing is not None and existing != kind:
                    self._drop_key(key)
                    continue
                self.known_kinds[key] = kind
            else:
                kind = self.known_kinds.get(key)
                if kind is None:
                    continue
            if kind == "numeric":
                arr = np.full(n, np.nan, dtype=np.float64)
                for i, value in enumerate(values):
                    if _is_finite_numeric(value):
                        arr[i] = float(value)
                with np.errstate(over="ignore", under="ignore"):
                    compact = arr.astype(np.float32)
                if np.array_equal(arr, compact.astype(np.float64), equal_nan=True):
                    arr = compact
            elif kind == "boolean":
                arr = np.full(n, -1, dtype=np.int8)
                for i, value in enumerate(values):
                    if isinstance(value, bool):
                        arr[i] = 1 if value else 0
            else:
                code_map = self.category_maps.setdefault(key, {})
                if self.allow_new_categories:
                    categories = self._categories.setdefault(key, [])
                    for value in values:
                        if isinstance(value, str) and value not in code_map:
                            code_map[value] = len(categories)
                            categories.append(value)
                arr = np.full(n, -1, dtype=np.int32)
                for i, value in enumerate(values):
                    if isinstance(value, str):
                        arr[i] = code_map.get(value, -1)
            self._key_days.setdefault(key, {})[day_idx] = arr

        self._records.append((day, timestamps, close, high, low))

    def finalize(self, *, safety_check=lambda: None) -> ColumnarBars:
        if not self._records:
            return ColumnarBars(
                timestamps=np.empty(0, dtype=np.int64),
                day_codes=np.empty(0, dtype=np.int32),
                day_names=(),
                close=np.empty(0, dtype=np.float64),
                high=np.empty(0, dtype=np.float64),
                low=np.empty(0, dtype=np.float64),
            )
        lengths = [int(record[1].shape[0]) for record in self._records]
        timestamps = np.concatenate([record[1] for record in self._records])
        day_names = tuple(record[0] for record in self._records)
        day_codes = np.repeat(np.arange(len(self._records), dtype=np.int32), lengths)
        close = np.concatenate([record[2] for record in self._records])
        high = np.concatenate([record[3] for record in self._records])
        low = np.concatenate([record[4] for record in self._records])

        numeric: dict[str, np.ndarray] = {}
        boolean: dict[str, np.ndarray] = {}
        categorical: dict[str, tuple[np.ndarray, tuple[str, ...]]] = {}
        key_kinds = {k: v for k, v in self.known_kinds.items() if k not in self._dropped}
        for key, kind in sorted(key_kinds.items()):
            safety_check()
            per_day = self._key_days.pop(key, {})
            dtype = np.result_type(*(a.dtype for a in per_day.values())) if per_day else None
            parts: list[np.ndarray] = []
            for day_idx, length in enumerate(lengths):
                arr = per_day.get(day_idx)
                if arr is None:
                    arr = (np.full(length, np.nan, dtype=dtype) if kind == "numeric" and dtype is not None
                           else _missing_array(kind, length))
                parts.append(arr)
            full = np.concatenate(parts) if parts else _missing_array(kind, 0)
            if kind == "numeric":
                numeric[key] = full
            elif kind == "boolean":
                boolean[key] = full
            else:
                categorical[key] = (
                    full,
                    tuple(self._categories.get(key, [])),
                )
            self._key_days.pop(key, None)
        self._key_days.clear()
        return ColumnarBars(
            timestamps=timestamps,
            day_codes=day_codes,
            day_names=day_names,
            close=close,
            high=high,
            low=low,
            numeric=numeric,
            boolean=boolean,
            categorical=categorical,
            key_kinds=key_kinds,
        )
