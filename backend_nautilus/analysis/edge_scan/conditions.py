"""Condition generation and evaluation for edge scan."""
from __future__ import annotations

import math
import numbers
from collections import Counter
from collections.abc import Iterable, Sequence
from typing import Any

import numpy as np

from backend_nautilus.analysis.edge_scan.models import Bar, Condition

EXCLUDED_PREFIXES = ("oi_", "liq_", "net_")
DEFAULT_QUANTILES = (0.10, 0.20, 0.80, 0.90)


def _is_container(value: Any) -> bool:
    return isinstance(value, (list, dict, tuple, set, frozenset, bytearray))


def _is_numeric_scalar(value: Any) -> bool:
    return isinstance(value, numbers.Real) and not isinstance(value, bool)


def _is_finite_numeric(value: Any) -> bool:
    if not _is_numeric_scalar(value):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _is_present(value: Any) -> bool:
    if value is None:
        return False
    if _is_numeric_scalar(value):
        return _is_finite_numeric(value)
    return True


def format_scalar(value: Any) -> str:
    """Stable compact rendering of a threshold/value for CSV and sort keys."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, numbers.Real):
        f = float(value)
        if not math.isfinite(f):
            return str(f)
        if f == 0.0:
            f = 0.0
        return f"{f:.10g}"
    return str(value)


def _value_sort_key(value: Any) -> tuple[int, Any]:
    if isinstance(value, bool):
        return (0, 1 if value else 0)
    if isinstance(value, numbers.Real):
        return (1, float(value))
    return (2, str(value))


def condition_sort_key(condition: Condition) -> tuple[Any, ...]:
    return (
        condition.key,
        condition.kind,
        condition.op,
        _value_sort_key(condition.threshold),
    )


def condition_holds(condition: Condition, bar: Bar) -> bool:
    """Evaluate one frozen condition against one bar's registry values."""
    if condition.key not in bar.values:
        return False
    value = bar.values.get(condition.key)
    if condition.kind == "numeric":
        if not _is_finite_numeric(value):
            return False
        f = float(value)
        if condition.op == "<=":
            return f <= float(condition.threshold)
        if condition.op == ">=":
            return f >= float(condition.threshold)
        raise ValueError(f"unsupported numeric operator: {condition.op!r}")
    if condition.op != "==":
        raise ValueError(f"unsupported categorical operator: {condition.op!r}")
    threshold = condition.threshold
    if isinstance(threshold, bool):
        return isinstance(value, bool) and value == threshold
    if isinstance(threshold, numbers.Real):
        return (
            _is_finite_numeric(value)
            and float(value) == float(threshold)
            and not isinstance(value, bool)
        )
    return isinstance(value, type(threshold)) and value == threshold


def _build_for_key(key: str, bars: Sequence[Bar], min_n: int) -> list[Condition]:
    total = len(bars)
    present: list[Any] = []
    missing = 0
    for bar in bars:
        value = bar.values.get(key)
        if not _is_present(value):
            missing += 1
        else:
            present.append(value)
    if total == 0 or not present:
        return []
    if missing / total > 0.5:
        return []
    if any(_is_container(v) for v in present):
        return []
    if all(isinstance(v, bool) for v in present):
        counts = Counter(present)
        out = []
        for value in sorted(counts, key=_value_sort_key):
            if counts[value] >= min_n:
                out.append(Condition(key=key, kind="boolean", op="==", threshold=bool(value)))
        return out
    if all(isinstance(v, str) for v in present):
        counts = Counter(present)
        out = []
        for value in sorted(counts, key=_value_sort_key):
            if counts[value] >= min_n:
                out.append(Condition(key=key, kind="categorical", op="==", threshold=value))
        return out
    if all(_is_finite_numeric(v) for v in present):
        floats = [float(v) for v in present]
        if min(floats) == max(floats):
            return []
        arr = np.array(floats, dtype=np.float64)
        out: list[Condition] = []
        seen: set[tuple[str, float]] = set()
        for q in DEFAULT_QUANTILES:
            threshold = float(np.quantile(arr, q))
            op = "<=" if q <= 0.5 else ">="
            key2 = (op, threshold)
            if key2 in seen:
                continue
            seen.add(key2)
            out.append(Condition(key=key, kind="numeric", op=op, threshold=threshold))
        return out
    return []


def build_conditions(
    design_bars: Sequence[Bar],
    *,
    min_n: int,
    quantiles: Iterable[float] = DEFAULT_QUANTILES,
) -> list[Condition]:
    """Derive frozen conditions using ONLY the design-window bars.

    Numeric keys get design quantiles q10/q20/q80/q90; boolean/categorical keys
    get one equality condition per value with design count >= min_n. OI,
    liquidation and net-position families (`oi_*`, `liq_*`, `net_*`), constant
    keys, container-valued keys and keys missing on >50% of design bars are
    excluded.
    """
    if min_n < 1:
        raise ValueError(f"build_conditions: min_n must be >= 1, got {min_n}")
    if not design_bars:
        return []
    keys: set[str] = set()
    for bar in design_bars:
        keys.update(bar.values.keys())
    conditions: list[Condition] = []
    for key in sorted(keys):
        if key.startswith(EXCLUDED_PREFIXES):
            continue
        conditions.extend(_build_for_key(key, design_bars, min_n))
    conditions.sort(key=condition_sort_key)
    return conditions
