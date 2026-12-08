"""Private in-process inputs for the research live classifier.

This is not a serialization contract. Unknown payload shapes remain references
for compatibility with the classifier's tolerant input handling.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

_GENERAL_KEYS = (
    "volume_5m_zscore",
    "price_prev_high_daily",
    "price_prev_low_daily",
    "price_high_daily",
    "price_low_daily",
)
_ORDERFLOW_KEYS = ("delta_history_5m",)
_PRIMITIVES = (type(None), bool, int, float, str)


@dataclass(frozen=True)
class LiveMarketInputs:
    symbol: str
    is_stale: bool
    price: Any
    general_values: dict[str, Any] | None
    orderflow_values: dict[str, Any] | None


def _select(values: dict[str, Any] | None, keys: tuple[str, ...], *, strict: bool = False) -> dict[str, Any] | None:
    if strict and values is not None and type(values) is not dict:
        raise ValueError("unsupported indicator collection")
    if values is None:
        return None
    if not values:
        return {}
    return {key: values[key] for key in keys if key in values}


def capture_live_market_inputs(state: Any, *, clock: Callable[[], float], strict: bool = False) -> LiveMarketInputs:
    """Capture only classifier inputs; do not normalize or parse indicator values."""
    symbol = str(getattr(state, "symbol", "BTCUSDT") or "BTCUSDT").upper()
    scheduler = getattr(state, "indicator_scheduler", None)
    captured = scheduler.node_snapshot() if scheduler is not None else None
    if captured is not None:
        metadata, values = captured
        is_stale = not metadata['fresh']
        general_values = {key: values.get(key) for key in _GENERAL_KEYS}
        orderflow_values = {key: values.get(key) for key in _ORDERFLOW_KEYS}
    else:
        signal_engine = getattr(state, "signal_engine", None)
        freshness = getattr(signal_engine, "freshness", None) if signal_engine is not None else None
        is_stale = True
        if freshness is not None:
            has_critical, _stale_sources = freshness.has_critical_stale(clock() * 1000)
            is_stale = bool(has_critical)

        registry = getattr(state, "indicator_registry", None)
        general = registry.get_module("general") if registry is not None else None
        orderflow = registry.get_module("orderflow") if registry is not None else None
        general_values = _select(general.get_all_values() if general is not None else None, _GENERAL_KEYS, strict=strict)
        orderflow_values = _select(orderflow.get_all_values() if orderflow is not None else None, _ORDERFLOW_KEYS, strict=strict)
    if orderflow_values is not None and "delta_history_5m" in orderflow_values:
        history = orderflow_values["delta_history_5m"]
        # DeltaCalculator publishes a list of ordinary bar dictionaries. Copy
        # only its consumed field when every bar has a primitive delta; leave
        # unverified shapes untouched rather than inventing parsing semantics.
        if type(history) is list and all(
            type(bar) is dict and "delta" in bar and type(bar["delta"]) in _PRIMITIVES
            for bar in history
        ):
            orderflow_values["delta_history_5m"] = [{"delta": bar["delta"]} for bar in history]

    return LiveMarketInputs(
        symbol=symbol, is_stale=is_stale, price=getattr(state, "last_price", None),
        general_values=general_values, orderflow_values=orderflow_values,
    )
