"""Carga estrategias desde archivos YAML."""
from __future__ import annotations

import os
from typing import Dict, List, Optional

import yaml

from backend_nautilus.signals.models import (
    ExitCondition,
    ExitConfig,
    OptionalConditionsConfig,
    PositionSizeConfig,
    SignalCondition,
    StopLossConfig,
    Strategy,
    TakeProfitConfig,
)
from backend_nautilus.signals.strategy_validator import (
    StrategyValidationError,
    precheck_raw_strategy_shapes,
    validate_and_normalize_strategy,
)
from backend_nautilus.utils.logger import get_logger

logger = get_logger("signals.strategy_loader")


def load_strategies(
    strategies_dir: str,
    strategy_name: Optional[str] = None,
) -> Dict[str, Strategy]:
    """Carga estrategias .yaml de un directorio.

    Si strategy_name no es None, solo carga el archivo cuyo nombre de archivo
    (sin extensión) coincida exactamente con strategy_name.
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
        except StrategyValidationError:
            # FAIL CLOSED: una estrategia con config estructuralmente inválida
            # NO se salta en silencio — se propaga para abortar la carga. Un
            # sistema de trading no arranca con una estrategia inválida.
            raise
        except Exception as exc:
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

    return strategies


def _load_condition(c: dict) -> SignalCondition:
    """Parsea una condición individual de señal."""
    return SignalCondition(
        module=c["module"],
        indicator=c["indicator"],
        operator=c["operator"],
        value=c["value"],
        description=c["description"],
        timeframe=c.get("timeframe"),
    )


def _load_from_file(filepath: str) -> Strategy | None:
    """Parsea un archivo YAML en un objeto Strategy (parse + validación)."""
    with open(filepath, encoding="utf-8") as f:
        data = yaml.safe_load(f)

    if not data:
        return None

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
    ps_data = data.get("position_size", {})

    sizing_mode = ps_data.get("sizing_mode", "convergence")

    if sizing_mode == "fixed_usd":
        position_size = PositionSizeConfig(
            sizing_mode="fixed_usd",
            fixed_usd_amount=float(ps_data.get("fixed_usd_amount", 100.0)),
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
        cooldown_seconds=data.get("cooldown_seconds", 300),
        max_daily_trades=data.get("max_daily_trades", 10),
        primary_timeframe=data.get("primary_timeframe", "5m"),
        tags=data.get("tags", []),
        exit_config=exit_config,
    )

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

    activation_rr = float(trailing.get("activation_rr", 1.0))
    if activation_rr <= 0:
        logger.warning("[%s] trailing.activation_rr debe ser > 0, usando 1.0", strategy_name)
        activation_rr = 1.0

    tp1_close_pct = float(ec.get("tp1_close_pct", 50.0))
    tp1_close_pct = max(0.0, min(100.0, tp1_close_pct))

    max_hold = int(ec.get("max_hold_seconds", 0))
    if max_hold < 0:
        logger.warning("[%s] max_hold_seconds no puede ser negativo, usando 0", strategy_name)
        max_hold = 0

    # Backward compat: contrary_exit en YAML → ignored (campo removido)
    # No hacer nada con él, solo ignorarlo si existe

    return ExitConfig(
        trailing_enabled=bool(trailing.get("enabled", False)),
        trailing_type=str(trailing.get("type", "structure")),
        trailing_activation_rr=activation_rr,
        trailing_pct=float(trailing.get("pct", 0.3)),
        trailing_use_vpoc=bool(trailing.get("use_vpoc", True)),
        trailing_use_swing=bool(trailing.get("use_swing", True)),
        trailing_offset_pct=float(trailing.get("offset_pct", 0.05)),
        tp1_close_pct=tp1_close_pct,
        exit_on_context_invalidation=bool(ec.get("context_invalidation", True)),
        max_hold_seconds=max_hold,
        exit_on_exhaustion=bool(ec.get("exit_on_exhaustion", False)),
    )
