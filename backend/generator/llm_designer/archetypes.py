"""Arquetipos de estrategias para RTB-Flow v1.0 — LLM Designer.

Define estructuras ejecutables para los 4 arquetipos canónicos del sistema
de convergencia de indicadores.  Cada arquetipo codifica:
  - Las familias e horizontes obligatorios para sus required_conditions.
  - Las familias recomendadas (opcionales).
  - El horizonte de contexto macro mínimo recomendado.
  - Guía de dirección y lógica de trading en markdown para inyectar en el LLM.

API pública
-----------
  list_archetypes()                               -> list[str]
  get_archetype(name)                             -> StrategyArchetype
  filter_catalog_for_archetype(catalog, name)     -> dict[str, dict]
  render_archetype_prompt_section(name)           -> str (markdown)

Validación semántica extendida
-------------------------------
  validate_strategy_for_archetype(yaml_dict, archetype_name, catalog)
      -> SemanticValidationResult

El módulo es STANDALONE: no requiere IndicatorRegistry runtime ni pipeline del
generador activo.
"""

from __future__ import annotations

import logging
import textwrap
from dataclasses import dataclass, field
from typing import Any

from backend.signals.semantic_validator import (
    SemanticIssue,
    SemanticValidationResult,
    Severity,
    load_semantic_catalog,
    validate_strategy_semantics,
)

logger = logging.getLogger("generator.llm_designer.archetypes")


# ═══════════════════════════════════════════════════════════════════════════════
# Payload de observabilidad para RA01
# ═══════════════════════════════════════════════════════════════════════════════


@dataclass
class RA01ObservabilityPayload:
    """Payload estructurado que acompaña a cada fallo RA01.

    Se incluye en el campo ``details`` de los ``SemanticIssue`` RA01 y
    en el log estructurado de auditoría.  No modifica la lógica accept/reject.

    Attributes:
        archetype_name:             Nombre del arquetipo validado.
        required_family_missing:    Familia que falta en required_conditions (primer slot).
        required_role_missing:      Rol semántico del slot faltante como enum cerrado:
                                    'trigger' | 'filter' | 'context' | 'either' | None.
                                    None cuando el slot del arquetipo no declara rol explícito.
        required_slot_description:  Descripción humana del slot faltante (texto libre,
                                    preserva el campo ``description`` del FamilyHorizonSpec).
        required_horizon_missing:   Lista de horizontes aceptables para el slot faltante.
        available_candidates:       Mapeo slot → cantidad de candidatos disponibles en catálogo.
        proposed_names:             Nombres de indicadores propuestos por el LLM (required + optional).
        proposed_families:          Familias de los indicadores propuestos.
        proposed_roles:             Roles (role_hint) de los indicadores propuestos.
    """

    # Roles válidos para required_role_missing (enum cerrado)
    VALID_ROLES: frozenset[str] = field(
        default_factory=lambda: frozenset({"trigger", "filter", "context", "either"}),
        init=False,
        repr=False,
        compare=False,
    )

    archetype_name: str
    required_family_missing: str | None = None
    # role enum: 'trigger' | 'filter' | 'context' | 'either' | None
    required_role_missing: str | None = None
    # descripción humana del slot faltante (text libre del FamilyHorizonSpec.description)
    required_slot_description: str | None = None
    required_horizon_missing: list[str] = field(default_factory=list)
    available_candidates: dict[str, int] = field(default_factory=dict)
    proposed_names: list[str] = field(default_factory=list)
    proposed_families: list[str] = field(default_factory=list)
    proposed_roles: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        """Valida que required_role_missing sea un valor de enum válido o None."""
        _valid = frozenset({"trigger", "filter", "context", "either"})
        if self.required_role_missing is not None and self.required_role_missing not in _valid:
            raise ValueError(
                f"required_role_missing debe ser uno de {sorted(_valid)} o None, "
                f"got {self.required_role_missing!r}"
            )

    def to_dict(self) -> dict[str, Any]:
        """Serializa a dict para persistencia en SQLite o logging."""
        return {
            "archetype_name": self.archetype_name,
            "required_family_missing": self.required_family_missing,
            "required_role_missing": self.required_role_missing,
            "required_slot_description": self.required_slot_description,
            "required_horizon_missing": self.required_horizon_missing,
            "available_candidates": self.available_candidates,
            "proposed_names": self.proposed_names,
            "proposed_families": self.proposed_families,
            "proposed_roles": self.proposed_roles,
        }


# ═══════════════════════════════════════════════════════════════════════════════
# Modelos de datos
# ═══════════════════════════════════════════════════════════════════════════════


@dataclass
class FamilyHorizonSpec:
    """Especifica una combinación family+horizon que el arquetipo requiere o prefiere.

    Attributes:
        family:      Familia semántica del catálogo (valor cerrado).
        horizons:    Horizontes aceptables para esta familia en el arquetipo.
        min_count:   Número mínimo de indicadores de esta spec en required_conditions.
                     0 = solo recomendado (para filtro de catálogo pero no validación dura).
        description: Texto explicativo para el prompt.
    """

    family: str
    horizons: list[str]
    min_count: int = 1
    description: str = ""


@dataclass
class StrategyArchetype:
    """Define un arquetipo de estrategia con sus reglas semánticas.

    Attributes:
        name:                  Identificador único del arquetipo.
        display_name:          Nombre legible para mostrar en prompts/UI.
        description:           Descripción narrativa del tipo de setup que representa.
        logic_markdown:        Sección markdown con la lógica de trading para el LLM.
        required_families:     Specs de family/horizon que DEBEN estar presentes en
                               required_conditions (min_count >= 1 para validación dura).
        recommended_families:  Specs adicionales recomendadas para optional_conditions.
        forbidden_families:    Familias que NO deben aparecer en required_conditions
                               de este arquetipo (violan la tesis del trade).
        example_required_indicators:   Indicadores concretos del catálogo que ilustran
                               cómo construir las required_conditions.
        example_optional_indicators:   Indicadores concretos para optional_conditions.
    """

    name: str
    display_name: str
    description: str
    logic_markdown: str
    required_families: list[FamilyHorizonSpec] = field(default_factory=list)
    recommended_families: list[FamilyHorizonSpec] = field(default_factory=list)
    forbidden_families: list[str] = field(default_factory=list)
    example_required_indicators: list[dict[str, Any]] = field(default_factory=list)
    example_optional_indicators: list[dict[str, Any]] = field(default_factory=list)


# ═══════════════════════════════════════════════════════════════════════════════
# Definición de arquetipos
# ═══════════════════════════════════════════════════════════════════════════════

_ARCHETYPE_MOMENTUM_CONTINUATION = StrategyArchetype(
    name="momentum_continuation",
    display_name="Momentum Continuation",
    description=(
        "Detecta movimientos direccionales sostenidos y opera a favor del flujo. "
        "Requiere confirmación de momentum en timeframe de scalping/intraday mediante "
        "delta acumulado o CVD, y al menos un filtro de régimen de volumen que evite "
        "entrar en mercados secos. El contexto macro (4h/1D) filtra la dirección. "
        "Setup típico: BTC en rally con delta + CVD alcistas y volumen en expansión."
    ),
    logic_markdown=textwrap.dedent("""\
        ## Archetype: Momentum Continuation

        **Tesis:** El precio ya tiene momentum establecido. Entrar a favor, no contra.

        **Lógica de entrada:**
        - required: al menos 1 indicador de `orderflow_momentum` (scalping o intraday)
          con delta acumulado o ratio positivo (LONG) / negativo (SHORT).
        - required: al menos 1 indicador de `volume_regime` o `trade_activity`
          que confirme que el volumen NO está seco (no operar en mercado muerto).
        - optional: `orderflow_momentum` en macro_context para sesgo direccional macro.
        - optional: `vwap_position` o `volume_profile` para referencia de precio.

        **Señales de invalidación:**
        - Delta acumulado revierte.
        - Volumen colapsa (volume_regime = DRY / DEAD).
        - CVD pierde su tendencia.

        **Timeframes objetivo:** 5m (scalping), 15m (intradía).
        **Dirección:** LONG o SHORT según la dirección del momentum.
    """),
    required_families=[
        FamilyHorizonSpec(
            family="orderflow_momentum",
            horizons=["scalping", "intraday"],
            min_count=1,
            description="Delta acumulado o ratio en timeframe rápido",
        ),
        FamilyHorizonSpec(
            family="volume_regime",
            horizons=["scalping", "intraday"],
            min_count=1,
            description="Confirmar que el volumen está activo, no seco",
        ),
    ],
    recommended_families=[
        FamilyHorizonSpec(
            family="orderflow_momentum",
            horizons=["macro_context", "macro"],
            min_count=0,
            description="Sesgo macro de delta acumulado 4h/1D",
        ),
        FamilyHorizonSpec(
            family="vwap_position",
            horizons=["scalping", "intraday"],
            min_count=0,
            description="Precio respecto a VWAP como referencia",
        ),
        FamilyHorizonSpec(
            family="trade_activity",
            horizons=["scalping", "intraday"],
            min_count=0,
            description="Divergencia volumen/trades para calidad de la señal",
        ),
    ],
    forbidden_families=["orderflow_reversal", "depth_manipulation"],
    example_required_indicators=[
        {"module": "orderflow", "indicator": "delta_accum_24bars_5m",
         "operator": ">", "value": 0,
         "description": "Delta acum 8h 5m positivo"},
        {"module": "general", "indicator": "volume_5m_regime",
         "operator": "!=", "value": "DEAD",
         "description": "Volumen no muerto"},
    ],
    example_optional_indicators=[
        {"module": "orderflow", "indicator": "delta_accum_24bars_4h",
         "operator": ">", "value": 0,
         "description": "Sesgo macro delta 4h positivo"},
        {"module": "general", "indicator": "price_above_vwap_session",
         "operator": "==", "value": True,
         "description": "Precio sobre VWAP de sesión"},
        {"module": "general", "indicator": "trades_5m_vol_divergence",
         "operator": "==", "value": "WHALE",
         "description": "Divergencia institutional (WHALE)"},
    ],
)

_ARCHETYPE_MEAN_REVERSION_REJECTION = StrategyArchetype(
    name="mean_reversion_rejection",
    display_name="Mean Reversion / Rejection",
    description=(
        "Opera rebotes desde zonas de soporte/resistencia con evidencia de absorción "
        "o rechazo del precio. Requiere un indicador de orderflow_reversal (absorción "
        "o divergencia CVD) en timeframe rápido, combinado con un nivel de precio "
        "estructural (VWAP, perfil de volumen o nivel de precio). "
        "Evita usar momentum directo como required — la tesis es el RECHAZO, no la continuación."
    ),
    logic_markdown=textwrap.dedent("""\
        ## Archetype: Mean Reversion / Rejection

        **Tesis:** El precio llegó a un extremo y el mercado lo está rechazando.
        Entrar en la dirección del rechazo.

        **Lógica de entrada:**
        - required: al menos 1 indicador de `orderflow_reversal` (scalping/intraday)
          que muestre absorción activa o divergencia CVD en el punto de rechazo.
        - required: al menos 1 indicador de `vwap_position` o `volume_profile`
          que confirme la zona estructural (VWAP, VPOC, VAH/VAL).
        - optional: `depth_liquidity` (paredes de bid/ask) como evidencia adicional.
        - optional: `orderflow_momentum` macro_context para confirmar que el sesgo
          general es a favor del rebote (evitar fade contra la tendencia mayor).

        **Señales de invalidación:**
        - La absorción cede y el precio rompe el nivel (context_invalidation).
        - Delta acumulado en timeframe rápido revierte en contra.

        **Timeframes objetivo:** 5m (scalping), 15m (intradía).
        **Dirección:** LONG desde soporte, SHORT desde resistencia.
    """),
    required_families=[
        FamilyHorizonSpec(
            family="orderflow_reversal",
            horizons=["scalping", "intraday"],
            min_count=1,
            description="Absorción activa o divergencia CVD en el nivel",
        ),
        FamilyHorizonSpec(
            family="vwap_position",
            horizons=["scalping", "intraday", "intraday_long"],
            min_count=1,
            description="Precio en zona VWAP o perfil estructural",
        ),
    ],
    recommended_families=[
        FamilyHorizonSpec(
            family="depth_liquidity",
            horizons=["scalping"],
            min_count=0,
            description="Pared de liquidez que sustenta el rechazo",
        ),
        FamilyHorizonSpec(
            family="orderflow_momentum",
            horizons=["macro_context"],
            min_count=0,
            description="Sesgo macro para no fadear contra tendencia dominante",
        ),
        FamilyHorizonSpec(
            family="volume_profile",
            horizons=["intraday_long", "macro"],
            min_count=0,
            description="VPOC/VAH/VAL como referencia de nivel estructural",
        ),
    ],
    forbidden_families=["market_structure"],
    example_required_indicators=[
        {"module": "orderflow", "indicator": "absorption_buy_cluster_5m",
         "operator": "==", "value": True,
         "description": "Absorción compradora activa (longs absorbiendo vendedores en soporte)"},
        {"module": "general", "indicator": "price_above_vwap_session",
         "operator": "==", "value": False,
         "description": "Precio bajo VWAP — zona de soporte"},
    ],
    example_optional_indicators=[
        {"module": "depth", "indicator": "bid_wall_count",
         "operator": ">", "value": 0,
         "description": "Paredes de compra presentes"},
        {"module": "orderflow", "indicator": "delta_accum_24bars_4h",
         "operator": ">", "value": 0,
         "description": "Sesgo macro alcista (no fadear contra tendencia)"},
    ],
)

_ARCHETYPE_BREAKOUT_CONFIRMATION = StrategyArchetype(
    name="breakout_confirmation",
    display_name="Breakout Confirmation",
    description=(
        "Opera roturas confirmadas de niveles estructurales (máximos/mínimos de período, "
        "VWAP, perfiles de volumen). La clave es la CONFIRMACIÓN: no entrar en el primer "
        "tick de rotura sino esperar evidencia de volumen y order flow que validen el breakout. "
        "Se diferencia del momentum_continuation en que el catalizador es la rotura de un nivel "
        "específico, no el mantenimiento de un flujo ya establecido."
    ),
    logic_markdown=textwrap.dedent("""\
        ## Archetype: Breakout Confirmation

        **Tesis:** El precio rompió un nivel estructural clave con volumen real.
        Entrar en la dirección del breakout después de confirmación.

        **Lógica de entrada:**
        - required: al menos 1 indicador de `price_level` (scalping/intraday)
          con breakout confirmado de high/low del período anterior.
        - required: al menos 1 indicador de `orderflow_event` (scalping/intraday)
          que confirme el evento de rotura (sweep, volumen de breakout, etc.).
        - optional: `volume_regime` para confirmar que el volumen es HIGH o EXPLOSIVE.
        - optional: `orderflow_momentum` en scalping para confirmar dirección del flujo.
        - optional: evitar cuando `price_level` indica `false_breakout`.

        **Señales de invalidación:**
        - `price_high_{period}_breakout_false` o `price_low_{period}_breakout_false` = True.
        - Volumen colapsa en la barra de confirmación.

        **Timeframes objetivo:** 5m (scalping), 15m (intradía).
        **Dirección:** LONG en breakout alcista, SHORT en breakout bajista.
    """),
    required_families=[
        FamilyHorizonSpec(
            family="price_level",
            horizons=["scalping", "intraday"],
            min_count=1,
            description="Breakout confirmado de nivel estructural",
        ),
        FamilyHorizonSpec(
            family="orderflow_event",
            horizons=["scalping", "intraday"],
            min_count=1,
            description="Evento de volumen que confirma la rotura",
        ),
    ],
    recommended_families=[
        FamilyHorizonSpec(
            family="volume_regime",
            horizons=["scalping", "intraday"],
            min_count=0,
            description="Régimen de volumen HIGH/EXPLOSIVE en la rotura",
        ),
        FamilyHorizonSpec(
            family="orderflow_momentum",
            horizons=["scalping", "intraday"],
            min_count=0,
            description="Confirmación de flujo en la dirección del breakout",
        ),
        FamilyHorizonSpec(
            family="volume_profile",
            horizons=["scalping", "intraday"],
            min_count=0,
            description="VPOC/naked VPOC como objetivo o filtro del breakout",
        ),
    ],
    forbidden_families=["orderflow_reversal", "depth_manipulation"],
    example_required_indicators=[
        {"module": "general", "indicator": "price_high_daily_breakout",
         "operator": "==", "value": True,
         "description": "Breakout confirmado sobre máximo diario anterior (state machine persistente)"},
        {"module": "orderflow", "indicator": "sweep_direction",
         "operator": "==", "value": "UP",
         "description": "Sweep alcista confirma rotura (LONG)"},
    ],
    example_optional_indicators=[
        # Nota: operator "in" NO está soportado. Para varios valores, agregar UNA
        # condition por valor con operator "==" en optional_conditions (min_required=1).
        {"module": "general", "indicator": "volume_5m_regime",
         "operator": "==", "value": "HIGH",
         "description": "Volumen alto en la rotura (alternativa: agregar segunda condition con EXPLOSIVE)"},
        {"module": "orderflow", "indicator": "delta_accum_24bars_5m",
         "operator": ">", "value": 0,
         "description": "Delta acum confirma compras agresivas"},
    ],
)

_ARCHETYPE_POSITIONING_SQUEEZE_CONTINUATION = StrategyArchetype(
    name="positioning_squeeze_continuation",
    display_name="Positioning Squeeze Continuation",
    description=(
        "Opera cuando el posicionamiento institucional (OI + ratio L/S de top traders) "
        "está sesgado hacia un lado y comienza a comprimirse, creando condiciones para "
        "un movimiento explosivo al liquidar el lado equivocado. "
        "Requiere evidencia de positioning (OI, L/S ratio) combinada con señales de "
        "absorción en timeframe rápido que indiquen la dirección de la resolución."
    ),
    logic_markdown=textwrap.dedent("""\
        ## Archetype: Positioning Squeeze Continuation

        **Tesis:** El lado equivocado del mercado está atrapado. Cuando el precio
        se mueve en su contra, la liquidación en cascada amplifica el movimiento.

        **Lógica de entrada:**
        - required: al menos 1 indicador de `positioning` (macro_context o scalping)
          que muestre alineación o divergencia OI vs precio.
        - required: al menos 1 indicador de `orderflow_reversal` (scalping/intraday)
          que muestre absorción activa — el lado correcto está acumulando contra el atrapado.
        - optional: `open_interest` (macro_context) para confirmar dinámica de OI
          (OI cayendo = squeeze activo, OI subiendo = posiciones nuevas).
        - optional: `depth_manipulation` para detectar pulling/spoofing como señal precursora.

        **Señales de invalidación:**
        - OI vuelve a su estado neutral.
        - La absorción cede (context_invalidation).

        **Timeframes objetivo:** 5m/15m para timing, 4h para contexto de squeeze.
        **Dirección:** Contra el posicionamiento mayoritario atrapado.
    """),
    required_families=[
        FamilyHorizonSpec(
            family="positioning",
            horizons=["macro_context", "scalping", "intraday"],
            min_count=1,
            description="Alineación OI o divergencia L/S de institucionales",
        ),
        FamilyHorizonSpec(
            family="orderflow_reversal",
            horizons=["scalping", "intraday"],
            min_count=1,
            description="Absorción activa que indica acumulación contra el lado atrapado",
        ),
    ],
    recommended_families=[
        FamilyHorizonSpec(
            family="open_interest",
            horizons=["macro_context"],
            min_count=0,
            description="OI: dirección del cambio y divergencia vs precio",
        ),
        FamilyHorizonSpec(
            family="depth_manipulation",
            horizons=["scalping"],
            min_count=0,
            description="Pulling/spoofing como señal precursora del squeeze",
        ),
        FamilyHorizonSpec(
            family="orderflow_momentum",
            horizons=["scalping"],
            min_count=0,
            description="Delta rápido para timing de entrada en el squeeze",
        ),
    ],
    forbidden_families=["market_structure"],
    example_required_indicators=[
        {"module": "orderflow", "indicator": "oi_alignment_5m",
         "operator": "==", "value": "BULLISH",
         "description": "OI alineado con side alcista (LONG setup)"},
        {"module": "orderflow", "indicator": "absorption_buy_cluster_5m",
         "operator": "==", "value": True,
         "description": "Absorción compradora — longs acumulando contra shorts atrapados"},
    ],
    example_optional_indicators=[
        {"module": "general", "indicator": "oi_trend_4h",
         "operator": "==", "value": "falling",
         "description": "OI bajando = squeeze activo (shorts liquidándose)"},
        {"module": "depth", "indicator": "stacking_direction_signal",
         "operator": "==", "value": "BULLISH",
         "description": "Stacking de bids dominante = presión compradora en el squeeze"},
        {"module": "general", "indicator": "net_percentile_7d",
         "operator": ">=", "value": 90,
         "description": "Ratio L/S de Top Traders en extremo — positioning institucional sesgado"},
    ],
)


# ─── Registro central ─────────────────────────────────────────────────────────

_ARCHETYPES_REGISTRY: dict[str, StrategyArchetype] = {
    a.name: a
    for a in [
        _ARCHETYPE_MOMENTUM_CONTINUATION,
        _ARCHETYPE_MEAN_REVERSION_REJECTION,
        _ARCHETYPE_BREAKOUT_CONFIRMATION,
        _ARCHETYPE_POSITIONING_SQUEEZE_CONTINUATION,
    ]
}


# ═══════════════════════════════════════════════════════════════════════════════
# API pública — consulta de arquetipos
# ═══════════════════════════════════════════════════════════════════════════════


def list_archetypes() -> list[str]:
    """Retorna los nombres de todos los arquetipos registrados."""
    return list(_ARCHETYPES_REGISTRY.keys())


def get_archetype(name: str) -> StrategyArchetype:
    """Retorna el arquetipo por nombre.

    Args:
        name: Nombre del arquetipo (ver ``list_archetypes()``).

    Raises:
        KeyError: Si el arquetipo no existe.
    """
    if name not in _ARCHETYPES_REGISTRY:
        available = list(_ARCHETYPES_REGISTRY.keys())
        raise KeyError(
            f"Arquetipo '{name}' no encontrado. Disponibles: {available}"
        )
    return _ARCHETYPES_REGISTRY[name]


# ═══════════════════════════════════════════════════════════════════════════════
# API pública — filtrado de catálogo
# ═══════════════════════════════════════════════════════════════════════════════


def filter_catalog_for_archetype(
    catalog: dict[str, dict[str, Any]],
    archetype_name: str,
) -> dict[str, dict[str, Any]]:
    """Filtra el catálogo semántico para mostrar solo los indicadores relevantes
    para el arquetipo dado.

    La selección incluye indicadores con role_hint in {filter, either, trigger, context}
    en las familias e horizontes que el arquetipo declara como requeridos o recomendados.
    Los indicadores con role_hint=context se incluyen para que el LLM pueda usarlos en
    optional_conditions como confirmación informativa y para satisfacer requires_context.

    Args:
        catalog:        Catálogo semántico ya cargado (lookup plano {nombre: entry}).
                        Obtener con ``load_semantic_catalog()``.
        archetype_name: Nombre del arquetipo.

    Returns:
        Sub-diccionario del catálogo con solo los indicadores relevantes.
        Preserva la misma estructura {nombre: entry}.

    Raises:
        KeyError: Si el arquetipo no existe.
    """
    archetype = get_archetype(archetype_name)

    # Construir el conjunto de (family, horizon) que interesan al arquetipo
    relevant_specs: list[FamilyHorizonSpec] = (
        archetype.required_families + archetype.recommended_families
    )

    allowed_pairs: set[tuple[str, str]] = set()
    for spec in relevant_specs:
        for h in spec.horizons:
            allowed_pairs.add((spec.family, h))

    # Roles que pueden incluirse en el catálogo filtrado.
    # context se incluye para que el LLM pueda usarlos en optional_conditions
    # como confirmación informativa y satisfacer dependencias requires_context.
    # NUNCA deben ir en required_conditions (R06 lo rechaza).
    usable_roles: frozenset[str] = frozenset({"filter", "either", "trigger", "context"})

    filtered: dict[str, dict[str, Any]] = {}
    for name, entry in catalog.items():
        family = entry.get("family", "")
        horizon = entry.get("horizon", "")
        role = entry.get("role_hint", "")

        if (family, horizon) in allowed_pairs and role in usable_roles:
            filtered[name] = entry

    logger.debug(
        "filter_catalog_for_archetype('%s'): %d → %d indicadores",
        archetype_name,
        len(catalog),
        len(filtered),
    )
    return filtered


# ═══════════════════════════════════════════════════════════════════════════════
# API pública — render de prompt
# ═══════════════════════════════════════════════════════════════════════════════


def render_archetype_prompt_section(archetype_name: str) -> str:
    """Genera la sección markdown del arquetipo para inyectar en el prompt del LLM.

    La sección incluye:
    - Lógica de trading del arquetipo.
    - Familias e horizontes requeridos y recomendados.
    - Indicadores de ejemplo para required y optional_conditions.
    - Familias prohibidas en required_conditions.

    Args:
        archetype_name: Nombre del arquetipo.

    Returns:
        String markdown listo para insertar en un prompt de LLM.

    Raises:
        KeyError: Si el arquetipo no existe.
    """
    arch = get_archetype(archetype_name)

    lines: list[str] = [arch.logic_markdown.strip(), ""]

    # ── Familias requeridas ──
    if arch.required_families:
        lines.append("### Familias requeridas en `required_conditions`")
        lines.append("")
        for spec in arch.required_families:
            h_str = ", ".join(spec.horizons)
            lines.append(
                f"- **{spec.family}** (horizons: `{h_str}`) — {spec.description}"
            )
        lines.append("")

    # ── Familias recomendadas ──
    if arch.recommended_families:
        lines.append("### Familias recomendadas en `optional_conditions`")
        lines.append("")
        for spec in arch.recommended_families:
            h_str = ", ".join(spec.horizons)
            lines.append(
                f"- **{spec.family}** (horizons: `{h_str}`) — {spec.description}"
            )
        lines.append("")

    # ── Familias prohibidas ──
    if arch.forbidden_families:
        lines.append("### Familias PROHIBIDAS en `required_conditions` para este arquetipo")
        lines.append("")
        for fam in arch.forbidden_families:
            lines.append(f"- `{fam}`")
        lines.append("")

    # ── Atajo mono-trigger ────────────────────────────────────────────────────
    lines.append("### Atajo MONO-TRIGGER (override del arquetipo)")
    lines.append("")
    lines.append(
        "Si tu tesis es un ÚNICO indicador con `role_hint=trigger` (ej: "
        "`absorption_active_5m`, `oi_longs_exiting_5m`, `cvd_direction_5m`), "
        "podés usarlo como SOLA `required_condition` y dejar TODO lo demás "
        "(incluidas las familias requeridas del arquetipo) en `optional_conditions`. "
        "En ese caso el validador OMITE RA01 — el trigger ES la tesis. "
        "Esto reproduce la geometría validada del audit (PF 1.20+ en backtest)."
    )
    lines.append("")

    # ── Reglas de uso de indicadores context ──────────────────────────────────
    lines.append("### Reglas para indicadores `role_hint=context`")
    lines.append("")
    lines.append(
        "- **NUNCA** deben ir en `required_conditions` (el validador los rechaza con R06)."
    )
    lines.append(
        "- **PUEDEN** ir en `optional_conditions` como confirmación informativa del setup."
    )
    lines.append(
        "- **SATISFACEN** dependencias `requires_context` de otros indicadores que los referencian."
    )
    lines.append(
        "- Ejemplo válido: usar `delta_current_5m` (context) en optional para confirmar "
        "que la barra en formación va en la misma dirección que el setup."
    )
    lines.append("")

    # ── Indicadores de ejemplo ──
    if arch.example_required_indicators:
        lines.append("### Ejemplo de `required_conditions`")
        lines.append("```yaml")
        lines.append("required_conditions:")
        for ind in arch.example_required_indicators:
            if "timeframe" in ind:
                logger.warning(
                    "render_archetype_prompt_section('%s'): example_required_indicator '%s' "
                    "contiene campo 'timeframe' que ya no debe usarse — "
                    "el nombre del indicador debe incluir el TF directamente.",
                    archetype_name,
                    ind.get("indicator", "<desconocido>"),
                )
            lines.append(f"  - module: \"{ind.get('module', '')}\"")
            lines.append(f"    indicator: \"{ind.get('indicator', '')}\"")
            lines.append(f"    operator: \"{ind.get('operator', '>')}\"")
            lines.append(f"    value: {_yaml_value(ind.get('value', 0))}")
            lines.append(f"    description: \"{ind.get('description', '')}\"")
        lines.append("```")
        lines.append("")

    if arch.example_optional_indicators:
        lines.append("### Ejemplo de `optional_conditions`")
        lines.append("```yaml")
        lines.append("optional_conditions:")
        lines.append("  min_required: 1")
        lines.append("  conditions:")
        for ind in arch.example_optional_indicators:
            if "timeframe" in ind:
                logger.warning(
                    "render_archetype_prompt_section('%s'): example_optional_indicator '%s' "
                    "contiene campo 'timeframe' que ya no debe usarse — "
                    "el nombre del indicador debe incluir el TF directamente.",
                    archetype_name,
                    ind.get("indicator", "<desconocido>"),
                )
            lines.append(f"    - module: \"{ind.get('module', '')}\"")
            lines.append(f"      indicator: \"{ind.get('indicator', '')}\"")
            lines.append(f"      operator: \"{ind.get('operator', '>')}\"")
            lines.append(f"      value: {_yaml_value(ind.get('value', 0))}")
            lines.append(f"      description: \"{ind.get('description', '')}\"")
        lines.append("```")
        lines.append("")

    return "\n".join(lines)


def _yaml_value(v: Any) -> str:
    """Serializa un valor Python a representación YAML inline."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return f'"{v}"'
    if isinstance(v, list):
        inner = ", ".join(f'"{x}"' if isinstance(x, str) else str(x) for x in v)
        return f"[{inner}]"
    return str(v)


# ═══════════════════════════════════════════════════════════════════════════════
# Validación semántica extendida — con arquetipo
# ═══════════════════════════════════════════════════════════════════════════════

# ID de la regla de arquetipo
_RULE_ARCHETYPE = "RA01"


def validate_strategy_for_archetype(
    yaml_dict: dict,
    archetype_name: str,
    catalog: dict[str, dict[str, Any]] | None = None,
    catalog_path: str | None = None,
) -> SemanticValidationResult:
    """Valida una estrategia YAML contra las reglas semánticas base MÁS las del arquetipo.

    Reutiliza ``validate_strategy_semantics`` (R01-R08) y agrega la regla RA01:

    RA01 — Archetype Match: Las required_conditions deben cubrir todas las
    FamilyHorizonSpec con min_count >= 1 del arquetipo solicitado.

    Args:
        yaml_dict:       Dict parseado del YAML de la estrategia.
        archetype_name:  Nombre del arquetipo a verificar.
        catalog:         Catálogo semántico ya cargado. Si se omite, se carga automáticamente.
        catalog_path:    Ruta alternativa al YAML del catálogo.

    Returns:
        SemanticValidationResult con todos los issues (R01-R08 + RA01).
        is_valid=False si hay algún ERROR (incluyendo RA01).

    Raises:
        KeyError: Si ``archetype_name`` no existe.
    """
    # 1. Validación semántica base (R01-R08)
    if catalog is None:
        catalog = load_semantic_catalog(catalog_path)

    base_result = validate_strategy_semantics(yaml_dict, catalog=catalog)

    # 2. Obtener el arquetipo — KeyError si no existe (propagamos intencionalmente)
    archetype = get_archetype(archetype_name)

    # 3. Recopilar indicadores de required_conditions con sus entradas del catálogo
    req_conds = yaml_dict.get("required_conditions") if isinstance(yaml_dict, dict) else []
    if not isinstance(req_conds, list):
        req_conds = []

    # Modo mono-trigger: 1 sola required y es role=trigger.
    # En ese modo la tesis ES el trigger; el arquetipo no debe imponer familias
    # adicionales en required (las familias macro del arquetipo van en optional).
    _is_mono_trigger = False
    if len(req_conds) == 1 and isinstance(req_conds[0], dict):
        _ind = req_conds[0].get("indicator", "").strip()
        _tf = req_conds[0].get("timeframe")
        _entry = catalog.get(_ind) or (catalog.get(f"{_ind}_{_tf}") if _tf else None)
        if _entry and _entry.get("role_hint") == "trigger":
            _is_mono_trigger = True

    if _is_mono_trigger:
        # Saltar RA01 — mono-trigger es un patrón válido independiente del arquetipo.
        return base_result

    # Recopilar indicadores propuestos por el LLM (required + optional) para el payload
    _proposed_names: list[str] = []
    _proposed_families: list[str] = []
    _proposed_roles: list[str] = []
    for _cond_list in [
        req_conds,
        (yaml_dict.get("optional_conditions") or {}).get("conditions", [])
        if isinstance(yaml_dict.get("optional_conditions"), dict)
        else [],
    ]:
        for _cond in _cond_list:
            if not isinstance(_cond, dict):
                continue
            _ind = _cond.get("indicator", "").strip()
            if not _ind:
                continue
            _proposed_names.append(_ind)
            _tf = _cond.get("timeframe")
            _entry = catalog.get(_ind) or (catalog.get(f"{_ind}_{_tf}") if _tf else None)
            if _entry:
                _proposed_families.append(_entry.get("family", ""))
                _proposed_roles.append(_entry.get("role_hint", ""))

    # Para cada spec requerida con min_count >= 1, verificar cobertura
    archetype_issues: list[SemanticIssue] = []

    for spec in archetype.required_families:
        if spec.min_count < 1:
            continue  # solo recomendado, no validar duramente

        # Contar indicadores de required que coinciden con esta spec
        count = 0
        for cond in req_conds:
            if not isinstance(cond, dict):
                continue
            ind_name = cond.get("indicator", "").strip()
            if not ind_name:
                continue
            tf = cond.get("timeframe")
            entry = catalog.get(ind_name) or (
                catalog.get(f"{ind_name}_{tf}") if tf else None
            )
            if entry is None:
                continue
            fam = entry.get("family", "")
            hor = entry.get("horizon", "")
            if fam == spec.family and hor in spec.horizons:
                count += 1

        if count < spec.min_count:
            # Contar candidatos disponibles en el catálogo para el slot faltante
            _slot_key = f"{spec.family}:{','.join(spec.horizons)}"
            # Solo roles genuinamente usables como required_condition JUNTO a otras:
            # 'context' lo rechaza R06 en required, y 'trigger' solo vale como mono-
            # trigger (única required) — contar ambos como candidatos para un slot
            # FALTANTE (que se agrega a un set de requireds ya existente) es cobertura
            # optimista: guiaría al LLM a picks que fallan R01/R06 en la misma pasada.
            _USABLE_AS_EXTRA_REQUIRED = {"filter", "either"}
            # M-5: además del rol, excluir keys que están DEAD en Cribado
            # (funding_/refreshing_/técnicas ADR-0012/familias depth no porteadas).
            # is_cribado_supported hace los checks name-based module-agnósticos, así
            # que el módulo best-effort del entry alcanza para detectar las muertas.
            from backend.generator.nautilus_indicator_gate import is_cribado_supported
            _candidates_count = sum(
                1
                for _name, _e in catalog.items()
                if _e.get("family") == spec.family
                and _e.get("horizon") in spec.horizons
                and _e.get("role_hint") in _USABLE_AS_EXTRA_REQUIRED
                and is_cribado_supported(_e.get("module") or "", _name)
            )
            _available_candidates: dict[str, int] = {_slot_key: _candidates_count}

            # required_role_missing: rol enum cerrado del slot faltante.
            # FamilyHorizonSpec no declara un rol explícito, así que None.
            # La descripción humana va en required_slot_description.
            _payload = RA01ObservabilityPayload(
                archetype_name=archetype_name,
                required_family_missing=spec.family,
                required_role_missing=None,  # FamilyHorizonSpec no tiene role_hint explícito
                required_slot_description=spec.description,
                required_horizon_missing=list(spec.horizons),
                available_candidates=_available_candidates,
                proposed_names=list(_proposed_names),
                proposed_families=list(_proposed_families),
                proposed_roles=list(_proposed_roles),
            )

            archetype_issues.append(
                SemanticIssue(
                    rule_id=_RULE_ARCHETYPE,
                    message=(
                        f"Arquetipo '{archetype_name}' requiere al menos {spec.min_count} "
                        f"required_condition de familia='{spec.family}' con horizon en "
                        f"{spec.horizons}. Encontrado: {count}. "
                        f"({spec.description})"
                    ),
                    offending_indicators=[],
                    severity=Severity.ERROR,
                    details=_payload.to_dict(),
                )
            )

    # 4. Verificar familias prohibidas en required_conditions
    for cond in req_conds:
        if not isinstance(cond, dict):
            continue
        ind_name = cond.get("indicator", "").strip()
        if not ind_name:
            continue
        tf = cond.get("timeframe")
        entry = catalog.get(ind_name) or (
            catalog.get(f"{ind_name}_{tf}") if tf else None
        )
        if entry is None:
            continue
        fam = entry.get("family", "")
        if fam in archetype.forbidden_families:
            archetype_issues.append(
                SemanticIssue(
                    rule_id=_RULE_ARCHETYPE,
                    message=(
                        f"Arquetipo '{archetype_name}': la familia '{fam}' está "
                        f"prohibida en required_conditions de este arquetipo. "
                        f"Indicador ofensor: '{ind_name}'."
                    ),
                    offending_indicators=[ind_name],
                    severity=Severity.ERROR,
                )
            )

    # 5. Combinar resultados
    all_issues = base_result.issues + archetype_issues
    is_valid = not any(i.severity == Severity.ERROR for i in all_issues)

    if archetype_issues:
        # Sumarizar available_candidates de todos los issues RA01
        _total_candidates = sum(
            sum((i.details or {}).get("available_candidates", {}).values())
            for i in archetype_issues
            if i.rule_id == _RULE_ARCHETYPE
        )
        _missing_slots = [
            (i.details or {}).get("required_family_missing", "?")
            for i in archetype_issues
            if i.rule_id == _RULE_ARCHETYPE
        ]
        logger.info(
            "validate_strategy_for_archetype('%s', archetype='%s'): %d issue(s) RA01 "
            "— missing_slots=%s available_candidates_count=%d",
            yaml_dict.get("name", "<sin nombre>") if isinstance(yaml_dict, dict) else "?",
            archetype_name,
            len(archetype_issues),
            _missing_slots,
            _total_candidates,
        )

    return SemanticValidationResult(is_valid=is_valid, issues=all_issues)
