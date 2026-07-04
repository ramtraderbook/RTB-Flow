"""Extractor deterministico del espacio de busqueda Optuna (Familia B).

Pure/stdlib-only — CERO import de `optuna` en runtime. El type-hint de
`trial` en `suggest()` esta bajo un guard `TYPE_CHECKING` (nunca ejecutado),
per el requerimiento del spec "Module Isolation": SOLO `optimizer.py` puede
importar `optuna` en runtime; ningun otro archivo bajo `wfo/` puede hacerlo.

Dado el dict RAW de una estrategia YAML (el mismo dict que
`strategy_loader._load_from_file` produce via `yaml.safe_load`, ANTES de
parsearse a `Strategy`), `build_space` emite una lista de `ParamSpec`
deterministica y ordenada por `field_path`, usando un allow-list hardcodeado
(ver design.md "Search-space extractor"). NUNCA emite `indicator`/`module`/
`operator`/`timeframe` — esos campos son causales-by-design y no se tocan.

Los field-paths reflejan el schema REAL que produce `strategy_loader`: los
campos de `stop_loss`/`take_profit`/`take_profit_2` son claves TOP-LEVEL del
YAML (no anidados bajo `exit_config`), mientras que `trailing`/`tp1_close_pct`/
`max_hold_seconds` SI viven bajo `exit_config`. `yaml_variant.py::_set_by_path`
usa exactamente estos mismos field-paths para mutar el dict base.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    import optuna


@dataclass(frozen=True)
class ParamSpec:
    """Un parametro tuneable: field-path + kind + bounds."""

    field_path: str
    kind: Literal["float", "int"]
    low: float
    high: float
    step: float | None = None


def _is_numeric(value: object) -> bool:
    """`isinstance(base, (int, float)) and not isinstance(base, bool)` per
    design's numeric test — `bool` es subclase de `int` en Python, hay que
    excluirlo explicitamente o toda condicion booleana se tunearia como 0/1."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _condition_bounds(base: float) -> tuple[float, float] | None:
    """Delta=0.5 heuristic: base>0 -> [base*0.5, base*1.5]; base<0 ->
    [base*1.5, base*0.5]; base==0 -> None (skip, no se puede escalar cero
    de forma deterministica)."""
    if base > 0:
        return (base * 0.5, base * 1.5)
    if base < 0:
        return (base * 1.5, base * 0.5)
    return None


def build_space(strategy_dict: dict) -> list[ParamSpec]:
    """Deriva la lista de `ParamSpec` tuneables desde el dict RAW de una
    estrategia YAML, via un allow-list hardcodeado. Determinista: misma
    entrada -> misma salida (sorted by field_path)."""
    space: list[ParamSpec] = []

    for i, cond in enumerate(strategy_dict.get("required_conditions") or []):
        value = cond.get("value")
        if not _is_numeric(value):
            continue
        bounds = _condition_bounds(float(value))
        if bounds is None:
            continue
        low, high = bounds
        space.append(ParamSpec(field_path=f"required_conditions[{i}].value", kind="float", low=low, high=high))

    optional_conditions = strategy_dict.get("optional_conditions")
    if optional_conditions is not None:
        opt_conds = optional_conditions.get("conditions") or []
        for i, cond in enumerate(opt_conds):
            value = cond.get("value")
            if not _is_numeric(value):
                continue
            bounds = _condition_bounds(float(value))
            if bounds is None:
                continue
            low, high = bounds
            space.append(
                ParamSpec(
                    field_path=f"optional_conditions.conditions[{i}].value",
                    kind="float",
                    low=low,
                    high=high,
                )
            )
        if opt_conds:
            space.append(
                ParamSpec(
                    field_path="optional_conditions.min_required",
                    kind="int",
                    low=1,
                    high=len(opt_conds),
                )
            )

    stop_loss = strategy_dict.get("stop_loss")
    if stop_loss is not None:
        if "value" in stop_loss:
            space.append(ParamSpec(field_path="stop_loss.value", kind="float", low=0.1, high=5.0))
        if "offset_pct" in stop_loss:
            space.append(ParamSpec(field_path="stop_loss.offset_pct", kind="float", low=0.0, high=1.0))

    take_profit = strategy_dict.get("take_profit")
    if take_profit is not None and "value" in take_profit:
        space.append(ParamSpec(field_path="take_profit.value", kind="float", low=0.5, high=5.0))

    take_profit_2 = strategy_dict.get("take_profit_2")
    if take_profit_2 is not None and "value" in take_profit_2:
        space.append(ParamSpec(field_path="take_profit_2.value", kind="float", low=0.5, high=5.0))

    exit_config = strategy_dict.get("exit_config") or {}
    trailing = exit_config.get("trailing") or {}
    if "pct" in trailing:
        space.append(ParamSpec(field_path="exit_config.trailing.pct", kind="float", low=0.05, high=2.0))
    if "activation_rr" in trailing:
        space.append(
            ParamSpec(field_path="exit_config.trailing.activation_rr", kind="float", low=0.5, high=3.0)
        )
    if "offset_pct" in trailing:
        space.append(
            ParamSpec(field_path="exit_config.trailing.offset_pct", kind="float", low=0.0, high=1.0)
        )
    if "tp1_close_pct" in exit_config:
        space.append(
            ParamSpec(field_path="exit_config.tp1_close_pct", kind="float", low=10.0, high=100.0)
        )
    if "max_hold_seconds" in exit_config:
        space.append(
            ParamSpec(field_path="exit_config.max_hold_seconds", kind="int", low=300, high=7200)
        )

    return sorted(space, key=lambda p: p.field_path)


def suggest(trial: "optuna.Trial", space: list[ParamSpec]) -> dict[str, float | int]:
    """Muestrea un valor por `ParamSpec` via `trial.suggest_float`/`suggest_int`.

    Post-sample repair: si ambos `take_profit.value` y `take_profit_2.value`
    estan presentes en el resultado, `take_profit_2.value` se clampea a
    `>= take_profit.value` (un TP2 menor a TP1 es un config invalido)."""
    params: dict[str, float | int] = {}
    for spec in space:
        if spec.kind == "float":
            params[spec.field_path] = trial.suggest_float(spec.field_path, spec.low, spec.high)
        else:
            params[spec.field_path] = trial.suggest_int(spec.field_path, spec.low, spec.high)

    if "take_profit.value" in params and "take_profit_2.value" in params:
        params["take_profit_2.value"] = max(params["take_profit_2.value"], params["take_profit.value"])

    return params
