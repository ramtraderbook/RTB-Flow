"""Exact exchange-millisecond conversion for the live Binance adapter.

Nautilus 1.231 ``millis_to_nanos`` multiplies milliseconds in binary64.  At
2026 epoch values (~1.8e18 ns) the ULP is 256 ns, so for 37.5 % of integer
millisecond residues the product rounds down/up by 64 or 128 ns.  Flooring
``ts_event // 1_000_000`` then yields ``ms - 1``: trades, quotes, klines and
mark prices land one millisecond early in live while Replay uses exact integer
milliseconds.  This module installs an exact integer conversion in the
Binance adapter modules that carry exchange event times, at the start of a
live session.  Site-packages is never edited; the replacement is an in-memory
module attribute and is idempotent.
"""
from __future__ import annotations

import importlib
import logging
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

logger = logging.getLogger("live.exact_time")
_active_logger = logger

# Market data (required) plus the futures order/account/execution modules that
# carry exchange millisecond event times used by the ledger/reconciliation.
# Every field is an integer Binance millisecond time; exact conversion keeps
# all streams mutually consistent and preserves ordering/equality.
_TARGET_MODULES: tuple[str, ...] = (
    "nautilus_trader.adapters.binance.common.schemas.market",
    "nautilus_trader.adapters.binance.futures.schemas.market",
    "nautilus_trader.adapters.binance.futures.schemas.user",
    "nautilus_trader.adapters.binance.futures.schemas.account",
    "nautilus_trader.adapters.binance.common.schemas.account",
    "nautilus_trader.adapters.binance.futures.execution",
    "backend_nautilus.live.binance_exec_client",
)
_INSTALLED: set[str] = set()
_WARNED: set[str] = set()
_ONE_MS_NS = Decimal(1_000_000)


def exact_millis_to_nanos(ms: Any) -> int:
    """Convert exchange milliseconds to nanoseconds without binary64 loss.

    Whole milliseconds are multiplied as integers.  Decimal/fractional
    milliseconds are converted through Decimal and rounded half-up to the
    nearest nanosecond.
    """
    if isinstance(ms, bool):
        raise TypeError("milliseconds must be numeric")
    if isinstance(ms, int):
        return ms * 1_000_000
    try:
        dec = Decimal(str(ms))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise TypeError(f"invalid milliseconds: {ms!r}") from exc
    if not dec.is_finite():
        raise ValueError(f"non-finite milliseconds: {ms!r}")
    if dec == dec.to_integral_value():
        return int(dec) * 1_000_000
    return int((dec * _ONE_MS_NS).to_integral_value(rounding=ROUND_HALF_UP))


def _warn_once(name: str, reason: str) -> None:
    if name in _WARNED:
        return
    _WARNED.add(name)
    _active_logger.warning(
        "exact binance time: module %s %s; millis_to_nanos replacement skipped "
        "(library upgrade changed the adapter?)",
        name, reason,
    )


def _install_module(name: str) -> bool:
    if name in _INSTALLED:
        return True
    try:
        module = importlib.import_module(name)
    except Exception as exc:  # pragma: no cover - defensive on library change
        _warn_once(name, f"could not be imported ({type(exc).__name__}: {exc})")
        return False
    if not hasattr(module, "millis_to_nanos"):
        _warn_once(name, "has no millis_to_nanos name")
        return False
    module.millis_to_nanos = exact_millis_to_nanos
    _INSTALLED.add(name)
    return True


def install_exact_binance_millis_to_nanos(log: Any = None) -> None:
    """Idempotently replace ``millis_to_nanos`` in the live Binance modules.

    Missing modules or names produce one clear warning and never fail the
    session.  Call at the start of every live lane (paper/testnet/mainnet).
    """
    global _active_logger
    if log is not None:
        _active_logger = log
    for name in _TARGET_MODULES:
        _install_module(name)


# Convenience aliases for callers/tests.
install_exact_adapter_time = install_exact_binance_millis_to_nanos
apply_exact_binance_millis_to_nanos = install_exact_binance_millis_to_nanos
