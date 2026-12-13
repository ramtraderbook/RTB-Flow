"""
Modelos del LLM Designer — RTB-Flow v1.0

Define los dataclasses del loop autónomo de generación de estrategias:
  DesignerConfig  — parámetros del loop (presupuesto, paciencia, dry-run, etc.)
  IterationOutcome — resultado de una iteración individual
  StopReason      — razón de detención del loop
  LoopSummary     — resumen final del loop completo
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from backend.generator.features import GeneratorFeatures


# ─── Enums ────────────────────────────────────────────────────────────────────


class StopReason(str, Enum):
    """Razones por las que el loop puede detenerse."""
    TARGET_REACHED      = "target_reached"      # Se alcanzaron N estrategias aprobadas
    MAX_ITERATIONS      = "max_iterations"      # Se agotaron todas las iteraciones del run
    BUDGET_EXCEEDED     = "budget_exceeded"     # Se superó el presupuesto USD
    BUDGET_RESERVATION_EXHAUSTED = "budget_reservation_exhausted"  # La próxima llamada cruzaría el límite
    MAX_FAILURES        = "max_failures"        # Demasiados fallos consecutivos
    PATIENCE_REACHED    = "patience_reached"    # N iteraciones sin mejorar el mejor fitness
    STOPPED             = "stopped"             # stop() llamado externamente
    ERROR               = "error"              # Error fatal no recuperable
    PROVIDER_UNAVAILABLE = "provider_unavailable"  # Provider LLM inaccesible N veces consecutivas
    REPEATED_ABSTENTION = "repeated_abstention"


class IterationOutcome(str, Enum):
    """Resultado de una iteración individual."""
    PASS          = "pass"           # Fitness aprobado
    FAIL_FITNESS  = "fail_fitness"   # Backtest OK pero no pasó fitness
    FAIL_BACKTEST = "fail_backtest"  # Backtest falló (datos, replay error)
    FAIL_PARSE    = "fail_parse"     # YAML inválido o no parseable
    FAIL_VALIDATE = "fail_validate"  # YAML parseable pero estrategia inválida
    SKIPPED       = "skipped"        # dry_run=True, no se ejecutó backtest
    FAIL_PROVIDER = "fail_provider"  # Error del provider LLM (credenciales, 4xx, 5xx, timeout, red)
                                     # NO es falla del YAML ni del backtest.
                                     # rejection_layer='provider' en DB.


# ─── DesignerConfig ───────────────────────────────────────────────────────────


@dataclass
class DesignerConfig:
    """Parámetros de control del loop autónomo del LLM Designer.

    Estos parámetros son independientes de LLMRunConfig (que contiene los
    parámetros de backtest, fitness, timeframes, etc.). DesignerConfig solo
    controla el comportamiento del loop: cuándo parar, cuánto gastar, etc.
    """

    # ── Proveedor LLM ─────────────────────────────────────────────────────────
    provider: str = "openai"
    """Proveedor del Generator: 'openai' | 'anthropic' | 'opencode_zen'."""

    provider_fallback: str = "openai"
    """Fallback for Zen credit exhaustion: 'openai' or 'none'."""

    model: str | None = None
    """Modelo específico. Si None, usa el default_model del proveedor."""

    temperature: float = 0.7
    """Creatividad del LLM (0.0 = determinista, 1.0 = muy creativo).

    NOTA: por defecto el iterator IGNORA este valor y usa temperature adaptativa
    (proporcional al estado del run). Si querés que respete este valor literalmente,
    activá `temperature_override=True`.
    """

    temperature_override: bool = False
    """Si True, el iterator respeta `temperature` literal en cada iteración.
    Si False (default), usa `_compute_adaptive_temperature` que escala con el run.
    """

    max_tokens: int = 8192
    """Tokens máximos de salida por request. Tuning interno; no expuesto al usuario."""

    response_format: str = "yaml_strategy"
    """Formato de respuesta: 'yaml_strategy' | 'json' | 'text'."""

    # ── Criterios de parada ───────────────────────────────────────────────────
    target_passed: int = 1
    """Número de estrategias aprobadas que detienen el loop."""

    max_budget_usd: float = 1.0
    """Presupuesto máximo en USD. El loop para antes de excederlo."""

    max_failures: int = 12
    """Máximo de fallos CONSECUTIVOS antes de parar el loop."""

    patience: int = 10
    """Máximo de iteraciones sin mejorar best_fitness antes de parar."""

    # ── Comportamiento ────────────────────────────────────────────────────────
    dry_run: bool = False
    """Si True, ejecuta el loop y genera YAMLs pero NO corre backtest ni evalúa fitness."""

    context_window_budget: float = 0.85
    """Fracción del context window del modelo que puede usarse antes de trimear historial."""

    max_context_turns: int = 6
    """Número máximo de turnos (user+assistant) a mantener en el historial trimado.

    Con la política compacta activa, solo se guardan los últimos N pares completos
    más el primer mensaje base. El default fue reducido de 20 a 6 para evitar
    crecimiento lineal de tokens en runs largos.
    """

    compact_history: bool = True
    """Si True (default), aplica política compacta al historial:
    - Mensajes ASSISTANT más antiguos que los últimos `compact_keep_last_turns`
      se reemplazan por un resumen de una línea (nombre + outcome + fitness).
    - Esto estabiliza los input tokens mucho antes del límite del context window,
      evitando el crecimiento de ~8k → 46k+ por request observado en runs largos.
    - Desactivar solo para debug o análisis de historial completo.
    """

    compact_keep_last_turns: int = 2
    """Número de turnos recientes cuyas respuestas ASSISTANT se conservan completas.
    Los turnos más antiguos se compactan a un resumen de una línea. Default 2 = los
    últimos 2 pares user+assistant se mandan íntegros; el resto → línea de resumen.
    """

    compact_assistant_max_chars: int = 200
    """Máximo de caracteres por mensaje ASSISTANT compactado (resumen).
    Los mensajes que superen este límite se truncan con indicación del corte.
    Solo aplica cuando compact_history=True y el turno está fuera de la ventana
    compact_keep_last_turns.
    """

    semantic_repair_attempts: int = 1
    """Número máximo de reintentos LLM para corregir errores semánticos (RA01/R01-R08).

    Cada reintento genera un nuevo LLM call con feedback estructurado de los errores.
    Tradeoff: más reintentos = mayor chance de autocorrección, pero más costo.
    - Default 1: bajo costo, un intento de reparación antes de rechazar.
    - 0: sin reintentos — rechazar al primer fallo semántico (mínimo costo).
    - 2: comportamiento original (máximo autocorrección, ~2x costo semántico).
    Compatible con cualquier proveedor (anthropic, opencode_zen, etc.).
    """

    features: GeneratorFeatures = field(default_factory=GeneratorFeatures)
    planner_mode: str = "off"
    critic_mode: str = "deterministic"
    """'llm' suma el crítico LLM consultivo (M6.3) al determinístico; requiere hypothesis_critic_v1."""

    def __post_init__(self) -> None:
        if self.provider_fallback not in ("openai", "none"):
            raise ValueError("provider_fallback must be 'openai' or 'none'")
        if self.planner_mode not in ("off", "separate", "embedded"):
            raise ValueError("planner_mode must be 'off', 'separate' or 'embedded'")
        if self.critic_mode not in ("deterministic", "llm"):
            raise ValueError("critic_mode must be 'deterministic' or 'llm'")


# ─── IterationResult ──────────────────────────────────────────────────────────


@dataclass
class IterationResult:
    """Resultado de una iteración completa del loop."""

    iteration: int
    """Número de iteración (1-based)."""

    outcome: IterationOutcome
    """Resultado de esta iteración."""

    # ── YAML generado ─────────────────────────────────────────────────────────
    yaml_raw: str = ""
    """YAML crudo devuelto por el LLM (sin procesar)."""

    yaml_content: str = ""
    """YAML válido listo para usar (puede diferir de yaml_raw si hubo limpieza)."""

    strategy_name: str = ""
    """Nombre de la estrategia extraído del YAML."""

    # ── Backtest / Fitness ────────────────────────────────────────────────────
    fitness_score: float = 0.0
    """Fitness score (0.0–1.0). 0.0 si no se ejecutó backtest."""

    passed: bool = False
    """True si la estrategia pasó todos los filtros de fitness."""

    filter_failures: list[str] = field(default_factory=list)
    """Razones por las que falló fitness. Vacío si passed=True."""

    backtest_metrics: dict[str, Any] = field(default_factory=dict)
    """Métricas clave del backtest para el prompt de siguiente iteración."""

    # ── LLM metadata ──────────────────────────────────────────────────────────
    llm_reasoning: str = ""
    """Razonamiento del LLM (si usa <thinking> o similar). Deprecado en v2 — usar audit_blob."""

    audit_blob: str = ""
    """JSON del campo 'audit' del contrato v2 (hypothesis, why_changed, expected_frequency, main_risk).
    Vacío si la respuesta vino en formato legacy. Se persiste en llm_audit_json de la DB."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: float = 0.0

    # ── Error ─────────────────────────────────────────────────────────────────
    error_msg: str = ""
    """Mensaje de error si outcome es FAIL_* o hay excepción."""

    module_corrections: list[str] = field(default_factory=list)
    """Auto-correcciones de `module` aplicadas (cross-check vs catálogo).
    Se reportan al LLM en el feedback de la siguiente iteración para que
    aprenda el mapeo correcto indicador→módulo."""

    feedback_sent: str = ""
    """Feedback (USER prompt iterate completo) enviado al LLM en esta iter.
    Útil para auditoría posterior — ver exactamente qué le dijimos al modelo.
    Se persiste en `raw_yaml` de la DB junto con llm_reasoning. Vacío en iter 1."""

    transient_provider_error: bool = False
    """True si la iter falló por un error transitorio del provider HTTP (5xx,
    timeout, connection reset). NO debe contar contra max_failures porque NO
    es una falla del LLM ni del YAML — es un problema de red/servidor que
    típicamente se resuelve solo. Bug detectado run llm_c3fc46b6c9f3 iter 8:
    Cloudflare devolvió 503 y consumimos 1 iter del budget."""

    def is_pass(self) -> bool:
        return self.outcome == IterationOutcome.PASS

    def is_recoverable(self) -> bool:
        """True si el error es recuperable y el loop puede continuar."""
        return self.outcome not in (IterationOutcome.SKIPPED,)


# ─── LoopSummary ──────────────────────────────────────────────────────────────


@dataclass
class LoopSummary:
    """Resumen final del loop autónomo al terminar."""

    run_id: str
    stop_reason: StopReason
    strategy_brief_context: str = ""

    total_iterations: int = 0
    passed_count: int = 0
    failed_count: int = 0

    best_fitness: float = 0.0
    best_strategy_name: str = ""

    total_cost_usd: float = 0.0
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    total_latency_ms: float = 0.0

    elapsed_seconds: float = 0.0

    iterations: list[IterationResult] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "strategy_brief_context": self.strategy_brief_context,
            "stop_reason": self.stop_reason.value,
            "total_iterations": self.total_iterations,
            "passed_count": self.passed_count,
            "failed_count": self.failed_count,
            "best_fitness": round(self.best_fitness, 4),
            "best_strategy_name": self.best_strategy_name,
            "total_cost_usd": round(self.total_cost_usd, 6),
            "total_tokens": self.total_prompt_tokens + self.total_completion_tokens,
            "elapsed_seconds": round(self.elapsed_seconds, 2),
        }
