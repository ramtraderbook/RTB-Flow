"""Carga estrategias desde archivos YAML."""
from __future__ import annotations

import os
import hashlib
from dataclasses import dataclass
from types import MappingProxyType
from typing import Dict, List, Mapping, Optional

import yaml

from backend_nautilus.signals.execution_config import parse_execution_config
from backend_nautilus.signals.models import (
    DEFAULT_L2_UPDATE_MS,
    VALID_L2_UPDATE_MS,
    EvaluationConfig,
    ExitCondition,
    ExitConfig,
    OptionalConditionsConfig,
    PositionSizeConfig,
    SignalCondition,
    StopLossConfig,
    Strategy,
    TakeProfitConfig,
    default_cooldown_seconds_for_mode,
)
from backend_nautilus.signals.strategy_validator import (
    StrategyValidationError,
    precheck_raw_strategy_shapes,
    validate_and_normalize_strategy,
    validate_execution_evaluation_support,
    validate_intrabar_comparison_support,
)
from backend_nautilus.utils.logger import get_logger

logger = get_logger("signals.strategy_loader")


@dataclass(frozen=True)
class LoadedStrategy:
    """Immutable live-run authority for one parsed YAML file."""

    strategies: Mapping[str, Strategy]
    raw_bytes: bytes
    sha256: str
    file_stem: str
    yaml_name: str
    macro_entry_gate_enabled: bool


def load_loaded_strategy(filepath: str) -> LoadedStrategy:
    """Read, parse, and hash one YAML file exactly once for a live session."""
    with open(filepath, "rb") as strategy_file:
        raw_bytes = strategy_file.read()
    data = yaml.safe_load(raw_bytes)
    reject_duplicate_evaluation_keys(raw_bytes, data, source=filepath)
    strategy = parse_strategy_dict(data, source=filepath)
    if strategy is None:
        raise ValueError(f"Strategy YAML is empty: {filepath}")
    strategy = validate_and_normalize_strategy(strategy, data, source=filepath)
    strategy.freeze_macro_entry_gate_authority()
    filename = os.path.basename(filepath)
    return LoadedStrategy(
        strategies=MappingProxyType({strategy.name: strategy}),
        raw_bytes=raw_bytes,
        sha256=hashlib.sha256(raw_bytes).hexdigest(),
        file_stem=os.path.splitext(filename)[0],
        yaml_name=strategy.name,
        macro_entry_gate_enabled=strategy.macro_entry_gate_enabled,
    )


def load_strategies(
    strategies_dir: str,
    strategy_name: Optional[str] = None,
    strict: bool = False,
) -> Dict[str, Strategy]:
    """Carga estrategias .yaml de un directorio.

    Si strategy_name no es None, solo carga el archivo cuyo nombre de archivo
    (sin extensión) coincida exactamente con strategy_name.

    ``strict`` (default False) controls the failure mode of a NAMED
    (single-strategy) request whose file raises an unexpected error:
      - False (DEFAULT, tolerant): skip-with-error-log — the SAME behavior the
        whole-directory load has. This is what the Cribado BATCH evaluator and
        every shared caller (YAMLSignalStrategy, engine_runner) rely on: ONE
        malformed candidate among hundreds must NOT abort the entire screening
        run. This applies UNIFORMLY to BOTH generic build errors (yaml syntax,
        TypeError) AND StrategyValidationError (structural config error, e.g.
        base_pct<=0, bad fixed_usd_amount, NaN/Inf sizing) — otherwise a single
        malformed candidate could still abort the batch via the validation
        exception channel.
      - True (fail-closed): re-raise for a named-strategy request that could not
        be built (ValueError for generic errors, the original
        StrategyValidationError for structural config errors). Only the
        SINGLE-RUN CLI entrypoints (run_backtest_nautilus / run_live_nautilus)
        opt into this — a malformed/missing REQUESTED strategy must fail loud,
        not silently run 0 signals.
    A whole-directory load (``strategy_name is None``) is ALWAYS tolerant,
    regardless of ``strict``.
    """
    strategies: Dict[str, Strategy] = {}
    # name → filename de la primera estrategia cargada con ese nombre, para
    # detectar colisiones de `name` entre archivos distintos.
    name_to_file: Dict[str, str] = {}
    duplicates: list[tuple[str, str, str]] = []  # (name, primer_archivo, archivo_dup)

    if not os.path.isdir(strategies_dir):
        logger.warning("Directorio de estrategias no encontrado: %s", strategies_dir)
        return strategies

    # sorted(): os.listdir() no garantiza orden (varía cross-platform / filesystem).
    # Si dos estrategias disparan en la misma barra, el orden de carga determina
    # cuál "gana" (break aguas arriba) — debe ser determinístico bit-exact.
    for filename in sorted(os.listdir(strategies_dir)):
        if not filename.endswith(".yaml") and not filename.endswith(".yml"):
            continue
        filepath = os.path.join(strategies_dir, filename)

        if strategy_name is not None:
            basename = os.path.splitext(filename)[0]
            if basename != strategy_name:
                continue

        try:
            strategy = _load_from_file(filepath)
            if strategy:
                if strategy.name in name_to_file:
                    # Colisión de nombre entre dos archivos: config ambigua.
                    # Se registra y NO se sobrescribe; la carga aborta fail-closed
                    # tras el loop (ver abajo). En un sistema con capital real no
                    # se arranca con una elección silenciosa entre dos estrategias.
                    duplicates.append(
                        (strategy.name, name_to_file[strategy.name], filename)
                    )
                    continue
                name_to_file[strategy.name] = filename
                strategies[strategy.name] = strategy
                logger.info("Estrategia cargada: %s", strategy.name)
        except StrategyValidationError as exc:
            # Structural config error (bad operator, SL-TP type, base_pct<=0, bad
            # fixed_usd_amount, NaN/Inf sizing, allowed_market_modes=[], etc.).
            # Gated on the SAME `strict` knob as the generic except below:
            #   - strict=True + named request (single-run CLI) → re-raise loud,
            #     so a malformed REQUESTED strategy fails closed (a trading system
            #     must not start on an invalid strategy).
            #   - tolerant default (Cribado BATCH loop / whole-directory load) →
            #     skip-with-error-log. ONE structurally-invalid candidate (e.g. an
            #     LLM-generated YAML with base_pct: -1) must NEVER abort a
            #     100-1000 strategy screen via this exception channel.
            if strict and strategy_name is not None:
                raise
            logger.error(
                "Estrategia inválida (validación) en %s, se omite: %s",
                filename,
                exc,
            )
            continue
        except Exception as exc:
            # A SINGLE-strategy request (strategy_name set) that matches THIS file
            # failed with an unexpected error (yaml.safe_load syntax error,
            # TypeError, etc.) → the requested strategy could NOT be built.
            #
            # Only re-raise when strict=True (single-run CLI): returning {} there
            # would make a single-strategy backtest "succeed" with 0 signals —
            # indistinguishable from "no edge". The DEFAULT (strict=False) stays
            # tolerant: the Cribado BATCH loops load_strategies(..., strategy_name)
            # over hundreds of candidates, and one malformed YAML must NOT abort
            # the whole screening run. The whole-directory load (no strategy_name)
            # is likewise tolerant, always.
            if strict and strategy_name is not None:
                raise ValueError(
                    f"Error al cargar la estrategia solicitada '{strategy_name}' "
                    f"({filename}): {exc}"
                ) from exc
            logger.error("Error al cargar estrategia %s: %s", filename, exc)

    if duplicates:
        detail = "; ".join(
            f"'{name}' ({first} vs {dup})" for name, first, dup in duplicates
        )
        raise ValueError(
            "Nombres de estrategia duplicados (config ambigua — fail-closed, no se "
            f"carga ninguna estrategia): {detail}. Renombrá o eliminá los archivos "
            "en conflicto."
        )

    # JD3-001: strict honors the docstring's "malformed/MISSING requested strategy
    # must fail loud" promise at the loader level too. A named strict request that
    # loaded nothing (file absent, or present-but-empty YAML) would otherwise return
    # {} silently → a single-run CLI would "succeed" with 0 signals. The CLIs already
    # pre-check existence via _find_strategy_file, but this makes the loader itself
    # fail-closed for any future strict caller. Tolerant default (batch) is untouched.
    if strict and strategy_name is not None and not strategies:
        raise ValueError(
            f"Estrategia solicitada '{strategy_name}' no encontrada o vacía en "
            f"{strategies_dir} (strict) — no se puede continuar con 0 estrategias."
        )

    # S32: load_strategies stays tolerant of mixed `evaluation` settings so a
    # whole directory can be inspected/loaded. Running strategies with different
    # settings in one YAMLSignalStrategy still fails closed in
    # uniform_evaluation_config() (called from the strategy runtime before any
    # evaluation).
    return strategies


def uniform_evaluation_config(strategies) -> EvaluationConfig:
    """Return the shared evaluation config; reject mixed settings fail-closed."""
    values = list(strategies.values()) if isinstance(strategies, Mapping) else list(strategies)
    if not values:
        return EvaluationConfig()
    entries = []
    for strategy in values:
        validate_intrabar_comparison_support(strategy)
        ev = getattr(strategy, "evaluation", None) or EvaluationConfig()
        mode = getattr(ev, "mode", "bar_close")
        interval = getattr(ev, "interval_seconds", None) if mode == "interval" else None
        l2_update_ms = None
        if mode in ("interval", "on_change"):
            l2_update_ms = getattr(ev, "l2_update_ms", None)
            if l2_update_ms is None:
                l2_update_ms = DEFAULT_L2_UPDATE_MS
        entries.append(((mode, interval, l2_update_ms), getattr(strategy, "name", "?") or "?"))
    distinct = {setting for setting, _ in entries}
    if len(distinct) > 1:
        def _setting_label(setting) -> str:
            mode, interval, l2_update_ms = setting
            label = f"interval:{interval}s" if mode == "interval" else mode
            if l2_update_ms is not None:
                label += f",l2_update_ms:{l2_update_ms}"
            return label

        detail = ", ".join(
            f"'{name}'=" + _setting_label(setting)
            for setting, name in entries
        )
        raise ValueError(
            "Configuración de evaluación (evaluation) mixta en la misma corrida "
            f"(no soportada): {detail}. Usá el mismo evaluation en todas las "
            "estrategias o ejecutá una estrategia por vez."
        )
    mode, interval, l2_update_ms = entries[0][0]
    return EvaluationConfig(
        mode=mode, interval_seconds=interval, l2_update_ms=l2_update_ms,
    )


def reject_duplicate_evaluation_keys(raw_yaml, data, *, source: str = "?") -> None:
    """Reject duplicate/merge keys affecting the top-level `evaluation` mapping (S2).

    yaml.safe_load silently keeps the last duplicate key and resolves YAML merge
    keys (`<<`), so only the raw YAML node tree can see them. Inspection is scoped
    to `evaluation` (direct keys, its mapping, and evaluation entries supplied by
    top-level merges); every other YAML section keeps its existing parse behavior.
    Strategies without `evaluation` skip compose entirely.
    """
    if not isinstance(data, dict) or "evaluation" not in data:
        return
    try:
        root = yaml.compose(raw_yaml, Loader=yaml.SafeLoader)
    except yaml.YAMLError:
        return  # yaml.safe_load raises the normal syntax error
    if not isinstance(root, yaml.MappingNode):
        return
    name = data.get("name", source)

    def _is_eval_key(node) -> bool:
        return (
            isinstance(node, yaml.ScalarNode)
            and getattr(node, "tag", None) != "tag:yaml.org,2002:merge"
            and node.value == "evaluation"
        )

    def _is_merge_key(node) -> bool:
        return isinstance(node, yaml.ScalarNode) and (
            getattr(node, "tag", None) == "tag:yaml.org,2002:merge"
        )

    def _fail_duplicate(detail: str) -> None:
        raise StrategyValidationError(
            f"Strategy '{name}': evaluation tiene clave(s) duplicada(s): {detail}"
        )

    def _fail_merge() -> None:
        raise StrategyValidationError(
            f"Strategy '{name}': evaluation usa una clave de merge ('<<') no "
            "soportada; tampoco se permiten claves duplicadas (merge/duplicate key)"
        )

    safe_constructor = yaml.constructor.SafeConstructor()

    def _constructed_key(node):
        # SafeConstructor.flatten_mapping normalizes `!!value` keys to str before
        # constructing mapping keys; mirror that value semantics here.
        if (
            isinstance(node, yaml.ScalarNode)
            and getattr(node, "tag", None) == "tag:yaml.org,2002:value"
        ):
            return node.value
        try:
            return safe_constructor.construct_object(node, deep=True)
        except Exception:
            if isinstance(node, yaml.ScalarNode):
                return (getattr(node, "tag", None), node.value)
            return ("node", yaml.serialize(node))

    def _check_evaluation_mapping(value_node) -> None:
        if not isinstance(value_node, yaml.MappingNode):
            return
        duplicates: list[str] = []
        seen = []
        for inner_key, inner_val in value_node.value:
            if _is_merge_key(inner_key):
                _fail_merge()
            key_value = _constructed_key(inner_key)
            label = inner_key.value if isinstance(inner_key, yaml.ScalarNode) else "?"
            if any(key_value == prior for prior in seen):
                if label not in duplicates:
                    duplicates.append(label)
            seen.append(key_value)
        if duplicates:
            detail = ", ".join(repr(item) for item in duplicates)
            _fail_duplicate(detail)

    direct_eval_values = []
    merged_eval_values = []

    def _collect_from_merge_value(node, stack: set[int]) -> list:
        """Collect `evaluation` value nodes through merges at any depth."""
        found = []
        if isinstance(node, yaml.SequenceNode):
            for item in node.value:
                found.extend(_collect_from_merge_value(item, stack))
            return found
        if not isinstance(node, yaml.MappingNode):
            return found
        node_id = id(node)
        if node_id in stack:
            return found
        stack.add(node_id)
        try:
            for k, v in node.value:
                if _is_merge_key(k):
                    found.extend(_collect_from_merge_value(v, stack))
                elif _is_eval_key(k):
                    found.append(v)
        finally:
            stack.remove(node_id)
        return found

    for key_node, value_node in root.value:
        if _is_merge_key(key_node):
            merged_eval_values.extend(_collect_from_merge_value(value_node, set()))
        elif _is_eval_key(key_node):
            direct_eval_values.append(value_node)

    if len(direct_eval_values) > 1:
        _fail_duplicate("'evaluation' (nivel superior)")
    if len(direct_eval_values) + len(merged_eval_values) > 1:
        _fail_duplicate("'evaluation' (nivel superior / merge)")

    for value_node in (*direct_eval_values, *merged_eval_values):
        _check_evaluation_mapping(value_node)


# Backward-compatible private alias used by existing loader calls/tests.
_reject_duplicate_evaluation_keys = reject_duplicate_evaluation_keys


def _parse_evaluation_config(raw: object, strategy_name: str) -> EvaluationConfig:
    """Parse/validate the optional top-level `evaluation` YAML mapping (S2/S12)."""
    def _fail(msg: str):
        raise StrategyValidationError(f"Strategy '{strategy_name}': evaluation {msg}")

    if not isinstance(raw, dict):
        _fail(f"debe ser un mapping (dict); recibido {type(raw).__name__} ({raw!r})")
    allowed_keys = {"mode", "interval_seconds", "l2_update_ms"}
    unknown = [key for key in raw if key not in allowed_keys]
    if unknown:
        unknown_repr = ", ".join(sorted(repr(key) for key in unknown))
        _fail(
            f"tiene clave(s) desconocida(s): {unknown_repr}; "
            "permitidas: ['mode', 'interval_seconds']"
        )
    if "mode" not in raw:
        _fail("requiere el campo mode ('bar_close' | 'interval' | 'on_change')")
    mode = raw["mode"]
    if mode not in ("bar_close", "interval", "on_change"):
        _fail(
            f"mode={mode!r} inválido; esperado 'bar_close', 'interval' o 'on_change'"
        )

    def _parse_l2_update_ms() -> int:
        if "l2_update_ms" not in raw:
            return DEFAULT_L2_UPDATE_MS
        value = raw["l2_update_ms"]
        if type(value) is not int:
            _fail(
                f"l2_update_ms={value!r} debe ser un entero múltiplo de 100 entre "
                "100 y 500; recibido "
                f"{type(value).__name__}"
            )
        if value not in VALID_L2_UPDATE_MS:
            _fail(
                f"l2_update_ms={value} debe ser un entero múltiplo de 100 entre "
                "100 y 500"
            )
        return value

    if mode == "bar_close":
        if "interval_seconds" in raw:
            _fail(
                "interval_seconds solo es válido con mode='interval'; con "
                "mode='bar_close' no se debe declarar"
            )
        if "l2_update_ms" in raw:
            _fail(
                "l2_update_ms solo es válido con mode='interval' o "
                "mode='on_change'; con mode='bar_close' no se debe declarar"
            )
        return EvaluationConfig(mode="bar_close")

    if mode == "on_change":
        if "interval_seconds" in raw:
            _fail(
                "mode='on_change' no acepta interval_seconds; "
                "usá evaluation: {mode: on_change, l2_update_ms: 100..500}"
            )
        return EvaluationConfig(
            mode="on_change", l2_update_ms=_parse_l2_update_ms(),
        )

    if "interval_seconds" not in raw:
        _fail("con mode='interval' requiere interval_seconds (entero, divisor de 300)")
    interval = raw["interval_seconds"]
    if type(interval) is int:
        if interval < 1:
            _fail(f"interval_seconds={interval} debe ser >= 1")
        if 300 % interval != 0:
            _fail(f"interval_seconds={interval} debe ser divisor de 300")
    elif not (type(interval) is float and interval == 0.5):
        _fail(
            f"interval_seconds={interval!r} debe ser un entero >= 1 divisor de 300; "
            f"recibido {type(interval).__name__}"
        )
    return EvaluationConfig(
        mode="interval",
        interval_seconds=interval,
        l2_update_ms=_parse_l2_update_ms(),
    )


def parse_evaluation_config(raw: object, strategy_name: str = "?") -> EvaluationConfig:
    """Public parser/validator for a raw YAML `evaluation` mapping (same rules as loader)."""
    return _parse_evaluation_config(raw, strategy_name)


def _load_condition(c: dict) -> SignalCondition:
    """Parsea una condición individual de señal."""
    return SignalCondition(
        module=c["module"],
        indicator=c["indicator"],
        operator=c["operator"],
        value=c.get("value"),
        description=c["description"],
        timeframe=c.get("timeframe"),
        value_indicator=c.get("value_indicator"),
        value_timeframe=c.get("value_timeframe"),
        value_lag_evaluations=c.get("value_lag_evaluations"),
        only_at_close=c.get("only_at_close"),
    )


def _load_from_file(filepath: str) -> Strategy | None:
    """Parsea un archivo YAML en un objeto Strategy (parse + validación)."""
    with open(filepath, encoding="utf-8") as f:
        raw_text = f.read()
    data = yaml.safe_load(raw_text)

    if not data:
        return None

    reject_duplicate_evaluation_keys(raw_text, data, source=filepath)
    strategy = parse_strategy_dict(data, source=filepath)
    if strategy is None:
        return None

    # ── Validación load-time (FAIL CLOSED) ────────────────────────────────────
    # Normaliza direction/min_required/cooldown/max_daily y rechaza cualquier
    # config estructuralmente inválida (operador/tipo SL-TP/market mode/rango/
    # stop_loss ausente).
    return validate_and_normalize_strategy(strategy, data, source=filepath)


def parse_strategy_dict(data: dict, source: str = "?") -> Strategy | None:
    """Construye un objeto Strategy (SIN validar) desde un dict YAML ya parseado.

    Corre precheck_raw_strategy_shapes() PRIMERO, de modo que las formas
    malformadas (stop_loss escalar, condición sin 'module', etc.) fallan con un
    StrategyValidationError claro en vez de un TypeError/KeyError opaco durante
    la construcción. Retorna None para data vacía.

    Compartido por _load_from_file (motor) y la pre-flight de la API
    (/validate-yaml + backtest inline) para que ambos rechacen exactamente lo
    mismo que el loader rechazaría en runtime.
    """
    if not data:
        return None

    strategy_name = data.get("name", source)

    # Shape precheck (fail-closed) ANTES de construir cualquier config.
    precheck_raw_strategy_shapes(data, strategy_name)
    execution_kwargs = {}
    if "execution" in data:
        try:
            execution_kwargs["execution"] = parse_execution_config(data["execution"])
        except ValueError as exc:
            raise StrategyValidationError(f"Strategy '{strategy_name}': {exc}") from exc
    evaluation_config = (
        _parse_evaluation_config(data["evaluation"], strategy_name)
        if "evaluation" in data
        else EvaluationConfig()
    )

    # ── Parsear required_conditions ───────────────────────────────────────────
    # Nuevo formato: required_conditions
    # Backward compat: entry_conditions → treated as required_conditions
    raw_required = data.get("required_conditions")
    if raw_required is None:
        # Backward compat: entry_conditions → required_conditions
        raw_required = data.get("entry_conditions", [])

    required_conditions: List[SignalCondition] = []
    for c in raw_required:
        required_conditions.append(_load_condition(c))

    # ── Parsear optional_conditions ───────────────────────────────────────────
    optional_conditions: Optional[OptionalConditionsConfig] = None
    raw_optional = data.get("optional_conditions")
    if raw_optional is not None:
        min_required = raw_optional.get("min_required", 1)
        conditions = [_load_condition(c) for c in raw_optional.get("conditions", [])]
        optional_conditions = OptionalConditionsConfig(
            min_required=min_required,
            conditions=conditions,
        )

    # ── Parsear exit_conditions ───────────────────────────────────────────────
    exit_conditions = [
        ExitCondition(
            module=c["module"],
            indicator=c["indicator"],
            operator=c["operator"],
            value=c["value"],
            description=c["description"],
            timeframe=c.get("timeframe"),
        )
        for c in data.get("exit_conditions", [])
    ]

    # ── Parsear stop_loss ─────────────────────────────────────────────────────
    # Prioridad: top-level `stop_loss:` (formato canónico) → `exit_config.stop_loss` (formato LLM).
    raw_ec = data.get("exit_config") or {}
    stop_loss = None
    sl = data.get("stop_loss") or raw_ec.get("stop_loss")
    if sl:
        stop_loss = StopLossConfig(
            type=sl["type"],
            value=sl.get("value", 0.5),
            indicator=sl.get("indicator"),
            module=sl.get("module"),
            offset_pct=sl.get("offset_pct", 0.1),
        )

    # ── Parsear take_profit ───────────────────────────────────────────────────
    # Prioridad: top-level `take_profit:` → `exit_config.tp1_rr` (LLM schema, R:R multiple).
    take_profit = None
    if tp := data.get("take_profit"):
        take_profit = TakeProfitConfig(
            type=tp["type"],
            value=tp.get("value", 2.0),
            indicator=tp.get("indicator"),
            module=tp.get("module"),
        )
    elif (tp1_rr := raw_ec.get("tp1_rr")) is not None:
        take_profit = TakeProfitConfig(type="rr_ratio", value=float(tp1_rr))

    # ── Parsear take_profit_2 ─────────────────────────────────────────────────
    take_profit_2 = None
    if tp2 := data.get("take_profit_2"):
        take_profit_2 = TakeProfitConfig(
            type=tp2["type"],
            value=tp2.get("value", 3.0),
            indicator=tp2.get("indicator"),
            module=tp2.get("module"),
        )
    elif (tp2_rr := raw_ec.get("tp2_rr")) is not None:
        take_profit_2 = TakeProfitConfig(type="rr_ratio", value=float(tp2_rr))

    # ── Parsear position_size ─────────────────────────────────────────────────
    # A PRESENT-but-null `position_size:` returns None (not absent), and
    # None.get(...) raises AttributeError → the strategy is silently dropped
    # (directory load) or raised (strict). Coerce present-None → {} so it falls
    # through to the backward-compat convergence defaults, same as absent.
    ps_data = data.get("position_size") or {}

    sizing_mode = ps_data.get("sizing_mode", "convergence")

    if sizing_mode == "fixed_usd":
        # Null-coerce fixed_usd_amount: a present-null `fixed_usd_amount:` returns
        # None and an eager float(None) would raise TypeError → the strategy is
        # silently dropped. Coerce present-None → the default (100.0), same class
        # of fix as the exit_config `_num` fields. A NON-numeric value (a string
        # like "100") is passed through UNCHANGED (no eager float) so the Group E
        # validator can reject it with a clear, strategy-named message instead of
        # crashing opaquely here (mirrors how convergence base_pct/max_pct flow).
        raw_fixed = ps_data.get("fixed_usd_amount")
        position_size = PositionSizeConfig(
            sizing_mode="fixed_usd",
            fixed_usd_amount=100.0 if raw_fixed is None else raw_fixed,
        )
    elif "base_pct" in ps_data or "per_extra_optional" in ps_data or "max_pct" in ps_data:
        # Formato convergencia explícito
        position_size = PositionSizeConfig(
            sizing_mode="convergence",
            base_pct=ps_data.get("base_pct", 1.0),
            per_extra_optional=ps_data.get("per_extra_optional", 0.25),
            max_pct=ps_data.get("max_pct", 2.5),
        )
    else:
        # Backward compat: sin campos de modo → convergencia con defaults
        position_size = PositionSizeConfig(
            sizing_mode="convergence",
            base_pct=5.0,
            per_extra_optional=2.0,
            max_pct=10.0,
        )

    # ── Parsear exit_config ───────────────────────────────────────────────────
    exit_config = _parse_exit_config(data, strategy_name)

    strategy = Strategy(
        name=strategy_name,
        version=str(data.get("version", "2.0")),
        description=data.get("description", ""),
        direction=data.get("direction", ""),
        enabled=data.get("enabled", True),
        required_conditions=required_conditions,
        optional_conditions=optional_conditions,
        exit_conditions=exit_conditions,
        stop_loss=stop_loss,
        take_profit=take_profit,
        take_profit_2=take_profit_2,
        position_size=position_size,
        # `.get(key, default)` only applies the default when the key is ABSENT, not
        # when it's present with value None (`allowed_market_modes:` with no value,
        # or `null`). Coerce present-None → the 4-mode default too, so a null never
        # reaches the `for mode in allowed_market_modes` loop as a raw None (which
        # would TypeError and get silently swallowed by load_strategies' generic
        # except). An explicit [] stays [] and is rejected by validate_and_normalize.
        allowed_market_modes=(
            data.get("allowed_market_modes")
            if data.get("allowed_market_modes") is not None
            else ["TRENDING_BULLISH", "TRENDING_BEARISH", "RANGE", "TRANSITION"]
        ),
        cooldown_seconds=data.get(
            "cooldown_seconds",
            default_cooldown_seconds_for_mode(evaluation_config.mode),
        ),
        max_daily_trades=data.get("max_daily_trades", 10),
        primary_timeframe=data.get("primary_timeframe", "5m"),
        tags=data.get("tags", []),
        exit_config=exit_config,
        macro_entry_gate_enabled=data.get("macro_entry_gate_enabled", True),
        **execution_kwargs,
    )
    strategy.evaluation = evaluation_config
    validate_intrabar_comparison_support(strategy)
    validate_execution_evaluation_support(strategy)

    # Unvalidated — caller runs validate_and_normalize_strategy().
    return strategy


def _parse_exit_config(data: dict, strategy_name: str = "?") -> ExitConfig:
    """Parsea la sección exit_config del YAML en un ExitConfig.

    Si la sección no existe, retorna ExitConfig() con defaults (backward compat).
    """
    ec = data.get("exit_config") or {}
    trailing = ec.get("trailing") or {}
    # LLM schema flat: exit_config.trailing_type / trailing_pct / trailing_activation_rr
    flat_tt = ec.get("trailing_type")
    if flat_tt is not None:
        trailing.setdefault("type", flat_tt)
        # If user specifies a trailing_type at exit_config level, treat as enabled.
        trailing.setdefault("enabled", True)
    if (flat_tp := ec.get("trailing_pct")) is not None:
        trailing.setdefault("pct", flat_tp)
    if (flat_arr := ec.get("trailing_activation_rr")) is not None:
        trailing.setdefault("activation_rr", flat_arr)

    # `.get(key, default)` only applies the default when the key is ABSENT — a key
    # PRESENT with value None (`max_hold_seconds:` with no value, or an explicit
    # `null`) returns None, and int(None)/float(None) raises TypeError. That would
    # be swallowed by load_strategies' generic except → the strategy is SILENTLY
    # dropped. Coerce present-None → the same default as absent (same fix class as
    # allowed_market_modes at parse_strategy_dict).
    def _num(d: dict, key: str, default, cast):
        v = d.get(key)
        return default if v is None else cast(v)

    activation_rr = _num(trailing, "activation_rr", 1.0, float)
    if activation_rr <= 0:
        logger.warning("[%s] trailing.activation_rr debe ser > 0, usando 1.0", strategy_name)
        activation_rr = 1.0

    tp1_close_pct = _num(ec, "tp1_close_pct", 50.0, float)
    tp1_close_pct = max(0.0, min(100.0, tp1_close_pct))

    max_hold = _num(ec, "max_hold_seconds", 0, int)
    if max_hold < 0:
        logger.warning("[%s] max_hold_seconds no puede ser negativo, usando 0", strategy_name)
        max_hold = 0

    # Backward compat: contrary_exit en YAML → ignored (campo removido)
    # No hacer nada con él, solo ignorarlo si existe

    return ExitConfig(
        trailing_enabled=bool(trailing.get("enabled", False)),
        trailing_type=str(trailing.get("type", "structure")),
        trailing_activation_rr=activation_rr,
        trailing_pct=_num(trailing, "pct", 0.3, float),
        trailing_use_vpoc=bool(trailing.get("use_vpoc", True)),
        trailing_use_swing=bool(trailing.get("use_swing", True)),
        trailing_offset_pct=_num(trailing, "offset_pct", 0.05, float),
        tp1_close_pct=tp1_close_pct,
        # Default `True` mirrored in backend/generator/llm_designer/exit_policy.py::
        # LOADER_DEFAULT_WHEN_ABSENT and locked by
        # backend/tests/test_exit_policy_enforcement.py — do not change one without
        # the other.
        exit_on_context_invalidation=bool(ec.get("context_invalidation", True)),
        max_hold_seconds=max_hold,
        exit_on_exhaustion=bool(ec.get("exit_on_exhaustion", False)),
    )
