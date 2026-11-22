"""Pure validation of run-owned exit bands on generated strategies."""
from __future__ import annotations

import math


def _effective_object(strategy: dict, nested: dict, top_key: str, nested_key: str):
    """Mirror the loader's truthy top-level object fallback without mutation."""
    top = strategy.get(top_key)
    return (top, top_key) if top else (nested.get(nested_key), f"exit_config.{nested_key}")


def _loader_exit_number(ec: dict, key: str):
    """Mirror the loader's defaults and hold cast; non-numeric raw values are returned as-is.

    Omitted/null values take the loader default (tp1_close_pct 50, max_hold_seconds 0).
    A present value must be a real number: strings/bools are returned unchanged so the
    numeric check rejects them. tp1_close_pct is compared raw (the canonical validator
    rejects values outside 0-100 instead of clamping); max_hold_seconds uses the
    loader's int cast.
    """
    value = ec.get(key)
    if value is None:
        return 50.0 if key == 'tp1_close_pct' else 0
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        return value
    return float(value) if key == 'tp1_close_pct' else max(0, int(value))


def validate_generated_exit_bounds(strategy: dict, exit_constraints: dict | None) -> list[str]:
    """Reject unverifiable or out-of-band generated values; never rewrite them."""
    constraints = exit_constraints or {}
    ec = strategy.get("exit_config") or {}
    if not isinstance(ec, dict):
        ec = {}
    failures: list[str] = []

    def check(code: str, field: str, value, band, unit: str = "") -> None:
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
            failures.append(f"{code}: {field}={value!r}; tipo no numérico; rango del operador {band} {unit}".rstrip())
            return
        if not band[0] <= value <= band[1]:
            failures.append(f"{code}: {field}={value!r} fuera del rango del operador {band} {unit}".rstrip())

    if "sl_range" in constraints:
        band = constraints["sl_range"]
        stop, field = _effective_object(strategy, ec, "stop_loss", "stop_loss")
        if not stop or isinstance(stop, dict) and stop.get("type") == "none":
            failures.append(f"EXIT_RANGE_SL_MISSING: {field}={stop!r}; requerido stop en rango {band} (%)")
        elif not isinstance(stop, dict) or stop.get("type") not in {"fixed_pct", "pct_from_entry", "pct", "percentage"}:
            failures.append(f"EXIT_RANGE_SL_UNIT: {field}={stop!r}; unidad incompatible con rango {band} (%)")
        else:
            check("EXIT_RANGE_SL", field + ".value", stop.get("value", 0.5), band, "(%)")

    for top, nested, band_key, code, default in (
        ("take_profit", "tp1_rr", "tp1_range", "EXIT_RANGE_TP1", 2.0),
        ("take_profit_2", "tp2_rr", "tp2_range", "EXIT_RANGE_TP2", 3.0),
    ):
        if band_key not in constraints:
            continue
        value, field = _effective_object(strategy, ec, top, nested)
        if field == top:
            if not isinstance(value, dict) or value.get("type") != "rr_ratio":
                failures.append(f"{code}: {field}={value!r}; unidad incompatible con rango {constraints[band_key]} (RR)")
                continue
            value = value.get("value", default)
            field += ".value"
        if value is not None or field.startswith(top + '.'):
            check(code, field, value, constraints[band_key], "(RR)")

    for key, band_key, code in (("tp1_close_pct", "tp1_close_range", "EXIT_RANGE_TP1_CLOSE"),
                                ("max_hold_seconds", "max_hold_range", "EXIT_RANGE_MAX_HOLD")):
        if band_key in constraints:
            try:
                value = _loader_exit_number(ec, key)
            except (TypeError, ValueError, OverflowError):
                value = ec.get(key)
            if (key == "tp1_close_pct" and isinstance(value, (int, float)) and not isinstance(value, bool)
                    and math.isfinite(value) and not 0 < value <= 100):
                # Canonical validation rejects close percentages outside (0, 100] whatever the band.
                failures.append(f"{code}: exit_config.{key}={value!r} fuera del rango válido (0, 100]")
                continue
            check(code, f"exit_config.{key}", value, constraints[band_key])

    if "trailing_types" in constraints:
        trailing = ec.get("trailing") or {}
        if not isinstance(trailing, dict):
            trailing = {}
        flat = ec.get("trailing_type")
        enabled = trailing.get("enabled", flat is not None)
        # The loader executes `structure` when an enabled trailing block omits `type`.
        kind = trailing.get("type", flat if flat is not None else ("structure" if trailing else None))
        if enabled and kind != "none" and kind not in constraints["trailing_types"]:
            failures.append(f"EXIT_RANGE_TRAILING: exit_config.trailing_type={kind!r} fuera de los tipos permitidos {constraints['trailing_types']}")
    return failures
