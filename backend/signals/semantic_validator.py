"""Validador semántico de estrategias YAML — RTB-Flow v1.0.

Complementa al validador sintáctico (strategy_validator.py) con reglas
de coherencia basadas en el catálogo semántico (backend/llm/semantic_catalog.yaml).

Este módulo es STANDALONE: no depende del IndicatorRegistry runtime ni del
pipeline del generador. Puede importarse y ejecutarse de forma independiente.

Reglas implementadas
--------------------
R01  No MEZCLAR role_hint=trigger con otras required_conditions. Excepción
     mono-trigger: un único trigger como SOLA required está permitido (es la tesis).
R02  No 2+ required_conditions con la misma combinación (family, horizon).
R03  Al menos 1 required_condition con horizon en {scalping, intraday}.
R04  Conflictos incompatible_with: indicadores incompatibles no pueden coexistir
     en la misma estrategia.
R05  requires_context: si un indicador requiere contexto, al menos uno de los
     indicadores de contexto listados debe estar presente en la estrategia.
R06  Ningún indicador de role_hint=context puede usarse como required_condition.
R07  Advertencia cuando TODOS los horizons conocidos de required_conditions están
     en {macro, macro_context, intraday_long} — es decir, ninguno es scalping/
     intraday (la estrategia es demasiado lenta para el timing de entrada).
R08  Advertencia cuando la misma family aparece >2 veces en required_conditions
     (posible redundancia semántica fuerte).
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

import yaml

logger = logging.getLogger("signals.semantic_validator")

# ── Paths ──────────────────────────────────────────────────────────────────────

_DEFAULT_CATALOG_PATH = os.path.join(
    os.path.dirname(__file__), "..", "llm", "semantic_catalog.yaml"
)

# ── Constantes del schema ──────────────────────────────────────────────────────

VALID_HORIZONS: frozenset[str] = frozenset(
    {"scalping", "intraday", "intraday_long", "macro_context", "macro"}
)

VALID_FAMILIES: frozenset[str] = frozenset(
    {
        "orderflow_momentum",
        "orderflow_event",
        "orderflow_reversal",
        "volume_regime",
        "trade_activity",
        "price_level",
        "vwap_position",
        "volume_profile",
        "positioning",
        "open_interest",
        "depth_liquidity",
        "depth_manipulation",
        "market_structure",
        # Módulo 3.3 technical indicators (TechnicalIndicatorsActor). Split by
        # indicator type so the combinator treats them as diverse convergence
        # families instead of colliding with orderflow's market_structure.
        "technical_momentum",
        "technical_volatility",
        "technical_trend",
    }
)

VALID_ROLE_HINTS: frozenset[str] = frozenset({"trigger", "filter", "context", "either"})

# Horizontes que cuentan como "operativos rápidos" para la regla R03
FAST_HORIZONS: frozenset[str] = frozenset({"scalping", "intraday"})


# ── Modelos de resultado ───────────────────────────────────────────────────────


class Severity(str, Enum):
    """Severidad de un hallazgo de validación semántica."""

    ERROR = "ERROR"
    WARNING = "WARNING"


@dataclass
class SemanticIssue:
    """Entrada individual de error o advertencia semántica."""

    rule_id: str
    """Identificador de la regla violada (ej: 'R01')."""

    message: str
    """Descripción legible de la violación."""

    offending_indicators: list[str] = field(default_factory=list)
    """Nombres de los indicadores que provocan la violación."""

    severity: Severity = Severity.ERROR

    details: dict | None = None
    """Payload estructurado opcional con contexto adicional del issue.
    Para RA01 se usa ``RA01ObservabilityPayload.to_dict()``.
    Ninguna otra regla lo usa actualmente.
    """

    def __str__(self) -> str:  # pragma: no cover
        prefix = f"[{self.severity.value}][{self.rule_id}]"
        inds = f" (indicadores: {', '.join(self.offending_indicators)})" if self.offending_indicators else ""
        return f"{prefix} {self.message}{inds}"


@dataclass
class SemanticValidationResult:
    """Resultado completo de la validación semántica de una estrategia."""

    is_valid: bool
    """True si no hay errores (puede haber warnings)."""

    issues: list[SemanticIssue] = field(default_factory=list)
    """Lista de issues (errores y warnings)."""

    @property
    def errors(self) -> list[SemanticIssue]:
        """Filtra solo los issues de severidad ERROR."""
        return [i for i in self.issues if i.severity == Severity.ERROR]

    @property
    def warnings(self) -> list[SemanticIssue]:
        """Filtra solo los issues de severidad WARNING."""
        return [i for i in self.issues if i.severity == Severity.WARNING]

    def __bool__(self) -> bool:
        return self.is_valid


# ── Carga del catálogo semántico ──────────────────────────────────────────────


def load_semantic_catalog(catalog_path: str | None = None) -> dict[str, dict[str, Any]]:
    """Carga el catálogo semántico y retorna un lookup plano {nombre: entry}.

    Args:
        catalog_path: Ruta opcional al YAML del catálogo. Por defecto usa
                      backend/llm/semantic_catalog.yaml relativo a este módulo.

    Returns:
        dict nombre → dict con los campos semánticos del indicador.

    Raises:
        FileNotFoundError: Si el archivo no existe.
        yaml.YAMLError: Si el YAML es inválido.
    """
    path = catalog_path or _DEFAULT_CATALOG_PATH
    abs_path = os.path.abspath(path)

    with open(abs_path, encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)

    if not isinstance(raw, dict):
        raise ValueError(f"El catálogo semántico no tiene el formato esperado (dict raíz): {abs_path}")

    lookup: dict[str, dict[str, Any]] = {}
    for _module_key, entries in raw.items():
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name")
            if isinstance(name, str) and name.strip():
                lookup[name.strip()] = entry

    logger.debug("Catálogo semántico cargado: %d entradas desde %s", len(lookup), abs_path)
    return lookup


def load_semantic_catalog_module_map(catalog_path: str | None = None) -> dict[str, str]:
    """Carga el catálogo semántico y retorna {nombre: módulo_de_origen}.

    `load_semantic_catalog()` aplana todos los módulos (`orderflow:`,
    `general:`, `depth:`, ...) en un único lookup por nombre, descartando de
    qué módulo viene cada entrada — el YAML solo la conserva como la clave
    top-level bajo la que está anidada. Este helper preserva esa asociación
    para permitir validación module-aware (change: nautilus-vpin-indicator,
    fix JD F-B — ver strategy_validator._semantic_catalog_names_fallback()).

    Args:
        catalog_path: Ruta opcional al YAML del catálogo (igual que
                      load_semantic_catalog()).

    Returns:
        dict nombre → nombre del módulo top-level bajo el que está definido
        (ej: {"vpin_toxicity_active": "orderflow"}).

    Raises:
        FileNotFoundError: Si el archivo no existe.
        yaml.YAMLError: Si el YAML es inválido.
    """
    path = catalog_path or _DEFAULT_CATALOG_PATH
    abs_path = os.path.abspath(path)

    with open(abs_path, encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)

    if not isinstance(raw, dict):
        raise ValueError(f"El catálogo semántico no tiene el formato esperado (dict raíz): {abs_path}")

    module_map: dict[str, str] = {}
    for module_key, entries in raw.items():
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name")
            if isinstance(name, str) and name.strip():
                module_map[name.strip()] = module_key

    return module_map


# ── Helpers internos ───────────────────────────────────────────────────────────


def _collect_all_indicator_names(yaml_dict: dict) -> set[str]:
    """Recopila todos los nombres de indicadores usados en la estrategia (sin TF suffix)."""
    names: set[str] = set()

    def _add_from_list(conds: list[dict]) -> None:
        for c in conds:
            if isinstance(c, dict):
                ind = c.get("indicator")
                if isinstance(ind, str) and ind.strip():
                    names.add(ind.strip())

    req = yaml_dict.get("required_conditions")
    if isinstance(req, list):
        _add_from_list(req)

    opt = yaml_dict.get("optional_conditions")
    if isinstance(opt, dict):
        conds = opt.get("conditions", [])
        if isinstance(conds, list):
            _add_from_list(conds)

    return names


def _collect_required_indicator_names(yaml_dict: dict) -> list[str]:
    """Retorna lista (con duplicados) de nombres de indicadores requeridos."""
    names: list[str] = []
    req = yaml_dict.get("required_conditions")
    if isinstance(req, list):
        for c in req:
            if isinstance(c, dict):
                ind = c.get("indicator")
                if isinstance(ind, str) and ind.strip():
                    names.append(ind.strip())
    return names


def _lookup_entry(
    catalog: dict[str, dict[str, Any]],
    indicator_name: str,
    timeframe: str | None = None,
) -> dict[str, Any] | None:
    """Busca un indicador en el catálogo.

    Primero intenta el nombre exacto. Si no lo encuentra y hay timeframe,
    intenta nombre + '_' + timeframe (ej: 'delta' + '5m' → 'delta_5m').
    """
    entry = catalog.get(indicator_name)
    if entry is not None:
        return entry
    if timeframe:
        entry = catalog.get(f"{indicator_name}_{timeframe}")
        if entry is not None:
            return entry
    return None


def _resolve_strategy_indicators(
    yaml_dict: dict,
    catalog: dict[str, dict[str, Any]],
) -> list[tuple[str, dict[str, Any] | None, str]]:
    """Resuelve todos los indicadores de required_conditions con su entrada en el catálogo.

    Returns:
        Lista de tuplas (indicator_name, catalog_entry_or_None, context_path).
    """
    result: list[tuple[str, dict[str, Any] | None, str]] = []
    req = yaml_dict.get("required_conditions")
    if not isinstance(req, list):
        return result

    for i, cond in enumerate(req):
        if not isinstance(cond, dict):
            continue
        ind = cond.get("indicator", "")
        tf = cond.get("timeframe")
        if not isinstance(ind, str) or not ind.strip():
            continue
        ind = ind.strip()
        entry = _lookup_entry(catalog, ind, tf)
        result.append((ind, entry, f"required_conditions[{i}]"))

    return result


# ── Validador principal ────────────────────────────────────────────────────────


def validate_strategy_semantics(
    yaml_dict: dict,
    catalog: dict[str, dict[str, Any]] | None = None,
    catalog_path: str | None = None,
) -> SemanticValidationResult:
    """Valida la coherencia semántica de una estrategia YAML.

    Args:
        yaml_dict:    dict parseado del YAML de la estrategia.
        catalog:      Catálogo semántico ya cargado (lookup plano). Si se omite,
                      se carga automáticamente desde el path por defecto.
        catalog_path: Ruta alternativa al YAML del catálogo. Ignorado si `catalog` se provee.

    Returns:
        SemanticValidationResult con is_valid=True si no hay errores (ERRORs).
        Los warnings no afectan is_valid.
    """
    if catalog is None:
        catalog = load_semantic_catalog(catalog_path)

    issues: list[SemanticIssue] = []

    if not isinstance(yaml_dict, dict):
        issues.append(
            SemanticIssue(
                rule_id="R00",
                message="yaml_dict no es un dict — validación semántica abortada.",
                severity=Severity.ERROR,
            )
        )
        return SemanticValidationResult(is_valid=False, issues=issues)

    # Resolver indicadores requeridos con entradas del catálogo
    resolved = _resolve_strategy_indicators(yaml_dict, catalog)

    # L-4: hacer VISIBLE que las reglas R01-R08 saltan indicadores desconocidos
    # (`if entry is None: continue`). En los caminos canónicos strict/catálogo ya
    # rechazan los nombres inventados ANTES de esto, así que esto es defense-in-depth:
    # si algún path llegara acá sin pre-validar nombres, el WARNING lo delata en vez
    # de un "clean" silencioso (R03 incluso se auto-desactiva si TODOS son unknown).
    # dedup: _resolve_strategy_indicators puede repetir un nombre; mantener orden.
    _unresolved: list[str] = []
    for ind, entry, _ in resolved:
        if entry is None and ind not in _unresolved:
            _unresolved.append(ind)
    # Además de required (arriba), escanear optional + exit — un indicador
    # inventado en esos bloques también salta R01-R08 sin dejar rastro. GUARD
    # isinstance(list): un `exit_conditions: true`/`1` (escalar truthy no-iterable)
    # con `list += ...` lanzaría TypeError y abortaría el run entero.
    _extra_blocks: list = []
    _opt = yaml_dict.get("optional_conditions")
    if isinstance(_opt, dict):
        _opt_conds = _opt.get("conditions")
        if isinstance(_opt_conds, list):
            _extra_blocks += _opt_conds
    _exit_conds = yaml_dict.get("exit_conditions")
    if isinstance(_exit_conds, list):
        _extra_blocks += _exit_conds
    for _c in _extra_blocks:
        if not isinstance(_c, dict):
            continue
        _ci = _c.get("indicator")
        if not isinstance(_ci, str) or not _ci.strip():
            continue
        _ci = _ci.strip()
        if _lookup_entry(catalog, _ci, _c.get("timeframe")) is None and _ci not in _unresolved:
            _unresolved.append(_ci)
    if _unresolved:
        issues.append(
            SemanticIssue(
                rule_id="R00",
                message=(
                    "Indicadores no presentes en el catálogo semántico — las reglas "
                    f"R01-R08 no pueden evaluarlos: {_unresolved}. (Se asume que el "
                    "validador strict/catálogo ya los filtró en el path canónico.)"
                ),
                offending_indicators=list(_unresolved),
                severity=Severity.WARNING,
            )
        )

    # Conjunto plano de TODOS los indicadores en la estrategia (req + opt)
    # Contiene los nombres RAW del YAML (ej: "delta", "absorption_sell_cluster")
    all_names = _collect_all_indicator_names(yaml_dict)

    # ── R01: required no puede usar role_hint=trigger ─────────────────────────
    # Excepción: permitir un único trigger como SOLA required_condition
    # (modo mono-trigger). Cuando hay 2+ requireds, mezclar trigger+filter
    # diluye la señal; cuando es la única required, el trigger ES la tesis.
    required_count = len(yaml_dict.get("required_conditions", []) or [])
    for ind_name, entry, ctx in resolved:
        if entry is None:
            continue  # indicador no en catálogo, no podemos validar
        rh = entry.get("role_hint")
        if rh == "trigger" and ctx.startswith("required"):
            if required_count == 1:
                continue  # mono-trigger permitido
            issues.append(
                SemanticIssue(
                    rule_id="R01",
                    message=(
                        f"{ctx}: '{ind_name}' tiene role_hint=trigger y no puede "
                        "mezclarse con otras required_conditions (usar mono-trigger "
                        "como única required, o moverlo a optional_conditions)."
                    ),
                    offending_indicators=[ind_name],
                    severity=Severity.ERROR,
                )
            )

    # ── R06: required no puede usar role_hint=context ─────────────────────────
    for ind_name, entry, ctx in resolved:
        if entry is None:
            continue
        rh = entry.get("role_hint")
        if rh == "context":
            issues.append(
                SemanticIssue(
                    rule_id="R06",
                    message=(
                        f"{ctx}: '{ind_name}' tiene role_hint=context y no debe "
                        "usarse como required_condition (es informativo, no decisorio)."
                    ),
                    offending_indicators=[ind_name],
                    severity=Severity.ERROR,
                )
            )

    # ── R02: no 2+ required con la misma (family, horizon) ────────────────────
    seen_family_horizon: dict[tuple[str, str], list[str]] = {}
    for ind_name, entry, _ctx in resolved:
        if entry is None:
            continue
        family = entry.get("family")
        horizon = entry.get("horizon")
        if not isinstance(family, str) or not isinstance(horizon, str):
            continue
        key = (family, horizon)
        seen_family_horizon.setdefault(key, []).append(ind_name)

    for (family, horizon), names in seen_family_horizon.items():
        if len(names) >= 2:
            issues.append(
                SemanticIssue(
                    rule_id="R02",
                    message=(
                        f"required_conditions contiene {len(names)} indicadores de la misma "
                        f"familia='{family}' y horizon='{horizon}': {names}. "
                        "Esto introduce redundancia semántica — mover los extras a optional_conditions."
                    ),
                    offending_indicators=names,
                    severity=Severity.ERROR,
                )
            )

    # ── R03: al menos 1 required con horizon scalping o intraday ──────────────
    has_fast_horizon = any(
        entry is not None and entry.get("horizon") in FAST_HORIZONS
        for _, entry, _ in resolved
    )
    if not has_fast_horizon:
        # Solo aplicar R03 si hay algún required con entry en el catálogo
        # (si todos son desconocidos, no es culpa del schema semántico)
        has_any_known = any(entry is not None for _, entry, _ in resolved)
        if has_any_known:
            issues.append(
                SemanticIssue(
                    rule_id="R03",
                    message=(
                        "Ninguna required_condition tiene horizon=scalping o intraday. "
                        "RTB-Flow prioriza scalping/intradía — debe haber al menos un "
                        "required con horizonte operativo rápido."
                    ),
                    offending_indicators=[ind for ind, e, _ in resolved if e is not None],
                    severity=Severity.ERROR,
                )
            )

    # ── R04: conflictos incompatible_with ─────────────────────────────────────
    # Construir lookup completo de todos los indicadores (req + opt) con sus entradas
    all_resolved: list[tuple[str, dict[str, Any] | None]] = [
        (ind, entry) for ind, entry, _ in resolved
    ]
    # Agregar indicadores de optional_conditions
    opt_section = yaml_dict.get("optional_conditions")
    if isinstance(opt_section, dict):
        opt_conds = opt_section.get("conditions", [])
        if isinstance(opt_conds, list):
            for i, cond in enumerate(opt_conds):
                if not isinstance(cond, dict):
                    continue
                ind = cond.get("indicator", "")
                tf = cond.get("timeframe")
                if not isinstance(ind, str) or not ind.strip():
                    continue
                ind = ind.strip()
                entry = _lookup_entry(catalog, ind, tf)
                all_resolved.append((ind, entry))

    # Set de nombres RESUELTOS: incluye tanto el nombre raw del YAML como el nombre
    # que efectivamente matcheó en el catálogo (ej: "delta" raw → "delta_5m" resuelto).
    # Necesario para R04/R05: los campos incompatible_with y requires_context del catálogo
    # usan nombres resueltos (con sufijo _tf), mientras all_names usa nombres raw del YAML.
    all_resolved_names: set[str] = set(all_names)  # incluir raw siempre
    for _r_ind, _r_entry in all_resolved:
        if _r_entry is not None:
            _r_catalog_name = _r_entry.get("name")
            if isinstance(_r_catalog_name, str) and _r_catalog_name.strip():
                all_resolved_names.add(_r_catalog_name.strip())

    # Deduplicar pares ya reportados para no emitir el mismo conflicto dos veces
    _r04_seen: set[frozenset[str]] = set()

    for ind_name, entry in all_resolved:
        if entry is None:
            continue
        incompatible = entry.get("incompatible_with") or []
        if not isinstance(incompatible, list):
            continue
        for incompat in incompatible:
            if not isinstance(incompat, str):
                continue
            # buscar en cualquier punto de la estrategia (req + opt)
            # usando nombres resueltos para cubrir tanto "delta" como "delta_5m"
            if incompat in all_resolved_names:
                pair = frozenset({ind_name, incompat})
                if pair in _r04_seen:
                    continue  # ya reportado (relación bidireccional en el catálogo)
                _r04_seen.add(pair)
                issues.append(
                    SemanticIssue(
                        rule_id="R04",
                        message=(
                            f"'{ind_name}' y '{incompat}' son incompatibles "
                            "según el catálogo semántico y no pueden coexistir en la misma estrategia."
                        ),
                        offending_indicators=[ind_name, incompat],
                        severity=Severity.ERROR,
                    )
                )

    # ── R05: requires_context satisfecho ─────────────────────────────────────
    # Se evalúa sobre required Y optional: un indicador optional que declara
    # requires_context y no lo tiene también produce una señal ambigua. Antes R05
    # solo miraba required (cobertura parcial).
    _r05_scan: list[tuple[str, dict[str, Any] | None, str]] = list(resolved)
    if isinstance(opt_section, dict):
        _opt_conds = opt_section.get("conditions", [])
        if isinstance(_opt_conds, list):
            for _i, _cond in enumerate(_opt_conds):
                if not isinstance(_cond, dict):
                    continue
                _ind = _cond.get("indicator", "")
                _tf = _cond.get("timeframe")
                if not isinstance(_ind, str) or not _ind.strip():
                    continue
                _ind = _ind.strip()
                _r05_scan.append((_ind, _lookup_entry(catalog, _ind, _tf), f"optional_conditions[{_i}]"))

    for ind_name, entry, ctx in _r05_scan:
        if entry is None:
            continue
        req_ctx = entry.get("requires_context") or []
        if not isinstance(req_ctx, list) or not req_ctx:
            continue
        # Al menos uno de los indicadores de contexto debe estar en la estrategia
        # (en cualquier condición — req o opt), usando nombres resueltos para cubrir
        # tanto nombres raw del YAML como nombres con sufijo _tf del catálogo.
        satisfied = any(c in all_resolved_names for c in req_ctx if isinstance(c, str))
        if not satisfied:
            issues.append(
                SemanticIssue(
                    rule_id="R05",
                    message=(
                        f"'{ind_name}' (en {ctx}) requiere al menos uno de estos indicadores "
                        f"de contexto como condición: {req_ctx}. "
                        "Sin ellos la señal puede ser ambigua o poco fiable."
                    ),
                    offending_indicators=[ind_name],
                    severity=Severity.WARNING,  # warning: el uso es subóptimo pero no inválido
                )
            )

    # ── R07: advertencia si todos los horizons son macro (sin nada rápido) ────
    # Complementa R03 pero también cubre casos donde hay indicadores desconocidos
    # mezclados con macro conocidos.
    known_horizons = {
        entry.get("horizon")
        for _, entry, _ in resolved
        if entry is not None
    }
    all_macro = bool(known_horizons) and known_horizons.issubset({"macro", "macro_context", "intraday_long"})
    if all_macro:
        issues.append(
            SemanticIssue(
                rule_id="R07",
                message=(
                    f"Todos los required conocidos tienen horizons macro/intraday_long: {sorted(known_horizons)}. "
                    "Considera agregar al menos un indicador de scalping/intraday para guiar el timing de entrada."
                ),
                offending_indicators=[ind for ind, e, _ in resolved if e is not None],
                severity=Severity.WARNING,
            )
        )

    # ── R08: advertencia por redundancia de familia (>2 en required) ─────────
    family_counts: dict[str, list[str]] = {}
    for ind_name, entry, _ in resolved:
        if entry is None:
            continue
        family = entry.get("family")
        if isinstance(family, str):
            family_counts.setdefault(family, []).append(ind_name)

    for family, names in family_counts.items():
        if len(names) > 2:
            issues.append(
                SemanticIssue(
                    rule_id="R08",
                    message=(
                        f"La familia '{family}' aparece {len(names)} veces en required_conditions: "
                        f"{names}. Más de 2 indicadores de la misma familia sugiere redundancia semántica."
                    ),
                    offending_indicators=names,
                    severity=Severity.WARNING,
                )
            )

    is_valid = not any(i.severity == Severity.ERROR for i in issues)

    if issues:
        strategy_name = yaml_dict.get("name", "<sin nombre>")
        error_count = sum(1 for i in issues if i.severity == Severity.ERROR)
        warn_count = sum(1 for i in issues if i.severity == Severity.WARNING)
        logger.info(
            "Validación semántica '%s': %d error(es), %d advertencia(s). is_valid=%s",
            strategy_name, error_count, warn_count, is_valid,
        )
    else:
        logger.debug("Validación semántica '%s': OK", yaml_dict.get("name", "<sin nombre>"))

    return SemanticValidationResult(is_valid=is_valid, issues=issues)
