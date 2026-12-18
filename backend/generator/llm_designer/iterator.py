"""
StrategyIterator — RTB-Flow v1.0 LLM Designer

Loop autónomo de generación de estrategias. Orquesta:
  1. LLM → genera YAML
  2. Parser → extrae y valida YAML
  3. Nautilus Cribado (subprocess) → ejecuta backtest
  4. FitnessEvaluator → evalúa fitness
  5. Storage → persiste cada iteración
  6. ContextManager → gestiona el historial del LLM
  7. Criterios de parada → target_passed, max_budget, max_failures, patience
"""

from __future__ import annotations

import asyncio

from backend.generator.llm_designer.cribado_control import CribadoStopped as _CribadoStopped, wait_for_cribado
import json
import logging
import os
import time
from datetime import datetime, timezone
from dataclasses import replace
from enum import Enum
from typing import TYPE_CHECKING, Any, Callable

import yaml

from backend.generator.fitness import FitnessEvaluator, FitnessFilters, effective_llm_fitness_targets
from backend.generator.nautilus_indicator_gate import (
    find_unsupported_nautilus_indicators,
    build_unsupported_error_message,
)
from backend.generator.llm_designer.context_manager import ContextManager
from backend.generator.llm_designer.provider_fallback import is_credit_exhaustion, is_quota_exhaustion
from backend.generator.llm_designer.exploration_progress import ExplorationProgress
from backend.generator.llm_designer.exit_bounds import validate_generated_exit_bounds
from backend.generator.llm_designer.key_exclusions import validate_excluded_keys
from backend.generator.llm_designer.exit_policy import (
    apply_exit_policy,
    normalize_exit_policy,
)
from backend.generator.llm_designer.models import (
    DesignerConfig,
    IterationOutcome,
    IterationResult,
    LoopSummary,
    StopReason,
)
from backend.generator.llm_designer.hypothesis import Issue, card_sha256, fingerprint_card
from backend.generator.llm_designer.hypothesis_planner import HypothesisPlanner
from backend.generator.llm_designer.prompt_builder import PromptBuilder, planned_niche_direction
from backend.generator.llm_designer.response_parser import ResponseParser
from backend.generator.models import LLMRunConfig
from backend.generator.run_execution import apply_run_execution
from backend.generator.storage import GeneratorStorage
from backend.llm.base import LLMProvider
from backend.llm.budget_guard import BudgetGuard, BudgetReservationExhausted
from backend.llm.retry import current_budget_guard, budget_unpriced_attempt_observer, budget_billed_retry_observer, budget_settlement_observer
from backend.llm.factory import get_provider
from backend.signals.strategy_validator import (
    validate_strategy_dict,
    validate_strategy_dict_strict,
    validate_strategy_dict_with_catalog,
)
from backend.signals.semantic_validator import (
    load_semantic_catalog,
    SemanticValidationResult,
)
from backend.generator.llm_designer.archetypes import validate_strategy_for_archetype

if TYPE_CHECKING:
    from backend.generator.strategy_intent import StrategyIntent
    from backend.indicators.base import IndicatorRegistry, validate_strategy_dict_strict

logger = logging.getLogger(__name__)

# Caracteres de la respuesta cruda del LLM que se conservan cuando no se pudo
# parsear: sin esto un fail_parse deja pagada una respuesta que nadie puede leer.
PARSE_FAILURE_EXCERPT_CHARS = 2000
MAX_CONSECUTIVE_ABSTENTIONS = 2
ABSTENTION_FEEDBACK = (
    "Abstaining is not accepted. Propose the closest falsifiable strategy that satisfies "
    "the operator question using only ALLOWED INDICATORS; do not silently substitute the thesis."
)

# ─── Helpers internos ─────────────────────────────────────────────────────────


def _request_attempt_cost(provider: LLMProvider, request: Any) -> float:
    """Estimate one attempt using its effective messages and highest known tariff."""
    from backend.llm.catalog import get_model_info
    from backend.llm.cost_tracker import calculate_cost, maximum_attempt_cost
    from backend.llm.exceptions import LLMConfigError

    model_name = request.model or provider.default_model
    model = get_model_info(provider.provider_name, model_name)
    # UTF-8 bytes bound text token counts; reserve extra for message framing.
    messages = request.messages
    input_tokens = sum(len(message.content.encode('utf-8')) + 256 for message in messages) + 256
    if request.system_prompt:
        input_tokens += len(request.system_prompt.encode('utf-8')) + 256
    cost = maximum_attempt_cost([model], request.max_tokens, input_tokens=input_tokens)
    if cost is None:
        raise LLMConfigError('Cannot estimate LLM attempt cost')
    settlement_cost = calculate_cost(model_name, input_tokens, request.max_tokens)
    return max(cost, settlement_cost)


class BudgetCheckpointError(RuntimeError):
    """A settled LLM charge could not be durably checkpointed."""


class _DuplicateOutcome(str, Enum):
    DUPLICATE = "duplicate"


def _passing_candidate_identity(result: IterationResult) -> str:
    """Identidad estable de una candidata aprobada de Cribado."""
    yaml_content = getattr(result, "yaml_content", "") or ""
    if yaml_content:
        try:
            from backend.generator.screening_priority import canonical_yaml_sha256
            return canonical_yaml_sha256(yaml_content)
        except Exception:
            pass
    name = getattr(result, "strategy_name", "") or ""
    if name:
        return f"name:{name}"
    return f"iteration:{getattr(result, 'iteration', '')}"


def counts_toward_consecutive_failures(result: IterationResult) -> bool:
    """True solo para salida rota del LLM/pipeline (parse, validación, backtest).

    FAIL_FITNESS = el backtest corrió bien y lo rechazaron los gates de Cribado o
    los filtros de fitness: no es una falla del LLM y no debe cortar el run por
    max_failures (S7). Los errores transitorios del proveedor tampoco. La paciencia
    (iteraciones sin mejorar) sigue aplicando igual.
    """
    if result.passed or getattr(result, "transient_provider_error", False):
        return False
    return result.outcome not in (IterationOutcome.SKIPPED, IterationOutcome.FAIL_FITNESS, _DuplicateOutcome.DUPLICATE)


def next_consecutive_failures(current: int, result: IterationResult) -> int:
    """Reset after a valid backtest; preserve the streak across transient skips."""
    if result.passed:
        return 0
    if getattr(result, "transient_provider_error", False):
        return current
    if result.outcome == IterationOutcome.FAIL_FITNESS:
        return 0
    return current + int(counts_toward_consecutive_failures(result))


def classify_llm_request_failure(exc: BaseException) -> tuple[IterationOutcome, bool]:
    """Clasifica una excepción de ``provider.generate`` como ``(outcome, transitorio)``.

    Credenciales/config rotas, cualquier error HTTP del proveedor (incluidos 4xx
    como saldo insuficiente), timeout y red son ``FAIL_PROVIDER``: el LLM nunca
    respondió, así que no hay nada que parsear. ``transitorio`` es True solo para
    lo que conviene reintentar (timeout, red, rate limit, 5xx) y no consume
    max_failures. El resto (respuesta mal formada, error inesperado) queda como
    ``FAIL_PARSE``.
    """
    from backend.llm.exceptions import (
        LLMAPIError, LLMConfigError, LLMConnectionError, LLMRateLimitError,
        LLMTimeoutError,
    )

    status_code = getattr(exc, "status_code", None)
    transient = isinstance(exc, (LLMTimeoutError, LLMConnectionError, LLMRateLimitError)) or (
        isinstance(exc, LLMAPIError) and isinstance(status_code, int) and status_code >= 500
    )
    if transient or isinstance(exc, (LLMConfigError, LLMAPIError)):
        return IterationOutcome.FAIL_PROVIDER, transient
    return IterationOutcome.FAIL_PARSE, False


def _make_fitness_filters(run_config: LLMRunConfig) -> FitnessFilters:
    """Convierte fitness_targets dict → FitnessFilters."""
    t = effective_llm_fitness_targets(run_config.fitness_targets)
    return FitnessFilters(
        min_profit_factor=t["min_pf"],
        max_drawdown_pct=t["max_dd"],
        min_trades=t["min_trades"],
        min_win_rate=t["min_win_rate"],
        max_consecutive_losses=t["max_consec_loss"],
        min_avg_trade_pnl=t["min_avg_pnl"],
        min_avg_trade_pnl_enabled=t["min_avg_pnl_enabled"],
        max_stagnation_pct=t["max_stagnation"],
        min_payout_ratio=t["min_payout"],
    )


def _calc_period_days(date_from: str, date_to: str) -> int:
    try:
        from datetime import datetime as dt
        d0 = dt.strptime(date_from, "%Y-%m-%d")
        d1 = dt.strptime(date_to, "%Y-%m-%d")
        return max(1, (d1 - d0).days)
    except ValueError:
        return 69


def _compute_adaptive_temperature(
    iteration: int,
    max_iterations: int,
    prev_passed: int,
    iterations_without_improvement: int,
) -> float:
    """Wrapper compat — devuelve solo la temperatura. Para fase usar
    `_compute_adaptive_temperature_with_phase`."""
    temp, _ = _compute_adaptive_temperature_with_phase(
        iteration, max_iterations, prev_passed, iterations_without_improvement,
    )
    return temp


def _compute_adaptive_temperature_with_phase(
    iteration: int,
    max_iterations: int,
    prev_passed: int,
    iterations_without_improvement: int,
) -> tuple[float, str]:
    """Temperature adaptativa proporcional al estado del loop.

    La política responde a SEÑALES del run, no a iteraciones absolutas. Escala
    naturalmente para runs de cualquier tamaño (5, 25, 40, 80 iter).

    Política:
      A) prev_passed > 0:
         → 0.5 — ya encontramos al menos 1 winner, variar sin re-explorar.

      B) iter <= max(2, max_iterations * 0.20):
         → 0.7 — fase de exploración inicial (primer 20% del run).

      C) iterations_without_improvement >= max(3, max_iterations * 0.15):
         → 0.8 — estancamiento: el fitness no mejora hace 15% del run, romper
                  con temp más alta que la exploración inicial.

      D) caso restante (sin pass, fitness mejorando):
         → 0.3 — refinar; las iteraciones previas se acercan, ajustar parámetros.

    Rango total [0.3, 0.8] ⊆ [0.0, 1.0] (compatible con todas las familias:
    claude/gpt/gemini/oss).

    Args:
        iteration:                       Iteración actual (1-based).
        max_iterations:                  Total de iteraciones del run.
        prev_passed:                     Cuántas estrategias pasaron fitness ya.
        iterations_without_improvement:  Iteraciones sin mejora del best_fitness.
    """
    # A) Ya pasó algo → variar
    if prev_passed > 0:
        return 0.5, "post_pass"

    # B) Fase exploración inicial: primer 20% del run, mínimo 2 iter
    exploration_phase = max(2, int(max_iterations * 0.20))
    if iteration <= exploration_phase:
        return 0.7, "exploration"

    # C) Estancamiento: 15% del run sin mejora, mínimo 3 iter
    stag_threshold = max(3, int(max_iterations * 0.15))
    if iterations_without_improvement >= stag_threshold:
        return 0.8, "stagnation"

    # D) Refinamiento (fitness mejorando, no estancado)
    return 0.3, "refinement"


def _apply_position_size_override(yaml_data: dict, run_config: LLMRunConfig) -> dict:
    """Inyecta position_size desde run_config, sobreescribiendo lo que ponga el LLM."""
    sp = run_config.sizing_params
    sizing_mode = run_config.sizing_mode

    if sizing_mode == "fixed_usd":
        ps = {
            "sizing_mode": "fixed_usd",
            "fixed_usd_amount": float(sp.get("fixed_usd_amount", sp.get("fixed_usd", 250.0))),
        }
    elif sizing_mode == "pct_capital":
        pct = float(sp.get("position_pct", sp.get("base_pct", 5.0)))
        ps = {
            "sizing_mode": "convergence",
            "base_pct": pct,
            "per_extra_optional": 0.0,
            "max_pct": pct,
        }
    else:  # convergence
        ps = {
            "sizing_mode": "convergence",
            "base_pct": float(sp.get("base_pct", 1.0)),
            "per_extra_optional": float(sp.get("per_extra", sp.get("per_extra_optional", 0.25))),
            "max_pct": float(sp.get("max_pct", 2.5)),
        }

    yaml_data = dict(yaml_data)
    yaml_data["position_size"] = ps
    return yaml_data


def _summarize_metrics_for_feedback(metrics: dict[str, Any]) -> dict[str, Any]:
    """Extrae las métricas más relevantes para el feedback al LLM."""
    screening = metrics.get("screening_evidence")
    if isinstance(screening, dict):
        safe_keys = (
            "eval_clean", "coverage_ppm", "entry_signal_count", "eligible",
            "activity_gate",
        )
        return {key: screening[key] for key in safe_keys if key in screening}
    keys = [
        "total_trades", "total_pnl", "profit_factor", "win_rate",
        "max_drawdown_pct", "avg_trade", "sharpe_ratio", "sortino_ratio",
        "avg_duration_seconds", "max_consecutive_losses",
    ]
    return {k: metrics[k] for k in keys if k in metrics}


# ─── StrategyIterator ─────────────────────────────────────────────────────────


class StrategyIterator:
    """Loop autónomo de generación y evaluación de estrategias LLM.

    Uso típico:
        iterator = StrategyIterator(run_config, designer_config, storage)
        summary = await iterator.run(data_dir="data", output_dir="results")

    Para detener externamente:
        iterator.stop()  # el loop termina al final de la iteración en curso
    """

    def __init__(
        self,
        run_config: LLMRunConfig,
        designer_config: DesignerConfig,
        storage: GeneratorStorage,
        provider: LLMProvider | None = None,
        indicator_registry: "IndicatorRegistry | None" = None,
        # Nautilus Cribado is the canonical engine (mirrors API/UI default);
        # Legacy BacktestReplay only when a caller explicitly passes False.
        use_nautilus: bool = True,
        strategy_intent: "StrategyIntent | None" = None,
        hypothesis_planner: HypothesisPlanner | None = None,
    ) -> None:
        self._run = run_config
        self._cfg = designer_config
        self._storage = storage
        self._indicator_registry = indicator_registry
        self._use_nautilus = use_nautilus
        self._strategy_intent = strategy_intent
        self._hypothesis_planner = hypothesis_planner
        self._prior_hypotheses: list[str] = []

        # Proveedor LLM
        self._provider: LLMProvider = provider or get_provider(
            designer_config.provider,
            model=designer_config.model,
        )

        # Componentes del loop
        self._parser = ResponseParser()
        self._prompt_builder = PromptBuilder(
            run_config,
            designer_config,
            indicator_registry=indicator_registry,
            use_nautilus=use_nautilus,
            strategy_intent=strategy_intent,
        )
        self._ctx_manager = ContextManager(self._provider, designer_config)
        self._fitness_eval = FitnessEvaluator(filters=_make_fitness_filters(run_config))

        # Estado del loop
        self._stop_flag = asyncio.Event()
        self._pause_event = asyncio.Event()
        self._pause_event.set()  # no pausado por defecto
        self._total_cost: float = 0.0

        # Contadores acumulados. run() los resetea a 0 al arrancar; se inicializan
        # también acá para que _run_iteration (que lee self._passed_count /
        # _no_improvement_count / _best_fitness para la temperatura adaptativa) sea
        # robusto si se invoca sin pasar por run() primero. No cambia el
        # comportamiento de producción — run() siempre los vuelve a poner en 0.
        self._passed_count = 0
        self._failed_count = 0
        self._no_improvement_count = 0
        self._best_fitness = 0.0

        # Callback de actividad granular (inyectado desde GeneratorEngine)
        self._activity_callback: Callable | None = None

        # Caché de datos del backtester: evita I/O repetido entre iteraciones
        # Formato: {"klines": df, "agg_trades": df, "oi_lookup": dict}
        # Invalidado si cambia (date_from, date_to, mode)
        self._data_cache: dict | None = None
        self._data_cache_key: tuple | None = None  # (date_from, date_to, mode)

        # Catálogo semántico precargado para validación (cargado lazy la primera vez)
        self._semantic_catalog: dict | None = None

        # P4 — Memoria intra-run de combos perdedores (R01/RA01).
        # Trackea {indicador: [iteraciones_donde_falló]}. Vive solo en RAM —
        # se borra al instanciar un StrategyIterator nuevo (i.e. al iniciar otro run).
        # Esto es DELIBERADO: no contaminar runs futuros con bias del período.
        self._validation_blacklist: dict[str, list[int]] = {}

        # P4 ext — Memoria intra-run de "missing slot" por arquetipo.
        # Trackea {(arquetipo, family_missing): [iteraciones]} para RA01 que
        # NO tienen offending_indicators (falta UN indicador, no sobra). Sin
        # esto el LLM repetía exactamente el mismo arquetipo+slot 2-3 veces.
        self._archetype_slot_blacklist: dict[tuple[str, str], list[int]] = {}

        # P5 — Memoria de fingerprints de required_conditions.
        # Bug observado en run llm_49eaf422eac6: iter 2 y 4 tenían required
        # idéntica (absorption_active_5m == true) con nombres distintos →
        # mismas métricas (266 trades, PF 0.15) → 2 iter quemadas en lo mismo.
        # Trackeamos {fingerprint: [(iter, name, fitness)]}. La fingerprint
        # captura solo (module, indicator, op, str(value)) ordenado de las
        # required_conditions — refleja la entrada REAL de la estrategia.
        # Cuando una iter genera una fingerprint que ya vimos, la próxima iter
        # recibe un aviso explícito.
        self._required_fingerprints: dict[tuple, list[tuple[int, str, float]]] = {}

        # P6 — Anti-stall por familia/trigger repetido sin mejora de fitness.
        # Trackeamos {primary_family: [(iter, fp_tuple, fitness)]} para detectar
        # cuando el LLM queda anclado a la misma familia de indicadores sin avanzar.
        # "primary_family" es la familia semántica del primer indicador de required_conditions.
        # Esto es meta-aprendizaje: NO prohibe familias por haber fallado en un rango
        # de mercado específico — solo detecta estancamiento funcional dentro del run.
        self._family_stall_tracker: dict[str, list[tuple[int, tuple, float]]] = {}

        # Estado de stall detectado: se setea en _run_iteration y lo lee build_request.
        # Formato: {"family": str, "count": int, "best_fitness": float, "iters": [int,...]}
        # None si no hay stall activo.
        self._active_stall_signal: dict | None = None

        # Fix 3 — Historial de direcciones (LONG/SHORT) por iteración.
        # Usado por el prompt builder para detectar 3+ iters consecutivas del mismo
        # lado y forzar el opuesto como mandato duro (no sugerencia).
        self._direction_history: list[str] = []

    def _validate_strategy(self, yaml_dict: dict, *, retry: bool = False) -> list[str]:
        """Valida con las fuentes actuales, conservando el fallback de cada etapa."""
        excluded = self._run.catalog_snapshot.get("excluded_families", {})
        errors = []

        def check_refs(node):
            if isinstance(node, dict):
                name = node.get("indicator")
                if isinstance(name, str):
                    from backend.backtest.indicator_availability import generator_feed_family_matches
                    for family in excluded:
                        if generator_feed_family_matches(family, name):
                            details = excluded[family]
                            from backend.backtest.indicator_availability import summarize_missing_days
                            summary = (summarize_missing_days(details['missing_days'])
                                       if 'missing_days' in details else details)
                            ranges = ', '.join(a if a == b else f'{a}–{b}' for a, b in summary.get('ranges', []))
                            if summary.get('ranges_truncated'):
                                ranges += ', …'
                            days = (f"{summary.get('missing_count', 0)} ({summary.get('first_missing')}–"
                                    f"{summary.get('last_missing')}; {ranges})")
                            errors.append(f"Indicador {name}: familia {family} excluida; días sin datos: {days}. {details.get('reason', '')}")
                for value in node.values():
                    check_refs(value)
            elif isinstance(node, list):
                for value in node:
                    check_refs(value)

        if excluded:
            check_refs(yaml_dict)
        if errors:
            return errors
        allowed_modules = list(self._run.indicator_filters.get("modules", ["general", "orderflow"]))
        registry = getattr(self, "_indicator_registry", None)
        if registry is not None:
            if retry:
                # El retry históricamente resuelve este símbolo al momento de validar.
                from backend.signals.strategy_validator import validate_strategy_dict_strict as strict
            else:
                strict = validate_strategy_dict_strict
            return strict(yaml_dict, allowed_modules=allowed_modules,
                          indicator_registry=registry, use_nautilus=self._use_nautilus)
        catalog = self._get_semantic_catalog()
        if catalog:
            return validate_strategy_dict_with_catalog(
                yaml_dict, allowed_names=set(catalog.keys()), catalog=catalog,
            )
        return [] if retry else validate_strategy_dict(yaml_dict)

    async def _reject_disabled_strategy(self, yaml_dict: dict, result: IterationResult, iteration: int) -> bool:
        """Rechaza borradores deshabilitados antes de enviarlos a Cribado."""
        if yaml_dict.get("enabled", True):
            return False
        result.outcome = IterationOutcome.FAIL_VALIDATE
        result.error_msg = ("El campo enabled de nivel superior deshabilita la estrategia. Devolvé una estrategia habilitada "
                            "y válida; no un borrador deshabilitado. El campo anidado exit_config.trailing.enabled queda sin cambios, según las instrucciones.")
        result.filter_failures = [result.error_msg]
        await self._persist_iteration(result, iteration)
        await self._persist_rejected(result=result, iteration_number=iteration,
                                     rejection_layer="config", rejection_details=result.error_msg,
                                     rejection_payload={"enabled": yaml_dict["enabled"]})
        return True

    # ── Control externo ───────────────────────────────────────────────────────

    def stop(self) -> None:
        """Solicita detención cooperative del loop al final de la iteración en curso."""
        self._stop_flag.set()
        # Si estaba pausado, despertar para que procese el stop
        self._pause_event.set()
        logger.info("[StrategyIterator] Detención solicitada externamente.")

    def pause(self) -> None:
        """Solicita pausa cooperative del loop: se detendrá entre iteraciones."""
        self._pause_event.clear()
        logger.info("[StrategyIterator] Pausa solicitada externamente.")

    def resume(self) -> None:
        """Reanuda un loop pausado."""
        self._pause_event.set()
        logger.info("[StrategyIterator] Reanudación solicitada externamente.")

    def register_activity_callback(self, callback: Callable) -> None:
        """Registra callback para emitir actividad granular por step (DI desde GeneratorEngine)."""
        self._activity_callback = callback

    async def _emit_activity(
        self,
        run_id: str,
        iteration: int,
        step: str,
        detail: str = "",
    ) -> None:
        """Emite un evento llm_activity si hay callback registrado."""
        if self._activity_callback is None:
            return
        payload = {
            "type": "llm_activity",
            "run_id": run_id,
            "iteration": iteration,
            "step": step,
            "detail": detail,
            "timestamp": datetime.now(tz=timezone.utc).isoformat(),
        }
        try:
            if asyncio.iscoroutinefunction(self._activity_callback):
                await self._activity_callback(payload)
            else:
                self._activity_callback(payload)
        except Exception as exc:
            logger.warning("[StrategyIterator] Error en activity callback: %s", exc)

    # ── Loop principal ────────────────────────────────────────────────────────

    async def run(
        self,
        data_dir: str = "data",
        output_dir: str = "results",
    ) -> LoopSummary:
        """Ejecuta el loop autónomo y retorna el resumen final.

        Args:
            data_dir:   Directorio de datos históricos para el backtester.
            output_dir: Directorio de salida para reportes del backtester.
        """
        run_id = self._run.run_id
        max_iter = self._run.max_iterations
        start_time = time.time()
        from backend.generator.llm_designer.diversity import catalog_version
        version = catalog_version(self._prompt_builder._get_allowed_catalog(), self._prompt_builder._semantic_lookup)
        self._prompt_builder._cross_run_niche_counts = {}
        if version:
            try:
                self._prompt_builder._cross_run_niche_counts = await self._storage.get_prior_niche_counts(run_id, version)
            except Exception:
                logger.warning('[StrategyIterator] Cross-run niche counts unavailable; using this run only', exc_info=True)
        try:
            from backend.generator.llm_designer.transcript import prune_transcripts
            logs_root = os.environ.get('RTB_LLM_LOGS_ROOT', os.path.join(os.getcwd(), 'logs'))
            await asyncio.to_thread(prune_transcripts, logs_root)
        except Exception:
            logger.warning('[StrategyIterator] LLM transcript retention unavailable', exc_info=True)

        summary = LoopSummary(
            run_id=run_id,
            stop_reason=StopReason.ERROR,
            strategy_brief_context=self._prompt_builder.strategy_brief_context,
        )

        # Contadores de parada
        consecutive_failures = 0
        no_improvement_count = 0
        iterations_without_exploration_progress = 0
        seen_exploration_fingerprints: set[str] = set()
        exploration_enabled = getattr(getattr(self._cfg, "features", None), "exploration_progress_v1", False)
        best_fitness_seen = 0.0
        # Cribado deja fitness_score en 0.0: sin señal financiera, una candidata
        # nueva aprobada es el único progreso disponible para la paciencia.
        fitness_progress_usable = False
        seen_passing_candidates: set[str] = set()
        last_result: IterationResult | None = None

        # Contadores acumulados accesibles desde el except (para mark_run_completed en fallo)
        self._best_fitness = 0.0
        self._passed_count = 0
        self._failed_count = 0
        # Tracking para temperature adaptativa
        self._no_improvement_count = 0
        # Conteo de errores consecutivos del provider (para corte temprano)
        # Si el provider está caído/inaccesible N veces seguidas, no tiene sentido
        # seguir quemando iteraciones. N = MAX_CONSECUTIVE_PROVIDER_ERRORS.
        consecutive_provider_errors = 0

        logger.info(
            "[StrategyIterator] Iniciando loop run_id=%s max_iter=%d target_passed=%d budget=$%.4f",
            run_id, max_iter, self._cfg.target_passed, self._cfg.max_budget_usd,
        )

        # Refusal is a read-only preflight, before any run finalization.
        rows = []
        restored_totals = None
        if exploration_enabled:
            from backend.generator.llm_designer.exploration_checkpoint import (
                TERMINAL_OUTCOMES, restore_progress, restore_streaks, restore_totals,
            )
            rows = await self._storage.get_run_iterations(run_id)
            if any(row.get('outcome') not in TERMINAL_OUTCOMES for row in rows):
                raise ValueError('Cannot resume exploration with an unfinished iteration')
            # Totales inválidos (NaN/inf/negativos) rechazan el resume antes de
            # cualquier finalización: un costo NaN desactivaría el corte de presupuesto.
            restored_totals = restore_totals(run_id, rows) if rows else None

        # ── Guardrail de fechas: abortar antes del primer LLM call ───────────
        # Un rango inválido/inverso causa FAIL_BACKTEST en TODAS las iteraciones,
        # quemando tokens LLM sin posibilidad de producir un PASS.
        _date_from = self._run.date_from or ""
        _date_to = self._run.date_to or ""
        if _date_from and _date_to:
            try:
                from datetime import datetime as _dt_chk
                _d0_chk = _dt_chk.strptime(_date_from, "%Y-%m-%d")
                _d1_chk = _dt_chk.strptime(_date_to, "%Y-%m-%d")
                if _d0_chk >= _d1_chk:
                    _err_range = (
                        f"Rango de fechas inválido: date_from={_date_from} >= date_to={_date_to}. "
                        "Abortando loop sin consumir tokens."
                    )
                    logger.error("[StrategyIterator] %s", _err_range)
                    summary.stop_reason = StopReason.ERROR
                    if getattr(self._storage, '_classic_resume_loop_started', None) is None:
                        try:
                            await self._storage.mark_run_completed(
                                run_id=run_id,
                                final_status="failed",
                                best_fitness=0.0,
                                passed_count=0,
                                failed_count=0,
                                stop_reason="error",
                            )
                        except Exception:
                            pass
                    raise ValueError(_err_range)
            except ValueError:
                raise
            except Exception as exc_dates:
                logger.warning("[StrategyIterator] No se pudo validar rango de fechas: %s", exc_dates)

        # Sólo el hook asignado explícitamente por `auto-run --resume` en esta instancia;
        # getattr haría aparecer uno falso en storages mockeados y cambiaría la finalización.
        resume_started = vars(self._storage).get('_classic_resume_loop_started')
        if not callable(resume_started):
            resume_started = None
        if not exploration_enabled:
            from backend.generator.llm_designer.exploration_checkpoint import restore_totals, include_inflight_totals
            import inspect
            getter = getattr(self._storage, 'get_run_iterations', None)
            pending = getter(run_id) if callable(getter) else None
            loaded = await pending if inspect.isawaitable(pending) else None
            rows = loaded if isinstance(loaded, list) else []
            if rows:
                restored_totals = include_inflight_totals(run_id, rows, restore_totals(run_id, rows))
                summary.total_cost_usd = restored_totals['cost_usd']
                self._total_cost = summary.total_cost_usd
        loop_entered = False
        self._active_budget_result = None
        self._active_budget_planner = None
        def accounted_total():
            active = self._active_budget_result
            planner = self._active_budget_planner
            planned = getattr(planner, '_active_result', None)
            return (self._total_cost + (active.cost_usd if active is not None else 0.0)
                    + (planned.cost_usd if planned is not None else 0.0))
        def charge_unpriced(amount, exc):
            if self._active_budget_result is not None:
                self._active_budget_result.cost_usd += amount
        def charge_billed(usage):
            active = self._active_budget_result
            if active is not None:
                active.prompt_tokens += usage.prompt_tokens
                active.completion_tokens += usage.completion_tokens
                active.cost_usd += usage.estimated_cost_usd
        settled_by_iteration = {}
        async def persist_settlement(amount, usage):
            active = self._active_budget_result
            if active is None:
                return
            number = active.iteration
            ledger = settled_by_iteration.setdefault(number, [0.0, 0, 0])
            ledger[0] += amount
            if usage is not None:
                ledger[1] += usage.prompt_tokens
                ledger[2] += usage.completion_tokens
            try:
                await self._storage.save_rejected_strategy(
                    run_id=run_id, iteration_number=number, strategy_name=f'iter_{number}',
                    raw_yaml='', rejection_layer='', rejection_details=None, outcome='backtesting',
                    cost_usd=ledger[0], tokens_in=ledger[1], tokens_out=ledger[2], latency_ms=0,
                    audit_blob=self._iteration_audit_blob(active), raise_on_error=True,
                )
            except Exception as exc:
                if usage is not None:
                    active.cost_usd += amount
                    active.prompt_tokens += usage.prompt_tokens
                    active.completion_tokens += usage.completion_tokens
                raise BudgetCheckpointError(f'budget checkpoint failed: {exc}; charged ${amount:.6f}') from exc
        settlement_token = budget_settlement_observer.set(persist_settlement)
        guard_token = current_budget_guard.set((BudgetGuard(self._cfg.max_budget_usd, accounted_total), _request_attempt_cost))
        observer_token = budget_unpriced_attempt_observer.set(charge_unpriced)
        billed_observer_token = budget_billed_retry_observer.set(charge_billed)
        try:
            start_iteration = 1
            if not exploration_enabled and restored_totals is not None:
                start_iteration = restored_totals['iterations'] + 1
                summary.total_iterations = restored_totals['iterations']
            if exploration_enabled:
                # Las filas se deduplican por iteración (el JOIN de estrategias puede repetirlas).
                iterations_without_exploration_progress, seen_exploration_fingerprints = restore_progress(run_id, rows)
                no_improvement_count = iterations_without_exploration_progress
                self._no_improvement_count = no_improvement_count
                # Las rachas se restauran para que reanudar no otorgue intentos extra.
                consecutive_failures, consecutive_provider_errors = restore_streaks(run_id, rows)
                if restored_totals is not None:
                    start_iteration = restored_totals['iterations'] + 1
                    summary.total_iterations = restored_totals['iterations']
                    summary.total_cost_usd = restored_totals['cost_usd']
                    summary.total_prompt_tokens = restored_totals['tokens_in']
                    summary.total_completion_tokens = restored_totals['tokens_out']
                    summary.total_latency_ms = restored_totals['latency_ms']
                    summary.passed_count = restored_totals['passed']
                    summary.failed_count = restored_totals['failed']
                    summary.best_fitness = restored_totals['best_fitness']
                    summary.best_strategy_name = restored_totals['best_strategy_name']
                    self._total_cost = summary.total_cost_usd
                    self._best_fitness = summary.best_fitness
                    self._passed_count, self._failed_count = summary.passed_count, summary.failed_count
            if resume_started is not None:
                resume_started()
            loop_entered = True
            # Reuse the checkpoint selector: terminal rows from this run only,
            # deduplicated in iteration order despite the storage join.
            from backend.generator.llm_designer.exploration_checkpoint import final_rows
            previous_by_iteration = dict(final_rows(run_id, rows))
            consecutive_abstentions = 0
            for row in reversed(list(previous_by_iteration.values())):
                if row.get('rejection_layer') != 'abstention':
                    break
                consecutive_abstentions += 1
                details = row.get('rejection_details')
                if isinstance(details, str):
                    try:
                        import json
                        details = json.loads(details)
                    except (TypeError, ValueError):
                        details = None
                if isinstance(details, dict) and details.get('abstention_after_non_abstaining_response') is True:
                    break
            # Classic retries retain the requested number of new attempts while
            # assigning fresh iteration numbers to avoid overwriting paid history.
            end_iteration = max_iter
            if not exploration_enabled and start_iteration > 1:
                end_iteration = start_iteration + max_iter - 1
            for iteration in range(start_iteration, end_iteration + 1):

                # Una racha restaurada no concede una llamada extra al provider.
                if consecutive_abstentions >= MAX_CONSECUTIVE_ABSTENTIONS:
                    summary.stop_reason = StopReason.REPEATED_ABSTENTION
                    break
                self._abstention_feedback = consecutive_abstentions > 0
                if consecutive_provider_errors >= self._MAX_CONSECUTIVE_PROVIDER_ERRORS:
                    summary.stop_reason = StopReason.PROVIDER_UNAVAILABLE
                    break

                # ── Check criterios de parada ANTES de la iteración ──────────────
                stop = await self._check_stop_criteria(
                    iteration, summary, consecutive_failures, no_improvement_count
                )
                if stop:
                    summary.stop_reason = stop
                    break

                # ── Check de detención externa ────────────────────────────────────
                if self._stop_flag.is_set():
                    summary.stop_reason = StopReason.STOPPED
                    logger.info("[StrategyIterator] Loop detenido externamente en iteración %d", iteration)
                    break

                # ── Check de pausa externa (espera cooperativa entre iteraciones) ──
                if not self._pause_event.is_set():
                    logger.info("[StrategyIterator] Loop pausado — esperando reanudación...")
                    await self._pause_event.wait()
                    # Después de reanudar, verificar si llegó un stop durante la pausa
                    if self._stop_flag.is_set():
                        summary.stop_reason = StopReason.STOPPED
                        logger.info("[StrategyIterator] Stop detectado al reanudar — saliendo")
                        break
                    logger.info("[StrategyIterator] Loop reanudado en iteración %d", iteration)

                # Record the original base prompt once; never replace resume provenance.
                if iteration == start_iteration:
                    try:
                        identity = self._prompt_builder.system_prompt_identity()
                        config = await self._storage.get_run_config_dict(run_id)
                        present = {key: config[key] for key in identity if key in config}
                        if any(present[key] != identity[key] for key in present):
                            logger.warning("[StrategyIterator] Existing system prompt identity differs; preserving original for run %s", run_id)
                        elif not present:
                            await self._storage.merge_run_config_json(run_id, identity)
                        elif len(present) != len(identity):
                            logger.warning("[StrategyIterator] Incomplete system prompt identity; preserving original for run %s", run_id)
                    except Exception as exc:
                        logger.warning("[StrategyIterator] System prompt identity not persisted: %s", exc)

                # ── Ejecutar iteración ────────────────────────────────────────────
                logger.info("[StrategyIterator] Iteración %d/%d", iteration, max_iter)
                self._rejection_history = list(previous_by_iteration.values()) + summary.iterations
                iter_result = await self._run_iteration(
                    iteration=iteration,
                    last_result=last_result,
                    data_dir=data_dir,
                    output_dir=output_dir,
                )

                if exploration_enabled:
                    from backend.generator.llm_designer.exploration_checkpoint import checkpoint
                    # Fail-soft como el resto de la persistencia: sin checkpoint, un resume
                    # trata esa iteración como evidencia desconocida (no inventa progreso).
                    try:
                        if not await self._storage.save_exploration_checkpoint(
                                run_id, iteration, checkpoint(run_id, iter_result)):
                            logger.warning(
                                "[StrategyIterator] exploration checkpoint matched no final row iter=%d", iteration)
                    except Exception as exc:
                        logger.warning(
                            "[StrategyIterator] exploration checkpoint not persisted iter=%d: %s", iteration, exc)

                # ── Actualizar contadores ──────────────────────────────────────────
                summary.iterations.append(iter_result)
                summary.total_iterations = iteration
                summary.total_cost_usd += iter_result.cost_usd
                summary.total_prompt_tokens += iter_result.prompt_tokens
                summary.total_completion_tokens += iter_result.completion_tokens
                summary.total_latency_ms += iter_result.latency_ms
                self._total_cost = summary.total_cost_usd
                self._active_budget_result = None

                if exploration_enabled and getattr(iter_result, '_operator_stopped', False):
                    # El costo ya se contabilizó; una parada no consume fallos ni paciencia.
                    summary.stop_reason = StopReason.STOPPED
                    break

                if getattr(iter_result, "_quota_exhaustion", False):
                    # Credits/quota exhausted and no fallback applied: retrying cannot help.
                    # Stop now and report the provider as the cause (not max_failures).
                    summary.failed_count += 1
                    logger.error(
                        "[StrategyIterator] iter=%d cuota/créditos del proveedor agotados "
                        "— abortando run con stop_reason=provider_unavailable.", iteration,
                    )
                    summary.stop_reason = StopReason.PROVIDER_UNAVAILABLE
                    break

                consecutive_abstentions = (1 if getattr(iter_result, '_repair_abstention', False)
                                           else consecutive_abstentions + 1
                                           if getattr(iter_result, 'rejection_layer', '') == 'abstention'
                                           else 0)
                consecutive_failures = next_consecutive_failures(consecutive_failures, iter_result)
                if iter_result.passed:
                    summary.passed_count += 1
                    consecutive_provider_errors = 0  # reset: el provider respondió OK
                    # Persistir a memoria SIEMPRE (independiente de use_memory).
                    # use_memory controla solo si se INYECTA en el prompt; el guardado
                    # post-validación es siempre activo.
                    try:
                        if not getattr(self._run, "execution", None):
                            self._persist_winner_to_memory(iter_result)
                    except Exception as exc:
                        logger.warning(
                            "[StrategyIterator] No se pudo persistir winner a memoria: %s", exc,
                        )
                elif getattr(iter_result, "transient_provider_error", False):
                    # Provider error transitorio (HTTP 5xx, timeout, etc) — NO es
                    # falla del LLM ni del YAML. NO debe consumir max_failures.
                    summary.failed_count += 1  # sí contar en stats globales
                    consecutive_provider_errors += 1
                    # NO incrementar consecutive_failures: el próximo intento
                    # probablemente funcione y no queremos abortar el run por
                    # un hipo del proveedor.
                    logger.warning(
                        "[StrategyIterator] iter=%d FAIL_PROVIDER "
                        "— NO consume max_failures. consecutive_provider_errors=%d/%d.",
                        iteration, consecutive_provider_errors,
                        self._MAX_CONSECUTIVE_PROVIDER_ERRORS,
                    )
                    # ── Corte temprano por provider no disponible ─────────────
                    if consecutive_provider_errors >= self._MAX_CONSECUTIVE_PROVIDER_ERRORS:
                        logger.error(
                            "[StrategyIterator] Provider inaccesible %d veces consecutivas "
                            "— abortando run con stop_reason=provider_unavailable. "
                            "Verificar modelo/proveedor configurado.",
                            consecutive_provider_errors,
                        )
                        summary.stop_reason = StopReason.PROVIDER_UNAVAILABLE
                        break
                elif iter_result.outcome not in (IterationOutcome.SKIPPED, _DuplicateOutcome.DUPLICATE):
                    summary.failed_count += 1
                    consecutive_provider_errors = 0  # el provider respondió (aunque el LLM falló)
                    # Guardar near-miss si tiene señal útil (fitness_score > 0
                    # o falló por un solo criterio de fitness).
                    # NO guardar parse/validate fails (sin yaml → sin señal útil).
                    try:
                        if not getattr(self._run, "execution", None):
                            self._persist_nearmiss_to_memory(iter_result)
                    except Exception as exc:
                        logger.debug(
                            "[StrategyIterator] No se pudo persistir near-miss: %s", exc,
                        )

                # Bug fix: best_fitness ahora trackea el max de TODAS las iter (no solo passed).
                # Antes solo se actualizaba si passed=True, lo que dejaba best_fitness=0 cuando
                # ningún iter pasaba — rompiendo `patience` y dejando al usuario sin señal del
                # mejor intento parcial. Si querés "mejor entre los aprobados", usá
                # passed_count + filtrar por outcome=PASS al revisar iterations[].
                if iter_result.fitness_score > summary.best_fitness:
                    summary.best_fitness = iter_result.fitness_score
                    summary.best_strategy_name = iter_result.strategy_name

                is_new_passing_candidate = False
                if iter_result.passed:
                    candidate_identity = _passing_candidate_identity(iter_result)
                    if candidate_identity not in seen_passing_candidates:
                        seen_passing_candidates.add(candidate_identity)
                        is_new_passing_candidate = True

                if exploration_enabled:
                    # Feedback is flattened by _summarize_metrics_for_feedback; restore
                    # the evidence envelope only for this non-financial projection.
                    metrics = iter_result.backtest_metrics
                    if isinstance(metrics, dict) and "screening_evidence" not in metrics:
                        metrics = {"screening_evidence": metrics}
                    progress = ExplorationProgress.from_iteration(
                        replace(iter_result, backtest_metrics=metrics), seen_exploration_fingerprints,
                    )
                    event = progress.progress_event()
                    if event == "exploration_progress":
                        iterations_without_exploration_progress = 0
                        seen_exploration_fingerprints.add(progress.thesis_fingerprint)
                    elif event in ("same_hypothesis", "rejected"):
                        iterations_without_exploration_progress += 1
                    # Unknown, including provider errors, neither resets nor increments.
                    no_improvement_count = iterations_without_exploration_progress
                elif fitness_progress_usable or iter_result.fitness_score > 0:
                    # Con fitness real se conserva la regla histórica: solo una
                    # mejora estricta del best_fitness reinicia la paciencia.
                    fitness_progress_usable = True
                    if iter_result.fitness_score > best_fitness_seen:
                        best_fitness_seen = iter_result.fitness_score
                        no_improvement_count = 0
                    else:
                        no_improvement_count += 1
                elif is_new_passing_candidate:
                    # Fitness suprimido/cero (milestone / Cribado): una candidata
                    # nueva que pasa Cribado reinicia la paciencia.
                    no_improvement_count = 0
                else:
                    no_improvement_count += 1
                # Sincronizar para que _run_iteration de la próxima iter pueda
                # usarlo en _compute_adaptive_temperature
                self._no_improvement_count = no_improvement_count

                # Sincronizar contadores de instancia (usados en el except)
                self._best_fitness = summary.best_fitness
                self._passed_count = summary.passed_count
                self._failed_count = summary.failed_count

                # Actualizar stats del run en storage: siempre, no solo si fitness > 0.
                # Bug detectado run llm_c15359bf00cd: total_tested/failed/passed quedaban en 0
                # porque el guard anterior (fitness_score > 0) excluía iteraciones con
                # FAIL_PARSE / FAIL_VALIDATE / FAIL_BACKTEST donde fitness es 0.
                try:
                    await self._storage.update_run_stats(
                        run_id=run_id,
                        best_fitness=summary.best_fitness,
                        passed_count=summary.passed_count,
                        failed_count=summary.failed_count,
                    )
                except Exception as exc:
                    logger.warning("[StrategyIterator] No se pudo actualizar run stats: %s", exc)

                last_result = iter_result
                if consecutive_abstentions >= MAX_CONSECUTIVE_ABSTENTIONS:
                    summary.stop_reason = StopReason.REPEATED_ABSTENTION
                    break

                # ── Log progreso ──────────────────────────────────────────────────
                status = "PASS" if iter_result.passed else iter_result.outcome.value
                logger.info(
                    "[StrategyIterator] iter=%d status=%s fitness=%.4f cost_total=$%.4f "
                    "passed=%d failed=%d",
                    iteration, status, iter_result.fitness_score,
                    summary.total_cost_usd, summary.passed_count, summary.failed_count,
                )

            else:
                # Una racha restaurada en la última iteración conserva su causa.
                summary.stop_reason = (StopReason.REPEATED_ABSTENTION
                                       if consecutive_abstentions >= MAX_CONSECUTIVE_ABSTENTIONS
                                       else StopReason.PROVIDER_UNAVAILABLE
                                       if consecutive_provider_errors >= self._MAX_CONSECUTIVE_PROVIDER_ERRORS
                                       else StopReason.MAX_ITERATIONS)
                summary.total_iterations = max_iter

        except BudgetReservationExhausted:
            if self._active_budget_result is not None:
                active = self._active_budget_result
                summary.total_cost_usd += active.cost_usd
                summary.total_prompt_tokens += active.prompt_tokens
                summary.total_completion_tokens += active.completion_tokens
                if active.cost_usd or getattr(active, '_unpriced_repair_timeouts', 0):
                    active.outcome = IterationOutcome.SKIPPED
                    active.error_msg = 'budget_reservation_exhausted'
                    await self._persist_iteration(active, active.iteration)
                    summary.iterations.append(active)
                    summary.total_iterations = active.iteration
            summary.stop_reason = StopReason.BUDGET_RESERVATION_EXHAUSTED
        except Exception as exc:
            if isinstance(exc, BudgetCheckpointError) and self._active_budget_result is not None:
                self._total_cost += self._active_budget_result.cost_usd
            logger.exception(
                "[StrategyIterator] Loop LLM abortado por excepción no manejada en run %s",
                run_id,
            )
            if resume_started is not None and not loop_entered:
                raise
            try:
                await self._storage.mark_run_completed(
                    run_id=run_id,
                    final_status="failed",
                    best_fitness=self._best_fitness if self._best_fitness else None,
                    passed_count=self._passed_count,
                    failed_count=self._failed_count,
                    stop_reason=StopReason.ERROR.value,
                )
            except Exception as storage_exc:
                logger.warning(
                    "[StrategyIterator] No se pudo marcar run como failed tras excepción: %s",
                    storage_exc,
                )
            raise
        finally:
            budget_settlement_observer.reset(settlement_token)
            budget_billed_retry_observer.reset(billed_observer_token)
            budget_unpriced_attempt_observer.reset(observer_token)
            current_budget_guard.reset(guard_token)
            self._active_budget_result = None
            self._active_budget_planner = None
            # Also flush the last completed iteration on early exit or cancellation.
            if resume_started is None or loop_entered:
                try:
                    await self._storage.update_run_stats(
                        run_id=run_id, best_fitness=summary.best_fitness,
                        passed_count=summary.passed_count, failed_count=summary.failed_count,
                    )
                except Exception as exc:
                    logger.warning("[StrategyIterator] No se pudo finalizar run stats: %s", exc)

        summary.elapsed_seconds = time.time() - start_time

        # Marcar run como completado en storage
        stop_reason_met = summary.stop_reason in (
            StopReason.TARGET_REACHED, StopReason.MAX_ITERATIONS,
            StopReason.BUDGET_EXCEEDED, StopReason.BUDGET_RESERVATION_EXHAUSTED, StopReason.PATIENCE_REACHED,
            StopReason.MAX_FAILURES, StopReason.STOPPED,
            StopReason.PROVIDER_UNAVAILABLE, StopReason.REPEATED_ABSTENTION,
        )
        if stop_reason_met:
            try:
                await self._storage.mark_run_completed(
                    run_id=run_id,
                    final_status="completed",
                    best_fitness=summary.best_fitness,
                    passed_count=summary.passed_count,
                    failed_count=summary.failed_count,
                    **({'stop_reason': summary.stop_reason.value}
                       if summary.stop_reason == StopReason.REPEATED_ABSTENTION else {}),
                )
            except Exception as exc:
                logger.warning("[StrategyIterator] No se pudo marcar run como completado: %s", exc)

        logger.info(
            "[StrategyIterator] Loop terminado. stop_reason=%s passed=%d failed=%d "
            "best_fitness=%.4f total_cost=$%.6f elapsed=%.1fs",
            summary.stop_reason.value, summary.passed_count, summary.failed_count,
            summary.best_fitness, summary.total_cost_usd, summary.elapsed_seconds,
        )

        return summary

    # ── Caché de datos del backtester ─────────────────────────────────────────

    def _get_or_build_data_cache(self, data_dir: str) -> dict | None:
        """Retorna caché de datos cargado en memoria, construyéndolo si es necesario.

        Evita recargar klines/aggTrades/oi desde disco en cada iteración del loop.
        El caché es invalidado si cambian date_from, date_to o backtest_mode.

        Returns:
            dict con los datos precargados, o None si ocurre error al cargar.
        """
        cache_key = (self._run.date_from, self._run.date_to, self._run.backtest_mode)

        # Validar si el caché actual sigue siendo válido
        if self._data_cache is not None and self._data_cache_key == cache_key:
            return self._data_cache

        # Invalidar caché anterior si los parámetros cambiaron
        if self._data_cache is not None:
            logger.info(
                "[StrategyIterator] Caché de datos invalidado: params cambiaron de %s a %s",
                self._data_cache_key, cache_key,
            )
            self._data_cache = None

        logger.info(
            "[StrategyIterator] Cargando datos en caché para modo=%s rango=%s→%s ...",
            self._run.backtest_mode, self._run.date_from, self._run.date_to,
        )
        t_load_start = time.time()

        try:
            from backend.backtest.data_loader import DataLoader
            import os
            import pandas as pd

            loader = DataLoader(data_dir)
            mode = self._run.backtest_mode
            symbol = "btcusdt"
            cache: dict = {}

            if mode == "fast":
                df = loader.load_klines_1m(
                    self._run.date_from, self._run.date_to, symbol
                )
                cache["klines"] = df
                logger.info(
                    "[StrategyIterator] Caché klines cargado: %d filas (%.2fs)",
                    len(df), time.time() - t_load_start,
                )
            elif mode == "precise":
                df = loader.load_agg_trades(
                    self._run.date_from, self._run.date_to, symbol
                )
                cache["agg_trades"] = df
                logger.info(
                    "[StrategyIterator] Caché aggTrades cargado: %d filas (%.2fs)",
                    len(df), time.time() - t_load_start,
                )
                # También cachear OI history para _replay_precise
                oi_lookup: dict[int, float] = {}
                oi_dir = os.path.join(data_dir, symbol, "oi_history")
                if os.path.isdir(oi_dir):
                    for fname in sorted(os.listdir(oi_dir)):
                        if fname.endswith(".parquet"):
                            try:
                                df_oi = pd.read_parquet(os.path.join(oi_dir, fname))
                                for row in df_oi.itertuples(index=False):
                                    oi_lookup[int(row.timestamp)] = float(row.sum_open_interest)
                            except Exception:
                                pass
                cache["oi_lookup"] = oi_lookup
            else:
                # modo "full": no cachear (requiere depth snapshots, demasiado grande)
                logger.info(
                    "[StrategyIterator] Modo 'full': sin caché en memoria (datos demasiado grandes)."
                )

            self._data_cache = cache
            self._data_cache_key = cache_key
            return cache

        except Exception as exc:
            logger.warning(
                "[StrategyIterator] No se pudo construir caché de datos: %s. "
                "El backtester cargará datos en cada iteración.",
                exc,
            )
            return None

    # ── Anti-stall por familia de indicadores ────────────────────────────────

    # Umbral de iteraciones consecutivas en la misma familia sin mejorar
    # best_fitness antes de activar el aviso de stall. El valor 3 balancea:
    # - Demasiado bajo (2): falsos positivos — el LLM puede repetir familia
    #   una vez más mientras refina sin que sea stall real.
    # - Demasiado alto (5): se queman demasiadas iters antes del aviso.
    _FAMILY_STALL_THRESHOLD: int = 3

    # Umbral de errores CONSECUTIVOS del provider antes de abortar el run.
    # Si el provider está caído N veces seguidas, no tiene sentido gastar
    # el budget restante del run. NO aplica a errores intercalados (un error
    # de provider seguido de una respuesta exitosa resetea el contador).
    # Valor 3: suficiente para detectar caída real sin abortar por un hipo puntual.
    _MAX_CONSECUTIVE_PROVIDER_ERRORS: int = 3

    def _update_family_stall_tracker(
        self,
        iteration: int,
        yaml_dict: dict,
        fitness: float,
        best_fitness_seen: float,
    ) -> None:
        """Actualiza el tracker de stall por familia de indicadores.

        Extrae la familia primaria del primer indicador de required_conditions
        del YAML generado en esta iter y la registra junto con el fitness obtenido.
        Si la misma familia aparece >= _FAMILY_STALL_THRESHOLD veces consecutivas
        SIN que best_fitness_seen mejore, setea _active_stall_signal para que
        el prompt builder lo inyecte como aviso en la proxima iter.

        El mecanismo es SOLO META: no prohibe familias por su comportamiento en
        un rango de mercado. Solo detecta estancamiento funcional dentro del run
        (el LLM que repite la misma hipotesis sin explorar).
        """
        # Cribado forces fitness to 0.0; its legacy fitness stall is misleading.
        if getattr(getattr(self._cfg, "features", None), "exploration_progress_v1", False):
            self._active_stall_signal = None
            return

        # Extraer familia del primer required (indicador clave/trigger)
        required = yaml_dict.get("required_conditions") or []
        primary_family: str | None = None
        for cond in required:
            if not isinstance(cond, dict):
                continue
            ind_name = str(cond.get("indicator", ""))
            # Buscar family en el catalogo semantico (lazy, no fatal si falla)
            try:
                catalog = self._get_semantic_catalog()
                ind_info = catalog.get(ind_name, {})
                primary_family = str(ind_info.get("family", "")) or None
            except Exception:
                pass
            # Fallback: inferir familia desde prefijo del indicador
            if not primary_family and ind_name:
                primary_family = ind_name.split("_")[0] if "_" in ind_name else ind_name
            if primary_family:
                break

        if not primary_family:
            self._active_stall_signal = None
            return

        # Registrar la iter en el tracker de esa familia
        _fp: tuple = ()
        try:
            _required = yaml_dict.get("required_conditions") or []
            _fp = tuple(sorted(
                (str(c.get("indicator", "")),)
                for c in _required if isinstance(c, dict)
            ))
        except Exception:
            pass

        self._family_stall_tracker.setdefault(primary_family, []).append(
            (iteration, _fp, fitness)
        )

        # Detectar stall: N consecutivas de la misma familia sin mejorar fitness
        entries = self._family_stall_tracker[primary_family]
        if len(entries) < self._FAMILY_STALL_THRESHOLD:
            self._active_stall_signal = None
            return

        recent = entries[-self._FAMILY_STALL_THRESHOLD:]
        # Todas son de iteraciones consecutivas (o casi)?
        recent_iters = [e[0] for e in recent]
        is_consecutive = (max(recent_iters) - min(recent_iters)) <= (self._FAMILY_STALL_THRESHOLD + 1)
        if not is_consecutive:
            self._active_stall_signal = None
            return

        # Ninguna mejoro best_fitness_seen?
        best_in_recent = max(e[2] for e in recent)
        if best_in_recent > best_fitness_seen:
            # Hubo mejora en alguna de las recientes — no es stall real
            self._active_stall_signal = None
            return

        # Stall confirmado: misma familia, N iters consecutivas, sin mejora
        self._active_stall_signal = {
            "family": primary_family,
            "count": len(recent),
            "best_fitness": best_in_recent,
            "iters": recent_iters,
        }
        logger.info(
            "[StrategyIterator] Anti-stall P6: familia '%s' repetida %d veces "
            "(iters %s) sin mejorar fitness=%.4f — inyectando aviso al LLM.",
            primary_family, len(recent), recent_iters, best_in_recent,
        )

    # ── Evaluación vía Nautilus subprocess (batch-de-1 micro-run) ────────────

    async def _eval_via_nautilus_subprocess(
        self,
        yaml_dict_local: dict,
        strategy_name: str,
        iteration: int,
        output_dir: str,
    ) -> tuple[dict, list, str | None, dict | None]:
        """Evalúa una estrategia mediante un micro-run en el worker Nautilus.

        Ciclo de vida:
          1. Crear micro_id efímero.
          2. Stagear config_dict en generator_runs vía save_manual_run_config.
          3. Spawnear nautilus_batch_worker en .venv-nautilus.
          4. Esperar con polling de stop_flag; terminar proceso si stop solicitado.
          5. En exit != 0, leer error_message y retornar como error.
          6. SELECT fila de generator_strategies para el micro_id.
          7. Eliminar el micro-run (delete_run).

        Retorna:
            (metrics_dict, equity_curve, error_str_or_None, fitness_row_or_None)
        """
        import subprocess as _subprocess

        run_id = self._run.run_id
        micro_id = f"{run_id}__iter{iteration}"

        # Serializar el YAML con position_size sobreescrito
        yaml_content_local = yaml.dump(
            yaml_dict_local,
            allow_unicode=True,
            default_flow_style=False,
            sort_keys=False,
            width=120,
        )

        # GOTCHA: worker lee fees_pct como PORCENTAJE (0.055 = 0.00055 * 100).
        # NO pasar taker_fee directamente (fracción); multiplicar * 100.
        # Forward the operator's LLM fitness_targets to the Cribado worker so the
        # micro-run applies the SAME thresholds the LLM loop uses (self._fitness_eval),
        # instead of FitnessFilters() defaults. fitness_targets is nested in the LLM
        # config; flatten it to the 7 top-level keys the worker reads (_build_fitness_filters).
        _ff = _make_fitness_filters(self._run)
        config_dict = {
            "date_from": self._run.date_from,
            "date_to": self._run.date_to,
            "initial_capital": self._run.initial_capital,
            "leverage": self._run.leverage,
            "slippage_pct": self._run.slippage_pct,
            "fees_pct": self._run.taker_fee * 100,
            "imbalance_warmup_days": self._run.imbalance_warmup_days,
            "min_profit_factor": _ff.min_profit_factor,
            "max_drawdown_pct": _ff.max_drawdown_pct,
            "min_trades": _ff.min_trades,
            "min_win_rate": _ff.min_win_rate,
            "max_consecutive_losses": _ff.max_consecutive_losses,
            "min_avg_trade_pnl": _ff.min_avg_trade_pnl,
            "min_avg_trade_pnl_enabled": _ff.min_avg_trade_pnl_enabled,
            "max_stagnation_pct": _ff.max_stagnation_pct,
            "min_payout_ratio": _ff.min_payout_ratio,
            # Window-relative activity gate (non-financial). The operator's
            # min_trades is authoritative when > 0; 0 means "auto".
            # financial_prefilter: the operator's financial targets reject on the
            # APPROXIMATE Cribado metrics only to pick who earns a full Replay.
            "screening_gates": {
                **(getattr(self._run, "screening_gates", None) or {}),
                "enabled": True,
                "min_trades": _ff.min_trades,
                "financial_prefilter": True,
            },
            "llm_capture_evidence_v1": True,
            "generated_strategies": [
                {"name": strategy_name, "yaml": yaml_content_local}
            ],
        }
        config_json_micro = json.dumps(config_dict, default=str)

        # Persistir micro-run como pending
        try:
            await self._storage.save_manual_run_config(
                run_id=micro_id,
                config_json=config_json_micro,
                date_from=self._run.date_from,
                date_to=self._run.date_to,
                initial_capital=self._run.initial_capital,
                leverage=self._run.leverage,
                backtest_mode="precise",
            )
        except Exception as exc:
            return {}, [], f"Error staging micro-run {micro_id}: {exc}", None

        # A partir de acá la fila micro-run EXISTE en generator_runs. Garantizar
        # su limpieza en TODO path de salida (éxito, error, stop, o excepción
        # inesperada durante proc.wait) con un único delete_run en el finally —
        # evita filas huérfanas (requisito de spec "no orphan rows"). delete_run
        # es idempotente y cascada a generator_strategies; los SELECT corren antes
        # del finally, así que el orden read-then-delete se preserva.
        try:
            # Resolver venv y db_path
            try:
                import backend.config as _cfg
                venv_python: str = _cfg.NAUTILUS_VENV_PATH or os.environ.get("NAUTILUS_VENV_PATH", "")
            except Exception:
                venv_python = os.environ.get("NAUTILUS_VENV_PATH", "")

            if not venv_python:
                return {}, [], "NAUTILUS_VENV_PATH not configured (mid-iteration check)", None

            db_path = self._storage._db._path

            # Abrir log compartido por run (append) — un único archivo por run en
            # vez de uno por iteración, así no se acumulan N archivos por corrida.
            logs_dir = os.path.join(os.getcwd(), "logs")
            os.makedirs(logs_dir, exist_ok=True)
            log_path = os.path.join(logs_dir, f"nautilus_llm_{run_id}.log")
            try:
                _log_fh = open(log_path, "a", encoding="utf-8", buffering=1)
            except OSError:
                _log_fh = None

            proc: "_subprocess.Popen | None" = None
            try:
                from backend.api.generator_routes import _nautilus_cache_dir
                cmd = [
                    venv_python, "-m",
                    "backend_nautilus.generator.nautilus_batch_worker",
                    micro_id, "--db-path", db_path, "--cache-dir", str(_nautilus_cache_dir()),
                ]
                proc = _subprocess.Popen(
                    cmd, cwd=os.getcwd(),
                    stdout=_log_fh if _log_fh is not None else _subprocess.DEVNULL,
                    stderr=_log_fh if _log_fh is not None else _subprocess.DEVNULL,
                )
            except Exception as exc:
                return {}, [], f"Failed to spawn Nautilus worker: {exc}", None
            finally:
                # Cerrar handle en el padre (el hijo ya heredó los FDs)
                if _log_fh is not None:
                    try:
                        _log_fh.close()
                    except Exception:
                        pass

            # Esperar con polling del stop_flag
            POLL_S = 2.0
            ret_code: int | None = None
            cooperative_stop = getattr(getattr(self._cfg, 'features', None), 'exploration_progress_v1', False)
            if cooperative_stop:
                ret_code = await wait_for_cribado(proc, self._stop_flag)
            while not cooperative_stop:
                if self._stop_flag.is_set():
                    logger.info(
                        "[StrategyIterator] Stop detectado durante wait Nautilus iter=%d — terminando proceso",
                        iteration,
                    )
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                    raise asyncio.CancelledError("Stop requested during Nautilus subprocess wait")

                try:
                    ret_code = await asyncio.wait_for(
                        asyncio.to_thread(proc.wait), timeout=POLL_S
                    )
                    break
                except asyncio.TimeoutError:
                    continue

            if ret_code != 0:
                # Leer error_message desde DB antes de que el finally elimine el micro-run
                error_msg = f"Nautilus worker exit {ret_code}"
                try:
                    _db_err = await self._storage.get_run_error_message(micro_id)
                    if _db_err:
                        error_msg = _db_err
                except Exception:
                    pass
                return {}, [], error_msg, None

            # Leer fila de estrategia (vía accesor público de storage)
            fitness_row: dict | None = None
            equity_curve: list = []
            try:
                fitness_row = await self._storage.get_first_strategy_row(micro_id)
            except Exception as exc:
                logger.warning(
                    "[StrategyIterator] No se pudo leer fitness_row micro_id=%s: %s",
                    micro_id, exc,
                )

            # Extraer equity_curve_json del fitness_row si existe
            if (fitness_row and fitness_row.get("run_id") == micro_id
                    and fitness_row.get("strategy_name") == strategy_name):
                try:
                    _eq_raw = fitness_row.get("equity_curve_json") or "[]"
                    equity_curve = json.loads(_eq_raw) if isinstance(_eq_raw, str) else []
                except Exception:
                    equity_curve = []

            from backend.generator.llm_screening_evidence import extract_evidence
            evidence = extract_evidence(fitness_row, micro_id, strategy_name)
            return evidence, equity_curve, None, fitness_row
        finally:
            # Cleanup garantizado del micro-run en cualquier salida (cascada a
            # generator_strategies). Idempotente: si ya no existe, es no-op.
            try:
                await self._storage.delete_run(micro_id)
            except Exception as exc:
                logger.warning(
                    "[StrategyIterator] Error eliminando micro_id=%s: %s", micro_id, exc,
                )

    def _fitness_row_to_iteration_result(
        self, row: dict
    ) -> tuple[dict, Any]:
        """Adapta una fila de generator_strategies a (metrics_dict, fitness_ns).

        El shape de metrics_dict debe ser idéntico al producido por
        _summarize_metrics_for_feedback para que el PromptBuilder reciba
        el mismo contrato independientemente del path de evaluación.

        fitness_ns es un SimpleNamespace que imita FitnessResult con los
        campos mínimos necesarios para el wiring posterior en _run_iteration.
        """
        import types

        try:
            fitness_json = row.get("fitness_json") or "{}"
            fitness_payload = (
                json.loads(fitness_json) if isinstance(fitness_json, str) else fitness_json
            )
            screening_evidence = fitness_payload.get("screening_evidence")
        except Exception:
            screening_evidence = None

        # Preserve the SCREENING class so save_llm_iteration never defaults to LEGACY.
        result_class = row.get("result_class") or "LEGACY"
        if isinstance(screening_evidence, dict) and screening_evidence.get("execution_ignored") == "maker":
            metrics = {"result_class": result_class, "entry_signal_count": screening_evidence["entry_signal_count"]}
        else:
            total_trades = int(row.get("total_trades") or 0)
            net_profit = float(row.get("net_profit") or 0.0)
            metrics = {
                "total_trades": total_trades,
                "total_pnl": net_profit,
                "profit_factor": float(row.get("profit_factor") or 0.0),
                "win_rate": float(row.get("win_rate") or 0.0),
                "max_drawdown_pct": float(row.get("max_drawdown_pct") or 0.0),
                "avg_trade": net_profit / total_trades if total_trades > 0 else 0.0,
                "sharpe_ratio": float(row.get("sharpe") or 0.0),
                "sortino_ratio": 0.0,
                "avg_duration_seconds": float(row.get("avg_duration_minutes") or 0.0) * 60.0,
                "max_consecutive_losses": int(row.get("max_consecutive_losses") or 0),
                "result_class": result_class,
            }
        if isinstance(screening_evidence, dict):
            metrics["screening_evidence"] = screening_evidence

        try:
            _ff_raw = row.get("filter_failures") or "[]"
            filter_failures: list = json.loads(_ff_raw) if isinstance(_ff_raw, str) else []
        except Exception:
            filter_failures = []

        fitness_ns = types.SimpleNamespace(
            fitness_score=float(row.get("fitness_score") or 0.0),
            passes_filters=bool(row.get("passes_filters")),
            filter_failures=filter_failures,
            # Carry the strategy direction from the Cribado micro-run row so the
            # terminal persist does not fall back to save_llm_iteration's "LONG"
            # default — that silently mislabels SHORT strategies and corrupts the
            # by_direction aggregation.
            direction=str(row.get("direction") or "LONG"),
        )

        return metrics, fitness_ns

    # ── Ejecución de una iteración ────────────────────────────────────────────

    async def _switch_credit_provider(self, exc: Exception, iteration: int, phase: str) -> bool:
        """Persist and activate the one permitted Zen credit fallback."""
        if (self._cfg.provider_fallback != "openai" or self._cfg.provider != "opencode_zen"
                or not is_credit_exhaustion(exc)):
            return False
        from backend.llm.factory import list_available_providers
        from backend.llm.exceptions import LLMConfigError
        if not any(p["provider"] == "openai" and p["configured"] for p in list_available_providers()):
            return False
        config = await self._storage.get_run_config_dict(self._run.run_id)
        if config.get("provider_fallback_event"):
            return False
        try:
            provider = get_provider("openai", model="gpt-6.1-sol")
        except LLMConfigError:
            return False
        event = {
            "from_provider": "opencode_zen", "from_model": self._cfg.model or self._provider.default_model,
            "to_provider": "openai", "to_model": "gpt-6.1-sol", "iteration": iteration,
            "reason": "credit_exhaustion", "phase": phase, "at": datetime.now(timezone.utc).isoformat(),
        }
        designer = dict(config.get("designer") or {})
        designer.update(provider="openai", model="gpt-6.1-sol")
        await self._storage.merge_run_config_json(self._run.run_id, {
            "provider_fallback_event": event, "designer": designer,
        })
        self._provider = provider
        self._cfg.provider, self._cfg.model = "openai", "gpt-6.1-sol"
        self._ctx_manager._provider = provider
        if self._hypothesis_planner is not None:
            self._hypothesis_planner.provider = provider
        logger.warning("[StrategyIterator] Zen credit exhaustion: switched to openai/gpt-6.1-sol at iteration %d", iteration)
        return True

    async def _transcribed_generate(self, provider, request, iteration, phase):
        """Record each outer provider call without affecting its result or accounting."""
        from dataclasses import asdict
        import hashlib
        from backend.generator.llm_designer import transcript

        try:
            response = await provider.generate(request)
        except Exception as exc:
            response, error = None, exc
        else:
            error = None
        try:
            attempts = getattr(self, '_transcript_attempts', None)
            if attempts is None:
                self._transcript_attempts = attempts = {}
            key = (iteration, phase)
            attempts[key] = attempts.get(key, 0) + 1
            serialized = json.dumps(asdict(request), ensure_ascii=False, sort_keys=True, separators=(',', ':'))
            system = request.system_prompt or ''
            usage = getattr(response if error is None else error, 'usage', None)
            record = {
                'iteration': iteration, 'phase': phase, 'attempt': attempts[key],
                'provider': getattr(response, 'provider', None) or provider.provider_name,
                'model': getattr(response, 'model', None) or request.model or provider.default_model,
                'system_prompt_sha256': hashlib.sha256(system.encode('utf-8')).hexdigest(),
                'request_sha256': hashlib.sha256(serialized.encode('utf-8')).hexdigest(),
                'messages': transcript.variable_messages(request.messages, system, [
                    ('## ALLOWED INDICATORS', '## Cómo usar los indicadores — REGLA ÚNICA'),
                ]),
                'response': getattr(response, 'content', None),
                'tokens_in': getattr(usage, 'prompt_tokens', 0),
                'tokens_out': getattr(usage, 'completion_tokens', 0),
                'cost': getattr(usage, 'estimated_cost_usd', 0.0),
                'outcome': 'error' if error else 'success',
                'error_class': type(error).__name__ if error else None,
            }
            timestamp = getattr(response, 'timestamp', None)
            if timestamp is not None:
                record['timestamp'] = str(timestamp)
            root = os.environ.get('RTB_LLM_LOGS_ROOT', os.path.join(os.getcwd(), 'logs'))
            await asyncio.to_thread(transcript.append_transcript, root, self._run.run_id, record)
        except Exception:
            logger.warning('[StrategyIterator] Could not record LLM transcript', exc_info=True)
        if error is not None:
            raise error
        return response

    async def _generate_with_credit_fallback(self, request, iteration, current_cost=0.0, provider=None, phase='designer'):
        """Retry the same request once after a run-wide credit switch."""
        from backend.llm.base import LLMUsage
        try:
            return await self._transcribed_generate(provider or self._provider, request, iteration, phase)
        except (BudgetReservationExhausted, BudgetCheckpointError):
            raise
        except Exception as exc:
            usage = getattr(exc, 'usage', None)
            billed = usage.estimated_cost_usd if isinstance(usage, LLMUsage) else 0.0
            if self._total_cost + current_cost + billed >= self._cfg.max_budget_usd:
                raise
            if not await self._switch_credit_provider(exc, iteration, phase):
                raise
            billed_observer = budget_billed_retry_observer.get()
            if isinstance(usage, LLMUsage) and billed_observer is not None:
                billed_observer(usage)
                usage = None  # Already included in the active iteration; do not merge again.
            request.model = self._cfg.model
            try:
                response = await self._transcribed_generate(self._provider, request, iteration, phase)
            except Exception as retry_error:
                if isinstance(usage, LLMUsage):
                    retry_usage = getattr(retry_error, 'usage', None)
                    if not isinstance(retry_usage, LLMUsage):
                        retry_usage = LLMUsage()
                    retry_usage.prompt_tokens += usage.prompt_tokens
                    retry_usage.completion_tokens += usage.completion_tokens
                    retry_usage.estimated_cost_usd += usage.estimated_cost_usd
                    retry_error.usage = retry_usage
                raise
            if isinstance(usage, LLMUsage):
                response.usage.prompt_tokens += usage.prompt_tokens
                response.usage.completion_tokens += usage.completion_tokens
                response.usage.estimated_cost_usd += usage.estimated_cost_usd
            return response

    async def _run_iteration(
        self,
        iteration: int,
        last_result: IterationResult | None,
        data_dir: str,
        output_dir: str,
    ) -> IterationResult:
        """Ejecuta una iteración completa: LLM → parse → validate → backtest → fitness → persist."""

        result = IterationResult(iteration=iteration, outcome=IterationOutcome.FAIL_PARSE)
        self._active_budget_result = result
        t0 = time.time()
        run_id = self._run.run_id

        # ── 1. Construir request para el LLM ─────────────────────────────────
        # Pasamos la memoria intra-run para que el prompt iterate avise al LLM
        # de combos R01/RA01 que ya fallaron en este run (P4).
        history = self._ctx_manager.get_history_for_request()
        hypothesis_kwargs = {}
        if self._cfg.features.hypothesis_planner_v1 and self._cfg.planner_mode == "separate":
            if self._hypothesis_planner is None:
                self._hypothesis_planner = HypothesisPlanner(self._provider)
            planner = self._hypothesis_planner
            # Respect the remaining run budget, including retries inside the planner.
            planner.max_budget_usd = max(0.0, self._cfg.max_budget_usd - self._total_cost)
            archetypes = [self._prompt_builder.prepare_iteration(iteration, last_result, getattr(self, '_rejection_history', None))]
            self._prompt_builder.select_catalog(getattr(self, '_rejection_history', None))
            niche_instruction = self._prompt_builder.select_niche(getattr(self, '_rejection_history', None))
            result._niche = self._prompt_builder.current_niche
            result._niche_coverage = dict(self._prompt_builder.current_niche_coverage)
            result._catalog_version = self._prompt_builder.current_catalog_version
            result._niche_universe_size = self._prompt_builder.current_niche_universe_size
            async def generate_planner_request(request, cost):
                messages = list(request.messages)
                if messages:
                    messages[-1] = replace(messages[-1], content=messages[-1].content + '\n' + niche_instruction)
                return await self._generate_with_credit_fallback(replace(request, messages=messages), iteration, cost, planner.provider, phase='planner')
            planner.generate_request = generate_planner_request
            allowed = set(self._prompt_builder.current_catalog_exposure)
            catalog = {name: value for name, value in self._get_semantic_catalog().items() if name in allowed}
            from backend.generator.llm_designer.archetypes import filter_catalog_for_archetype
            planner_catalog = filter_catalog_for_archetype(catalog, archetypes[0])
            result._catalog_exposure = [name for name, entry in planner_catalog.items() if planner._supported(name, entry)]
            self._active_budget_planner = planner
            planned_direction = self._both_planned_direction()
            try:
                planned = await planner.plan_brief(
                    {'direction': planned_direction or self._run.direction, 'archetypes': archetypes,
                     'strategy_brief': self._run.strategy_brief},
                    self._strategy_intent, catalog, self._prior_hypotheses,
                )
            except BudgetReservationExhausted:
                planned = getattr(planner, '_active_result', None)
                if planned is not None:
                    result.prompt_tokens += planned.prompt_tokens
                    result.completion_tokens += planned.completion_tokens
                    result.cost_usd += planned.cost_usd
                raise
            finally:
                self._active_budget_planner = None
            result.prompt_tokens += planned.prompt_tokens
            result.completion_tokens += planned.completion_tokens
            result.cost_usd += planned.cost_usd
            def bind_provenance(card):
                return card.model_copy(update={'provenance': {
                    'run_id': str(run_id), 'iteration': str(iteration),
                    'provider': str(self._cfg.provider), 'model': str(self._cfg.model or ''),
                    'planner_template_version': '1', 'card_schema_version': str(card.schema_version),
                }})
            if planned.card is None:
                result._planner_failure = True
                result._planner_issue_messages = [issue.message for issue in planned.issues]
                rejected = dict(planned.rejected_card) if planned.rejected_card is not None else None
                if rejected is not None:
                    rejected['provenance'] = {'run_id': str(run_id), 'iteration': str(iteration),
                        'provider': str(self._cfg.provider), 'model': str(self._cfg.model or ''),
                        'planner_template_version': '1', 'card_schema_version': '1'}
                planner_details = {
                    'issues': [issue.model_dump(mode='json') for issue in (planned.issue_history or planned.issues)],
                    'retry_count': planned.retry_count,
                    'rejected_card': rejected,
                }
                result.outcome = IterationOutcome.FAIL_VALIDATE
                if planned.provider_exception is not None:
                    outcome, transient = classify_llm_request_failure(planned.provider_exception)
                    if outcome == IterationOutcome.FAIL_PROVIDER:
                        result.outcome = outcome
                        result.transient_provider_error = transient
                        result._quota_exhaustion = is_quota_exhaustion(planned.provider_exception)
                result.error_msg = 'hypothesis_planner: ' + (planned.issues[0].message if planned.issues else 'no card')
                result.latency_ms = (time.time() - t0) * 1000
                if result.outcome == IterationOutcome.FAIL_PROVIDER:
                    exc = planned.provider_exception
                    await self._persist_rejected(
                        result=result, iteration_number=iteration, rejection_layer='provider',
                        rejection_details=result.error_msg,
                        rejection_payload={'error_type': type(exc).__name__, 'status_code': getattr(exc, 'status_code', None), 'provider': getattr(exc, 'provider', None), **planner_details},
                    )
                    from backend.llm.exceptions import LLMConfigError
                    if isinstance(exc, LLMConfigError) and not is_quota_exhaustion(exc):
                        logger.error('[StrategyIterator] Error de configuración del provider — abortando run para no agotar el presupuesto en reintentos inútiles.')
                        raise exc
                else:
                    await self._persist_iteration(result, iteration)
                    await self._persist_rejected(result, iteration, 'hypothesis_planner', result.error_msg, planner_details)
                return result
            planned.card = bind_provenance(planned.card)
            if planned_direction is not None and planned.card.direction != planned_direction:
                result._planner_failure = True
                result._planner_issue_messages = ['Direction is not allowed by the run']
                result.outcome = IterationOutcome.FAIL_VALIDATE
                result.error_msg = 'hypothesis_planner: Direction is not allowed by the run'
                result.latency_ms = (time.time() - t0) * 1000
                await self._persist_iteration(result, iteration)
                await self._persist_rejected(
                    result, iteration, 'hypothesis_planner', result.error_msg,
                    {'issues': [{'code': 'direction', 'severity': 'error', 'field': 'direction',
                                 'message': 'Direction is not allowed by the run'}],
                     'retry_count': planned.retry_count,
                     'rejected_card': planned.card.model_dump(mode='json')},
                )
                return result
            result._hypothesis_card = {
                'schema_version': 1, 'card': planned.card.model_dump(mode='json'),
                'card_sha256': card_sha256(planned.card), 'fingerprint': fingerprint_card(planned.card, catalog),
            }
            if self._total_cost + result.cost_usd >= self._cfg.max_budget_usd:
                result._planner_failure = True
                result._planner_issue_messages = ['Remaining run budget exhausted']
                result.outcome = IterationOutcome.FAIL_VALIDATE
                result.error_msg = 'hypothesis_planner: Remaining run budget exhausted'
                result.latency_ms = (time.time() - t0) * 1000
                await self._persist_iteration(result, iteration)
                return result
            hypothesis_kwargs['hypothesis_context'] = planner.serialize_card_for_strategy_prompt(planned.card)
            hypothesis_kwargs['archetype_prepared'] = True
            hypothesis_kwargs['niche_already_selected'] = planned_direction is not None
            if planned_direction is None:
                hypothesis_kwargs['hypothesis_direction'] = planned.card.direction
        embedded_snapshot = None
        if (self._cfg.features.hypothesis_planner_v1 and self._cfg.planner_mode == 'embedded'
                and self._cfg.features.structured_strategy_draft_v1):
            # M2.6 embedded: sin llamada previa; la ficha llega en la respuesta tipada y se
            # valida con el mismo snapshot que usa el planner separado.
            rejection_history = getattr(self, '_rejection_history', None)
            archetype = self._prompt_builder.prepare_iteration(iteration, last_result, rejection_history)
            self._prompt_builder.select_catalog(rejection_history)
            self._prompt_builder.select_niche(rejection_history)
            planned_direction = self._both_planned_direction()
            allowed = set(self._prompt_builder.current_catalog_exposure)
            embedded_snapshot = {
                'direction': planned_direction or self._run.direction,
                'archetypes': [archetype],
                'filtered_catalog': {name: value for name, value in self._get_semantic_catalog().items() if name in allowed},
                'prior_fingerprints': list(self._prior_hypotheses), 'strategy_intent': self._strategy_intent,
            }
            hypothesis_kwargs['archetype_prepared'] = True
            hypothesis_kwargs['niche_already_selected'] = planned_direction is not None
            if self._hypothesis_planner is None:
                self._hypothesis_planner = HypothesisPlanner(self._provider)
            hypothesis_kwargs['hypothesis_context'] = self._hypothesis_planner.embedded_card_rules(embedded_snapshot)
        request = self._prompt_builder.build_request(
            iteration=iteration,
            history=history,
            last_result=last_result,
            validation_blacklist=self._validation_blacklist,
            archetype_slot_blacklist=self._archetype_slot_blacklist,
            required_fingerprints=self._required_fingerprints,
            stall_signal=self._active_stall_signal,
            last_directions=list(self._direction_history),
            previous_results=getattr(self, '_rejection_history', None),
            **hypothesis_kwargs,
        )
        result._catalog_exposure = list(self._prompt_builder.current_catalog_exposure)
        result._catalog_coverage = dict(self._prompt_builder.current_catalog_coverage)
        result._catalog_version = self._prompt_builder.current_catalog_version
        result._niche_universe_size = self._prompt_builder.current_niche_universe_size
        result._niche = self._prompt_builder.current_niche
        result._niche_coverage = dict(self._prompt_builder.current_niche_coverage)
        history_user_msg = request.messages[-1] if request.messages else None
        structured_adapter = self._structured_adapter()
        if structured_adapter is not None:
            request = self._structured_request(request, self._prompt_catalog_adapter(structured_adapter))

        if getattr(self, '_abstention_feedback', False) and request.messages:
            request.messages[-1].content += '\n\n' + ABSTENTION_FEEDBACK

        # Fix C (light) — capturar el feedback que VA al LLM (último USER msg
        # del request, que es el prompt iterate construido para esta iter).
        # Lo persistimos junto con el reasoning del LLM en `raw_yaml` de la DB
        # (campo que estaba vacío) para auditoría posterior. NO se loguea a
        # archivo — solo un snippet INFO con primeros chars.
        _feedback_to_llm = ""
        if request.messages:
            _last_user = request.messages[-1]
            _feedback_to_llm = getattr(_last_user, "content", "") or ""
        result.feedback_sent = _feedback_to_llm
        if iteration > 1 and _feedback_to_llm:
            _preview = _feedback_to_llm.replace("\n", " | ")[:200]
            logger.info(
                "[StrategyIterator] feedback_to_llm iter=%d len=%d preview=%r",
                iteration, len(_feedback_to_llm), _preview,
            )

        # Temperature: override manual si el usuario lo activó, si no adaptativa.
        # Adaptativa responde al estado del loop (proporcional a max_iterations).
        # Rango [0.3, 0.8] compatible con claude/gpt/gemini/oss.
        if getattr(self._cfg, "temperature_override", False):
            request.temperature = self._cfg.temperature
            logger.info(
                "[StrategyIterator] iter=%d temp=%.2f mode=manual_override",
                iteration, request.temperature,
            )
        else:
            # Bug fix: la fase del log antes se calculaba con `int(max_iter)*0.15`
            # (orden incorrecto) que daba 3.75 en vez de 3, dejando el log inconsistente
            # con la temp real. Ahora la función adaptativa devuelve (temp, phase) y el
            # log usa exactamente la fase que decidió la temperatura — single source of truth.
            adaptive_temp, _phase = _compute_adaptive_temperature_with_phase(
                iteration=iteration,
                max_iterations=int(self._run.max_iterations),
                prev_passed=self._passed_count,
                iterations_without_improvement=self._no_improvement_count,
            )
            request.temperature = adaptive_temp
            logger.info(
                "[StrategyIterator] iter=%d/%d temp=%.2f mode=adaptive phase=%s "
                "passed=%d no_improve=%d best_fit=%.4f",
                iteration, self._run.max_iterations, adaptive_temp, _phase,
                self._passed_count, self._no_improvement_count,
                getattr(self, "_best_fitness", 0.0),
            )

        # ── 2. Llamar al LLM ─────────────────────────────────────────────────
        await self._emit_activity(run_id, iteration, "prompting",
                                  f"{self._cfg.provider}/{self._cfg.model or 'default'}")
        t_llm_start = time.time()
        try:
            response = await self._generate_with_credit_fallback(request, iteration, result.cost_usd)
        except (BudgetReservationExhausted, BudgetCheckpointError):
            raise
        except Exception as exc:
            from backend.llm.exceptions import (
                LLMConfigError, LLMAPIError, LLMTimeoutError, LLMConnectionError,
                LLMRateLimitError,
            )
            # ── Clasificación de errores del PROVIDER (no del LLM) ──────────
            # Tres categorías:
            #   A) LLMConfigError (401, 403): config rota → FAIL_PROVIDER y
            #      abortar run (credenciales inválidas no se resuelven reintentando)
            #   A2) LLMAPIError 4xx (p. ej. saldo insuficiente): FAIL_PROVIDER no
            #      transitorio → sí cuenta contra max_failures.
            #   B) 5xx, timeout, rate limit, connection error: error TRANSITORIO
            #      del servidor/red → FAIL_PROVIDER con rejection_layer='provider'
            #      NO cuenta contra max_failures (no es falla del LLM/YAML).
            #      Se rastrean consecutive_provider_errors para corte temprano.
            #   C) Otros: FAIL_PARSE (error en el lado del LLM/respuesta)
            # Bug original: runs llm_6170811c7c59 / llm_25d43a904f39 usaron
            # opencode_zen/minimax-m2.5 → HTTP 500 en todos los reintentos →
            # se guardaban como fail_backtest/FAIL_BT confundiendo la causa.
            failure_outcome, is_transient = classify_llm_request_failure(exc)
            is_provider_error = failure_outcome == IterationOutcome.FAIL_PROVIDER

            # Extraer status_code y error_type para persistencia
            _status_code: int | None = getattr(exc, "status_code", None)
            _error_type = type(exc).__name__
            _provider_name: str | None = getattr(exc, "provider", None)

            result.error_msg = (
                f"Provider error [{_error_type}]: {exc}"
                if is_provider_error
                else f"LLM error: {exc}"
            )
            result.outcome = failure_outcome
            # Algunas respuestas facturadas fallan antes de producir texto util.
            # Conservar su uso en persistencia y en el presupuesto del run.
            from backend.llm.base import LLMUsage
            billed_usage = getattr(exc, "usage", None)
            if isinstance(billed_usage, LLMUsage):
                result.prompt_tokens += billed_usage.prompt_tokens
                result.completion_tokens += billed_usage.completion_tokens
                result.cost_usd += billed_usage.estimated_cost_usd
            result.transient_provider_error = is_transient
            result._quota_exhaustion = is_quota_exhaustion(exc)
            result.latency_ms = (time.time() - t0) * 1000

            if is_transient:
                logger.warning(
                    "[StrategyIterator] FAIL_PROVIDER iter=%d "
                    "(tipo=%s status=%s provider=%s) — NO consume max_failures: %s",
                    iteration, _error_type, _status_code, _provider_name, str(exc)[:200],
                )
            else:
                logger.error(
                    "[StrategyIterator] LLM request fallido en iter=%d: %s",
                    iteration, exc,
                )

            # Persistir con rejection_layer='provider' si es error de provider
            if is_provider_error:
                await self._persist_rejected(
                    result=result,
                    iteration_number=iteration,
                    rejection_layer="provider",
                    rejection_details=result.error_msg,
                    rejection_payload={
                        "error_type": _error_type,
                        "status_code": _status_code,
                        "provider": _provider_name,
                    },
                )
            else:
                await self._persist_iteration(result, iteration)

            # Errores de configuración/credenciales NO se resuelven reintentando.
            if isinstance(exc, LLMConfigError) and not is_quota_exhaustion(exc):
                logger.error(
                    "[StrategyIterator] Error de configuración del provider — "
                    "abortando run para no agotar el presupuesto en reintentos inútiles."
                )
                raise
            return result
        t_llm_call = time.time() - t_llm_start

        result.prompt_tokens += response.usage.prompt_tokens
        result.completion_tokens += response.usage.completion_tokens
        result.cost_usd += response.usage.estimated_cost_usd
        result.latency_ms = response.latency_ms

        # ── Guardrail de truncamiento: detectar respuesta cortada por max_tokens ──
        # Si completion_tokens >= max_tokens configurado, la respuesta probablemente
        # fue truncada → el YAML estará incompleto → FAIL_PARSE innecesario.
        # Marcar como FAIL_PARSE con mensaje específico para que el LLM reciba
        # feedback de "generar YAML más corto, sin razonamiento largo".
        # No rompe proveedores que no exponen finish_reason (comprobamos ambos).
        _max_tokens_cfg = getattr(self._cfg, "max_tokens", 0) or 0
        _completion_toks = response.usage.completion_tokens or 0
        _finish_reason = getattr(response, "finish_reason", None) or ""
        _finish_reason_lower = _finish_reason.lower() if isinstance(_finish_reason, str) else ""
        _is_truncated = (
            (_max_tokens_cfg > 0 and _completion_toks >= _max_tokens_cfg)
            or _finish_reason_lower in ("length", "max_tokens")
        )
        if _is_truncated:
            _trunc_msg = (
                f"Respuesta LLM probablemente truncada: completion_tokens={_completion_toks} "
                f">= max_tokens={_max_tokens_cfg} (finish_reason={_finish_reason!r}). "
                "Generar YAML más corto — sin razonamiento largo, sin comentarios, solo YAML."
            )
            logger.warning(
                "[StrategyIterator] TRUNCATION_GUARD iter=%d %s",
                iteration, _trunc_msg,
            )
            result.error_msg = _trunc_msg
            result.outcome = IterationOutcome.FAIL_PARSE
            result.yaml_raw = response.content[:500] if response.content else ""
            if structured_adapter is not None:
                from types import SimpleNamespace
                self._record_structured_draft(result, response.content, SimpleNamespace(
                    success=False, structured_failure_class='truncated', structured_draft=None, yaml_raw=''))
            await self._persist_iteration(result, iteration)
            await self._persist_rejected(
                result=result,
                iteration_number=iteration,
                rejection_layer="parse",
                rejection_details=_trunc_msg,
                rejection_payload={"truncated": True, "completion_tokens": _completion_toks,
                                   "max_tokens": _max_tokens_cfg, "finish_reason": _finish_reason},
            )
            return result

        if response.content.strip() in ('', '---'):
            result.outcome = IterationOutcome.FAIL_PARSE
            result.yaml_raw = response.content
            result.error_msg = ABSTENTION_FEEDBACK
            if structured_adapter is not None:
                parsed = structured_adapter.to_parse_result(response.content)
                self._record_structured_draft(result, response.content, parsed)
                result.error_msg = 'parse_error: ' + ABSTENTION_FEEDBACK
            await self._persist_rejected(result, iteration, 'abstention', result.error_msg)
            return result

        # Añadir el prompt del usuario al historial
        # (el último mensaje USER del request, que es el nuevo turno)
        user_msg = history_user_msg
        if user_msg:
            self._ctx_manager.add_message(user_msg)
        # Añadir la respuesta del asistente al historial.
        # Para YAML_STRATEGY con prefill, el contenido devuelto por la API
        # es la continuación posterior al prefill "---". Guardamos el mensaje
        # completo (prefill + contenido) para que el historial sea coherente y
        # el LLM en la siguiente iteración vea una respuesta YAML válida, no
        # un fragmento que empieza a mitad del documento.
        from backend.llm.base import ResponseFormat
        if request.response_format == ResponseFormat.YAML_STRATEGY and not response.content.startswith("---"):
            assistant_content = "---\n" + response.content
            # YAML válido no requiere '---' al inicio; sólo lo prependemos
            # para que el historial conversacional refleje el documento completo.
            # Este caso es esperado, no un error — log DEBUG.
            logger.debug(
                "[StrategyIterator] Normalizando respuesta YAML iter=%d: "
                "se antepuso '---' para historial conversacional.",
                iteration,
            )
        else:
            assistant_content = response.content
        self._ctx_manager.add_assistant(assistant_content)

        # ── 3. Parsear la respuesta ───────────────────────────────────────────
        await self._emit_activity(run_id, iteration, "parsing", "")
        t_parse_start = time.time()
        if structured_adapter is not None:
            parse_result = structured_adapter.to_parse_result(response.content)
            self._record_structured_draft(result, response.content, parse_result)
        else:
            parse_result = self._parser.parse(response.content)
        t_parse = time.time() - t_parse_start
        # Reasoning: priorizar el reasoning_content nativo del provider (Claude
        # thinking blocks, OSS reasoning_content). Si el modelo no lo devuelve,
        # usar el reasoning extraído por el ResponseParser (texto antes del YAML).
        # Estamos pagando esos tokens igual — capturarlos cuesta cero extra.
        provider_reasoning = (response.reasoning or "").strip()
        result.llm_reasoning = provider_reasoning or parse_result.reasoning
        result.audit_blob = parse_result.audit_blob or ""
        if structured_adapter is not None:
            result.audit_blob = self._safe_draft_audit(result.audit_blob)
        result.yaml_raw = parse_result.yaml_raw
        if structured_adapter is not None:
            self._update_final_yaml_hash(result)

        # Fix C (light) — snippet del reasoning al log INFO. Source ('provider'
        # = thinking nativo, 'parser' = prose pre-YAML) ayuda a debug.
        if result.llm_reasoning:
            _src = "provider" if provider_reasoning else "parser"
            _preview = result.llm_reasoning.replace("\n", " | ")[:300]
            logger.info(
                "[StrategyIterator] llm_reasoning iter=%d src=%s len=%d preview=%r",
                iteration, _src, len(result.llm_reasoning), _preview,
            )

        if not parse_result.success:
            result.error_msg = parse_result.error
            # Contrato tipado (M3): JSON válido que viola el schema es una falla de
            # validación, no de parseo. OFF: siempre FAIL_PARSE como antes.
            failure_class = getattr(parse_result, 'structured_failure_class', '')
            schema_failure = failure_class in ('schema_error', 'card_error')
            result.outcome = IterationOutcome.FAIL_VALIDATE if schema_failure else IterationOutcome.FAIL_PARSE
            if failure_class == 'card_error':
                parse_result.error = 'hypothesis_planner: ' + parse_result.error.removeprefix('card_error: ')
                result.error_msg = parse_result.error
            logger.warning(
                "[StrategyIterator] %s iter=%d: %s", result.outcome.value.upper(), iteration, parse_result.error
            )
            logger.info(
                "[StrategyIterator][TIMING] iter=%d t_llm_call=%.2fs t_parse=%.2fs "
                "outcome=%s total=%.2fs",
                iteration, t_llm_call, t_parse, result.outcome.value.upper(), time.time() - t0,
            )
            await self._persist_iteration(result, iteration)
            await self._persist_rejected(
                result=result,
                iteration_number=iteration,
                rejection_layer=("hypothesis_planner" if failure_class == 'card_error'
                                 else "schema" if schema_failure else "parse"),
                rejection_details=parse_result.error,
                rejection_payload={
                    "error": parse_result.error,
                    "raw_response_excerpt": (response.content or "")[:PARSE_FAILURE_EXCERPT_CHARS],
                    "raw_response_chars": len(response.content or ""),
                    "raw_response_truncated": len(response.content or "") > PARSE_FAILURE_EXCERPT_CHARS,
                    "finish_reason": response.finish_reason,
                },
            )
            # NO llamar inject_error_feedback: _build_iterate_user_prompt ya reconstruye
            # el error desde last_result.error_msg / last_result.outcome, por lo que
            # inject_error_feedback generaría un segundo USER consecutivo en el historial.
            return result

        yaml_dict = parse_result.yaml_dict
        result.yaml_content = parse_result.yaml_content
        result.strategy_name = str(yaml_dict.get("name", f"strategy_iter_{iteration}"))
        if await self._reject_disabled_strategy(yaml_dict, result, iteration):
            return result
        if embedded_snapshot is not None:
            if await self._bind_embedded_card(result, parse_result, embedded_snapshot, iteration, t0):
                return result

        hypothesis = getattr(result, '_hypothesis_card', None)
        if hypothesis is not None:
            if str(yaml_dict.get('direction', '')).strip().upper() != hypothesis['card']['direction']:
                result.outcome = IterationOutcome.FAIL_VALIDATE
                result.error_msg = 'hypothesis_direction_mismatch'
                await self._persist_rejected(result, iteration, 'hypothesis_direction_mismatch', result.error_msg)
                return result
            from backend.generator.nautilus_indicator_gate import _iter_condition_refs
            actual = {name for _, name in _iter_condition_refs(yaml_dict) if name}
            result._hypothesis_warnings = sorted(actual - set(hypothesis['card']['indicator_requirements']))
        if await self._reject_planned_niche_direction(result, iteration, yaml_dict):
            return result

        # Fix 3 — Registrar dirección de esta iter para el guard de diversidad
        try:
            _parsed_dir = str(yaml_dict.get("direction", "")).upper().strip()
            if _parsed_dir in ("LONG", "SHORT"):
                self._direction_history.append(_parsed_dir)
        except Exception:
            pass

        # ── 4. Dry-run: saltar backtest (pero NO validaciones) ───────────────
        # dry_run salta el backtest pesado, pero la validación semántica
        # (paso 5b) se ejecuta igualmente para garantizar que el YAML generado
        # no viola las reglas del arquetipo activo.
        _dry_run_active = self._cfg.dry_run

        # ── 5. Validar estructura del YAML ────────────────────────────────────
        await self._emit_activity(run_id, iteration, "validating",
                                  result.strategy_name or "")
        t_validate_start = time.time()

        # ── 5.0 Auto-corrección de módulos vs catálogo semántico ────────────
        # El LLM frecuentemente declara module='general' para indicadores que
        # viven en orderflow (o viceversa). Sin esto, el evaluator hace lookup
        # contra el módulo equivocado y devuelve None — que en backtest se cae
        # al fallback "_backtest_mode = True", silenciando el bug y produciendo
        # estrategias con 0 trades sin razón visible. Aquí reescribimos el
        # módulo al correcto basado en semantic_catalog.yaml (single source of
        # truth) y reportamos las correcciones al feedback del LLM.
        try:
            from backend.signals.strategy_validator import autocorrect_modules_from_catalog
            module_corrections, unknown_indicators = autocorrect_modules_from_catalog(yaml_dict)
            if module_corrections:
                result.module_corrections = list(module_corrections)
                logger.info(
                    "[StrategyIterator] iter=%d auto-corrected %d module(s): %s",
                    iteration, len(module_corrections), module_corrections,
                )
            if unknown_indicators:
                numbered = "\n".join(f"{i+1}. {e}" for i, e in enumerate(unknown_indicators))
                result.error_msg = (
                    f"Previous YAML referenced indicators not found in the semantic catalog "
                    f"(possibly invented names). Use ONLY indicator names from the provided "
                    f"catalog:\n{numbered}"
                )
                result.outcome = IterationOutcome.FAIL_VALIDATE
                result.filter_failures = unknown_indicators
                t_validate = time.time() - t_validate_start
                logger.warning(
                    "[StrategyIterator] FAIL_VALIDATE iter=%d unknown_indicators: %s",
                    iteration, unknown_indicators,
                )
                await self._persist_iteration(result, iteration)
                await self._persist_rejected(
                    result=result,
                    iteration_number=iteration,
                    rejection_layer="syntactic",
                    rejection_details=result.error_msg,
                    rejection_payload={"unknown_indicators": unknown_indicators},
                )
                return result
        except Exception as exc:
            logger.warning(
                "[StrategyIterator] auto-corrección de módulos falló (no fatal): %s", exc,
            )
            module_corrections = []

        try:
            validate_errors = self._validate_strategy(yaml_dict)
            if validate_errors:
                # Formatear como lista numerada para que el LLM vea cada error claramente
                numbered = "\n".join(f"{i+1}. {e}" for i, e in enumerate(validate_errors))
                result.error_msg = f"Previous YAML was rejected by validator:\n{numbered}"
                result.outcome = IterationOutcome.FAIL_VALIDATE
                result.filter_failures = validate_errors  # exponer errores detallados
                t_validate = time.time() - t_validate_start
                logger.warning(
                    "[StrategyIterator] FAIL_VALIDATE iter=%d: %s", iteration, result.error_msg
                )
                logger.info(
                    "[StrategyIterator][TIMING] iter=%d t_llm_call=%.2fs t_parse=%.2fs "
                    "t_validate=%.2fs outcome=FAIL_VALIDATE total=%.2fs",
                    iteration, t_llm_call, t_parse, t_validate, time.time() - t0,
                )
                await self._persist_iteration(result, iteration)
                await self._persist_rejected(
                    result=result,
                    iteration_number=iteration,
                    rejection_layer="syntactic",
                    rejection_details=result.error_msg,
                    rejection_payload={"errors": validate_errors},
                )
                # NO llamar inject_error_feedback: _build_iterate_user_prompt ya incluye
                # last.error_msg y last.outcome en el próximo prompt USER, evitando
                # dos mensajes USER consecutivos en el historial del LLM.
                return result
        except Exception as exc:
            result.error_msg = f"Error en validate_strategy_dict: {exc}"
            result.outcome = IterationOutcome.FAIL_VALIDATE
            await self._persist_iteration(result, iteration)
            await self._persist_rejected(
                result=result,
                iteration_number=iteration,
                rejection_layer="syntactic",
                rejection_details=result.error_msg,
                rejection_payload={"error": result.error_msg},
            )
            return result
        t_validate = time.time() - t_validate_start

        # ── 5a2. Exit policy enforcement (context_invalidation / exit_on_exhaustion) ──
        yaml_dict, result, exit_policy_early_return = await self._enforce_exit_policy(
            yaml_dict=yaml_dict,
            result=result,
            iteration=iteration,
            t0=t0,
            t_llm_call=t_llm_call,
            t_parse=t_parse,
            t_validate=t_validate,
            stage="pre_semantic",
        )
        if exit_policy_early_return:
            return result

        # ── 5b. Validación semántica (R01-R08 + RA01 del arquetipo) ──────────
        # Hasta `semantic_repair_attempts` reintentos si falla la validación semántica.
        # Configurable en DesignerConfig.semantic_repair_attempts (default 1).
        # Tradeoff: más reintentos = mayor chance de autocorrección, más costo LLM.
        # Para reducir costo en modelos caros, usar semantic_repair_attempts=0 o 1.
        _sem_retries = max(0, getattr(self._cfg, "semantic_repair_attempts", 1))
        structured_audit = getattr(result, '_structured_draft_audit', None)
        if structured_audit is not None:
            structured_audit['metrics']['semantic_success'] = False
        yaml_dict, result, semantic_early_return = await self._run_semantic_validation_with_retry(
            yaml_dict=yaml_dict,
            result=result,
            iteration=iteration,
            t0=t0,
            t_llm_call=t_llm_call,
            t_parse=t_parse,
            t_validate=t_validate,
            run_id=run_id,
            max_retries=_sem_retries,
        )
        if semantic_early_return:
            return result
        # El retry semántico puede reemplazar la estrategia inicial.
        if await self._reject_disabled_strategy(yaml_dict, result, iteration):
            return result
        structured_audit = getattr(result, '_structured_draft_audit', None)
        if structured_audit is not None:
            structured_audit['metrics']['semantic_success'] = True

        if self._run.composition is not None:
            from backend.generator.llm_designer.composition import (
                CompositionRules, evaluate_composition, render_feedback_es,
            )
            violations = evaluate_composition(yaml_dict, CompositionRules.from_dict(self._run.composition))
            if violations:
                feedback = render_feedback_es(
                    violations, self._prompt_builder._get_allowed_catalog(),
                    self._prompt_builder.current_catalog_exposure,
                )
                result.outcome = IterationOutcome.FAIL_VALIDATE
                result.error_msg = feedback
                result.filter_failures = [feedback]
                await self._persist_iteration(result, iteration)
                await self._persist_rejected(result, iteration, 'composition', feedback,
                                             {'violations': violations})
                return result

        # ── 5b2. Re-enforce exit policy ──────────────────────────────────────
        # El retry semántico puede REEMPLAZAR yaml_dict por un YAML recién generado
        # por el LLM, que no pasó por el chequeo de 5a2. Sin este segundo pase, esa
        # rama devolvería la política del usuario a la nada. `apply_exit_policy` es
        # idempotente: en el camino sin retry esto es un no-op.
        yaml_dict, result, exit_policy_early_return = await self._enforce_exit_policy(
            yaml_dict=yaml_dict,
            result=result,
            iteration=iteration,
            t0=t0,
            t_llm_call=t_llm_call,
            t_parse=t_parse,
            t_validate=None,  # ver docstring: t_validate original ya no es fresco acá
            stage="post_semantic",
        )
        if exit_policy_early_return:
            return result

        # F1 — re-serializar el YAML coercionado a `result.yaml_content` INMEDIATAMENTE
        # después del último punto donde `yaml_dict` puede cambiar (retry semántico +
        # ambos pases de exit policy). Sin esto, el path `dry_run=True` persistía/
        # retornaba `parse_result.yaml_content` — el YAML ORIGINAL pre-coerción — y
        # reproducía en silencio el mismo bug que este módulo vino a arreglar (una
        # `context_invalidation` ausente en el YAML del LLM se veía "resuelta" en
        # memoria pero nunca llegaba al string persistido). El path de backtest
        # (no dry_run) ya re-serializa yaml_dict_local_n más abajo — esa asignación
        # posterior es la que prevalece ahí, así que esto no la duplica de forma
        # inconsistente.
        result.yaml_content = yaml.dump(
            yaml_dict,
            allow_unicode=True,
            default_flow_style=False,
            sort_keys=False,
            width=120,
        )

        # Evaluate the final YAML after retries; neither niche nor novelty uses validation outcomes.
        from backend.generator.llm_designer.diversity import compare_ideas, complexity_errors
        semantic_catalog = self._get_semantic_catalog()
        complexity = complexity_errors(yaml_dict, semantic_catalog)
        if complexity:
            result.outcome = IterationOutcome.FAIL_VALIDATE
            result.filter_failures = complexity
            result.error_msg = ' '.join(complexity)
            await self._persist_iteration(result, iteration)
            await self._persist_rejected(result, iteration, 'complexity', result.error_msg, {'errors': complexity})
            return result
        exact, similarity, previous_iteration = compare_ideas(
            yaml_dict, getattr(self, '_rejection_history', None) or [], semantic_catalog)
        result._novelty = {'score': similarity if previous_iteration is not None else None,
                           'reason': 'exact' if exact else ('similar' if similarity >= 0.8 else
                                     ('distinct' if previous_iteration is not None else 'no_previous_idea')),
                           'previous_iteration': previous_iteration}
        if exact:
            result.outcome = IterationOutcome.FAIL_VALIDATE
            result.error_msg = f'idea repetida de la iteración {previous_iteration}: proponé una tesis distinta'
            result.filter_failures = [result.error_msg]
            await self._persist_iteration(result, iteration)
            await self._persist_rejected(result, iteration, 'novelty', result.error_msg,
                                         {'previous_iteration': previous_iteration, 'similarity': similarity})
            return result
        if similarity >= 0.8:
            result._novelty_warning = (f'Advertencia: idea similar a la iteración {previous_iteration} '
                                       f'(similitud {similarity:.2f}); proponé una tesis distinta.')

        # Validate the final YAML after semantic retries and policy coercion, before dedupe or Cribado.
        exit_bounds_errors = validate_generated_exit_bounds(yaml_dict, self._run.exit_constraints)
        if exit_bounds_errors:
            result.outcome = IterationOutcome.FAIL_VALIDATE
            result.filter_failures = exit_bounds_errors
            result.error_msg = "Rechazado por rangos de salida: " + "; ".join(exit_bounds_errors)
            await self._persist_iteration(result, iteration)
            await self._persist_rejected(
                result=result, iteration_number=iteration, rejection_layer="exit_bounds",
                rejection_details=result.error_msg, rejection_payload={"errors": exit_bounds_errors},
            )
            return result

        excluded_errors = validate_excluded_keys(
            yaml_dict, (getattr(self._run, "indicator_filters", None) or {}).get("exclude"))
        if excluded_errors:
            result.outcome = IterationOutcome.FAIL_VALIDATE
            result.filter_failures = excluded_errors
            result.error_msg = "Rechazado por indicadores excluidos: " + "; ".join(excluded_errors)
            await self._persist_iteration(result, iteration)
            await self._persist_rejected(
                result=result, iteration_number=iteration, rejection_layer="excluded_keys",
                rejection_details=result.error_msg, rejection_payload={"errors": excluded_errors},
            )
            return result

        # ── 5c. Fire-rate guard (guidance → enforcement) ─────────────────────
        # Los runs recientes demostraron que ciertos patrones son YAML válido pero
        # queman backtests: generan 400-700 trades con PF < 0.8 o directamente 0
        # trades en modo fast. Rechazarlos ANTES del backtest acelera el loop y
        # fuerza al LLM a explorar tesis menos ruidosas.
        fire_rate_errors = self._detect_fire_rate_antipatterns(yaml_dict)
        if fire_rate_errors:
            result.outcome = IterationOutcome.FAIL_VALIDATE
            result.error_msg = "Rechazado por fire-rate guard: " + "; ".join(fire_rate_errors)
            result.filter_failures = fire_rate_errors
            await self._persist_iteration(result, iteration)
            await self._persist_rejected(
                result=result,
                iteration_number=iteration,
                rejection_layer="fire_rate",
                rejection_details=result.error_msg,
                rejection_payload={"errors": fire_rate_errors},
            )
            logger.info(
                "[StrategyIterator] FIRE_RATE_REJECT iter=%d strategy=%s errors=%s",
                iteration, result.strategy_name, fire_rate_errors,
            )
            # Fix B: blacklist fire-rate rejected indicators so the iterate prompt
            # includes them in "ya probaste esto" — fuerza al LLM a explorar otro tesis
            try:
                for _cond in (yaml_dict.get("required_conditions") or []):
                    _ind = str(_cond.get("indicator", "")).strip()
                    if _ind:
                        self._validation_blacklist.setdefault(_ind, []).append(iteration)
            except Exception:
                pass
            return result

        # A partir del último borrador válido, la ejecución pertenece al operador.
        execution = getattr(self._run, "execution", None)
        if execution:
            yaml_dict = apply_run_execution(yaml_dict, execution)
            result.yaml_content = yaml.dump(yaml_dict, allow_unicode=True, default_flow_style=False,
                                            sort_keys=False, width=120)

        # ── 4a-critic. Crítico causal determinístico (M6, hypothesis_critic_v1) ──
        # Solo cubre huecos no cubiertos por R01-R08/RA01/fire-rate (ver
        # docs/generator_evals/M6_INVARIANT_MAP.md). Errores bloquean antes del
        # Cribado; warnings/info quedan en el audit. Nunca afirma rentabilidad.
        if getattr(getattr(self._cfg, 'features', None), 'hypothesis_critic_v1', False):
            # Un retry semántico puede cambiar el lado: rechazar antes del crítico pago.
            if await self._reject_card_or_niche_direction(result, iteration, yaml_dict):
                return result
            # El sizing es run-owned; inspeccionarlo antes del Cribado para ligar
            # findings al mismo YAML que será evaluado y persistido.
            yaml_dict = _apply_position_size_override(yaml_dict, self._run)
            result.yaml_content = yaml.dump(yaml_dict, allow_unicode=True, default_flow_style=False,
                                            sort_keys=False, width=120)
            if await self._apply_hypothesis_critic(result, yaml_dict, iteration):
                return result

        # ── 4a-gate. Nautilus Cribado gate — ANTES del early-return de dry_run ──
        # Fail the iteration loud if the strategy references indicators unsupported
        # by Nautilus Cribado (unported depth / always-None keys). Va ANTES del
        # dry_run para que un PREVIEW también reporte el problema (antes dry_run
        # salteaba el gate y mostraba un YAML que en un run real sería rechazado).
        # Se gatea sobre yaml_dict (los indicadores no cambian con el position-size).
        _yaml_for_gate = yaml.dump(
            yaml_dict, allow_unicode=True, default_flow_style=False,
            sort_keys=False, width=120,
        )
        _warmup = {}
        if getattr(self._run, "holdout_window", None) is not None:
            from backend.generator.indicator_warmup import MAX_BOUNDED_FRESH_WARMUP_DAYS
            _warmup["max_warmup_days"] = MAX_BOUNDED_FRESH_WARMUP_DAYS
        _unsupported_cribado = find_unsupported_nautilus_indicators(_yaml_for_gate, **_warmup)
        if _unsupported_cribado:
            _gate_msg = build_unsupported_error_message(_unsupported_cribado, **_warmup)
            logger.warning(
                "[StrategyIterator] Nautilus Cribado gate rejected iter=%d — "
                "unsupported indicators: %s",
                iteration, _unsupported_cribado,
            )
            result.error_msg = (
                f"NAUTILUS_UNSUPPORTED_INDICATORS: {', '.join(_unsupported_cribado)}\n"
                f"{_gate_msg}"
            )
            result.outcome = IterationOutcome.FAIL_BACKTEST
            # Steer the LLM away from repeating these unsupported indicators (same
            # blacklist the fire-rate guard feeds into the "ya probaste esto" prompt).
            # L-3: cosechar nombres de required + optional + exit (el gate escanea los
            # tres; antes el blacklist solo miraba required y el LLM podía repetir un
            # indicador no soportado puesto en optional/exit).
            try:
                _blk_conds = list(yaml_dict.get("required_conditions") or [])
                _opt = yaml_dict.get("optional_conditions") or {}
                if isinstance(_opt, dict):
                    _blk_conds += list(_opt.get("conditions") or [])
                _blk_conds += list(yaml_dict.get("exit_conditions") or [])
                for _cond in _blk_conds:
                    if isinstance(_cond, dict):
                        _ind = str(_cond.get("indicator", "")).strip()
                        if _ind:
                            self._validation_blacklist.setdefault(_ind, []).append(iteration)
            except Exception:
                pass
            await self._persist_iteration(result, iteration)
            # M-3: registrar el rechazo en el audit trail estructurado (rejection_layer),
            # igual que parse/syntactic/fire_rate/provider — antes solo iba a
            # _persist_iteration y no aparecía en el breakdown de rechazos.
            try:
                await self._persist_rejected(
                    result=result,
                    iteration_number=iteration,
                    rejection_layer="cribado_gate",
                    rejection_details=result.error_msg,
                    rejection_payload={"unsupported_indicators": _unsupported_cribado},
                )
            except Exception as _pr_exc:
                logger.warning(
                    "[StrategyIterator] no se pudo persistir el rechazo del gate "
                    "iter=%d: %s", iteration, _pr_exc,
                )
            return result

        # Dirección final, después del retry semántico y antes del éxito de dry-run o del Cribado.
        if await self._reject_card_or_niche_direction(result, iteration, yaml_dict):
            return result

        # ── 4b. Dry-run: ahora sí saltar el backtest pesado ──────────────────
        if _dry_run_active:
            result.outcome = IterationOutcome.SKIPPED
            # NO reasignar result.yaml_content = parse_result.yaml_content acá — ese
            # es el YAML original PRE exit-policy (ver F1 arriba). result.yaml_content
            # ya tiene la versión coercionada.
            logger.info(
                "[StrategyIterator] dry_run=True — iter=%d YAML generado: %s",
                iteration, result.strategy_name,
            )
            await self._persist_iteration(result, iteration)
            return result

        # ── 4c. Nautilus path: batch-de-1 micro-run vía subprocess ──────────
        # NOTE: legacy BacktestReplay fallback (use_nautilus=False) removed —
        # unreachable dead code after `retire-legacy-use-nautilus-flag` (D2 cleanup).
        # (El gate de indicadores no soportados YA corrió antes del early-return
        # de dry_run — ver bloque 4a-gate arriba — así que acá la estrategia ya
        # tiene indicadores válidos para Cribado.)
        yaml_dict_local_n = (yaml_dict if getattr(getattr(self._cfg, 'features', None), 'hypothesis_critic_v1', False)
                             else _apply_position_size_override(yaml_dict, self._run))
        evaluated_yaml = yaml.dump(yaml_dict_local_n, allow_unicode=True, default_flow_style=False,
                                   sort_keys=False, width=120)
        try:
            match = await self._storage.find_cross_run_match(run_id, evaluated_yaml)
        except Exception as exc:
            logger.warning("[StrategyIterator] Cross-run lookup failed for run %s: %s", run_id, exc)
            match = None
        if match:
            reference = f"run {match['run_id']} strategy {match['strategy_id']}"
            if match['kind'] == 'duplicate':
                result.outcome = _DuplicateOutcome.DUPLICATE
                result.error_msg = f"duplicate of {reference}"
                result.yaml_content = evaluated_yaml
                await self._persist_rejected(result, iteration, 'duplicate', result.error_msg, match)
                return result
            result.cross_run_note = f"same thesis as {reference}"

        await self._emit_activity(
            run_id, iteration, "backtesting",
            f"nautilus {self._run.date_from} → {self._run.date_to}",
        )

        # Persist the paid request with the provisional row before starting Cribado.
        # The terminal write replaces this row, so each iteration is counted once.
        try:
            await self._storage.save_rejected_strategy(
                run_id=run_id, iteration_number=iteration,
                strategy_name=result.strategy_name, raw_yaml=result.yaml_content,
                rejection_layer='', rejection_details=None, outcome='backtesting',
                cost_usd=result.cost_usd, tokens_in=result.prompt_tokens,
                tokens_out=result.completion_tokens, latency_ms=result.latency_ms,
            )
        except Exception as exc:
            logger.warning("[StrategyIterator] No se pudo persistir fila temprana iter=%d: %s", iteration, exc)

        hypothesis_card = getattr(result, '_hypothesis_card', None)
        if hypothesis_card is not None:
            if str(yaml_dict_local_n.get('direction', '')).strip().upper() != hypothesis_card['card']['direction']:
                result.outcome = IterationOutcome.FAIL_VALIDATE
                result.error_msg = 'hypothesis_direction_mismatch'
                await self._persist_rejected(result, iteration, 'hypothesis_direction_mismatch', result.error_msg)
                return result
            from backend.generator.nautilus_indicator_gate import _iter_condition_refs
            actual = {name for _, name in _iter_condition_refs(yaml_dict_local_n) if name}
            result._hypothesis_warnings = sorted(actual - set(hypothesis_card['card']['indicator_requirements']))
            self._prior_hypotheses.append(hypothesis_card['fingerprint'])
        try:
            _evidence_n, equity_curve_n, bt_error_n, fitness_row_n = (
                await self._eval_via_nautilus_subprocess(
                    yaml_dict_local=yaml_dict_local_n,
                    strategy_name=result.strategy_name,
                    iteration=iteration,
                    output_dir=output_dir,
                )
            )
        except _CribadoStopped:
            # Señal privada: el hijo ya terminó. Nunca capturar CancelledError aquí.
            result.yaml_content = evaluated_yaml
            result.outcome = IterationOutcome.SKIPPED
            result._operator_stopped = True
            result.error_msg = 'stopped by operator during Cribado evaluation'
            await self._storage.save_stopped_llm_iteration(
                run_id=run_id, iteration=iteration, strategy_name=result.strategy_name,
                yaml_content=evaluated_yaml, cost_usd=result.cost_usd,
                latency_ms=result.latency_ms, tokens_in=result.prompt_tokens,
                tokens_out=result.completion_tokens,
                audit_blob=self._iteration_audit_blob(result, evaluated_yaml),
            )
            return result

        yaml_content_n = yaml.dump(
            yaml_dict_local_n,
            allow_unicode=True,
            default_flow_style=False,
            sort_keys=False,
            width=120,
        )
        result.yaml_content = yaml_content_n

        if bt_error_n:
            result.error_msg = bt_error_n
            result.outcome = IterationOutcome.FAIL_BACKTEST
            logger.warning(
                "[StrategyIterator] FAIL_BACKTEST (nautilus) iter=%d: %s",
                iteration, bt_error_n,
            )
            await self._persist_iteration(result, iteration)
            return result

        if fitness_row_n is None:
            result.error_msg = "Nautilus worker returned no fitness row"
            result.outcome = IterationOutcome.FAIL_BACKTEST
            logger.warning(
                "[StrategyIterator] FAIL_BACKTEST (nautilus) iter=%d: no fitness row",
                iteration,
            )
            await self._persist_iteration(result, iteration)
            return result

        metrics_n, fitness_result_n = self._fitness_row_to_iteration_result(fitness_row_n)
        result.backtest_metrics = _summarize_metrics_for_feedback(metrics_n)
        # Keep approximate metrics private to the rejection classifier, not LLM feedback.
        result._rejection_metrics = metrics_n
        await self._emit_activity(run_id, iteration, "evaluating_fitness",
                                  result.strategy_name or "")
        result.fitness_score = fitness_result_n.fitness_score
        result.passed = fitness_result_n.passes_filters
        result.filter_failures = fitness_result_n.filter_failures
        result.outcome = (
            IterationOutcome.PASS if result.passed else IterationOutcome.FAIL_FITNESS
        )

        await self._persist_iteration(
            result=result,
            iteration_number=iteration,
            metrics=metrics_n,
            equity_curve=equity_curve_n,
            trades=_evidence_n.get("trades", []),
            exit_breakdown=_evidence_n.get("by_exit_reason"),
            fitness_result=fitness_result_n,
        )
        return result

    # ── Validación semántica con retry ────────────────────────────────────────

    def _get_semantic_catalog(self) -> dict:
        """Carga el catálogo semántico lazy; lo cachea en instancia para reutilizar."""
        if self._semantic_catalog is None:
            try:
                self._semantic_catalog = load_semantic_catalog()
                logger.debug(
                    "[StrategyIterator] Catálogo semántico cargado: %d entradas.",
                    len(self._semantic_catalog),
                )
            except Exception as exc:
                logger.warning(
                    "[StrategyIterator] No se pudo cargar el catálogo semántico: %s. "
                    "La validación semántica se omitirá.",
                    exc,
                )
                self._semantic_catalog = {}
        return self._semantic_catalog

    def _detect_fire_rate_antipatterns(self, yaml_dict: dict) -> list[str]:
        """Detecta patrones required que ya demostraron mal fire-rate/edge.

        La guardia corre para TODOS los modos de backtest (fast, precise, full).
        Los antipatrones de fire-rate son estructuralmente malos independientemente
        del modo: un trigger de alta frecuencia sin ancla causal va a sobre-operar
        en cualquier modo. No tiene sentido gastar compute de precise/full en YAMLs
        que ya sabemos que no generalizan.
        """

        required = yaml_dict.get("required_conditions") or []
        if not isinstance(required, list):
            return []

        def _norm(v: object) -> str:
            return str(v).strip().upper()

        conds: list[tuple[str, str, object]] = []
        for cond in required:
            if not isinstance(cond, dict):
                continue
            conds.append((
                str(cond.get("indicator", "")).strip(),
                str(cond.get("operator", "")).strip(),
                cond.get("value"),
            ))

        if not conds:
            return []

        errors: list[str] = []
        required_names = {name for name, _, _ in conds}

        def _is_directional_continuous(name: str) -> bool:
            """Indicadores direccionales continuos: útiles, pero no edge por sí solos."""
            return (
                name in {
                    "delta_5m", "delta_15m",
                    "cvd_change_5m", "cvd_change_15m",
                    "cvd_direction_5m", "cvd_direction_15m",
                    "delta_accum_24bars_5m", "delta_accum_24bars_15m",
                }
                or name.startswith("delta_accum_24bars_")
            )

        def _is_lax_volume_or_activity(name: str, op: str, value: object) -> bool:
            """Filtros de actividad que confirman participación, pero no timing."""
            v = _norm(value)
            if name.startswith("volume_") and name.endswith("_regime"):
                return (op == "!=" and v == "DEAD") or (op == "==" and v in {"NORMAL", "HIGH"})
            if name.startswith("volume_") and name.endswith("_percentile"):
                try:
                    return op in {">", ">="} and float(value) < 85
                except (TypeError, ValueError):
                    return False
            if name.startswith("trades_") and name.endswith("_percentile"):
                try:
                    return op in {">", ">="} and float(value) < 85
                except (TypeError, ValueError):
                    return False
            return False

        def _is_selective_structure_or_positioning(name: str, op: str, value: object) -> bool:
            """Anclas que aportan contexto causal y suelen generalizar mejor que ruido 5m."""
            v = _norm(value)
            if name in {"oi_trend_1h", "oi_trend_4h"} and op == "==" and v in {"RISING", "FALLING"}:
                return True
            if name in {"oi_change_1h_pct", "oi_change_4h_pct"} and op in {">", "<", ">=", "<="}:
                try:
                    return abs(float(value)) >= (0.5 if name == "oi_change_1h_pct" else 1.0)
                except (TypeError, ValueError):
                    return False
            if name.startswith("price_") and ("breakout" in name or name.endswith("_tap")):
                return op == "==" and v == "TRUE"
            if name in {"price_above_vwap_session", "price_above_vwap_weekly", "price_above_vwap_daily"}:
                return op == "=="
            if name.startswith("vwap_") and (name.endswith("_tap") or "2sd" in name):
                return op == "==" and v == "TRUE"
            if name.startswith("volume_") and name.endswith("_regime"):
                return op == "==" and v == "EXPLOSIVE"
            if name.startswith("volume_") and name.endswith("_percentile"):
                try:
                    return op in {">", ">="} and float(value) >= 85
                except (TypeError, ValueError):
                    return False
            return False

        high_fire_mono = {"delta_5m", "delta_15m", "cvd_change_5m", "cvd_change_15m"}
        if len(conds) == 1:
            name, op, value = conds[0]
            if name in high_fire_mono and op in {">", "<", ">=", "<="}:
                errors.append(
                    f"{name} {op} {value} como única required genera alto fire-rate sin edge; "
                    "usalo solo con una segunda required selectiva o movelo a optional."
                )
            if name == "trades_5m_vol_divergence" and _norm(value) == "WHALE":
                errors.append(
                    "trades_5m_vol_divergence == WHALE como única required produjo 600+ trades; "
                    "combinalo con estructura/VWAP o movelo a optional."
                )
            if name in {"imbalance_stacked_buy_5m", "imbalance_stacked_sell_5m"}:
                errors.append(
                    f"{name} como mono-trigger produjo 0 trades en fast; usá un filter medio "
                    "o dejalo como optional con filtros laxos."
                )

        for name, op, value in conds:
            if name.startswith("volume_") and name.endswith("_regime") and op == "!=" and _norm(value) == "DEAD":
                errors.append(
                    f"{name} != DEAD casi no filtra; usar == HIGH/EXPLOSIVE o mover a optional."
                )

        directional_count = sum(1 for name, _, _ in conds if _is_directional_continuous(name))
        lax_activity_count = sum(1 for name, op, value in conds if _is_lax_volume_or_activity(name, op, value))
        selective_anchor_count = sum(1 for name, op, value in conds if _is_selective_structure_or_positioning(name, op, value))

        if directional_count and lax_activity_count and selective_anchor_count == 0:
            errors.append(
                "Combinación de indicador direccional continuo + filtro de volumen/actividad laxa "
                "sin ancla causal selectiva: suele sobre-operar y no generaliza. "
                "SOLUCIÓN — agrega en required_conditions (NO en optional_conditions) al menos "
                "una ancla selectiva: OI change/trend, tap/breakout de nivel de precio, "
                "VWAP position, o volume_*_percentile >= 85. "
                "Una ancla en optional_conditions NO satisface este guard porque min_required "
                "puede no exigirla en cada trade."
            )

        mono_required_name = conds[0][0] if len(conds) == 1 else ""
        high_fire_triggers = {
            "absorption_active_5m",
            "absorption_sell_cluster_5m",
            "absorption_buy_cluster_5m",
            "oi_longs_exiting_5m",
            "oi_shorts_exiting_5m",
        }
        if mono_required_name in high_fire_triggers:
            optional = yaml_dict.get("optional_conditions") or {}
            optional_conditions = optional.get("conditions") if isinstance(optional, dict) else []
            optional_min = optional.get("min_required", 0) if isinstance(optional, dict) else 0
            has_selective_optional = False
            if isinstance(optional_conditions, list):
                for cond in optional_conditions:
                    if not isinstance(cond, dict):
                        continue
                    if _is_selective_structure_or_positioning(
                        str(cond.get("indicator", "")).strip(),
                        str(cond.get("operator", "")).strip(),
                        cond.get("value"),
                    ):
                        has_selective_optional = True
                        break
            if optional_min < 1 or not has_selective_optional:
                errors.append(
                    f"{mono_required_name} como mono-trigger de alta frecuencia necesita "
                    "al menos una ancla selectiva en required_conditions "
                    "(estructura/OI/VWAP/nivel de precio). "
                    "IMPORTANTE: una ancla en optional_conditions NO satisface este guard — "
                    "el guard evalúa required_conditions únicamente, porque optional "
                    "puede no cumplirse en cada trade y dejaría el trigger sin filtro."
                )

        has_delta_accum_5m = any(name == "delta_accum_24bars_5m" and op in {">", "<", ">=", "<="} for name, op, _ in conds)
        has_lax_volume = any(
            name == "volume_5m_regime" and op == "!=" and _norm(value) == "DEAD"
            for name, op, value in conds
        )
        if has_delta_accum_5m and has_lax_volume:
            errors.append(
                "delta_accum_24bars_5m + volume_5m_regime != DEAD produjo 483 trades/PF<1; "
                "reemplazá volume != DEAD por == HIGH o usa un filtro de otra family."
            )

        return errors

    async def _enforce_exit_policy(
        self,
        yaml_dict: dict,
        result: IterationResult,
        iteration: int,
        t0: float,
        t_llm_call: float,
        t_parse: float,
        t_validate: float | None,
        stage: str,
    ) -> tuple[dict, IterationResult, bool]:
        """Aplica la política tri-state de exits del usuario sobre el YAML del LLM.

        El usuario configura `context_invalidation` y `exit_on_exhaustion` como
        allow/optional/deny desde el frontend del Generator (`run.exit_constraints`).
        El prompt ya le pide al LLM emitirlas explícitas, pero un LLM no es un
        contrato: acá se verifica y, si hace falta, se coerciona el YAML ANTES del
        backtest. Sin esto el runtime hereda en silencio el default `true` de
        `context_invalidation` del strategy_loader cuando el LLM omite el campo.

        Idempotente: correrla dos veces sobre el mismo dict no cambia nada.

        Args:
            stage: "pre_semantic" o "post_semantic" — identifica cuál de las dos
                llamadas del wiring en `_run_iteration` es esta (solo para logs).
            t_validate: duración de la validación estructural que la precede, o
                `None` si no aplica a este `stage` (evita loguear un componente
                stale — ver `post_semantic`, que corre DESPUÉS del retry semántico
                y no tiene una medición fresca de "validate" en este punto).

        Returns:
            (yaml_dict coercionado, result, early_return) — si `early_return` es
            True el llamador debe retornar `result` (FAIL_VALIDATE ya persistido).

        No lanza: cualquier excepción de `normalize_exit_policy`/`apply_exit_policy`
        (p.ej. `exit_constraints` malformado) se captura acá y se convierte en un
        FAIL_VALIDATE de ESTA iteración — nunca debe abortar el run entero (F2).
        """
        try:
            # F8: detectar si esta coerción va a APAGAR la red de seguridad macro
            # (context_invalidation True→False) para loguearlo más fuerte que las
            # demás coerciones — antes de mutar, para comparar contra el "after".
            _exit_cfg_before = yaml_dict.get("exit_config")
            _ci_absent_before = (
                isinstance(_exit_cfg_before, dict)
                and "context_invalidation" not in _exit_cfg_before
            )

            yaml_dict, errors = apply_exit_policy(
                yaml_dict, normalize_exit_policy(self._run.exit_constraints)
            )
        except Exception as exc:
            result.error_msg = f"Error en exit policy enforcement: {exc}"
            result.outcome = IterationOutcome.FAIL_VALIDATE
            logger.warning(
                "[StrategyIterator] EXIT_POLICY_ENFORCEMENT_ERROR iter=%d stage=%s: %s",
                iteration, stage, exc,
            )
            await self._persist_iteration(result, iteration)
            await self._persist_rejected(
                result=result,
                iteration_number=iteration,
                rejection_layer="exit_policy",
                rejection_details=result.error_msg,
                rejection_payload={"error": str(exc), "stage": stage},
            )
            return yaml_dict, result, True

        if _ci_absent_before:
            _exit_cfg_after = yaml_dict.get("exit_config") or {}
            if _exit_cfg_after.get("context_invalidation") is False:
                logger.warning(
                    "[StrategyIterator] EXIT_POLICY_SAFETY_NET_DISABLED run_id=%s "
                    "iter=%d stage=%s strategy=%s — context_invalidation coercionado "
                    "True→False (policy='deny', key ausente en el YAML del LLM). La "
                    "red de seguridad macro queda desactivada para esta estrategia.",
                    self._run.run_id, iteration, stage, result.strategy_name or "?",
                )

        if not errors:
            return yaml_dict, result, False

        numbered = "\n".join(f"{i+1}. {e}" for i, e in enumerate(errors))
        result.error_msg = f"Previous YAML was rejected by validator:\n{numbered}"
        result.outcome = IterationOutcome.FAIL_VALIDATE
        result.filter_failures = errors
        logger.warning(
            "[StrategyIterator] FAIL_VALIDATE iter=%d stage=%s: %s", iteration, stage, result.error_msg
        )
        if t_validate is not None:
            logger.info(
                "[StrategyIterator][TIMING] iter=%d stage=%s t_llm_call=%.2fs t_parse=%.2fs "
                "t_validate=%.2fs outcome=FAIL_VALIDATE total=%.2fs",
                iteration, stage, t_llm_call, t_parse, t_validate, time.time() - t0,
            )
        else:
            # post_semantic: t_validate del pase estructural original ya no
            # describe el trabajo hecho desde entonces (retry semántico incluido)
            # — omitirlo es más honesto que loguear un número que no suma a total.
            logger.info(
                "[StrategyIterator][TIMING] iter=%d stage=%s t_llm_call=%.2fs t_parse=%.2fs "
                "outcome=FAIL_VALIDATE total=%.2fs",
                iteration, stage, t_llm_call, t_parse, time.time() - t0,
            )
        await self._persist_iteration(result, iteration)
        await self._persist_rejected(
            result=result,
            iteration_number=iteration,
            rejection_layer="exit_policy",
            rejection_details=result.error_msg,
            rejection_payload={"errors": errors, "stage": stage},
        )
        return yaml_dict, result, True

    async def _run_semantic_validation_with_retry(
        self,
        yaml_dict: dict,
        result: "IterationResult",
        iteration: int,
        t0: float,
        t_llm_call: float,
        t_parse: float,
        t_validate: float,
        run_id: str,
        max_retries: int = 2,
    ) -> tuple[dict, "IterationResult", bool]:
        """Ejecuta la validación semántica con hasta max_retries reintentos LLM.

        Retorna:
            (yaml_dict, result, early_return)
            - yaml_dict: el dict final (posiblemente corregido por retry).
            - result: el IterationResult actualizado.
            - early_return: True si el llamador debe retornar result inmediatamente
              (validación semántica falló definitivamente o no se pudo recuperar).
        """
        catalog = self._get_semantic_catalog()
        if not catalog:
            # FAIL-CLOSED: antes esto pasaba de largo (early_return=False) y
            # backtesteaba la estrategia SIN aplicar R01-R08+RA01 — un catálogo
            # que no carga (archivo corrupto/faltante/encoding) apagaba TODA la
            # validación semántica en silencio. No se puede generar estrategias
            # sin la validación disponible: se marca FAIL_VALIDATE ruidoso.
            logger.error(
                "[StrategyIterator] semantic_catalog VACÍO/no cargable — validación "
                "semántica IMPOSIBLE. Rechazando iter=%d fail-closed (no se backtestea "
                "sin R01-R08). Revisar backend/llm/semantic_catalog.yaml.",
                iteration,
            )
            result.error_msg = (
                "SEMANTIC_CATALOG_UNAVAILABLE: no se pudo cargar el catálogo semántico; "
                "la validación R01-R08 no puede aplicarse (iteración rechazada fail-closed)."
            )
            result.outcome = IterationOutcome.FAIL_VALIDATE
            # Persistir la iteración como toda otra rama FAIL_VALIDATE — sin esto el
            # rechazo desaparecía del historial DB/UI. (El run igual se detiene solo
            # al acumular max_consecutive_failures si el catálogo sigue sin cargar.)
            try:
                await self._persist_iteration(result, iteration)
            except Exception as _persist_exc:
                logger.warning(
                    "[StrategyIterator] no se pudo persistir la iteración fail-closed "
                    "iter=%d: %s", iteration, _persist_exc,
                )
            return yaml_dict, result, True

        archetype = self._prompt_builder.current_archetype

        for attempt in range(max_retries + 1):
            sem_result: SemanticValidationResult = validate_strategy_for_archetype(
                yaml_dict=yaml_dict,
                archetype_name=archetype,
                catalog=catalog,
            )

            if sem_result.is_valid:
                if attempt > 0:
                    logger.info(
                        "[StrategyIterator] Validación semántica PASÓ tras %d reintento(s) "
                        "(iter=%d, arquetipo='%s').",
                        attempt, iteration, archetype,
                    )
                return yaml_dict, result, False

            # Hay errores semánticos
            error_names = ", ".join(
                ind
                for issue in sem_result.errors
                for ind in (issue.offending_indicators or [])
            ) or "(sin indicadores específicos)"

            logger.info(
                "[StrategyIterator] FAIL_SEMANTIC iter=%d arquetipo='%s' "
                "intento=%d/%d — reglas violadas: %s — indicadores: %s",
                iteration, archetype, attempt + 1, max_retries + 1,
                [i.rule_id for i in sem_result.errors],
                error_names,
            )

            features = getattr(self._cfg, 'features', None)
            budget_exhausted = (
                (getattr(features, 'hypothesis_planner_v1', False)
                 or getattr(features, 'structured_strategy_draft_v1', False))
                and self._total_cost + (result.cost_usd or 0.0) >= self._cfg.max_budget_usd
            )
            if attempt >= max_retries or budget_exhausted:
                # P4 — Populate validation_blacklist con los indicadores ofensivos
                # antes de rechazar definitivamente. La próxima iter va a recibir
                # un aviso explícito de que estos indicadores ya fallaron.
                for issue in sem_result.errors:
                    if issue.rule_id not in ("R01", "RA01"):
                        continue
                    # Caso 1: indicadores ofensivos concretos (R01: trigger en
                    # required, R02: duplicado, etc).
                    for ind in (issue.offending_indicators or []):
                        if not ind:
                            continue
                        self._validation_blacklist.setdefault(ind, []).append(iteration)
                    # Caso 2 (RA01 missing slot): NO hay offending_indicators
                    # porque falta UN indicador, no sobra. Trackeamos
                    # (arquetipo, family_faltante) para que el LLM no repita
                    # exactamente la misma combinación arquetipo+slot otra vez.
                    # Bug detectado en run llm_0849384fe268: iter 11 repitio
                    # exactamente el RA01 de iter 3 (breakout + price_level).
                    if issue.rule_id == "RA01" and not (issue.offending_indicators or []):
                        details = issue.details or {}
                        family_missing = details.get("required_family_missing", "")
                        if family_missing:
                            key = (archetype, family_missing)
                            self._archetype_slot_blacklist.setdefault(key, []).append(iteration)

                # Agotados los reintentos → rechazar definitivamente
                rejection_details = "; ".join(
                    f"[{i.rule_id}] {i.message}" for i in sem_result.errors
                )
                result.error_msg = (
                    f"Rechazado por validación semántica (arquetipo='{archetype}') "
                    f"tras {max_retries} reintento(s): {rejection_details}"
                )
                result.outcome = IterationOutcome.FAIL_VALIDATE
                result.filter_failures = [str(i) for i in sem_result.errors]
                await self._persist_iteration(result, iteration)

                # Log RA01 estructurado con available_candidates_count
                _ra01_issues = [i for i in sem_result.errors if i.rule_id == "RA01"]
                if _ra01_issues:
                    _total_candidates = sum(
                        sum((i.details or {}).get("available_candidates", {}).values())
                        for i in _ra01_issues
                    )
                    _missing_slots = [
                        (i.details or {}).get("required_family_missing", "?")
                        for i in _ra01_issues
                    ]
                    logger.info(
                        "[StrategyIterator] RA01_REJECTED run_id=%s iter=%d archetype='%s' "
                        "missing_slots=%s available_candidates_count=%d",
                        run_id, iteration, archetype,
                        _missing_slots, _total_candidates,
                    )
                    # Pasar el payload RA01 estructurado (lista de details de cada issue)
                    _ra01_payload = [i.details for i in _ra01_issues if i.details]
                    await self._persist_rejected(
                        result=result,
                        iteration_number=iteration,
                        rejection_layer="archetype",
                        rejection_details=rejection_details,
                        rejection_payload=_ra01_payload if _ra01_payload else None,
                    )
                else:
                    # Errores semánticos no-RA01: pasar lista de mensajes como payload
                    _sem_payload = [
                        {"rule_id": i.rule_id, "message": i.message,
                         "offending_indicators": i.offending_indicators or []}
                        for i in sem_result.errors
                    ]
                    await self._persist_rejected(
                        result=result,
                        iteration_number=iteration,
                        rejection_layer="archetype",
                        rejection_details=rejection_details,
                        rejection_payload=_sem_payload if _sem_payload else None,
                    )

                logger.info(
                    "[StrategyIterator] FAIL_SEMANTIC_FINAL iter=%d arquetipo='%s' "
                    "— estrategia rechazada definitivamente.",
                    iteration, archetype,
                )
                return yaml_dict, result, True

            # Reintento: pedir corrección al LLM
            await self._emit_activity(
                run_id, iteration, "semantic_retry",
                f"intento {attempt + 1}/{max_retries}",
            )

            history = self._ctx_manager.get_history_for_request()
            retry_request = self._prompt_builder.build_semantic_retry_request(
                issues=sem_result.errors,
                history=history,
                retry_attempt=attempt + 1,
            )
            retry_history_user = retry_request.messages[-1]
            retry_adapter = self._structured_adapter()
            if retry_adapter is not None:
                retry_request = self._structured_request(retry_request, self._prompt_catalog_adapter(retry_adapter))

            from backend.llm.base import LLMUsage
            from backend.llm.exceptions import LLMTimeoutError
            from backend.llm.retry import retry_timeout_observer

            unpriced_timeouts = 0

            def observe_timeout():
                nonlocal unpriced_timeouts
                unpriced_timeouts += 1

            observer_token = retry_timeout_observer.set(observe_timeout)
            try:
                try:
                    retry_response = await self._generate_with_credit_fallback(retry_request, iteration, result.cost_usd, phase='repair')
                except (LLMTimeoutError, TimeoutError) as exc:
                    if not isinstance(getattr(exc, 'usage', None), LLMUsage) and not unpriced_timeouts:
                        observe_timeout()
                    raise
                finally:
                    retry_timeout_observer.reset(observer_token)
                    if unpriced_timeouts:
                        result._unpriced_repair_timeouts = getattr(result, '_unpriced_repair_timeouts', 0) + unpriced_timeouts
            except (BudgetReservationExhausted, BudgetCheckpointError):
                raise
            except Exception as exc:

                billed_usage = getattr(exc, "usage", None)
                if isinstance(billed_usage, LLMUsage):
                    result.prompt_tokens += billed_usage.prompt_tokens
                    result.completion_tokens += billed_usage.completion_tokens
                    result.cost_usd += billed_usage.estimated_cost_usd
                logger.warning(
                    "[StrategyIterator] Error LLM en semantic retry iter=%d intento=%d: %s",
                    iteration, attempt + 1, exc,
                )
                if is_quota_exhaustion(exc):
                    result._quota_exhaustion = True
                    result.outcome = IterationOutcome.FAIL_PROVIDER
                    result.error_msg = f'Provider error [{type(exc).__name__}]: {exc}'
                    result.transient_provider_error = False
                    await self._persist_rejected(result, iteration, 'provider', result.error_msg,
                                                 {'error_type': type(exc).__name__, 'status_code': getattr(exc, 'status_code', None), 'provider': getattr(exc, 'provider', None)})
                    return yaml_dict, result, True
                # Si el LLM falla en el retry, usar la versión anterior y continuar
                break

            # Actualizar historial con el par retry (user=feedback, assistant=nueva resp)
            self._ctx_manager.add_message(retry_history_user)
            from backend.llm.base import ResponseFormat as _RF
            retry_content = retry_response.content
            if retry_request.response_format == _RF.YAML_STRATEGY and not retry_content.startswith("---"):
                retry_content = "---\n" + retry_content
            self._ctx_manager.add_assistant(retry_content)

            # Acumular costos del retry en result
            result.cost_usd = (result.cost_usd or 0.0) + (retry_response.usage.estimated_cost_usd or 0.0)
            result.prompt_tokens = (result.prompt_tokens or 0) + (retry_response.usage.prompt_tokens or 0)
            result.completion_tokens = (result.completion_tokens or 0) + (retry_response.usage.completion_tokens or 0)

            # Una reparación vacía también es una respuesta paga de abstención,
            # salvo que el provider indique agotamiento del presupuesto de tokens.
            retry_finish = getattr(retry_response, 'finish_reason', None) or ''
            retry_truncated = (
                ((getattr(self._cfg, 'max_tokens', 0) or 0) > 0
                 and (retry_response.usage.completion_tokens or 0) >= self._cfg.max_tokens)
                or (isinstance(retry_finish, str) and retry_finish.lower() in ('length', 'max_tokens'))
            )
            if retry_truncated:
                retry_tokens = retry_response.usage.completion_tokens or 0
                max_tokens = getattr(self._cfg, 'max_tokens', 0) or 0
                message = (f"Respuesta LLM probablemente truncada: completion_tokens={retry_tokens} "
                           f">= max_tokens={max_tokens} (finish_reason={retry_finish!r}). "
                           "Generar YAML más corto — sin razonamiento largo, sin comentarios, solo YAML.")
                result.outcome = IterationOutcome.FAIL_PARSE
                result.yaml_raw = (retry_response.content or '')[:500]
                result.error_msg = message
                if retry_adapter is not None:
                    from types import SimpleNamespace
                    self._record_structured_draft(result, retry_response.content, SimpleNamespace(
                        success=False, structured_failure_class='truncated', structured_draft=None, yaml_raw=''),
                        repair_attempts=attempt + 1)
                await self._persist_iteration(result, iteration)
                await self._persist_rejected(result, iteration, 'parse', message,
                    {'truncated': True, 'completion_tokens': retry_tokens,
                     'max_tokens': max_tokens, 'finish_reason': retry_finish})
                return yaml_dict, result, True
            if retry_response.content.strip() in ('', '---'):
                result._repair_abstention = True
                result.outcome = IterationOutcome.FAIL_PARSE
                result.yaml_raw = retry_response.content
                result.error_msg = ABSTENTION_FEEDBACK
                if retry_adapter is not None:
                    parsed = retry_adapter.to_parse_result(retry_response.content)
                    self._record_structured_draft(result, retry_response.content, parsed,
                                                  repair_attempts=attempt + 1)
                    result.error_msg = 'parse_error: ' + ABSTENTION_FEEDBACK
                await self._persist_rejected(result, iteration, 'abstention', result.error_msg)
                return yaml_dict, result, True

            # Parsear nueva respuesta
            if retry_adapter is not None:
                retry_parse = retry_adapter.to_parse_result(retry_response.content)
                self._record_structured_draft(result, retry_response.content, retry_parse,
                                              repair_attempts=attempt + 1)
            else:
                retry_parse = self._parser.parse(retry_response.content)
            if not retry_parse.success:
                logger.warning(
                    "[StrategyIterator] Semantic retry iter=%d intento=%d: parse fallido: %s",
                    iteration, attempt + 1, retry_parse.error,
                )
                break  # no pudimos parsear el retry, continuar con lo que hay
            if not self._embedded_retry_keeps_card(result, retry_parse):
                # La reparación corrige la estrategia, no la tesis ya validada.
                logger.warning(
                    "[StrategyIterator] Semantic retry iter=%d intento=%d: la ficha embedded cambió; se descarta",
                    iteration, attempt + 1,
                )
                break

            # Bug #4 fix: guardar yaml_dict anterior antes de sobreescribir con el del retry.
            # Si el yaml del retry falla revalidación sintáctica, revertimos al anterior.
            _prev_yaml_dict = yaml_dict
            _prev_yaml_content = result.yaml_content
            _prev_yaml_raw = result.yaml_raw
            _prev_strategy_name = result.strategy_name

            yaml_dict = retry_parse.yaml_dict
            result.yaml_content = retry_parse.yaml_content
            result.strategy_name = str(yaml_dict.get("name", result.strategy_name))
            result.yaml_raw = retry_parse.yaml_raw
            if retry_adapter is not None:
                self._update_final_yaml_hash(result)

            # Bug #4 fix: revalidar sintácticamente después de que el retry parsee.
            # El LLM podría haber corregido errores semánticos pero introducido un
            # indicador inventado que pasa el parse YAML pero viola el registry.
            # Si falla la revalidación sintáctica, revertimos al yaml anterior y salimos.
            _strict_errors = self._validate_strategy(yaml_dict, retry=True)
            if _strict_errors:
                logger.info(
                    "[StrategyIterator] Semantic retry iter=%d intento=%d: "
                    "el yaml corregido falló revalidación sintáctica (%d error(es)): %s — "
                    "revertiendo al yaml anterior.",
                    iteration, attempt + 1, len(_strict_errors), _strict_errors[:3],
                )
                # Revertir al yaml previo (sintácticamente válido)
                yaml_dict = _prev_yaml_dict
                result.yaml_content = _prev_yaml_content
                result.yaml_raw = _prev_yaml_raw
                if retry_adapter is not None:
                    self._update_final_yaml_hash(result)
                result.strategy_name = _prev_strategy_name
                break

        # Si llegamos aquí por un break, el retry del LLM falló (parse error o provider
        # error) y tenemos un yaml_dict que NO pasó la validación semántica. Permitir que
        # ese YAML siga al backtest produce resultados no comparables y quema presupuesto.
        # → Marcar FAIL_SEMANTIC y retornar early_return=True para que el caller NO
        # proceda al backtest. El feedback de los errores semánticos ya está en el
        # historial del LLM (se inyectó en build_semantic_retry_request), así que la
        # próxima iteración recibirá el contexto correcto sin datos de backtest falsos.
        rejection_details_break = "; ".join(
            f"[{i.rule_id}] {i.message}" for i in sem_result.errors
        )
        result.error_msg = (
            f"Rechazado por validación semántica (arquetipo='{archetype}'): "
            f"retry del LLM falló (parse o provider error). "
            f"Errores semánticos originales: {rejection_details_break}"
        )
        result.outcome = IterationOutcome.FAIL_VALIDATE
        result.filter_failures = [str(i) for i in sem_result.errors]

        # Populate blacklists igual que en el path de agotamiento de reintentos
        for issue in sem_result.errors:
            if issue.rule_id not in ("R01", "RA01"):
                continue
            for ind in (issue.offending_indicators or []):
                if not ind:
                    continue
                self._validation_blacklist.setdefault(ind, []).append(iteration)
            if issue.rule_id == "RA01" and not (issue.offending_indicators or []):
                details = issue.details or {}
                family_missing = details.get("required_family_missing", "")
                if family_missing:
                    key = (archetype, family_missing)
                    self._archetype_slot_blacklist.setdefault(key, []).append(iteration)

        await self._persist_iteration(result, iteration)
        await self._persist_rejected(
            result=result,
            iteration_number=iteration,
            rejection_layer="archetype",
            rejection_details=rejection_details_break,
            rejection_payload=None,
        )
        logger.info(
            "[StrategyIterator] FAIL_SEMANTIC_BREAK iter=%d arquetipo='%s' "
            "— retry LLM falló, YAML semánticamente inválido NO pasa a backtest.",
            iteration, archetype,
        )
        return yaml_dict, result, True

    # ── Persistencia ──────────────────────────────────────────────────────────

    async def _persist_rejected(
        self,
        result: "IterationResult",
        iteration_number: int,
        rejection_layer: str,
        rejection_details: str | None,
        rejection_payload: Any = None,
    ) -> None:
        """Persiste una iteración rechazada usando save_rejected_strategy.

        rejection_details se serializa como JSON con shape:
            {"layer": str, "summary": str, "payload": dict | list | None}

        Silencia errores para no interrumpir el loop.

        Args:
            result:             IterationResult con los datos de la iteración.
            iteration_number:   Número de iteración (1-based).
            rejection_layer:    Capa de rechazo, por ejemplo 'config', 'parse', 'syntactic',
                                'archetype', 'fire_rate', 'provider' o 'cribado_gate'.
            rejection_details:  Resumen humano del rechazo.
            rejection_payload:  Payload estructurado opcional (RA01 dict, lista de errores, etc.).
        """
        result.rejection_layer = rejection_layer
        import json as _json

        # Construir el objeto JSON estructurado para rejection_details
        details_obj: dict[str, Any] = {
            "layer": rejection_layer,
            "summary": rejection_details or "",
            "payload": rejection_payload,
        }
        if rejection_layer == 'abstention' and getattr(result, '_repair_abstention', False):
            # La generación anterior de esta misma iteración ya reinició la racha.
            details_obj['abstention_after_non_abstaining_response'] = True
        try:
            details_json = _json.dumps(details_obj, default=str)
        except Exception:
            details_json = _json.dumps({"layer": rejection_layer, "summary": rejection_details or "", "payload": None})

        # Fix C ext — para iter rechazadas, embebemos el audit_blob (feedback +
        # reasoning) dentro del JSON de rejection_details así no se pierde la
        # auditoría de iteraciones que fallaron validate. raw_yaml se queda
        # con el YAML crudo del LLM (info útil para debug) — el audit va aparte.
        if result.feedback_sent or result.llm_reasoning:
            details_obj["audit"] = {
                "feedback": (result.feedback_sent or "")[:8000],
                "reasoning": (result.llm_reasoning or "")[:8000],
            }
            try:
                details_json = _json.dumps(details_obj, default=str)
            except Exception:
                pass  # mantener el details_json original

        try:
            persisted_yaml = result.yaml_raw or result.yaml_content or ''
            result._checkpoint_persisted_yaml = persisted_yaml
            await self._storage.save_rejected_strategy(
                run_id=self._run.run_id,
                iteration_number=iteration_number,
                strategy_name=result.strategy_name or f"iter_{iteration_number}",
                raw_yaml=persisted_yaml,
                rejection_layer=rejection_layer,
                rejection_details=details_json,
                outcome=result.outcome.value,
                cost_usd=result.cost_usd or (0.0 if getattr(result, '_unpriced_repair_timeouts', 0) else None),
                latency_ms=result.latency_ms if result.latency_ms else None,
                tokens_in=result.prompt_tokens if result.prompt_tokens else None,
                tokens_out=result.completion_tokens if result.completion_tokens else None,
                audit_blob=self._iteration_audit_blob(result, persisted_yaml),
            )
        except Exception as exc:
            logger.warning(
                "[StrategyIterator] _persist_rejected falló en iter %d run %s layer=%s: %s",
                iteration_number, self._run.run_id, rejection_layer, type(exc).__name__,
            )

    def _persist_winner_to_memory(self, result: IterationResult) -> None:
        """Apenddea la estrategia ganadora al archivo de memoria.

        Solo se llama cuando result.passed=True. La memoria es Nivel 1:
        únicamente data factual del backtest, no opiniones del LLM.
        """
        from datetime import datetime, timezone
        from backend.generator.memory import MemoryWriter, MemoryEntry
        from backend.generator.memory.writer import (
            derive_pattern, derive_primary_trigger, derive_geometry,
        )

        # Parsear el YAML para extraer pattern/trigger/geometry
        try:
            yaml_dict = yaml.safe_load(result.yaml_content) or {}
        except Exception as exc:
            logger.warning("[Memory] No se pudo parsear yaml_content: %s", exc)
            return

        if not isinstance(yaml_dict, dict):
            return

        metrics = result.backtest_metrics or {}
        # Source of the metrics: a Nautilus Cribado run produces SCREENING
        # (approximate PnL/WR) — NOT validated edge. Derived from the engine in
        # use (result.backtest_metrics does not carry result_class). This must be
        # recorded so the winners memory never presents screening as ground truth.
        tiers_enabled = getattr(getattr(getattr(self, '_cfg', None), 'features', None), 'memory_evidence_tiers_v1', False)
        result_class = "SCREENING" if self._use_nautilus else ("UNKNOWN" if tiers_enabled else "LEGACY")
        entry_id = f"{result.strategy_name}_{self._run.run_id}_iter{result.iteration}"
        validation = {
            "period_from": self._run.date_from,
            "period_to": self._run.date_to,
            "backtest_mode": self._run.backtest_mode,
            "result_class": result_class,
            # fill-fidelity R2 polish: same prefer-with-fallback pattern as
            # _persist_iteration (~:2602-2610) so the winners memory archive
            # never surfaces an optimistic raw WR/PF/net_profit/sharpe for
            # NATIVE (Replay Nautilus) runs. Cribado cache/compat metrics
            # dicts never carry the *_haircut keys → identical to the raw
            # value, unchanged behavior.
            "pf": float(metrics.get("profit_factor_haircut", metrics.get("profit_factor", 0.0)) or 0.0),
            "win_rate": float(metrics.get("win_rate_haircut", metrics.get("win_rate", 0.0)) or 0.0),
            "total_trades": int(metrics.get("total_trades", 0)),
            "avg_trade": float(metrics.get("avg_trade", 0.0)),
            "sharpe": float(metrics.get("sharpe_ratio_haircut", metrics.get("sharpe_ratio", 0.0)) or 0.0),
            "max_drawdown_pct": float(metrics.get("max_drawdown_pct", 0.0)),
        }
        # Capturar el arquetipo activo en la iteración ganadora para
        # permitir filtrado por arquetipo en runs futuros.
        try:
            _archetype = self._prompt_builder.current_archetype or None
        except Exception:
            _archetype = None

        entry = MemoryEntry(
            id=entry_id,
            strategy_name=result.strategy_name,
            direction=str(yaml_dict.get("direction", "")).upper(),
            pattern=derive_pattern(yaml_dict),
            primary_trigger=derive_primary_trigger(yaml_dict),
            geometry=derive_geometry(yaml_dict),
            validation=validation,
            validated_at=datetime.now(timezone.utc).isoformat(),
            run_id=self._run.run_id,
            full_yaml=result.yaml_content,
            tags=list(yaml_dict.get("tags") or []),
            archetype=_archetype,
            backtest_mode=self._run.backtest_mode,
            result_class=result_class,
        )

        writer = MemoryWriter(evidence_tiers=True) if tiers_enabled else MemoryWriter()
        writer.append(entry)

    def _persist_nearmiss_to_memory(self, result: "IterationResult") -> None:
        """Guarda near-miss si tiene señal útil para análisis estadístico posterior.

        Criterios para guardar:
        - fitness_score > 0 (el backtest corrió y hubo señal).
        - O outcome es FAIL_FITNESS (pasó parse/validate, falló gates).
        No guardar: parse fails, validate fails, SKIPPED, transient errors.
        No incluye full_yaml para evitar que el LLM copie near-misses.
        """
        from backend.generator.memory.writer import NearMissWriter, derive_pattern, derive_primary_trigger, derive_geometry
        from backend.generator.memory.writer import NearMissEntry
        from datetime import datetime, timezone

        # Solo near-misses con señal útil
        outcome_val = result.outcome.value if hasattr(result.outcome, "value") else str(result.outcome)

        # Excluir outcomes sin señal de mercado
        _no_signal_outcomes = {"PARSE_ERROR", "VALIDATE_ERROR", "SKIPPED", "PROVIDER_ERROR"}
        if outcome_val in _no_signal_outcomes:
            return

        # Necesitamos al menos fitness_score > 0 o que sea un FAIL_FITNESS
        if result.fitness_score <= 0 and outcome_val != "FAIL_FITNESS":
            return

        # Intentar parsear el YAML para extraer metadata
        yaml_dict: dict = {}
        if result.yaml_content:
            try:
                import yaml as _yaml
                parsed = _yaml.safe_load(result.yaml_content)
                if isinstance(parsed, dict):
                    yaml_dict = parsed
            except Exception:
                pass

        # Determinar rejection_layer
        if outcome_val == "FAIL_FITNESS":
            rejection_layer = "fitness"
        elif outcome_val in ("FAIL_FIRERATE", "FAIL_SEMANTIC"):
            rejection_layer = outcome_val.lower().replace("fail_", "")
        else:
            rejection_layer = "other"

        # Extraer failures del fitness_result si disponible
        failures: list[str] = []
        if result.error_msg:
            failures.append(str(result.error_msg)[:120])

        metrics = result.backtest_metrics or {}

        try:
            _archetype = self._prompt_builder.current_archetype or None
        except Exception:
            _archetype = None

        direction = str(yaml_dict.get("direction", "")).upper() or "UNKNOWN"
        if direction not in ("LONG", "SHORT"):
            direction = "UNKNOWN"

        entry_id = f"nm_{result.strategy_name}_{self._run.run_id}_iter{result.iteration}"

        entry = NearMissEntry(
            id=entry_id,
            strategy_name=result.strategy_name or "unknown",
            direction=direction,
            pattern=derive_pattern(yaml_dict) if yaml_dict else "unknown",
            primary_trigger=derive_primary_trigger(yaml_dict) if yaml_dict else "unknown",
            outcome=outcome_val,
            failures=failures,
            rejection_layer=rejection_layer,
            fitness_score=float(result.fitness_score or 0.0),
            metrics={
                # fill-fidelity R2 polish: prefer-with-fallback to the
                # haircut-adjusted keys, same pattern as _persist_winner_to_memory
                # and _persist_iteration — the near-miss archive should not
                # surface an optimistic raw WR/PF for NATIVE runs either.
                "pf": float(metrics.get("profit_factor_haircut", metrics.get("profit_factor", 0.0)) or 0.0),
                "win_rate": float(metrics.get("win_rate_haircut", metrics.get("win_rate", 0.0)) or 0.0),
                "total_trades": int(metrics.get("total_trades", 0)),
                "max_drawdown_pct": float(metrics.get("max_drawdown_pct", 0.0)),
            },
            geometry=derive_geometry(yaml_dict) if yaml_dict else {},
            saved_at=datetime.now(timezone.utc).isoformat(),
            run_id=self._run.run_id,
            backtest_mode=self._run.backtest_mode,
            archetype=_archetype,
            tags=list(yaml_dict.get("tags") or []) if yaml_dict else [],
        )

        tiers_enabled = getattr(getattr(getattr(self, '_cfg', None), 'features', None), 'memory_evidence_tiers_v1', False)
        writer = (NearMissWriter(evidence_tiers=True, result_class='SCREENING' if self._use_nautilus else 'UNKNOWN')
                  if tiers_enabled else NearMissWriter())
        writer.append(entry)

    @staticmethod
    def _iteration_audit_blob(result: IterationResult, persisted_yaml: str | None = None) -> str:
        raw = result.audit_blob or ''
        card = getattr(result, '_hypothesis_card', None)
        structured = getattr(result, '_structured_draft_audit', None)
        critic = getattr(result, '_critic_issues', None)
        unpriced_timeouts = getattr(result, '_unpriced_repair_timeouts', 0)
        exposure = getattr(result, '_catalog_exposure', None)
        niche = getattr(result, '_niche', None)
        novelty_warning = getattr(result, '_novelty_warning', None)
        coverage = getattr(result, '_catalog_coverage', None)
        niche_coverage = getattr(result, '_niche_coverage', None)
        novelty = getattr(result, '_novelty', None)
        version = getattr(result, '_catalog_version', None)
        universe_size = getattr(result, '_niche_universe_size', None)
        planner_failure = getattr(result, '_planner_failure', False)
        if planner_failure:
            raw = raw or '{}'
        if not planner_failure and card is None and structured is None and critic is None and not unpriced_timeouts and exposure is None and niche is None and novelty_warning is None and coverage is None and niche_coverage is None and novelty is None and version is None and universe_size is None:
            return raw
        try:
            audit = json.loads(raw)
        except (TypeError, ValueError):
            audit = {'audit_raw': raw}
        if not isinstance(audit, dict):
            audit = {'audit_raw': raw}
        if structured is not None:
            audit = json.loads(StrategyIterator._safe_draft_audit(json.dumps(audit, ensure_ascii=False)))
        if planner_failure:
            audit['planner_failure_v1'] = True
        if exposure is not None:
            audit['catalog_exposure_v1'] = exposure
        if niche is not None:
            audit['niche_v1'] = niche
        if version is not None:
            audit['catalog_version_v1'] = version
        if universe_size is not None:
            audit['niche_universe_size_v1'] = universe_size
        if novelty_warning:
            audit['novelty_warning_v1'] = novelty_warning
        if coverage is not None:
            audit['catalog_coverage_v1'] = coverage
        if niche_coverage is not None:
            audit['niche_coverage_v1'] = niche_coverage
        if novelty is not None:
            audit['novelty_v1'] = novelty
        if unpriced_timeouts:
            audit['unpriced_repair_timeouts'] = unpriced_timeouts
        if card is not None:
            audit['hypothesis_card'] = card
            warnings = getattr(result, '_hypothesis_warnings', [])
            if warnings:
                audit['hypothesis_warnings'] = warnings
        if structured is not None:
            StrategyIterator._update_final_yaml_hash(result)
            audit['structured_draft'] = structured
        if critic is not None:
            audit['critic_issues'] = critic
            llm_critic = getattr(result, '_llm_critic', None)
            if llm_critic is not None:
                # Registro propio del crítico LLM: versión, modelo, tokens, costo y latencia.
                audit['llm_critic'] = llm_critic
            binding = getattr(result, '_critic_yaml_binding', None)
            if binding is not None:
                import hashlib
                stored_text = (result.yaml_content or '') if persisted_yaml is None else persisted_yaml
                current_hash = hashlib.sha256(stored_text.encode('utf-8')).hexdigest()
                audit['critic_yaml_binding'] = {
                    **binding, 'persisted_sha256': current_hash,
                    'status': ('unavailable' if binding.get('unavailable') else
                               'verified' if binding['inspected_sha256'] == current_hash else 'mismatch'),
                }
        if structured is not None:
            def redact(value):
                if isinstance(value, str):
                    return StrategyIterator._redact_structured(value)
                if isinstance(value, list):
                    return [redact(item) for item in value]
                if isinstance(value, dict):
                    import re
                    return {StrategyIterator._redact_structured(str(key)):
                            ('[redacted]' if re.fullmatch(r'(?i)api[_-]?key', str(key)) else redact(item))
                            for key, item in value.items()}
                return value
            audit = redact(audit)
        return json.dumps(audit, ensure_ascii=False)

    @staticmethod
    def _embedded_retry_keeps_card(result: IterationResult, retry_parse: Any) -> bool:
        """Un retry embedded sólo se acepta si repite la ficha validada (sin procedencia)."""
        bound = getattr(result, '_hypothesis_card', None)
        if not hasattr(retry_parse, 'embedded_card') or bound is None:
            return True
        card = retry_parse.embedded_card
        if card is None:
            return False
        strip = lambda data: {k: v for k, v in data.items() if k != 'provenance'}
        return strip(card.model_dump(mode='json')) == strip(bound['card'])

    def _both_planned_direction(self) -> str | None:
        """Dirección de un nicho nuevo de 5 celdas en un run BOTH; None si no aplica."""
        if str(getattr(self._run, 'direction', '') or '').upper().strip() != 'BOTH':
            return None
        return planned_niche_direction(getattr(self._prompt_builder, 'current_niche', None))

    async def _reject_planned_niche_direction(self, result: IterationResult, iteration: int,
                                              yaml_dict: dict) -> bool:
        """Rechaza un YAML de otro lado antes del Cribado. No reescribe la dirección."""
        planned = self._both_planned_direction()
        if planned is None:
            return False
        if str(yaml_dict.get('direction', '')).strip().upper() == planned:
            return False
        result.outcome = IterationOutcome.FAIL_VALIDATE
        result.error_msg = 'hypothesis_direction_mismatch'
        await self._persist_rejected(result, iteration, 'hypothesis_direction_mismatch', result.error_msg)
        return True

    async def _reject_card_or_niche_direction(self, result: IterationResult, iteration: int,
                                              yaml_dict: dict) -> bool:
        """Antes de dry-run, sólo un BOTH con nicho de 5 celdas bloquea otro lado.

        LONG/SHORT fijos y BOTH sin nicho conservan el chequeo de ficha posterior
        al dry-run: un dry-run no rechaza un desajuste introducido por la reparación.
        """
        if self._both_planned_direction() is None:
            return False
        hypothesis = getattr(result, '_hypothesis_card', None)
        if isinstance(hypothesis, dict) and isinstance(hypothesis.get('card'), dict):
            if str(yaml_dict.get('direction', '')).strip().upper() != hypothesis['card'].get('direction'):
                result.outcome = IterationOutcome.FAIL_VALIDATE
                result.error_msg = 'hypothesis_direction_mismatch'
                await self._persist_rejected(result, iteration, 'hypothesis_direction_mismatch', result.error_msg)
                return True
        return await self._reject_planned_niche_direction(result, iteration, yaml_dict)

    async def _bind_embedded_card(self, result: IterationResult, parse_result: Any, snapshot: dict,
                                  iteration: int, t0: float) -> bool:
        """planner_mode=embedded: valida la ficha de la misma respuesta; True si rechazó.

        La ficha nunca adquiere autoridad: se valida como la del planner separado y una
        ficha inválida rechaza la iteración antes del Cribado, sin llamada de reparación.
        """
        card = getattr(parse_result, 'embedded_card', None)
        if self._hypothesis_planner is None:
            self._hypothesis_planner = HypothesisPlanner(self._provider)
        issues = (self._hypothesis_planner.validate_card(card, snapshot) if card is not None else
                  [Issue(code='card_missing', severity='error', field='hypothesis_card', message='Embedded card missing')])
        planned = self._both_planned_direction()
        if card is not None and planned is not None and card.direction != planned:
            issues = list(issues) + [Issue(code='direction', severity='error', field='direction',
                                           message='Direction is not allowed by the run')]
        errors = [issue for issue in issues if issue.severity == 'error']
        if card is not None:
            # La procedencia la fija el run, nunca el modelo — también en fichas rechazadas.
            card = card.model_copy(update={'provenance': {
                'run_id': str(self._run.run_id), 'iteration': str(iteration),
                'provider': str(self._cfg.provider), 'model': str(self._cfg.model or ''),
                'planner_template_version': '1', 'card_schema_version': str(card.schema_version),
                'planner_mode': 'embedded',
            }})
        if errors:
            # Sin _planner_failure: en embedded no hay una ficha nueva que seguir; el
            # feedback genérico del error pide corregir la ficha y la rotación sigue normal.
            result.outcome = IterationOutcome.FAIL_VALIDATE
            result.error_msg = 'hypothesis_planner: ' + errors[0].message
            result.latency_ms = (time.time() - t0) * 1000
            details = {'issues': [issue.model_dump(mode='json') for issue in issues], 'retry_count': 0,
                       'planner_mode': 'embedded',
                       'rejected_card': card.model_dump(mode='json') if card is not None else None}
            await self._persist_iteration(result, iteration)
            await self._persist_rejected(result, iteration, 'hypothesis_planner', result.error_msg, details)
            return True
        result._hypothesis_card = {
            'schema_version': 1, 'card': card.model_dump(mode='json'),
            'card_sha256': card_sha256(card), 'fingerprint': fingerprint_card(card, snapshot['filtered_catalog']),
        }
        return False

    async def _apply_llm_critic(self, result: IterationResult, stored_card: Any, strategy: dict, iteration: int) -> None:
        """Crítico LLM consultivo (M6.3, adoptado por benchmark L67): sólo agrega warnings.

        Corre sólo si el determinístico no bloqueó y el gate de Cribado no va a rechazar la
        estrategia, cobra uso y latencia en la iteración y deja su propio registro
        (`_llm_critic`). Ante cualquier falla agrega `critic_unavailable` con source=llm;
        nunca bloquea ni aprueba. Un error de configuración del proveedor aborta como en el
        resto del loop.
        """
        import math as _math

        from backend.generator.llm_designer.llm_critic import (
            RUNTIME_CODES, SUPPORTED_PROVIDERS, TEMPLATE_VERSION, LLMCritic,
        )
        from backend.llm.exceptions import LLMConfigError

        record = {'schema_version': 1, 'template_version': TEMPLATE_VERSION, 'provider': str(self._cfg.provider),
                  'model': str(self._cfg.model or ''), 'status': 'skipped'}
        result._llm_critic = record

        def unavailable(reason: str) -> None:
            record['status'] = 'unavailable'
            record['reason'] = reason
            result._critic_issues.append({'code': 'critic_unavailable', 'severity': 'warning', 'source': 'llm',
                                          'evidence': f'llm critic: {reason}',
                                          'suggestion': 'LLM critic skipped for this iteration.'})

        def number(value, cast):
            try:
                value = cast(value or 0)
            except (TypeError, ValueError, OverflowError):
                return cast(0)
            return value if _math.isfinite(value) and value >= 0 else cast(0)

        if self._cfg.provider not in SUPPORTED_PROVIDERS:
            unavailable(f'provider {self._cfg.provider} not supported')
            return
        try:
            from backend.generator.nautilus_indicator_gate import find_unsupported_nautilus_indicators
            if find_unsupported_nautilus_indicators(result.yaml_content or ''):
                return  # el gate de Cribado la rechazará: no gastar en una revisión inútil
        except Exception:
            pass
        if self._total_cost + result.cost_usd >= self._cfg.max_budget_usd:
            unavailable('budget exhausted')
            return
        t0 = time.time()
        usage, issues = None, None
        try:
            owner = self
            provider = self._provider
            class CriticProvider:
                def __getattr__(self, name):
                    return getattr(provider, name)

                async def generate(self, request):
                    return await owner._transcribed_generate(provider, request, iteration, 'critic')

            critic = LLMCritic(CriticProvider(), model=self._cfg.model, max_tokens=max(64, min(1500, int(self._cfg.max_tokens))))
            issues, usage = await critic.inspect(stored_card.get('card') if isinstance(stored_card, dict) else None, strategy)
        except (LLMConfigError, BudgetReservationExhausted, BudgetCheckpointError):
            raise
        except Exception as exc:  # incluye LLMCriticError; su uso facturado se cobra igual
            usage = getattr(exc, 'usage', None)
            logger.warning('[StrategyIterator] LLM critic unavailable iter=%d: %s', iteration, type(exc).__name__)
            unavailable(type(exc).__name__)
        elapsed = (time.time() - t0) * 1000
        prompt_tokens = number(getattr(usage, 'prompt_tokens', 0), int)
        completion_tokens = number(getattr(usage, 'completion_tokens', 0), int)
        cost = number(getattr(usage, 'estimated_cost_usd', 0), float)
        result.prompt_tokens += prompt_tokens
        result.completion_tokens += completion_tokens
        result.cost_usd += cost
        result.latency_ms = (result.latency_ms or 0) + elapsed
        record.update({'prompt_tokens': prompt_tokens, 'completion_tokens': completion_tokens,
                       'cost_usd': cost, 'latency_ms': elapsed})
        if issues is None:
            return
        present = {issue.get('code') for issue in result._critic_issues}
        added = 0
        for issue in issues:
            if issue.code in RUNTIME_CODES and issue.code not in present:
                result._critic_issues.append({'code': issue.code, 'severity': 'warning', 'source': 'llm',
                                              'evidence': issue.evidence, 'suggestion': issue.suggestion})
                present.add(issue.code)
                added += 1
        record.update({'status': 'ok', 'issues_added': added})

    async def _apply_hypothesis_critic(self, result: IterationResult, yaml_dict: dict, iteration: int) -> bool:
        """Corre el crítico; True si hubo error bloqueante (iteración ya persistida)."""
        from dataclasses import asdict

        from backend.generator.llm_designer.hypothesis import HypothesisCard
        from backend.generator.llm_designer.hypothesis_critic import HypothesisCritic

        card = None
        stored = getattr(result, '_hypothesis_card', None)
        if stored is not None:
            try:
                card = HypothesisCard.model_validate(stored['card'])
            except Exception:
                card = None
        try:
            by_module = self._prompt_builder._get_allowed_catalog()
        except Exception:
            by_module = {}
        # El crítico busca por nombre de indicador; el catálogo del run es {módulo: [entries]}.
        catalog = {
            entry['name']: entry
            for entries in (by_module or {}).values() for entry in (entries or [])
            if isinstance(entry, dict) and entry.get('name')
        }
        import hashlib
        # Inspeccionar exactamente los bytes que se ligan al audit, no otro dict.
        inspected = result.yaml_content or ''
        result._critic_yaml_binding = {'schema_version': 1,
                                      'inspected_sha256': hashlib.sha256(inspected.encode('utf-8')).hexdigest()}
        try:
            inspected_dict = yaml.safe_load(inspected) if inspected else yaml_dict
            if not inspected:
                # Los callers históricos del helper pueden aportar sólo un dict.
                # Conservar el diagnóstico, pero nunca afirmar binding de bytes.
                result._critic_yaml_binding['unavailable'] = True
            if not isinstance(inspected_dict, dict) or inspected_dict != yaml_dict:
                raise ValueError('Critic input does not match YAML bytes')
            issues = HypothesisCritic().inspect(card, inspected_dict, catalog)
        except Exception as exc:  # crítico no autoritativo: nunca aborta el run
            result._critic_yaml_binding['unavailable'] = True
            logger.warning('[StrategyIterator] critic unavailable iter=%d: %s', iteration, exc)
            result._critic_issues = [{'code': 'critic_unavailable', 'severity': 'warning',
                                      'evidence': type(exc).__name__, 'suggestion': 'Critic skipped for this iteration.'}]
            return False
        result._critic_issues = [asdict(issue) for issue in issues]
        errors = [issue for issue in issues if issue.severity == 'error']
        if not errors:
            if getattr(self._cfg, 'critic_mode', 'deterministic') == 'llm':
                await self._apply_llm_critic(result, stored, inspected_dict, iteration)
            return False
        codes = list(dict.fromkeys(issue.code for issue in errors))
        result.outcome = IterationOutcome.FAIL_VALIDATE
        # Feedback accionable para la próxima iteración: código + evidencia concreta.
        result.error_msg = 'critic: ' + '; '.join(
            dict.fromkeys(f'{issue.code} ({issue.evidence})' for issue in errors))
        result.filter_failures = codes
        await self._persist_iteration(result, iteration)
        await self._persist_rejected(
            result=result,
            iteration_number=iteration,
            rejection_layer='critic',
            rejection_details=result.error_msg,
            rejection_payload={'issues': result._critic_issues},
        )
        return True

    # ── Structured strategy draft (M3, flag structured_strategy_draft_v1) ────

    _STRUCTURED_FIELD_CAP = 32 * 1024

    def _structured_adapter(self) -> "GeneratorStructuredAdapter | None":
        """Adapter solo con el flag ON; OFF conserva ResponseParser intacto."""
        features = getattr(self._cfg, 'features', None)
        if not getattr(features, 'structured_strategy_draft_v1', False):
            return None
        adapter = getattr(self, '_structured_adapter_instance', None)
        if adapter is None:
            from backend.generator.llm_designer.structured_adapter import GeneratorStructuredAdapter
            # Catálogo compacto: solo claves por módulo, nunca el catálogo semántico completo.
            compact = {
                module: sorted(entry['name'] for entry in entries if isinstance(entry, dict) and entry.get('name'))
                for module, entries in self._prompt_builder._get_allowed_catalog().items()
            }
            embedded = (getattr(features, 'hypothesis_planner_v1', False)
                        and getattr(self._cfg, 'planner_mode', 'off') == 'embedded')
            adapter = GeneratorStructuredAdapter(compact, embedded=embedded)
            self._structured_adapter_instance = adapter
        return adapter

    def _prompt_catalog_adapter(self, adapter: Any) -> Any:
        """Use the displayed slice in instructions, without narrowing validation."""
        from backend.generator.llm_designer.structured_adapter import GeneratorStructuredAdapter
        compact = {module: [entry['name'] for entry in entries]
                   for module, entries in self._prompt_builder._active_catalog.items()}
        return GeneratorStructuredAdapter(compact, embedded=adapter.embedded)

    @staticmethod
    def _structured_request(request: Any, adapter: Any) -> Any:
        """Texto sin prefill de proveedor; el contrato exige JSON en el mensaje USER."""
        from backend.llm.base import ResponseFormat as _RF
        messages = list(request.messages)
        if messages:
            last = messages[-1]
            content = last.content
            if 'SEMANTIC VALIDATION FAILED (intento ' in content:
                content = content.replace('Corrige TODOS estos errores y reemite el YAML.',
                                          'Corrige TODOS estos errores y reemite el objeto JSON.')
                content = content.replace('Output ONLY valid YAML, no markdown fences, no explanation outside the YAML.',
                                          'Output only the JSON object, without markdown or explanation.')
            messages[-1] = replace(last, content=f"{content}\n\n{adapter.instructions()}")
        # Preserve all trading rules; this last system paragraph supersedes only output format.
        system = request.system_prompt + ('\n\nOUTPUT FORMAT OVERRIDE: respond with one JSON object '
                  'per the schema in the last user message; ignore earlier instructions to emit YAML.')
        return replace(request, response_format=_RF.TEXT, messages=messages, system_prompt=system)

    @staticmethod
    def _redact_structured(text: str) -> str:
        import re
        return re.sub(r'(?i)\b(?:sk-[a-z0-9_-]+|api[_-]?key["\']?\s*[=:]\s*["\']?[^\s,}"\']+|bearer\s+[a-z0-9._~+/-]+)', '[redacted]', text)

    @classmethod
    def _safe_draft_audit(cls, raw: str) -> str:
        try:
            data = json.loads(raw or '{}')
        except (TypeError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        safe = {cls._redact_structured(str(k))[:2048]: cls._redact_structured(
            json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v)[:2048]
            for k, v in list(data.items())[:16]}
        return json.dumps(safe, ensure_ascii=False)

    @staticmethod
    def _update_final_yaml_hash(result: IterationResult) -> None:
        import hashlib
        audit = getattr(result, '_structured_draft_audit', None)
        if audit is not None:
            audit['final_yaml_raw_sha256'] = hashlib.sha256((result.yaml_raw or '').encode('utf-8')).hexdigest()

    @classmethod
    def _cap_structured_text(cls, text: str) -> str:
        text = cls._redact_structured(text)
        if len(text) <= cls._STRUCTURED_FIELD_CAP:
            return text
        return text[: cls._STRUCTURED_FIELD_CAP] + '[truncated]'

    def _record_structured_draft(self, result: IterationResult, raw_response: str, parse_result: Any,
                                 repair_attempts: int | None = None) -> None:
        """Auditoría del draft tipado; métricas técnicas, nunca financieras."""
        import hashlib
        audit = getattr(result, '_structured_draft_audit', None) or {
            'schema_version': 1,
            'metrics': {'parse_success': False, 'schema_success': False,
                        'semantic_success': None, 'repair_attempts': 0},
        }
        draft = getattr(parse_result, 'structured_draft', None)
        kind = getattr(parse_result, 'structured_failure_class', '')
        audit['raw_response'] = self._cap_structured_text(raw_response or '')
        if draft is not None:
            draft_data = draft.model_dump(mode='json')
            draft_data['audit'] = json.loads(self._safe_draft_audit(json.dumps(draft_data.get('audit') or {}, ensure_ascii=False)))
            audit['draft'] = self._cap_structured_text(json.dumps(draft_data, ensure_ascii=False))
        else:
            audit['draft'] = None
        audit['failure_class'] = kind or None
        audit['yaml_raw_sha256'] = (
            hashlib.sha256(parse_result.yaml_raw.encode('utf-8')).hexdigest()
            if parse_result.success else None
        )
        audit.setdefault('attempts', []).append({
            'attempt': (repair_attempts or 0) + 1, 'raw_response': audit['raw_response'],
            'draft': audit['draft'], 'failure_class': audit['failure_class'],
            'yaml_raw_sha256': audit['yaml_raw_sha256'],
        })
        audit['metrics']['parse_success'] = bool(parse_result.success or kind == 'schema_error')
        audit['metrics']['schema_success'] = bool(parse_result.success)
        if repair_attempts is not None:
            audit['metrics']['repair_attempts'] = repair_attempts
        result._structured_draft_audit = audit
        self._update_final_yaml_hash(result)

    async def _persist_iteration(
        self,
        result: IterationResult,
        iteration_number: int,
        metrics: dict | None = None,
        equity_curve: list | None = None,
        trades: list | None = None,
        fitness_result: Any = None,
        exit_breakdown: dict | None = None,
    ) -> None:
        """Persiste la iteración en storage. Silencia errores para no interrumpir el loop."""
        try:
            backtest_payload: dict = {
                "strategy_name": result.strategy_name,
                "metrics": metrics or {},
                "equity_curve": equity_curve or [],
                "trades": trades or [],
                "exit_breakdown": exit_breakdown,
                "outcome": result.outcome.value,
                "error": result.error_msg,
                "cross_run_note": getattr(result, "cross_run_note", ""),
            }

            fitness_payload: dict = {
                "passed": result.passed,
                "score": result.fitness_score,
                "failures": result.filter_failures,
                "filter_failures": result.filter_failures,
            }
            if fitness_result is not None:
                if hasattr(fitness_result, "to_dict"):
                    # Legacy path: real FitnessResult dataclass.
                    fitness_payload.update(fitness_result.to_dict())
                else:
                    # Nautilus Cribado path: fitness_result is a lightweight
                    # namespace (see _fitness_row_to_iteration_result) without
                    # to_dict. Backfill the fields save_llm_iteration persists
                    # from the namespace + metrics so the iteration row records
                    # the real screening result instead of staying stuck at the
                    # provisional 'backtesting' outcome with null metrics.
                    _m = metrics or {}
                    fitness_payload.update({
                        "fitness_score": getattr(fitness_result, "fitness_score", result.fitness_score),
                        "passes_filters": getattr(fitness_result, "passes_filters", result.passed),
                        "filter_failures": getattr(fitness_result, "filter_failures", result.filter_failures),
                        "direction": getattr(fitness_result, "direction", ""),
                        # WU2 fidelity fix H-a/H-b: prefer-with-fallback to the
                        # haircut-adjusted keys emitted by NATIVE (Replay
                        # Nautilus) runs (backend/generator/fitness.py has the
                        # full mapping docstring). Cribado cache/compat metrics
                        # dicts never carry the *_haircut keys → identical to
                        # the raw value, unchanged behavior.
                        "profit_factor": _m.get("profit_factor_haircut", _m.get("profit_factor")),
                        # fill-fidelity R4 fix: same prefer-with-fallback pattern
                        # as profit_factor/net_profit/sharpe above.
                        "win_rate": _m.get("win_rate_haircut", _m.get("win_rate")),
                        "max_drawdown_pct": _m.get("max_drawdown_pct"),
                        "total_trades": _m.get("total_trades"),
                        "net_profit": _m.get("total_pnl_haircut", _m.get("total_pnl")),
                        "max_consecutive_losses": _m.get("max_consecutive_losses"),
                        "sharpe": _m.get("sharpe_ratio_haircut", _m.get("sharpe_ratio")),
                        "avg_duration_minutes": None if (_m.get("screening_evidence") or {}).get("execution_ignored") == "maker"
                        else (_m.get("avg_duration_seconds") or 0.0) / 60.0,
                    })

            # Keep the Cribado gate evidence (activity rule / approximate prefilter)
            # so the API can explain WHY a valid backtest was rejected (S11).
            _evidence = (metrics or {}).get("screening_evidence") or (result.backtest_metrics or {}).get("screening_evidence")
            if isinstance(_evidence, dict):
                fitness_payload["screening_evidence"] = _evidence

            # audit_blob: SOLO el audit del contrato v2 {hypothesis, why_changed,
            # expected_frequency, main_risk}. Si el modelo respondió en formato
            # legacy (sin campo `audit`), se persiste "" — NO se guarda el
            # fallback {feedback, reasoning} en llm_audit_json porque mezcla
            # datos de control interno con datos de auditoría del modelo.
            audit_blob = self._iteration_audit_blob(result)

            await self._storage.save_llm_iteration(
                run_id=self._run.run_id,
                iteration_number=iteration_number,
                strategy_yaml=result.yaml_content,
                yaml_content=result.yaml_content,
                backtest_result=backtest_payload,
                fitness_result=fitness_payload,
                source="auto",
                llm_provider=self._cfg.provider,
                llm_model=self._cfg.model or "",
                llm_reasoning=result.llm_reasoning,
                cost_usd=result.cost_usd or (0.0 if getattr(result, '_unpriced_repair_timeouts', 0) else None),
                latency_ms=result.latency_ms if result.latency_ms else None,
                tokens_in=result.prompt_tokens if result.prompt_tokens else None,
                tokens_out=result.completion_tokens if result.completion_tokens else None,
                audit_blob=audit_blob,
            )
        except Exception as exc:
            # Resumen de datos intentados (truncado, sin campos sensibles)
            iteration_data_summary = {
                "run_id": self._run.run_id,
                "iteration_number": iteration_number,
                "strategy_name": result.strategy_name,
                "outcome": result.outcome.value,
                "fitness_score": result.fitness_score,
                "passed": result.passed,
                "yaml_len": len(result.yaml_content or "") if result.yaml_content else 0,
                "reasoning_preview": (result.llm_reasoning or "")[:200],
            }
            logger.exception(
                "[StrategyIterator] save_llm_iteration falló en iter %d del run %s. "
                "Datos que se intentaban guardar: %s. "
                "Tipo de error: %s",
                iteration_number, self._run.run_id, iteration_data_summary, type(exc).__name__,
            )

    # ── Criterios de parada ───────────────────────────────────────────────────

    async def _check_stop_criteria(
        self,
        iteration: int,
        summary: LoopSummary,
        consecutive_failures: int,
        no_improvement_count: int,
    ) -> StopReason | None:
        """Verifica criterios de parada. Retorna StopReason si debe parar, None si continúa."""

        # A milestone may stop only after its durable SCREENING rows include
        # the requested number of distinct canonical YAML identities.
        if summary.passed_count >= self._cfg.target_passed:
            milestone = await self._storage.get_milestone(self._run.run_id)
            if milestone is not None:
                distinct_yamls = await self._storage.count_distinct_canonical_screening_yamls(
                    self._run.run_id
                )
                if distinct_yamls < self._cfg.target_passed:
                    logger.info(
                        "[StrategyIterator] Milestone needs %d distinct durable YAMLs; found %d",
                        self._cfg.target_passed, distinct_yamls,
                    )
                else:
                    logger.info(
                        "[StrategyIterator] Target alcanzado: %d/%d estrategias aprobadas",
                        summary.passed_count, self._cfg.target_passed,
                    )
                    return StopReason.TARGET_REACHED
            else:
                logger.info(
                    "[StrategyIterator] Target alcanzado: %d/%d estrategias aprobadas",
                    summary.passed_count, self._cfg.target_passed,
                )
                return StopReason.TARGET_REACHED

        # Presupuesto excedido
        if summary.total_cost_usd >= self._cfg.max_budget_usd:
            logger.warning(
                "[StrategyIterator] Presupuesto excedido: $%.4f >= $%.4f",
                summary.total_cost_usd, self._cfg.max_budget_usd,
            )
            return StopReason.BUDGET_EXCEEDED

        # Fallos consecutivos
        if iteration > 1 and consecutive_failures >= self._cfg.max_failures:
            logger.warning(
                "[StrategyIterator] max_failures alcanzado: %d consecutivos",
                consecutive_failures,
            )
            return StopReason.MAX_FAILURES

        # Paciencia: sin mejora
        if iteration > self._cfg.patience and no_improvement_count >= self._cfg.patience:
            logger.warning(
                "[StrategyIterator] Paciencia agotada: %d iteraciones sin mejora",
                no_improvement_count,
            )
            return StopReason.PATIENCE_REACHED

        return None
