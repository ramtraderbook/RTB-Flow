"""Load-time strategy validation for the canonical Nautilus signal engine.

Ported in spirit from backend/signals/strategy_validator.py (legacy engine),
adapted to Nautilus idioms. Runs at load time (strategy_loader._load_from_file)
and FAILS CLOSED — raising StrategyValidationError with a clear, strategy-named
message — on any structural config error that would otherwise silently produce a
dead strategy (permanent HOLD), a naked entry, or a wrong-source lookup.

Validation is deterministic and free of wall-clock / IO — it only inspects the
already-parsed Strategy object plus the raw YAML dict.
"""
from __future__ import annotations

import math
from typing import List

from backend_nautilus.registry.bridge import ACTIVE_MODULES
from backend_nautilus.signals.models import (
    ExitCondition,
    MarketMode,
    SignalCondition,
    Strategy,
    default_cooldown_seconds_for_mode,
)
from backend_nautilus.utils.logger import get_logger

logger = get_logger("signals.strategy_validator")


class StrategyValidationError(ValueError):
    """A strategy YAML has a structural config error and must not be loaded.

    Subclasses ValueError so callers catching ValueError (e.g. the loader's
    duplicate-name guard) keep working.
    """


# Operators supported by trigger_evaluator._OPS (kept in sync manually — the
# import would create a cycle at module import time; both are tiny and stable).
VALID_OPERATORS = {">", "<", ">=", "<=", "==", "!="}

# Ordering operators — a lexicographic string compare here is a silent bug.
ORDERING_OPERATORS = {">", "<", ">=", "<="}

VALID_DIRECTIONS = {"LONG", "SHORT"}

# Explicit "no stop / no take-profit" opt-in. trigger_evaluator returns None for
# it (falls through), but here it is a KNOWN, intentional sentinel — not a typo —
# so it is whitelisted and A3's naked-SL downgrade honors it (see _create_signal
# path). Used by parity/test fixtures that exit only via max_hold_seconds.
_NO_STOP_SENTINEL = "none"

# stop_loss.type values handled by trigger_evaluator._calculate_stop_loss, PLUS
# the explicit no-stop sentinel. Everything else falls through to `return None`
# (naked SL) and is REJECTED as a likely typo.
VALID_STOP_LOSS_TYPES = {
    "fixed_pct",
    "pct_from_entry",
    "pct",
    "percentage",
    "below_indicator",
    "atr_multiple",
    _NO_STOP_SENTINEL,
}

# take_profit.type values handled by trigger_evaluator._calculate_take_profit,
# PLUS the explicit no-TP sentinel.
VALID_TAKE_PROFIT_TYPES = {
    "rr_ratio",
    "fixed_pct",
    "percentage",
    "indicator_level",
    _NO_STOP_SENTINEL,
}

VALID_MARKET_MODES = {m.value for m in MarketMode}

# FIX 5 (A-LOW2 typo masking): the set of module NAMES that EXIST at all — the
# union of every backtest mode's active set (general/orderflow/technical/depth),
# read from the canonical bridge registry so this stays in sync automatically.
# This is module-NAME validity (does the module exist?), which is DISTINCT from
# module ACTIVE-for-this-run (per backtest mode) that trigger_evaluator enforces.
# A typo'd module name (e.g. "geenral") would otherwise be indistinguishable from
# a genuinely-inactive module: an OPTIONAL condition on it silently degrades to
# False (A-LOW2 parity), starving the optional bucket without a peep. Reject the
# typo loudly at load instead.
KNOWN_MODULES: frozenset[str] = frozenset().union(*ACTIVE_MODULES.values())

# Keys the loader dereferences on every condition dict (`c["module"]`, etc.).
# Constant conditions keep the legacy diagnostic keys (including `value`);
# `value_indicator` conditions replace `value` so their required list omits it.
_REQUIRED_CONDITION_KEYS = ("module", "indicator", "operator", "description")
_LEGACY_REQUIRED_CONDITION_KEYS = (
    "module", "indicator", "operator", "value", "description"
)
_NEW_CONDITION_FIELD_KEYS = (
    "value_indicator",
    "value_timeframe",
    "value_lag_evaluations",
    "only_at_close",
)
_VALID_ONLY_AT_CLOSE = frozenset({"1D", "4h"})


def _intrabar_comparison_error(name: str, mode: str, description: str, fields: list[str]) -> str:
    fields_text = ", ".join(fields)
    return (
        f"Strategy '{name}': evaluation.mode={mode} no soporta la comparación "
        f"con {fields_text} en la condición '{description}': "
        "value_lag_evaluations y only_at_close mantienen su significado "
        "documentado solo en evaluación al cierre de vela (mode=bar_close); "
        "evaluar dentro de la vela no puede conservar su historial de "
        "evaluaciones 5m ni el cierre UTC exacto del timeframe. Usá "
        f"evaluation.mode=bar_close o quitá {fields_text}."
    )


def validate_intrabar_comparison_support(strategy: object) -> None:
    """Reject lagged/TF-close comparisons in intrabar evaluation modes (S38).

    ``value_lag_evaluations`` depends on the 5m evaluation sequence and
    ``only_at_close`` on a completed 5m bar at an exact UTC TF close; neither
    can keep its documented meaning when evaluating inside the bar, so fail
    closed instead of changing semantics. Default bar_close is untouched.
    """
    evaluation = getattr(strategy, "evaluation", None)
    mode = getattr(evaluation, "mode", "bar_close")
    if mode not in ("interval", "on_change"):
        return
    name = getattr(strategy, "name", "?")
    conditions = list(getattr(strategy, "required_conditions", ()) or ())
    optional = getattr(strategy, "optional_conditions", None)
    if optional is not None:
        conditions.extend(getattr(optional, "conditions", ()) or ())
    for cond in conditions:
        fields = []
        if getattr(cond, "value_lag_evaluations", None) is not None:
            fields.append("value_lag_evaluations")
        if getattr(cond, "only_at_close", None) is not None:
            fields.append("only_at_close")
        if fields:
            raise StrategyValidationError(
                _intrabar_comparison_error(
                    name, mode, getattr(cond, "description", ""), fields
                )
            )


def validate_execution_evaluation_support(strategy: object) -> None:
    """Reject limit_fok/limit_ioc entries outside intrabar evaluation modes."""
    execution = getattr(strategy, "execution", None)
    if not getattr(execution, "uses_limit_tif_entry", False):
        return
    evaluation = getattr(strategy, "evaluation", None)
    mode = getattr(evaluation, "mode", "bar_close")
    if mode not in ("interval", "on_change"):
        name = getattr(strategy, "name", "?")
        raise StrategyValidationError(
            f"Strategy '{name}': execution.entry_order={execution.entry_order} requires "
            f"evaluation.mode=interval or on_change (got {mode})"
        )


def validate_raw_intrabar_comparison_support(
    raw_data: object, *, name: str | None = None
) -> None:
    """Raw-YAML variant of S38 validation for API/Generator preflight."""
    if not isinstance(raw_data, dict):
        return
    evaluation = raw_data.get("evaluation")
    if not isinstance(evaluation, dict):
        return
    mode = evaluation.get("mode")
    if mode not in ("interval", "on_change"):
        return
    strategy_name = name or raw_data.get("name") or "?"
    conditions: list[object] = []
    required = raw_data.get("required_conditions")
    if required is None:
        required = raw_data.get("entry_conditions", [])
    if isinstance(required, list):
        conditions.extend(required)
    optional = raw_data.get("optional_conditions")
    if isinstance(optional, dict) and isinstance(optional.get("conditions"), list):
        conditions.extend(optional["conditions"])
    for cond in conditions:
        if not isinstance(cond, dict):
            continue
        fields = [
            field for field in ("value_lag_evaluations", "only_at_close")
            if cond.get(field) is not None
        ]
        if fields:
            raise StrategyValidationError(
                _intrabar_comparison_error(
                    strategy_name, mode, str(cond.get("description", "")), fields
                )
            )



def _is_number(v) -> bool:
    """True only for a FINITE real number. bool is an int subclass but is NOT a
    valid numeric config value. NaN/Inf are numbers but slip past every ``<= 0`` /
    ``< base_pct`` comparison (all False), so ``base_pct: .nan`` (YAML 1.1 parses
    ``.nan``/``.inf``) would otherwise be silently ACCEPTED — reject them here."""
    return (
        isinstance(v, (int, float))
        and not isinstance(v, bool)
        and math.isfinite(v)
    )


def precheck_raw_strategy_shapes(raw_data: dict, name: str = "?") -> None:
    """Validate the raw YAML dict's SHAPES before the loader constructs configs.

    FAILS CLOSED (StrategyValidationError) on malformed shapes that would
    otherwise raise an opaque TypeError/KeyError deep in construction (and be
    swallowed by the loader's generic ``except Exception``), e.g.:
      - stop_loss / take_profit / take_profit_2 / exit_config present but not a mapping
      - a condition entry that is not a mapping, or missing module/indicator/operator/…
      - required_conditions / optional_conditions.conditions / exit_conditions not a list

    Deterministic, IO-free. Idempotent — safe to call more than once.
    """
    if not isinstance(raw_data, dict):
        return

    def _fail(msg: str) -> None:
        raise StrategyValidationError(f"[{name}] {msg}")

    # ── mapping-shaped sections ───────────────────────────────────────────────
    if "macro_entry_gate_enabled" in raw_data and type(raw_data["macro_entry_gate_enabled"]) is not bool:
        _fail("macro_entry_gate_enabled debe ser exactamente bool (true/false)")

    exit_cfg = raw_data.get("exit_config")
    if exit_cfg is not None and not isinstance(exit_cfg, dict):
        _fail(
            f"exit_config debe ser un mapping (dict); recibido "
            f"{type(exit_cfg).__name__}"
        )
    exit_cfg_map = exit_cfg if isinstance(exit_cfg, dict) else {}

    for field_name, raw_val in (
        ("stop_loss", raw_data.get("stop_loss")),
        ("take_profit", raw_data.get("take_profit")),
        ("take_profit_2", raw_data.get("take_profit_2")),
        ("exit_config.stop_loss", exit_cfg_map.get("stop_loss")),
    ):
        if raw_val is not None and not isinstance(raw_val, dict):
            _fail(
                f"{field_name} debe ser un mapping (dict) con al menos 'type'; "
                f"recibido {type(raw_val).__name__} ({raw_val!r})"
            )

    # position_size must be a mapping (loader does ps_data.get(...) → AttributeError
    # on a scalar/string otherwise).
    raw_ps = raw_data.get("position_size")
    if raw_ps is not None and not isinstance(raw_ps, dict):
        _fail(
            f"position_size debe ser un mapping (dict) o estar ausente; "
            f"recibido {type(raw_ps).__name__} ({raw_ps!r})"
        )

    # allowed_market_modes must be a list (validate_and_normalize iterates it →
    # TypeError on a non-iterable like an int, or per-character on a string).
    raw_modes = raw_data.get("allowed_market_modes")
    if raw_modes is not None and not isinstance(raw_modes, list):
        _fail(
            f"allowed_market_modes debe ser una lista o estar ausente; "
            f"recibido {type(raw_modes).__name__} ({raw_modes!r})"
        )

    # ── condition lists ───────────────────────────────────────────────────────
    def _check_condition_list(raw_list, ctx: str) -> None:
        if raw_list is None:
            return
        if not isinstance(raw_list, list):
            _fail(f"{ctx} debe ser una lista; recibido {type(raw_list).__name__}")
        for i, cond in enumerate(raw_list):
            if not isinstance(cond, dict):
                _fail(f"{ctx}[{i}] debe ser un mapping (dict); recibido "
                      f"{type(cond).__name__}")
            if ctx == "exit_conditions":
                required_keys = _LEGACY_REQUIRED_CONDITION_KEYS
            elif "value_indicator" in cond:
                required_keys = _REQUIRED_CONDITION_KEYS
            else:
                required_keys = _LEGACY_REQUIRED_CONDITION_KEYS
            missing = [k for k in required_keys if k not in cond]
            if missing:
                _fail(
                    f"{ctx}[{i}] le falta(n) el/los campo(s) {missing} "
                    f"(requeridos: {list(required_keys)})"
                )
            if ctx == "exit_conditions":
                forbidden = [k for k in _NEW_CONDITION_FIELD_KEYS if k in cond]
                if forbidden:
                    _fail(
                        f"{ctx}[{i}] usa campo(s) {forbidden} — solo soportados "
                        f"en required_conditions/optional_conditions (entrada), "
                        f"no en exit_conditions"
                    )
                continue
            has_value = "value" in cond
            has_value_indicator = "value_indicator" in cond
            if has_value_indicator and cond.get("value_indicator") is None:
                _fail(
                    f"{ctx}[{i}] value_indicator no puede ser null "
                    f"(omitilo si no aplica; ausente = default)"
                )
            if has_value and has_value_indicator:
                _fail(
                    f"{ctx}[{i}] tiene 'value' y 'value_indicator' a la vez "
                    f"(mutuamente excluyentes; usá uno solo)"
                )
            if not has_value and not has_value_indicator:
                _fail(
                    f"{ctx}[{i}] le falta 'value' o 'value_indicator' "
                    f"(uno de los dos es requerido)"
                )
            if has_value_indicator:
                vi = cond.get("value_indicator")
                if not isinstance(vi, str) or not vi.strip():
                    _fail(
                        f"{ctx}[{i}] value_indicator debe ser un nombre de "
                        f"indicador no vacío; recibido {vi!r}"
                    )
            if "value_timeframe" in cond:
                vt = cond.get("value_timeframe")
                if vt is None:
                    _fail(
                        f"{ctx}[{i}] value_timeframe no puede ser null "
                        f"(omitilo si no aplica; ausente = default)"
                    )
                if not has_value_indicator:
                    _fail(
                        f"{ctx}[{i}] value_timeframe requiere value_indicator"
                    )
                if not isinstance(vt, str) or not vt.strip():
                    _fail(
                        f"{ctx}[{i}] value_timeframe debe ser un timeframe "
                        f"no vacío; recibido {vt!r}"
                    )
            if "value_lag_evaluations" in cond:
                lag = cond.get("value_lag_evaluations")
                if lag is None:
                    _fail(
                        f"{ctx}[{i}] value_lag_evaluations no puede ser null "
                        f"(omitilo si no aplica; ausente = default)"
                    )
                if not has_value_indicator:
                    _fail(
                        f"{ctx}[{i}] value_lag_evaluations requiere "
                        f"value_indicator"
                    )
                if isinstance(lag, bool) or not isinstance(lag, int) or lag < 1:
                    _fail(
                        f"{ctx}[{i}] value_lag_evaluations={lag!r} inválido; "
                        f"esperado entero >= 1"
                    )
            if "only_at_close" in cond:
                only_at_close = cond.get("only_at_close")
                if only_at_close is None:
                    _fail(
                        f"{ctx}[{i}] only_at_close no puede ser null "
                        f"(omitilo si no aplica; ausente = default)"
                    )
                if (
                    not isinstance(only_at_close, str)
                    or only_at_close not in _VALID_ONLY_AT_CLOSE
                ):
                    _fail(
                        f"{ctx}[{i}] only_at_close={only_at_close!r} inválido; "
                        f"esperado uno de {sorted(_VALID_ONLY_AT_CLOSE)}"
                    )

    # required_conditions OR the legacy entry_conditions alias (loader accepts both)
    raw_required = raw_data.get("required_conditions")
    if raw_required is None:
        raw_required = raw_data.get("entry_conditions")
    _check_condition_list(raw_required, "required_conditions")

    raw_optional = raw_data.get("optional_conditions")
    if raw_optional is not None:
        if not isinstance(raw_optional, dict):
            _fail(
                f"optional_conditions debe ser un mapping (dict); recibido "
                f"{type(raw_optional).__name__}"
            )
        _check_condition_list(
            raw_optional.get("conditions"), "optional_conditions.conditions"
        )

    _check_condition_list(raw_data.get("exit_conditions"), "exit_conditions")


def validate_and_normalize_strategy(
    strategy: Strategy,
    raw_data: dict,
    source: str = "?",
) -> Strategy:
    """Validate + normalize a parsed Strategy in-place. FAILS CLOSED on error.

    Normalizations applied in-place:
      - direction → .upper()
      - optional_conditions.min_required → int(...)
      - cooldown_seconds / max_daily_trades → int(...)

    Raises:
        StrategyValidationError: on any structural config error, naming the
            strategy + offending field.

    Returns:
        The same Strategy object (mutated), for convenience.
    """
    name = strategy.name

    def _fail(msg: str) -> None:
        raise StrategyValidationError(f"[{name}] {msg}")

    # ── direction: normalize + validate ──────────────────────────────────────
    strategy.direction = str(strategy.direction).upper()
    if strategy.direction not in VALID_DIRECTIONS:
        _fail(
            f"direction='{strategy.direction}' inválido; "
            f"esperado uno de {sorted(VALID_DIRECTIONS)}"
        )

    # ── operators on every condition (required / optional / exit) ────────────
    all_conditions: List[tuple[str, object]] = []
    for cond in strategy.required_conditions:
        all_conditions.append(("required_conditions", cond))
    if strategy.optional_conditions is not None:
        for cond in strategy.optional_conditions.conditions:
            all_conditions.append(("optional_conditions", cond))
    for cond in strategy.exit_conditions:
        all_conditions.append(("exit_conditions", cond))

    for ctx, cond in all_conditions:
        if cond.operator not in VALID_OPERATORS:
            _fail(
                f"{ctx}: operador '{cond.operator}' inválido "
                f"(condición '{cond.description}'); "
                f"esperado uno de {sorted(VALID_OPERATORS)}"
            )

    # ── new optional indicator-vs-indicator condition fields ─────────────────
    # Validates parsed SignalCondition objects too (programmatic construction),
    # not only raw YAML (precheck handles missing/mutually-exclusive raw keys).
    entry_conditions = list(strategy.required_conditions)
    if strategy.optional_conditions is not None:
        entry_conditions.extend(strategy.optional_conditions.conditions)
    for cond in entry_conditions:
        vi = getattr(cond, "value_indicator", None)
        vt = getattr(cond, "value_timeframe", None)
        lag = getattr(cond, "value_lag_evaluations", None)
        only_at_close = getattr(cond, "only_at_close", None)
        if vi is not None and cond.value is not None:
            _fail(
                "condición '" + str(cond.description) + "' tiene 'value' y "
                "'value_indicator' a la vez (mutuamente excluyentes; usá uno solo)"
            )
        if vi is not None:
            if not isinstance(vi, str) or not vi.strip():
                _fail(
                    f"condición '{cond.description}': value_indicator debe ser "
                    f"un nombre de indicador no vacío; recibido {vi!r}"
                )
        if vt is not None:
            if vi is None:
                _fail(
                    f"condición '{cond.description}': value_timeframe requiere "
                    f"value_indicator"
                )
            if not isinstance(vt, str) or not vt.strip():
                _fail(
                    f"condición '{cond.description}': value_timeframe debe ser "
                    f"un timeframe no vacío; recibido {vt!r}"
                )
        if lag is not None:
            if vi is None:
                _fail(
                    f"condición '{cond.description}': value_lag_evaluations "
                    f"requiere value_indicator"
                )
            if isinstance(lag, bool) or not isinstance(lag, int) or lag < 1:
                _fail(
                    f"condición '{cond.description}': "
                    f"value_lag_evaluations={lag!r} inválido; esperado entero >= 1"
                )
        if only_at_close is not None and (
            not isinstance(only_at_close, str)
            or only_at_close not in _VALID_ONLY_AT_CLOSE
        ):
            _fail(
                f"condición '{cond.description}': only_at_close={only_at_close!r} "
                f"inválido; esperado uno de {sorted(_VALID_ONLY_AT_CLOSE)}"
            )

    validate_intrabar_comparison_support(strategy)
    validate_execution_evaluation_support(strategy)

    # ── FIX 5: module NAME validity (typo guard) on every condition ───────────
    # A condition on an unknown/typo'd module NAME (not one of general/orderflow/
    # technical/depth) would silently degrade to False for an OPTIONAL condition
    # (A-LOW2 backtest↔live parity) — masking a config typo as a genuinely-inactive
    # module. Reject it loudly at load. NOTE: this is module-NAME validity, NOT
    # module ACTIVE-for-this-run — trigger_evaluator still handles the per-mode
    # active gate (e.g. 'depth' inactive in 'precise') separately.
    for ctx, cond in all_conditions:
        if cond.module not in KNOWN_MODULES:
            _fail(
                f"{ctx}: módulo '{cond.module}' desconocido "
                f"(condición '{cond.description}'); esperado uno de "
                f"{sorted(KNOWN_MODULES)}. ¿Typo? Un nombre de módulo inválido "
                f"degradaría la condición a False en silencio (paridad A-LOW2)."
            )

    # ── stop_loss REQUIRED + type whitelist ──────────────────────────────────
    # A3 defense-in-depth at load time: an ENTRY with an uncomputable stop is a
    # naked position. A YAML that OMITS stop_loss entirely would otherwise load
    # fine and then silently HOLD forever at runtime (the _evaluate A3 guard
    # downgrades every naked entry to HOLD). Convert that silent permanent-HOLD
    # into a LOUD load-time error: stop_loss must be present with a whitelisted
    # type, OR opt out explicitly via type: "none".
    if strategy.stop_loss is None:
        _fail(
            "falta stop_loss: toda estrategia debe declarar stop_loss con un type "
            f"de {sorted(VALID_STOP_LOSS_TYPES)} — o optar explícitamente por "
            "'none' (sin stop). Sin stop_loss cada entrada es una posición desnuda "
            "que el guard A3 degrada a HOLD permanente (config muerta silenciosa)."
        )
    if strategy.stop_loss.type not in VALID_STOP_LOSS_TYPES:
        _fail(
            f"stop_loss.type='{strategy.stop_loss.type}' no soportado; "
            f"esperado uno de {sorted(VALID_STOP_LOSS_TYPES)} "
            f"(cualquier otro deja el SL en None → entrada sin stop)"
        )
    for tp_field, tp_cfg in (
        ("take_profit", strategy.take_profit),
        ("take_profit_2", strategy.take_profit_2),
    ):
        if tp_cfg is not None and tp_cfg.type not in VALID_TAKE_PROFIT_TYPES:
            _fail(
                f"{tp_field}.type='{tp_cfg.type}' no soportado; "
                f"esperado uno de {sorted(VALID_TAKE_PROFIT_TYPES)}"
            )

    # ── A2: exit_config.tp1_close_pct sanity — reject dead 0% (and out-of-range) ──
    # A partial TP1 must close a positive slice of the position: valid range is
    # (0, 100] (100 = terminal full-qty TP1, a documented/used value — see
    # parity_test.yaml and the native bracket tests). The loader clamps to [0,100]
    # INCLUSIVE, so `tp1_close_pct: 0` loads and is then mishandled 3 DIFFERENT ways
    # across the lanes: compat `_partial_close` asserts `0 < close_pct < 100` →
    # AssertionError crash; native non-bracket → rounded qty 0 → TP1 never sets
    # tp1_hit → ExitManager re-fires TP1 every 5m bar; bracket lane → `float(... or
    # 100.0)` silently turns 0 into a FULL 100% close. Reject it loudly at load so it
    # can NEVER reach any lane. Read from the raw YAML (the user's literal value,
    # before the loader's clamp masks it). Absent → loader default 50.0 (valid).
    if isinstance(raw_data, dict):
        _raw_ec = raw_data.get("exit_config")
        if isinstance(_raw_ec, dict) and _raw_ec.get("tp1_close_pct") is not None:
            _raw_tp1 = _raw_ec.get("tp1_close_pct")
            try:
                _tp1_val = float(_raw_tp1)
            except (TypeError, ValueError):
                _fail(
                    f"exit_config.tp1_close_pct={_raw_tp1!r} no es un número; "
                    f"esperado un porcentaje en (0, 100]."
                )
            if not math.isfinite(_tp1_val) or _tp1_val <= 0 or _tp1_val > 100:
                _fail(
                    f"exit_config.tp1_close_pct={_raw_tp1!r} fuera de rango (0, 100]. "
                    f"Un TP1 parcial debe cerrar una fracción positiva de la posición: "
                    f"0 (o <= 0) es config muerta (no cierra nada) y los 3 carriles la "
                    f"tratan distinto (crash compat / re-fire nativo / cierre total en "
                    f"bracket); > 100 no tiene sentido (no se puede cerrar más del 100%). "
                    f"Usá 100 para un TP1 terminal de qty completa."
                )

    # ── min_required: coerce int + range 0..len(optional) ────────────────────
    n_optional = 0
    if strategy.optional_conditions is not None:
        n_optional = len(strategy.optional_conditions.conditions)
        raw_min_req = strategy.optional_conditions.min_required
        # Reject a fractional value (e.g. 1.5) instead of silently int()-truncating
        # it to 1 — a fractional min_required is a config typo, not a valid count.
        # An int-valued float (2.0) or an integer string ("2") is accepted and
        # normalized. bool is rejected (True/False is not a meaningful count).
        if isinstance(raw_min_req, bool):
            _fail(
                f"optional_conditions.min_required={raw_min_req!r} no es un entero "
                f"(bool no es un conteo válido)"
            )
        if isinstance(raw_min_req, float) and not raw_min_req.is_integer():
            _fail(
                f"optional_conditions.min_required={raw_min_req!r} no es un entero "
                f"(un conteo fraccionario no es válido)"
            )
        try:
            min_req = int(raw_min_req)
        except (TypeError, ValueError):
            _fail(
                f"optional_conditions.min_required="
                f"{strategy.optional_conditions.min_required!r} no es un entero"
            )
        strategy.optional_conditions.min_required = min_req
        if not (0 <= min_req <= n_optional):
            _fail(
                f"optional_conditions.min_required={min_req} fuera de rango "
                f"[0, {n_optional}] (hay {n_optional} condiciones opcionales)"
            )

    # ── FIX 1: no EFFECTIVE entry gate → reject (closes the always-fire hole) ─
    # A strategy fires when required_conditions (AND) pass AND optional_conditions
    # pass (>= min_required of N). Empty required is vacuously True — a LEGIT
    # N-of-M-only strategy — but ONLY when the optional gate is real
    # (min_required >= 1). If required is empty AND the optional gate is vacuous
    # too (no optional_conditions, OR min_required == 0), BOTH gates are vacuously
    # true → the strategy would emit an entry EVERY cycle with zero signal basis.
    # Before FIX 1 the legacy 'required-non-empty' error blocked this; A2 demoted
    # that error, so the canonical layer must reject it here at the SOURCE (guards
    # both /validate-yaml and the CLI loader).
    #
    # The two LEGIT cases stay valid:
    #   (a) empty required + min_required >= 1  → real N-of-M gate.
    #   (b) NON-empty required + min_required 0 → the required conditions ARE the
    #       gate (7 real YAMLs use min_required 0 as an optional booster).
    opt = strategy.optional_conditions
    no_effective_optional_gate = opt is None or opt.min_required == 0
    if not strategy.required_conditions and no_effective_optional_gate:
        if opt is None or n_optional == 0:
            _fail(
                "sin condiciones: no hay required_conditions ni optional_conditions "
                "efectivas — una estrategia sin ninguna condición nunca puede "
                "disparar (config muerta)"
            )
        _fail(
            "estrategia sin gate de entrada: required_conditions vacío y "
            "min_required=0 → dispararía en cada ciclo sin base de señal. "
            "Agregá al menos una required_condition o subí min_required a >= 1."
        )

    # An EXPLICITLY-empty allowed_market_modes is a DEAD strategy: the entry gate
    # (trigger_evaluator) requires context.market_mode in allowed_market_modes, so
    # [] can never match → the strategy NEVER enters. Symmetric with the "no entry
    # gate" reject above (dead config → fail-closed). Absent defaults to all 4 modes
    # (= no restriction), which is fine — only an explicit [] is rejected.
    if isinstance(raw_data.get("allowed_market_modes"), list) and not raw_data["allowed_market_modes"]:
        _fail(
            "allowed_market_modes vacío: la entrada exige context.market_mode ∈ "
            "allowed_market_modes → una lista vacía nunca matchea y la estrategia "
            "NUNCA entra (config muerta). Quitá el campo (= sin restricción de modo) "
            "o listá al menos un modo."
        )

    # ── position_size sanity (convergence sizing) ────────────────────────────
    # The validator otherwise has ZERO numeric checks on position_size. A degenerate
    # size (base_pct<=0, per_extra_optional<0, max_pct<base_pct) or a non-numeric
    # value ("5%") passes load, then downstream a computed size of 0.0/negative is
    # SILENTLY coerced to 1%/100% via `... or 1.0`/`... or 100.0` (simulator.py,
    # yaml_signal_strategy.py) — a sign-typo trades a silent 1% instead of failing
    # loud, and a string crashes live mid-session. Reject at load. Only the
    # convergence fields are validated (fixed_usd ignores base_pct/per/max, which
    # keep their harmless defaults). Absent position_size → convergence defaults
    # (all valid) → no false reject.
    # raw position_size dict (present-null → {}) — used to tell an EXPLICIT
    # max_pct apart from a parser DEFAULT (FIX 3 false-positive guard).
    raw_ps = raw_data.get("position_size") if isinstance(raw_data, dict) else None
    raw_ps = raw_ps if isinstance(raw_ps, dict) else {}

    ps = strategy.position_size
    if ps is not None and ps.sizing_mode == "convergence":
        for ps_field in ("base_pct", "per_extra_optional", "max_pct"):
            val = getattr(ps, ps_field)
            if not _is_number(val):
                _fail(
                    f"position_size.{ps_field}={val!r} no es un número finito "
                    f"(¿un string como '5%', o .nan/.inf?) — el sizing por "
                    f"convergencia lo usaría como valor numérico y fallaría en "
                    f"runtime."
                )
        if ps.base_pct <= 0:
            _fail(
                f"position_size.base_pct={ps.base_pct} debe ser > 0 (un base_pct "
                f"<= 0 produce un size muerto que el fallback `or 1.0` convierte "
                f"silenciosamente en 1%)."
            )
        if ps.per_extra_optional < 0:
            _fail(
                f"position_size.per_extra_optional={ps.per_extra_optional} no puede "
                f"ser negativo (un booster negativo reduce el size al sumar "
                f"convergencia — no tiene sentido)."
            )
        # FIX 3: only cross-check max_pct >= base_pct when max_pct was EXPLICITLY
        # written in the YAML. A partial `position_size: {base_pct: 5.0}` gets the
        # PARSER default max_pct (2.5) → cross-checking it would reject a value the
        # user never wrote, blaming a phantom cap. An explicit max_pct < base_pct
        # is still a real config error and is rejected.
        if "max_pct" in raw_ps and ps.max_pct < ps.base_pct:
            _fail(
                f"position_size.max_pct={ps.max_pct} < base_pct={ps.base_pct}: el "
                f"tope por debajo del base mata el sizing por convergencia "
                f"(min(max_pct, base + extras) queda clavado en max_pct)."
            )

    # FIX 2c: fixed_usd sizing has the SAME silent-coercion footgun as convergence
    # — a computed size of 0.0/negative/non-numeric fixed_usd_amount is masked by
    # a downstream `... or 100.0` fallback (yaml_signal_strategy.py). Validate it
    # is a finite number > 0 at load (rejects non-numeric string, null-coerced
    # default is fine, <= 0, NaN/Inf).
    if ps is not None and ps.sizing_mode == "fixed_usd":
        amt = ps.fixed_usd_amount
        if not _is_number(amt):
            _fail(
                f"position_size.fixed_usd_amount={amt!r} no es un número finito "
                f"(¿un string, null, o .nan/.inf?) — el sizing fixed_usd lo usaría "
                f"como monto y un valor inválido colapsaría al fallback `or 100.0` "
                f"en silencio o fallaría en runtime."
            )
        if amt <= 0:
            _fail(
                f"position_size.fixed_usd_amount={amt} debe ser > 0 (un monto <= 0 "
                f"produce un size muerto que el fallback `or 100.0` convierte "
                f"silenciosamente en 100 USD)."
            )

    # ── cooldown_seconds / max_daily_trades: coerce int, >= 0, warn on 0 ──────
    # Raw YAML absent `cooldown_seconds` defaults by evaluation mode: 1 s in
    # interval/on_change, 300 s in bar_close. The loader already applies this
    # on parse; applying it here too makes every raw-YAML validation path agree.
    if (
        isinstance(raw_data, dict)
        and raw_data
        and "cooldown_seconds" not in raw_data
    ):
        mode = getattr(getattr(strategy, "evaluation", None), "mode", "bar_close")
        strategy.cooldown_seconds = default_cooldown_seconds_for_mode(mode)
    for field_name in ("cooldown_seconds", "max_daily_trades"):
        try:
            coerced = int(getattr(strategy, field_name))
        except (TypeError, ValueError):
            _fail(f"{field_name}={getattr(strategy, field_name)!r} no es un entero")
        if coerced < 0:
            _fail(f"{field_name}={coerced} no puede ser negativo")
        setattr(strategy, field_name, coerced)

    if strategy.max_daily_trades == 0:
        logger.warning(
            "[%s] max_daily_trades=0 — la estrategia queda BLOQUEADA "
            "(0 trades/día permitidos). ¿Intencional?",
            name,
        )
    if strategy.cooldown_seconds == 0:
        logger.warning(
            "[%s] cooldown_seconds=0 — sin cooldown entre señales "
            "(puede re-disparar en cada barra). ¿Intencional?",
            name,
        )

    # ── allowed_market_modes ─────────────────────────────────────────────────
    # A bare string ("RANGE") instead of a list (["RANGE"]) would iterate
    # per-character below and reject 'R','A','N',… with a confusing message —
    # catch the shape up front with a clear error.
    if isinstance(strategy.allowed_market_modes, str):
        _fail(
            f"allowed_market_modes debe ser una lista de modos "
            f"(ej: ['RANGE']); recibido un string '{strategy.allowed_market_modes}'"
        )
    for mode in strategy.allowed_market_modes:
        if mode not in VALID_MARKET_MODES:
            _fail(
                f"allowed_market_modes: modo '{mode}' desconocido; "
                f"esperado uno de {sorted(VALID_MARKET_MODES)}"
            )

    # ── raw-dict-only warnings (non-fatal) ───────────────────────────────────
    if isinstance(raw_data, dict):
        if (
            raw_data.get("required_conditions") is not None
            and raw_data.get("entry_conditions") is not None
        ):
            logger.warning(
                "[%s] tanto required_conditions como entry_conditions (legacy) "
                "presentes — entry_conditions se IGNORA.",
                name,
            )

    # ── double-suffix trap: indicator already ends in _{tf} AND timeframe set ─
    def _warn_double_suffix(conds: List[SignalCondition | ExitCondition]) -> None:
        for cond in conds:
            tf = cond.timeframe
            if tf and isinstance(cond.indicator, str) and cond.indicator.endswith(f"_{tf}"):
                logger.warning(
                    "[%s] condición '%s': indicator='%s' ya termina en '_%s' Y "
                    "timeframe='%s' — el resolver concatenaría a '%s_%s' (doble sufijo → lookup muerto).",
                    name, cond.description, cond.indicator, tf, tf, cond.indicator, tf,
                )

    _warn_double_suffix(strategy.required_conditions)
    if strategy.optional_conditions is not None:
        _warn_double_suffix(strategy.optional_conditions.conditions)
    _warn_double_suffix(strategy.exit_conditions)

    return strategy
