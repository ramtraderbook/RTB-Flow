"""Configuración de ejecución maker y política común de admisión por carril."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
import math
from typing import Literal, TYPE_CHECKING

if TYPE_CHECKING:
    from backend_nautilus.signals.models import Strategy


@dataclass(frozen=True)
class ExecutionConfig:
    """Configuración de órdenes.

    ``limit`` es una entrada maker LIMIT post-only GTC. ``limit_fok`` e
    ``limit_ioc`` son entradas LIMIT taker (post_only=False) con precio peor
    aceptable derivado de ``max_slippage_bps``; solo se admiten en evaluación
    intrabar (``interval``/``on_change``) y Replay Nautilus nativo.
    """

    entry_order: Literal["market", "limit", "limit_fok", "limit_ioc"] = "market"
    entry_offset_bps: float = 0.0
    entry_timeout_seconds: int | None = None
    tp_order: Literal["limit", "limit_post_only"] = "limit"
    max_slippage_bps: float | None = None

    @property
    def uses_maker_execution(self) -> bool:
        return self.entry_order == "limit" or self.tp_order == "limit_post_only"

    @property
    def uses_limit_tif_entry(self) -> bool:
        return self.entry_order in ("limit_fok", "limit_ioc")


# Nautilus TestClock.set_time_alert_ns takes a Cython uint64_t.
NANOSECONDS_PER_SECOND = 1_000_000_000
MAX_CLOCK_NS = (1 << 64) - 1
_MAX_ENTRY_TIMEOUT_SECONDS = MAX_CLOCK_NS // NANOSECONDS_PER_SECOND
MAX_ENTRY_OFFSET_BPS = 1000
MAX_SLIPPAGE_BPS = 1000

_DEFAULT = ExecutionConfig()
_FIELDS = {
    "entry_order", "entry_offset_bps", "entry_timeout_seconds", "tp_order",
    "max_slippage_bps",
}


def parse_execution_config(raw: object) -> ExecutionConfig:
    """Valida un bloque execution presente; un bloque ausente usa el default del modelo."""
    if not isinstance(raw, dict):
        raise ValueError("execution must be a mapping")
    if unknown := raw.keys() - _FIELDS:
        raise ValueError("execution has unknown keys: " + ", ".join(sorted(map(repr, unknown))))

    entry_order = raw.get("entry_order", _DEFAULT.entry_order)
    if entry_order not in ("market", "limit", "limit_fok", "limit_ioc"):
        raise ValueError(
            "execution.entry_order must be 'market', 'limit', 'limit_fok' or 'limit_ioc'"
        )
    is_limit_tif = entry_order in ("limit_fok", "limit_ioc")
    tp_order = raw.get("tp_order", _DEFAULT.tp_order)
    if tp_order not in ("limit", "limit_post_only"):
        raise ValueError("execution.tp_order must be 'limit' or 'limit_post_only'")

    if is_limit_tif and "entry_offset_bps" in raw:
        raise ValueError(
            "execution.entry_offset_bps is not valid when execution.entry_order is "
            "'limit_fok' or 'limit_ioc'"
        )
    offset = raw.get("entry_offset_bps", _DEFAULT.entry_offset_bps)
    offset_error = "execution.entry_offset_bps must be a finite number >= 0"
    if type(offset) not in (int, float):
        raise ValueError(offset_error)
    try:
        offset = float(offset)
    except OverflowError as exc:
        raise ValueError(offset_error) from exc
    if not math.isfinite(offset) or offset < 0:
        raise ValueError(offset_error)
    if offset > MAX_ENTRY_OFFSET_BPS:
        raise ValueError(f"execution.entry_offset_bps must be <= {MAX_ENTRY_OFFSET_BPS}")

    timeout = raw.get("entry_timeout_seconds")
    if "entry_timeout_seconds" in raw:
        if is_limit_tif:
            raise ValueError(
                "execution.entry_timeout_seconds is not valid when execution.entry_order is "
                "'limit_fok' or 'limit_ioc'"
            )
        if type(timeout) is not int or timeout <= 0:
            raise ValueError("execution.entry_timeout_seconds must be an integer > 0")
        if timeout > _MAX_ENTRY_TIMEOUT_SECONDS:
            raise ValueError(
                f"execution.entry_timeout_seconds must be <= {_MAX_ENTRY_TIMEOUT_SECONDS} "
                "(uint64 nanosecond clock)"
            )
    elif entry_order == "limit":
        raise ValueError("execution.entry_timeout_seconds is required when execution.entry_order is 'limit'")

    max_slippage = raw.get("max_slippage_bps")
    if "max_slippage_bps" in raw:
        if not is_limit_tif:
            raise ValueError(
                "execution.max_slippage_bps is only valid when execution.entry_order is "
                "'limit_fok' or 'limit_ioc'"
            )
        error = "execution.max_slippage_bps must be a finite number >= 0"
        if type(max_slippage) not in (int, float):
            raise ValueError(error)
        try:
            max_slippage = float(max_slippage)
        except OverflowError as exc:
            raise ValueError(error) from exc
        if not math.isfinite(max_slippage) or max_slippage < 0:
            raise ValueError(error)
        if max_slippage > MAX_SLIPPAGE_BPS:
            raise ValueError(f"execution.max_slippage_bps must be <= {MAX_SLIPPAGE_BPS}")
    elif is_limit_tif:
        raise ValueError(
            "execution.max_slippage_bps is required when execution.entry_order is "
            "'limit_fok' or 'limit_ioc'"
        )
    else:
        max_slippage = None

    return ExecutionConfig(entry_order, offset, timeout, tp_order, max_slippage)


class MakerExecutionUnsupportedError(ValueError):
    """Un carril sin fills maker recibió una estrategia que los requiere."""


def require_replay_for_maker_execution(strategies: Iterable[Strategy], *, lane: str) -> None:
    """Rechaza ejecución maker en un carril que no la puede ejecutar."""
    for strategy in strategies:
        execution = strategy.execution
        if not execution.uses_maker_execution:
            continue
        features = []
        if execution.entry_order == "limit":
            features.append("execution.entry_order=limit")
        if execution.tp_order == "limit_post_only":
            features.append("execution.tp_order=limit_post_only")
        raise MakerExecutionUnsupportedError(
            f"{lane} does not support maker execution for strategy '{strategy.name}' "
            f"({', '.join(features)}). Run a fresh Replay Nautilus instead."
        )
