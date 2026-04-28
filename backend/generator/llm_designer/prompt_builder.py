"""
PromptBuilder — RTB-Flow v1.0 LLM Designer

Construye los LLMRequest para cada iteración del loop autónomo.
Lee templates desde archivos .txt y los rellena con el contexto del run.
"""

from __future__ import annotations

import os
import random
from pathlib import Path
from typing import Any

from typing import TYPE_CHECKING

from backend.utils.logger import get_logger
from backend.generator.llm_designer.models import DesignerConfig, IterationResult, IterationOutcome
from backend.generator.llm_designer.indicator_catalog import (
    build_allowed_catalog_from_registry,
    serialize_catalog_for_prompt,
)
from backend.generator.models import LLMRunConfig
from backend.llm.base import LLMMessage, LLMRequest, LLMRole, ResponseFormat
from backend.generator.llm_designer.archetypes import (
    filter_catalog_for_archetype,
    list_archetypes,
    render_archetype_prompt_section,
)
from backend.signals.semantic_validator import SemanticIssue

if TYPE_CHECKING:
    from backend.indicators.base import IndicatorRegistry


logger = get_logger(__name__)


# ─── Directorio de templates ──────────────────────────────────────────────────

_TEMPLATES_DIR = Path(__file__).parent / "templates"


def _load_template(name: str) -> str:
    """Lee un template desde el directorio de templates con encoding UTF-8."""
    path = _TEMPLATES_DIR / name
    return path.read_text(encoding="utf-8")


# ─── PromptBuilder ────────────────────────────────────────────────────────────


class PromptBuilder:
    """Construye los prompts para el loop de generación de estrategias.

    Uso típico:
        builder = PromptBuilder(run_config, designer_config)
        request = builder.build_request(iteration=1, history=[])
        # iteraciones siguientes:
        request = builder.build_request(iteration=2, history=[...], last_result=result)
    """

    def __init__(
        self,
        run_config: LLMRunConfig,
        designer_config: DesignerConfig,
        indicator_registry: "IndicatorRegistry | None" = None,
    ) -> None:
        self._run = run_config
        self._cfg = designer_config
        self._indicator_registry = indicator_registry

        # Cache de templates
        self._system_tpl = _load_template("system_prompt.txt")
        self._first_tpl = _load_template("user_prompt_first.txt")
        self._iterate_tpl = _load_template("user_prompt_iterate.txt")

        # Cargar catálogo semántico UNA SOLA VEZ por run (no en cada iteración)
        try:
            from backend.signals.semantic_validator import load_semantic_catalog
            self._semantic_lookup: dict | None = load_semantic_catalog()
        except Exception as exc:
            import logging as _log
            _log.getLogger(__name__).warning(
                "PromptBuilder: no se pudo cargar el catálogo semántico — "
                "serialize_catalog_for_prompt usará formato clásico. Error: %s", exc
            )
            self._semantic_lookup = None

        # Round-robin de arquetipos: si el run_config no especifica archetype,
        # se rota entre los 4 arquetipos disponibles por iteración.
        self._all_archetypes: list[str] = list_archetypes()
        self._archetype_rr_index: int = 0
        # El arquetipo de la primera iteración se fija al construir el builder
        # para que el system/first prompt sea coherente.
        self._current_archetype: str = self._resolve_archetype_for_next()

        # Construir catálogo permitido y persistirlo en run_config para audit
        self._ensure_catalog_snapshot()

    def _resolve_archetype_for_next(self) -> str:
        """Selecciona el próximo arquetipo: el de run_config si está fijo, o round-robin."""
        fixed = getattr(self._run, "archetype", None)
        if fixed and isinstance(fixed, str) and fixed in self._all_archetypes:
            return fixed
        # Round-robin
        arch = self._all_archetypes[self._archetype_rr_index % len(self._all_archetypes)]
        self._archetype_rr_index += 1
        return arch

    def advance_archetype(self) -> str:
        """Avanza al siguiente arquetipo (llamado por el iterator al inicio de cada iteración).

        Si el arquetipo está fijo en run_config, no rota.
        Retorna el arquetipo activo para la próxima iteración.
        """
        self._current_archetype = self._resolve_archetype_for_next()
        return self._current_archetype

    @property
    def current_archetype(self) -> str:
        """Arquetipo activo para la iteración actual."""
        return self._current_archetype

    # ── Interfaz pública ──────────────────────────────────────────────────────

    def build_request(
        self,
        iteration: int,
        history: list[LLMMessage],
        last_result: IterationResult | None = None,
        validation_blacklist: dict[str, list[int]] | None = None,
        archetype_slot_blacklist: dict[tuple[str, str], list[int]] | None = None,
        required_fingerprints: dict[tuple, list[tuple[int, str, float]]] | None = None,
    ) -> LLMRequest:
        """Construye el LLMRequest para la iteración dada.

        Args:
            iteration: Número de iteración (1-based).
            history:   Historial de mensajes previos (ya trimado por ContextManager).
            last_result: Resultado de la iteración anterior (None en la primera).
            validation_blacklist: Memoria intra-run de combos R01/RA01 que ya fallaron.
                                   Se inyecta en el iterate prompt para que el LLM no repita.
            archetype_slot_blacklist: Memoria de RA01 missing slot (arquetipo+family
                                       que repitió). Distinto del anterior porque RA01
                                       missing no tiene "indicador ofensivo".
        """
        # Avanzar arquetipo en iteraciones > 1 (la primera ya fue seleccionada en __init__)
        if iteration > 1:
            self.advance_archetype()

        system = self._build_system_prompt()

        if iteration == 1 or last_result is None:
            user_text = self._build_first_user_prompt()
        else:
            user_text = self._build_iterate_user_prompt(
                iteration, last_result,
                validation_blacklist=validation_blacklist,
                archetype_slot_blacklist=archetype_slot_blacklist,
                required_fingerprints=required_fingerprints,
            )

        messages = list(history) + [LLMMessage(role=LLMRole.USER, content=user_text)]

        return LLMRequest(
            system_prompt=system,
            messages=messages,
            model=self._cfg.model,
            temperature=self._cfg.temperature,
            max_tokens=self._cfg.max_tokens,
            response_format=ResponseFormat.YAML_STRATEGY,
        )

    def build_assistant_message(self, content: str) -> LLMMessage:
        """Crea un mensaje de asistente para añadir al historial."""
        return LLMMessage(role=LLMRole.ASSISTANT, content=content)

    def build_user_message(self, content: str) -> LLMMessage:
        """Crea un mensaje de usuario para añadir al historial."""
        return LLMMessage(role=LLMRole.USER, content=content)

    def build_semantic_retry_request(
        self,
        issues: list[SemanticIssue],
        history: list[LLMMessage],
        retry_attempt: int,
    ) -> LLMRequest:
        """Construye un LLMRequest de reintento por fallo semántico.

        Inyecta los errores semánticos estructurados como feedback USER para que
        el LLM corrija la estrategia en el siguiente turno.

        Args:
            issues:        Lista de SemanticIssue con los errores detectados.
            history:       Historial de mensajes incluyendo la respuesta inválida del LLM.
            retry_attempt: Número de reintento (1 o 2).
        """
        error_lines = []
        for issue in issues:
            inds = f" (indicadores: {', '.join(issue.offending_indicators)})" if issue.offending_indicators else ""
            error_lines.append(f"- [{issue.rule_id}] {issue.message}{inds}")

        feedback = (
            f"❌ SEMANTIC VALIDATION FAILED (intento {retry_attempt}/2)\n\n"
            f"La estrategia generada violó las siguientes reglas semánticas del arquetipo "
            f"'{self._current_archetype}':\n\n"
            + "\n".join(error_lines)
            + "\n\n"
            "Corrige TODOS estos errores y reemite el YAML. "
            "Recuerda las restricciones del arquetipo activo:\n"
            + render_archetype_prompt_section(self._current_archetype)
            + "\n\nOutput ONLY valid YAML, no markdown fences, no explanation outside the YAML."
        )

        system = self._build_system_prompt()
        messages = list(history) + [LLMMessage(role=LLMRole.USER, content=feedback)]

        return LLMRequest(
            system_prompt=system,
            messages=messages,
            model=self._cfg.model,
            temperature=self._cfg.temperature,
            max_tokens=self._cfg.max_tokens,
            response_format=ResponseFormat.YAML_STRATEGY,
        )

    # ── Catalog management ────────────────────────────────────────────────────

    def _ensure_catalog_snapshot(self) -> None:
        """Construye el catálogo filtrado y lo persiste en run_config.catalog_snapshot.

        Si catalog_snapshot ya tiene la clave 'allowed_catalog' (run reiniciado desde DB),
        no lo reconstruye — respeta el snapshot original para consistencia de audit.
        """
        snap = self._run.catalog_snapshot
        if snap.get("allowed_catalog"):
            # Ya fue construido (run recuperado de DB o constructor previo)
            return

        modules = list(self._run.indicator_filters.get("modules", ["orderflow", "general"]))
        backtest_mode = self._run.backtest_mode

        if self._indicator_registry is None:
            import logging as _logging
            _logging.getLogger(__name__).error(
                "PromptBuilder: indicator_registry es None. "
                "El catálogo de indicadores NO puede construirse desde el runtime. "
                "Pasa el IndicatorRegistry al instanciar PromptBuilder para garantizar "
                "que el LLM solo use indicadores que realmente existen en el sistema."
            )
            raise RuntimeError(
                "PromptBuilder requiere un IndicatorRegistry inicializado. "
                "No hay fallback estático — el catálogo se construye exclusivamente desde el runtime."
            )

        allowed = build_allowed_catalog_from_registry(
            registry=self._indicator_registry,
            modules=modules,
            backtest_mode=backtest_mode,
        )

        # Guardar en catalog_snapshot para persistencia/audit
        self._run.catalog_snapshot["allowed_catalog"] = {
            mod: [
                {
                    "name": ind["name"],
                    "module": ind["module"],
                    "type": ind["type"],
                    "description": ind["description"],
                }
                for ind in indicators
            ]
            for mod, indicators in allowed.items()
        }
        self._run.catalog_snapshot["allowed_modules"] = modules
        self._run.catalog_snapshot["backtest_mode"] = backtest_mode

    def _get_allowed_catalog(self) -> dict[str, list[dict]]:
        """Retorna el catálogo permitido desde el snapshot (ya construido en __init__)."""
        return self._run.catalog_snapshot.get("allowed_catalog", {})

    def _get_filtered_catalog_for_archetype(
        self,
        full_catalog: dict[str, list[dict]],
    ) -> dict[str, list[dict]]:
        """Filtra el catálogo por arquetipo activo usando la función de archetypes.

        Convierte el formato modular {mod: [{name, ...}]} a flat {name: entry},
        aplica el filtro de arquetipo, y reconvierte al formato modular para
        ``serialize_catalog_for_prompt``.

        Si el arquetipo no está disponible o el catálogo semántico no coincide,
        retorna el catálogo completo (fallback seguro).
        """
        try:
            filtered_flat = filter_catalog_for_archetype(self._semantic_lookup or {}, self._current_archetype) if self._semantic_lookup else {}
            if not filtered_flat:
                # Fallback: load fresh if needed
                from backend.signals.semantic_validator import load_semantic_catalog
                filtered_flat = filter_catalog_for_archetype(load_semantic_catalog(), self._current_archetype)

            # Re-estructurar como {module: [entry_dict, ...]} para serialize_catalog_for_prompt
            # Pero solo incluir indicadores que también están en el full_catalog permitido
            allowed_names: set[str] = set()
            for entries in full_catalog.values():
                for e in entries:
                    allowed_names.add(e["name"])

            result: dict[str, list[dict]] = {}
            for ind_name, entry in filtered_flat.items():
                if ind_name not in allowed_names:
                    continue  # no está en el catálogo runtime, omitir
                mod = entry.get("module", "general")
                result.setdefault(mod, []).append({
                    "name": ind_name,
                    "module": mod,
                    "type": entry.get("type", ""),
                    "description": entry.get("description", ""),
                })

            # Si el filtrado dejó el catálogo vacío, usar el catálogo completo
            if not result:
                import logging as _log
                _log.getLogger(__name__).warning(
                    "Catálogo filtrado para arquetipo '%s' quedó vacío. "
                    "Usando catálogo completo como fallback.",
                    self._current_archetype,
                )
                return full_catalog

            return result
        except Exception as exc:
            import logging as _log
            _log.getLogger(__name__).warning(
                "Error al filtrar catálogo para arquetipo '%s': %s. Usando catálogo completo.",
                self._current_archetype, exc,
            )
            return full_catalog

    # ── System prompt ─────────────────────────────────────────────────────────

    def _resolve_direction(self) -> str:
        """Resuelve la dirección efectiva para una iteración.

        Si el run_config tiene direction='BOTH', elige LONG o SHORT aleatoriamente
        para que cada iteración genere una estrategia con dirección única.
        El YAML generado NUNCA debe contener 'direction: BOTH'; el validator
        solo acepta LONG | SHORT.
        """
        d = self._run.direction.upper().strip()
        if d == "BOTH":
            return random.choice(["LONG", "SHORT"])
        return d

    def _build_system_prompt(self) -> str:
        """Retorna el system prompt (estático, no varía por iteración)."""
        return self._system_tpl.strip()

    # ── User prompts ──────────────────────────────────────────────────────────

    def _build_first_user_prompt(self) -> str:
        """Construye el user prompt para la primera iteración, con arquetipo activo."""
        run = self._run
        # Filtrar el catálogo para el arquetipo activo
        full_catalog = self._get_allowed_catalog()
        filtered = self._get_filtered_catalog_for_archetype(full_catalog)
        catalog_text = serialize_catalog_for_prompt(filtered, semantic_lookup=self._semantic_lookup)
        effective_direction = self._resolve_direction()

        # Sección del arquetipo para inyectar en el prompt
        archetype_section = render_archetype_prompt_section(self._current_archetype)

        # Sección dinámica de ejemplos de nombres válidos para el arquetipo
        archetype_examples_section = self._build_archetype_examples_section(filtered)

        base_prompt = self._first_tpl.format(
            direction=effective_direction,
            trigger_timeframes=", ".join(run.trigger_timeframes),
            context_timeframes=", ".join(run.context_timeframes),
            backtest_mode=run.backtest_mode,
            date_from=run.date_from,
            date_to=run.date_to,
            fitness_targets_text=self._format_fitness_targets(),
            exit_constraints_text=self._format_exit_constraints(),
            allowed_catalog_text=catalog_text,
            allowed_modules_text=", ".join(
                self._run.catalog_snapshot.get("allowed_modules", ["orderflow", "general"])
            ),
            sl_range_text=self._format_sl_range(),
            archetype_examples_section=archetype_examples_section,
        )

        # Inyectar sección del arquetipo después del bloque de catálogo
        archetype_injection = (
            f"\n## Arquetipo activo: {self._current_archetype}\n\n"
            f"{archetype_section}\n"
        )

        # Inyectar memoria de runs anteriores si está activada
        memory_injection = self._build_memory_section()

        return base_prompt + archetype_injection + memory_injection

    def _build_memory_section(self) -> str:
        """Inyecta estrategias ganadoras de runs anteriores si use_memory=True."""
        if not getattr(self._run, "use_memory", False):
            return ""
        try:
            from backend.generator.memory import MemoryReader
            reader = MemoryReader()
            if not reader.is_available():
                return ""
            top_n = int(getattr(self._run, "memory_top_n", 5))
            direction_filter = (
                self._resolve_direction()
                if self._resolve_direction() in ("LONG", "SHORT")
                else None
            )
            winners = reader.recent_winners(direction=direction_filter, top_n=top_n)
            section = reader.render_for_prompt(winners)
            if not section:
                return ""
            return f"\n{section}\n"
        except Exception as exc:
            import logging as _log
            _log.getLogger(__name__).warning(
                "PromptBuilder: no se pudo inyectar memoria — %s", exc
            )
            return ""

    def _build_iterate_user_prompt(
        self,
        iteration: int,
        last: IterationResult,
        validation_blacklist: dict[str, list[int]] | None = None,
        archetype_slot_blacklist: dict[tuple[str, str], list[int]] | None = None,
        required_fingerprints: dict[tuple, list[tuple[int, str, float]]] | None = None,
    ) -> str:
        """Construye el user prompt para iteraciones 2+.

        Args:
            iteration:            Número de iteración actual (>=2).
            last:                 IterationResult de la iteración previa.
            validation_blacklist: Memoria intra-run de combos que ya fallaron R01/RA01.
                                   Formato: {indicador: [iteraciones_que_fallaron, ...]}.
                                   Vive solo en RAM del iterator — se borra al terminar el run.
            archetype_slot_blacklist: Memoria de RA01 missing slot por arquetipo.
                                       Formato: {(arquetipo, family): [iter, ...]}.
                                       Distinto al anterior porque missing slot NO tiene
                                       "indicador ofensivo" — falta uno.
            required_fingerprints: Memoria de fingerprints de required_conditions ya
                                    probadas. Detecta estrategias funcionalmente
                                    equivalentes con nombres distintos.
        """
        metrics_text = self._format_metrics(last.backtest_metrics)

        if last.passed:
            result_header = "✅ Estrategia APROBADA"
            result_detail = (
                f"La estrategia '{last.strategy_name}' pasó todos los filtros "
                f"con fitness={last.fitness_score:.4f}.\n\n"
                "Genera una NUEVA estrategia diferente para explorar más el espacio de soluciones."
            )
            iteration_instructions = (
                "- Varía la combinación de indicadores: prueba diferentes timeframes o módulos.\n"
                "- Mantén la robustez: no copies exactamente la estrategia anterior.\n"
                "- Puedes aumentar o reducir la agresividad del filtro de condiciones."
            )
        elif last.outcome in (IterationOutcome.FAIL_PARSE, IterationOutcome.FAIL_VALIDATE):
            result_header = "❌ YAML inválido"
            failures_block = ""
            if last.filter_failures:
                failures_block = "\n\nErrores específicos del validador (corregí UNO POR UNO):\n" + \
                    "\n".join(f"  {i+1}. {f}" for i, f in enumerate(last.filter_failures))
            result_detail = (
                f"La iteración anterior falló:\n"
                f"- Motivo: {last.outcome.value}\n"
                f"- Error: {last.error_msg}{failures_block}\n\n"
                f"Corregí el YAML y reemitilo."
            )
            effective_direction = self._resolve_direction()
            iteration_instructions = (
                "**ANTES DE GENERAR EL NUEVO YAML, RELEÉ LOS ERRORES DE ARRIBA Y APLICÁ ESTE MAPEO:**\n\n"
                "- Error `R01` → un indicador con `role_hint=trigger` (eventos puntuales tipo "
                "`imbalance_stacked_*`, `sweep_*`, `absorption_*`) NO puede estar en "
                "`required_conditions` JUNTO con otras condiciones. **Tenés DOS opciones, "
                "elegí según la frecuencia del trigger:**\n"
                "    (a) **OPCIÓN PREFERIDA — Reemplazá el trigger por `role=filter` o `role=either`** "
                "de la misma family. Ejemplos: usá `delta_dominance_5m`, `cvd_direction_5m`, "
                "`delta_strength_5m`, `oi_change_*` en lugar de `imbalance_stacked_*`. "
                "Los filters disparan ~5-20% de las barras (vs <0.5% de los triggers raros).\n"
                "    (b) **MONO-TRIGGER (úsalo SOLO si el trigger tiene fire_rate alto)**: el "
                "trigger queda como única required y el resto va a optional_conditions. "
                "⚠️ ATENCIÓN: si usás triggers raros como `imbalance_stacked_*` o `sweep_*` en "
                "mono-trigger Y agregás optional con thresholds restrictivos (ej: "
                "`delta_accum < -40000`), el resultado va a ser **0 trades**. Si vas mono-trigger "
                "con un evento raro, las optional_conditions deben ser FILTERS LAXOS (operador "
                "categórico tipo `*_direction == 'FALLING'`, no thresholds numéricos extremos).\n"
                "  NUNCA pongas dos triggers juntos en required, NUNCA un trigger + un filter en required.\n"
                "- Error con código `R02` → hay 2+ required con la misma `(family, horizon)`. Cambiá uno a otra family u horizon.\n"
                "- Error con código `R03` → falta required con `horizon=scalping` o `intraday`. Agregá uno.\n"
                "- Error con código `R06` → un indicador `role=context` está en required. Movelo a optional.\n"
                "- Error con código `RA01` → faltan familias requeridas del arquetipo. Releé "
                "'Familias requeridas en required_conditions' del prompt y agregá indicadores que cumplan family+horizon.\n"
                "- Error tipo 'Indicador desconocido' o 'no aparece en el catálogo' → "
                "ese nombre NO EXISTE. Usá EXACTAMENTE un nombre de la lista ALLOWED INDICATORS. "
                "Errores frecuentes: `price_below_vwap_session` (no existe; usá `price_above_vwap_session==false`), "
                "`vwap_position` (no existe como indicador, es family).\n"
                f"- module debe ser exactamente uno de los permitidos en este run: "
                f"`{'`, `'.join(self._run.indicator_filters.get('modules', ['general', 'orderflow']))}`. "
                "Otros modules serán RECHAZADOS — verificado en run llm_49eaf422eac6 "
                "donde el LLM usó `depth` cuando solo se permitían `general` y `orderflow`.\n"
                "- operator debe ser EXACTAMENTE uno de: `>`, `<`, `>=`, `<=`, `==`, `!=`. "
                "**NO se soporta `in` ni listas de valores** (ej: `value: [\"HIGH\", \"EXPLOSIVE\"]` "
                "es INVÁLIDO). Si querés varios valores, agregá UNA condition por valor con `==` "
                "y movelas a optional_conditions con min_required=1.\n"
                "- Campos obligatorios: name, direction, required_conditions, exit_config.\n"
                "- `name:` de la estrategia debe respetar `^[A-Za-z0-9_\\-]+$`: SOLO letras, "
                "números, guion bajo y guion. NUNCA espacios, puntos, dos puntos ni "
                "caracteres especiales. ❌ MAL: `short_delta_dom volume regime`. "
                "✅ BIEN: `short_delta_dom_volume_regime`. NO confundas el `name:` (id de la "
                "estrategia, libre) con el `indicator:` (nombre del catálogo, exacto).\n"
                f"- direction DEBE ser exactamente `{effective_direction}` — NUNCA uses `BOTH`.\n"
                "- NO incluyas position_size."
            )
        elif last.outcome == IterationOutcome.FAIL_BACKTEST:
            result_header = "❌ Backtest fallido"
            result_detail = (
                f"La iteración anterior falló:\n"
                f"- Motivo: {last.outcome.value}\n"
                f"- Error: {last.error_msg}\n\n"
                f"Corregí el YAML y reemitilo."
            )
            iteration_instructions = (
                "- Verificá que los nombres de indicadores coincidan EXACTAMENTE con el catálogo.\n"
                "- timeframe debe ser uno de: `5m`, `15m`, `1h`, `4h`, `1D`.\n"
                f"- module debe ser uno de los permitidos en este run: "
                f"`{'`, `'.join(self._run.indicator_filters.get('modules', ['general', 'orderflow']))}`.\n"
                "- Simplificá las condiciones si el error persiste."
            )
        else:
            # FAIL_FITNESS — el caso más común
            result_header = "⚠️ Estrategia RECHAZADA por fitness"
            failures_text = "\n".join(f"  - {f}" for f in last.filter_failures)
            result_detail = (
                f"La estrategia '{last.strategy_name}' NO pasó los filtros:\n{failures_text}"
            )
            iteration_instructions = self._build_fitness_guidance(last)

        # Bug fix direction=BOTH: en iter 2+ el prompt iterate no recordaba la
        # direction permitida, así el LLM se quedaba inerciado a la primera
        # (12/12 iter SHORT en run llm_4209dd935825). Si run.direction=BOTH y la
        # última iter fue una direction concreta, alternamos explícitamente.
        if self._run.direction.upper().strip() == "BOTH":
            last_direction = ""
            try:
                import yaml as _yaml
                _last_yaml = _yaml.safe_load(last.yaml_content) if last.yaml_content else None
                if isinstance(_last_yaml, dict):
                    last_direction = str(_last_yaml.get("direction", "")).upper().strip()
            except Exception:
                last_direction = ""

            if last_direction in ("LONG", "SHORT"):
                suggested = "SHORT" if last_direction == "LONG" else "LONG"
                alt_note = (
                    f"\n\n🔄 ALTERNANCIA DE DIRECCIÓN — el run permite LONG y SHORT. "
                    f"Tu iteración anterior fue `direction: {last_direction}`. "
                    f"Para diversificar el espacio de búsqueda, esta vez generá "
                    f"`direction: {suggested}` (o probá una hipótesis fundamentalmente "
                    f"distinta si insistís con {last_direction})."
                )
                result_detail = result_detail + alt_note

        # P4 ext — Memoria de RA01 missing slot por arquetipo.
        # Cuando un arquetipo falla N>=2 veces por la misma family faltante,
        # avisar explícitamente para que el LLM cambie de arquetipo o complete
        # el slot. Distinto a validation_blacklist porque RA01 missing no
        # tiene "indicador ofensivo" — falta uno.
        # P5 — Memoria de fingerprints duplicados.
        # Si el LLM ya probó EXACTAMENTE las mismas required_conditions con
        # nombres distintos (caso run llm_49eaf422eac6 iter 2 vs iter 4 con
        # absorption_active_5m == true), avisarle. Si la fingerprint repetida
        # tuvo PF<1 antes, decirle el resultado para que entienda por qué
        # cambiar.
        if required_fingerprints:
            # Threshold >= 1 (consistente con blacklists). Las fingerprints se
            # populan DESPUÉS del backtest, así que cuando iter N+1 lee, las
            # fingerprints solo contienen iter previas (1 o más). Si len>=1
            # significa "esta fp ya se probó al menos 1 vez antes". Bug
            # detectado run llm_c3fc46b6c9f3: con >=2, iter 7 (segunda con
            # imbalance_stacked_sell_5m tras iter 4) NO recibió aviso —
            # solo iter 8 lo recibió cuando ya iban 2 iter perdidas.
            duplicates = [
                (fp, runs) for fp, runs in required_fingerprints.items()
                if len(runs) >= 1
            ]
            if duplicates:
                dup_lines = []
                for fp, runs in duplicates:
                    iters_str = ", ".join(f"iter{it}({nm}, fit={ft:.3f})" for it, nm, ft in runs)
                    fp_str = " AND ".join(f"`{ind} {op} {val}`" for _, ind, op, val in fp)
                    dup_lines.append(f"  - required = {fp_str} ya probada en {iters_str}")
                dup_note = (
                    "\n\n🔁 ESTRATEGIAS FUNCIONALMENTE DUPLICADAS — ya probaste exactamente "
                    "las mismas `required_conditions` con nombres distintos:\n"
                    + "\n".join(dup_lines) +
                    "\n\nLa entrada efectiva es la MISMA (cambian solo nombre y optional, "
                    "pero la lógica core es idéntica). NO repitas. **Variá el required_conditions**: "
                    "cambiá el indicador principal o agregá una segunda condición required que "
                    "filtre más selectivamente."
                )
                result_detail = result_detail + dup_note

        if archetype_slot_blacklist:
            # Threshold >= 1 (no >= 2): la blacklist se popula DESPUÉS de fallar.
            # Si iter N falla → blacklist tiene 1 entry. Iter N+1 lee blacklist
            # → debe ver "este combo ya falló en iter N" para no repetir.
            # Threshold >= 2 hacía que la PRIMERA repetición pasara silenciosa
            # (bug confirmado en run llm_a72496d52916: iter 7 repitió iter 3).
            arch_offenders = [
                (key, iters) for key, iters in archetype_slot_blacklist.items()
                if len(iters) >= 1
            ]
            if arch_offenders:
                arch_text = "\n".join(
                    f"  - arquetipo `{arch}` falló RA01 por falta de slot family=`{fam}` "
                    f"en iter {iters} ({len(iters)} veces)"
                    for (arch, fam), iters in arch_offenders
                )
                arch_note = (
                    "\n\n🧠 MEMORIA INTRA-RUN — arquetipos+slots que YA fallaron:\n"
                    + arch_text +
                    "\n\nEsto significa que el arquetipo elegido REQUIERE indicadores "
                    "de esa family en `required_conditions` y NO los pusiste. **2 opciones**:\n"
                    "    (a) Si insistís con ese arquetipo, AGREGÁ explícitamente un "
                    "indicador con esa family en required.\n"
                    "    (b) Probá un arquetipo diferente que no tenga ese slot."
                )
                result_detail = result_detail + arch_note

        # P4 — Memoria intra-run de combos perdedores (R01/RA01).
        # Si un indicador YA falló validación N>=2 veces en este run, advertirle
        # explícitamente al LLM con las iteraciones donde falló. Vive solo en
        # RAM del iterator — al terminar el run se borra.
        if validation_blacklist:
            # Threshold >= 1: avisar desde la PRIMERA repetición (la blacklist
            # se popula post-fallo, así que >= 1 = "ya falló al menos una vez").
            repeat_offenders = [
                (ind, iters) for ind, iters in validation_blacklist.items()
                if len(iters) >= 1
            ]
            if repeat_offenders:
                offenders_text = "\n".join(
                    f"  - `{ind}` falló en iter {iters} ({len(iters)} veces)"
                    for ind, iters in repeat_offenders
                )
                memory_note = (
                    "\n\n🧠 MEMORIA INTRA-RUN — combos que YA fallaron en este run:\n"
                    + offenders_text +
                    "\n\nNO repitas estos combos. Si querés usar uno de esos indicadores, "
                    "hacelo en MONO-TRIGGER (única `required_condition`) o moveelo a "
                    "`optional_conditions`. Probá una tesis con OTROS indicadores."
                )
                result_detail = result_detail + memory_note

        # P2 — Reasoning previo. Si la iter anterior produjo reasoning_content
        # SUSTANTIVO, se lo recordamos para mantener continuidad de pensamiento.
        # MIN_REASONING_CHARS=50 filtra basura: el parser fallback captura "---"
        # (separador YAML, 3 chars) cuando el provider no devuelve thinking blocks
        # nativos — inyectarlo era ruido inútil al LLM. Verificado en run
        # llm_0849384fe268 con claude-haiku-4-5 que no expone reasoning.
        MIN_REASONING_CHARS = 50
        _reasoning = (last.llm_reasoning or "").strip()
        if len(_reasoning) >= MIN_REASONING_CHARS:
            if len(_reasoning) > 800:
                _reasoning = _reasoning[:800] + "..."
            reasoning_note = (
                "\n\n💭 TU RAZONAMIENTO PREVIO (resumido):\n"
                f"{_reasoning}\n\n"
                "Tomalo como contexto. Si tu hipótesis previa no funcionó, "
                "no insistas con la misma — pivoteá la tesis."
            )
            result_detail = result_detail + reasoning_note

        # Si hubo auto-correcciones de módulo en la iteración previa, las
        # incluimos como instrucción agresiva al inicio del prompt user.
        # El tono suave anterior ("📝 NOTA...") era ignorado por modelos OSS
        # que repetían el mismo error indicador→módulo iter tras iter.
        if last.module_corrections:
            corrections_text = "\n".join(f"  - {c}" for c in last.module_corrections)
            note = (
                "\n\n🚨 ERROR REPETIDO — `module` INCORRECTO. Tu YAML anterior puso el módulo "
                "EQUIVOCADO en estos indicadores y tuvimos que auto-corregirlo:\n"
                + corrections_text +
                "\n\nESTOS INDICADORES VIVEN EN EL MÓDULO CORREGIDO (NO el que usaste). "
                "ANTES de escribir cada `module:` en este YAML, BUSCÁ el indicador en la "
                "sección ALLOWED INDICATORS del system prompt y copiá EXACTAMENTE el módulo "
                "que figura ahí. Si volvés a usar el módulo equivocado, esta iteración "
                "fallará otra vez."
            )
            result_detail = result_detail + note

        return self._iterate_tpl.format(
            iteration_number=iteration,
            strategy_name=last.strategy_name or "(sin nombre)",
            outcome=last.outcome.value,
            fitness_score=last.fitness_score,
            metrics_text=metrics_text,
            result_header=result_header,
            result_detail=result_detail,
            iteration_instructions=iteration_instructions,
        )

    # ── Helpers de formato ────────────────────────────────────────────────────

    def _format_fitness_targets(self) -> str:
        targets = self._run.fitness_targets
        if not targets:
            return "- Sin objetivos específicos — maximizar fitness score general."
        lines = []
        mapping = {
            "min_pf": ("Profit Factor mínimo", "≥ {v}"),
            "max_dd": ("Drawdown máximo", "≤ {v}%"),
            "min_trades": ("Trades mínimos", "≥ {v}"),
            "min_win_rate": ("Win Rate mínimo", "≥ {v}%"),
            "max_consec_losses": ("Pérdidas consecutivas máx.", "≤ {v}"),
            "min_avg_pnl": ("PnL promedio por trade", "≥ ${v}"),
            "max_stagnation": ("Estancamiento máximo", "≤ {v}%"),
        }
        for key, (label, fmt) in mapping.items():
            if key in targets:
                lines.append(f"- **{label}**: {fmt.format(v=targets[key])}")
        if not lines:
            for k, v in targets.items():
                lines.append(f"- {k}: {v}")
        return "\n".join(lines)

    def _format_exit_constraints(self) -> str:
        ec = self._run.exit_constraints
        if not ec:
            return "- Sin restricciones específicas de salida. Usa valores razonables."
        lines = []
        if "sl_range" in ec:
            lines.append(f"- **SL range**: {ec['sl_range'][0]}% – {ec['sl_range'][1]}%")
        if "tp1_range" in ec:
            lines.append(f"- **TP1 range** (RR ratio): {ec['tp1_range'][0]}x – {ec['tp1_range'][1]}x")
        if "tp2_range" in ec:
            lines.append(f"- **TP2 range** (RR ratio): {ec['tp2_range'][0]}x – {ec['tp2_range'][1]}x")
        if "trailing_types" in ec:
            lines.append(f"- **Trailing permitido**: {', '.join(ec['trailing_types'])}")
        if "max_hold_range" in ec:
            lines.append(f"- **max_hold_seconds**: {ec['max_hold_range'][0]}s – {ec['max_hold_range'][1]}s")
        if not lines:
            for k, v in ec.items():
                lines.append(f"- {k}: {v}")
        return "\n".join(lines)

    def _format_sl_range(self) -> str:
        ec = self._run.exit_constraints
        sl_range = ec.get("sl_range", [0.3, 0.8])
        if isinstance(sl_range, (list, tuple)) and len(sl_range) >= 2:
            return f"{sl_range[0]}% y {sl_range[1]}%"
        return "0.3% y 0.8%"

    def _format_metrics(self, metrics: dict[str, Any]) -> str:
        """Formatea las métricas de backtest de forma compacta."""
        if not metrics:
            return "(sin métricas disponibles)"
        lines = []
        field_map = [
            ("total_trades", "Trades", "{v}"),
            ("total_pnl", "PnL neto", "${v:.2f}"),
            ("profit_factor", "Profit Factor", "{v:.2f}"),
            ("win_rate", "Win Rate", "{v:.1f}%"),
            ("max_drawdown_pct", "Max Drawdown", "{v:.1f}%"),
            ("avg_trade", "PnL por trade", "${v:.4f}"),
            ("sharpe_ratio", "Sharpe", "{v:.2f}"),
            ("avg_duration_seconds", "Duración media", "{v:.0f}s"),
        ]
        for key, label, fmt in field_map:
            if key in metrics:
                try:
                    v = float(metrics[key])
                    lines.append(f"- **{label}**: {fmt.format(v=v)}")
                except (ValueError, TypeError):
                    pass

        # P3 — Asimetría temporal winners vs losers.
        # Si losers duran 5× más que winners → SL muy lejos o max_hold tarde
        # en cortar trades muertos. Si winners duran más que losers → entries
        # tomando ruido inicial antes de resolver bien.
        win_dur_s = float(metrics.get("avg_winner_duration_seconds", 0.0))
        los_dur_s = float(metrics.get("avg_loser_duration_seconds", 0.0))
        if win_dur_s > 0 or los_dur_s > 0:
            lines.append(
                f"- **Duración media** — winners: {win_dur_s:.0f}s "
                f"({win_dur_s/60:.1f}min) | losers: {los_dur_s:.0f}s "
                f"({los_dur_s/60:.1f}min)"
            )

        # P3 — Asimetría de magnitud: avg_win vs avg_loss
        avg_win = float(metrics.get("avg_win", 0.0))
        avg_loss = float(metrics.get("avg_loss", 0.0))
        if avg_win or avg_loss:
            lines.append(
                f"- **Magnitud media** — win: ${avg_win:.4f} | loss: ${avg_loss:.4f} "
                f"(payout {abs(avg_win/avg_loss) if avg_loss else 0:.2f})"
            )

        # P3 — Racha de losses (sensibilidad a régimen)
        max_consec_loss = int(metrics.get("max_consecutive_losses", 0))
        if max_consec_loss > 0:
            lines.append(f"- **Racha máx losses consecutivos**: {max_consec_loss}")

        # Desglose por razón de salida — crítico para diagnosticar SL/TP/max_hold.
        # Ahora incluye avg_pnl y avg_duration por reason: la "firma del setup"
        # es lo más diagnóstico que le podemos pasar al LLM.
        by_exit = metrics.get("by_exit_reason") or {}
        total_trades = 0
        try:
            total_trades = int(metrics.get("total_trades", 0))
        except (ValueError, TypeError):
            total_trades = 0
        if isinstance(by_exit, dict) and by_exit and total_trades > 0:
            lines.append("- **Salidas por razón** (count, %, WR, avg PnL, dur media):")
            for reason, data in sorted(
                by_exit.items(), key=lambda kv: -(kv[1] or {}).get("count", 0)
            ):
                if not isinstance(data, dict):
                    continue
                count = int(data.get("count", 0))
                pct = (count / total_trades) * 100.0 if total_trades else 0.0
                wr = float(data.get("win_rate", 0.0))
                avg_pnl_r = float(data.get("avg_pnl", 0.0))
                avg_dur_r = float(data.get("avg_duration_seconds", 0.0))
                lines.append(
                    f"    - `{reason}`: {count} ({pct:.0f}%) — WR {wr:.0f}% — "
                    f"avg ${avg_pnl_r:+.4f} — dur {avg_dur_r/60:.1f}min"
                )

            # Diagnóstico empírico — extraer counts de cada exit reason
            def _count(reason_key: str) -> int:
                d = by_exit.get(reason_key)
                return int(d.get("count", 0)) if isinstance(d, dict) else 0

            sl_count = _count("stop_loss")
            tp1_count = _count("take_profit_1")
            tp2_count = _count("take_profit_2")
            tp_count = tp1_count + tp2_count
            timeout_count = 0
            for r, d in by_exit.items():
                if isinstance(d, dict) and ("max_hold" in r.lower() or "timeout" in r.lower()):
                    timeout_count += int(d.get("count", 0))

            diagnostics: list[str] = []

            # CASO 1: SL >> TP — el SL es demasiado ajustado o los triggers son ruido
            if sl_count >= 3 and tp_count > 0 and sl_count >= tp_count * 2:
                diagnostics.append(
                    f"⚠️ **SL>>TP**: {sl_count} stop_loss vs {tp_count} take_profit "
                    f"(ratio {sl_count/max(tp_count,1):.1f}×). "
                    "El SL se gatilla mucho antes que el TP — está demasiado ajustado para "
                    "la volatilidad del trigger TF. Acciones: SUBIR `stop_loss.value` (ej: 0.4→0.7%) "
                    "o BAJAR `tp1_rr` (ej: 2.0→1.3) para que TP1 esté más cerca que SL."
                )
            elif sl_count >= 5 and tp_count == 0:
                diagnostics.append(
                    f"⚠️ **SL_ONLY**: {sl_count} stop_loss y 0 take_profit. "
                    "Los triggers entran sistemáticamente contra el movimiento. Replantear "
                    "`required_conditions` con indicadores con momentum direccional confirmado."
                )

            # CASO 2: Timeouts dominantes — TP1 lejos vs max_hold
            if total_trades > 0 and timeout_count / total_trades >= 0.5:
                diagnostics.append(
                    f"⚠️ **TIMEOUTS**: {timeout_count}/{total_trades} "
                    f"({timeout_count/total_trades*100:.0f}%) trades salieron por max_hold. "
                    "TP1 no se alcanza dentro de `max_hold_seconds`. Acciones: BAJAR `tp1_rr` "
                    "(ej: 2.0→1.0–1.3) y/o SUBIR `max_hold_seconds` (scalping: 1800→3600)."
                )

            # CASO 3: TP1 fire bajo aunque tenga WR alto — los triggers son válidos pero raros
            if tp1_count >= 1 and tp_count >= 1:
                tp1_data = by_exit.get("take_profit_1") or {}
                tp1_wr = float(tp1_data.get("win_rate", 0.0))
                if tp1_wr >= 80.0 and (tp_count / max(total_trades, 1)) < 0.15:
                    diagnostics.append(
                        f"💡 **TP1 confiable pero raro**: {tp1_count} TP1 hits con WR {tp1_wr:.0f}%, "
                        f"pero solo {tp_count}/{total_trades} ({tp_count/total_trades*100:.0f}%) "
                        "trades llegan a TP. El edge existe — los triggers son selectivos pero el "
                        "SL los mata antes. Bajar `tp1_rr` para asegurar más cierres en TP1."
                    )

            for d in diagnostics:
                lines.append(f"    {d}")
        return "\n".join(lines) if lines else "(sin métricas relevantes)"

    def _build_archetype_examples_section(
        self,
        filtered_catalog: dict[str, list[dict]],
    ) -> str:
        """Construye una sección de ejemplos de nombres válidos agrupados por familia.

        Selecciona 8-12 nombres reales del catálogo filtrado para el arquetipo activo,
        agrupados por familia semántica. Prefiere familias relevantes para el arquetipo.

        Raises:
            ValueError: Si algún nombre en los ejemplos no está en el catálogo serializado.
                        Esto garantiza consistencia interna.

        Returns:
            Bloque markdown listo para insertar en el user prompt.
        """
        if not self._semantic_lookup or not filtered_catalog:
            return ""

        # Construir set de nombres permitidos REFLEJANDO la truncación del serializador.
        # serialize_catalog_for_prompt trunca a max_per_module=250 por módulo; si armamos
        # ejemplos desde el catálogo completo podemos elegir nombres que nunca aparecerán
        # en el texto que ve el LLM, rompiendo la garantía de consistencia interna.
        # Debe mantenerse alineado con el default de serialize_catalog_for_prompt.
        # Subido de 120→250 tras detectar en run llm_2722b6745519 que arquetipos como
        # breakout_confirmation con 215 orderflow se truncaban a 120 (perdían 95
        # indicadores válidos del subset YA filtrado por arquetipo).
        MAX_PER_MODULE = 250
        allowed_names: set[str] = set()
        for entries in filtered_catalog.values():
            for e in entries[:MAX_PER_MODULE]:
                allowed_names.add(e["name"])

        # Obtener las familias relevantes del arquetipo (required + recommended)
        try:
            from backend.generator.llm_designer.archetypes import get_archetype
            arch = get_archetype(self._current_archetype)
            priority_families: list[str] = (
                [spec.family for spec in arch.required_families]
                + [spec.family for spec in arch.recommended_families]
            )
        except KeyError:
            priority_families = []

        # Agrupar nombres del catálogo filtrado por familia
        by_family: dict[str, list[str]] = {}
        for name in allowed_names:
            entry = self._semantic_lookup.get(name)
            if entry is None:
                continue
            fam = entry.get("family", "other")
            by_family.setdefault(fam, []).append(name)

        # Ordenar cada familia (reproducibilidad entre runs)
        for fam in by_family:
            by_family[fam].sort()

        # Seleccionar familias en orden de prioridad del arquetipo primero
        ordered_families: list[str] = []
        for fam in priority_families:
            if fam in by_family and fam not in ordered_families:
                ordered_families.append(fam)
        # Completar con el resto si hay espacio
        for fam in sorted(by_family.keys()):
            if fam not in ordered_families:
                ordered_families.append(fam)

        # Recopilar hasta 12 ejemplos totales, máx. 4 por familia
        examples: list[tuple[str, str]] = []  # (family, name)
        MAX_TOTAL = 12
        MAX_PER_FAMILY = 4

        for fam in ordered_families:
            if len(examples) >= MAX_TOTAL:
                break
            candidates = by_family.get(fam, [])
            taken = 0
            for name in candidates:
                if taken >= MAX_PER_FAMILY:
                    break
                if len(examples) >= MAX_TOTAL:
                    break
                examples.append((fam, name))
                taken += 1

        if not examples:
            return ""

        # ── Consistencia interna (defensiva) ──
        # Por construcción, todos los `examples` provienen del subset truncado a
        # MAX_PER_MODULE, así que deberían aparecer en el texto serializado.
        # Si algún nombre cae fuera, NO abortamos el run: lo filtramos y logueamos
        # warning. Un raise duro aquí rompe runs en prod por cambios benignos del
        # serializador (fue el bug del run llm_1777081041).
        catalog_text_check = serialize_catalog_for_prompt(filtered_catalog, semantic_lookup=self._semantic_lookup)
        valid_examples: list[tuple[str, str]] = []
        invalid: list[str] = []
        for fam, name in examples:
            if f"`{name}`" in catalog_text_check:
                valid_examples.append((fam, name))
            else:
                invalid.append(name)
        if invalid:
            logger.warning(
                "_build_archetype_examples_section: %d nombres filtrados por no aparecer "
                "en el catálogo serializado (posible divergencia con serialize_catalog_for_prompt): %s",
                len(invalid), invalid,
            )
        examples = valid_examples
        if not examples:
            return ""

        # ── Construir sección markdown ──
        lines: list[str] = [
            f"## EJEMPLOS DE NOMBRES VÁLIDOS PARA ARQUETIPO {self._current_archetype}",
            "",
            "Estos son nombres REALES del catálogo filtrado, agrupados por familia semántica.",
            "Úsalos como referencia de naming — cópialos exactamente como aparecen aquí:",
            "",
        ]

        # Agrupar para el output
        current_fam = None
        for fam, name in examples:
            if fam != current_fam:
                lines.append(f"**{fam}:**")
                current_fam = fam
            entry = self._semantic_lookup.get(name, {})
            role = entry.get("role_hint", "")
            horizon = entry.get("horizon", "")
            meta = f"[{horizon}, {role}]" if horizon and role else ""
            lines.append(f"  - `{name}` {meta}".rstrip())

        lines.append("")
        lines.append("Cualquier nombre que NO esté en ALLOWED INDICATORS es inválido y será rechazado.")
        lines.append("")

        return "\n".join(lines)

    def _build_fitness_guidance(self, last: IterationResult) -> str:
        """Genera instrucciones específicas basadas en los filtros que fallaron.

        Fix B (anti-bimodalidad): cuando el trade count cae en los polos
        (0-50 ó >800 en período de ~100 días), inyectamos guidance dimensional
        que le explica al LLM la propiedad estructural del catálogo:
          - role=trigger      → eventos puntuales (~0.5% de barras)
          - role=context      → indicadores continuos (~30-50%)
          - role=filter/either → punto medio (~5-20%)  ← los 502 sin usar
        Sin esta info el LLM oscila entre 0 trades y 1000 trades.
        """
        failures = set(f.split()[0].lower() for f in last.filter_failures)
        failures_text = " ".join(last.filter_failures).lower()
        instructions: list[str] = []

        # ── Fix B: guidance dimensional NORMALIZADA por trades/día ─────────
        # IMPORTANTE: thresholds en trades/día, no absolutos. Un run de 30 días
        # con 800 trades es muy distinto a uno de 500 días con 800 trades.
        # Bandas (orientadas a scalping/intradía 5-15m, que es el target del
        # generator):
        #   < 0.5/día  → setup demasiado restrictivo (trigger raro suelto)
        #   0.5-2/día  → conservador (intradía/swing)
        #   2-8/día    → razonable para scalping/intradía
        #   > 8/día    → demasiado frecuente (context continuo + filters laxos)
        metrics = last.backtest_metrics or {}
        trades_n = int(metrics.get("total_trades", 0))
        # Calcular período en días para normalizar (inline para evitar
        # import circular con iterator.py).
        try:
            from datetime import datetime as _dt
            d0 = _dt.strptime(self._run.date_from, "%Y-%m-%d")
            d1 = _dt.strptime(self._run.date_to, "%Y-%m-%d")
            period_days = max(1, (d1 - d0).days)
        except Exception:
            period_days = 99  # fallback razonable si fechas vienen raras
        trades_per_day = trades_n / period_days

        if trades_per_day < 0.5:
            # CLUSTER B — pocos trades/día. Probable trigger raro en required
            # o mono-trigger raro + optional con thresholds restrictivos.
            # Ejemplos concretos de role=filter para que el LLM no tenga que
            # escanear los 502 disponibles. Verificado en run llm_a72496d52916:
            # 6/7 fail_fitness fueron 0 trades porque el LLM no sabía qué
            # filters usar cuando le decíamos "usá role=filter".
            instructions.append(
                f"- **🎯 POCOS TRADES ({trades_n} en {period_days}d ≈ "
                f"{trades_per_day:.2f}/día)** — tu setup probablemente tiene un "
                "indicador con `role=trigger` (eventos puntuales tipo "
                "`imbalance_stacked_*`, `sweep_*`, `absorption_*`, `*_breakout`) "
                "como required. Estos disparan ~0.5% de las barras: por eso casi "
                "no abrís trades. **Cómo arreglar SIN ir al extremo opuesto:**\n"
                "    (a) **Reemplazá el trigger raro por UN solo `role=filter`** (elegí UNO de "
                "cada categoría, NO mezcles dos de la misma family — eso dispara R02). "
                "Ejemplos concretos del catálogo (~5-20% fire rate):\n"
                "        - direccionales (orderflow_momentum, ELEGÍ UNO): "
                "`delta_dominance_5m` O `cvd_direction_5m` O `delta_strength_5m`\n"
                "        - posicionamiento (positioning, ELEGÍ UNO): "
                "`oi_change_4h_pct` O `oi_change_1h_pct` O `net_ls_ratio`\n"
                "        - estructura/régimen (UNO de cada uno): `price_above_vwap_session`, "
                "`volume_5m_regime`\n"
                "        - momentum gradual (role=either, UNO): "
                "`delta_accum_24bars_5m` O `delta_accum_24bars_15m`\n"
                "    Combinación válida en required: 1 direccional + 1 estructura/régimen "
                "(distinta family). Más se vuelve redundante.\n"
                "    (b) Si **insistís con MONO-TRIGGER raro**, las optional_conditions "
                "DEBEN ser FILTERS LAXOS (categóricos tipo `cvd_direction == 'FALLING'`), "
                "**no thresholds numéricos extremos** como `delta_accum < -40000` que "
                "casi nunca se cumplen junto con el trigger. Target sano: 2-8 trades/día."
            )
        elif trades_per_day > 8:
            # CLUSTER A — demasiados trades/día. Probable context continuo en required.
            instructions.append(
                f"- **🎯 DEMASIADOS TRADES ({trades_n} en {period_days}d ≈ "
                f"{trades_per_day:.1f}/día)** — tu setup tiene un indicador "
                "con `role=context` (continuo tipo `delta_*`, `*_direction`, "
                "`*_percentile`, `cvd_*_direction`) en required. Estos disparan "
                "~30-50% de las barras: por eso operás en casi cada barra. "
                "**Cómo arreglar SIN caer a 0 trades:**\n"
                "    (a) Subí los thresholds (en lugar de `delta_5m > 0` usá "
                "`delta_5m > 50` o un `*_zscore > 1.5` más selectivo).\n"
                "    (b) O agregá AL MENOS UN indicador `role=filter` (no trigger) "
                "como segunda required. NO agregues triggers raros — caés a 0 trades. "
                "Target sano: 2-8 trades/día."
            )
        elif 0.5 <= trades_per_day <= 8:
            instructions.append(
                f"- ✅ Frecuencia razonable ({trades_n} en {period_days}d ≈ "
                f"{trades_per_day:.1f}/día). El problema es la calidad del setup, "
                "no la frecuencia. Refiná los filtros sin cambiar drásticamente el régimen."
            )

        # ── Guidance clásica por filter failure ─────────────────────────
        if "pf" in failures or "profit" in failures.union({"pf"}):
            instructions.append(
                "- **Profit Factor bajo**: Mejorá la relación ganancia/pérdida. "
                "Aumentá el RR ratio del TP o usá trailing para dejar correr las ganancias."
            )
        if "dd" in failures or "drawdown" in failures_text:
            instructions.append(
                "- **Drawdown excesivo**: Reducí el SL o agregá filtros de contexto macro (4h) "
                "para evitar entrar contra la tendencia."
            )
        if "wr" in failures or "win" in failures_text:
            instructions.append(
                "- **Win Rate bajo**: Las entradas no son lo suficientemente selectivas. "
                "Agregá confirmación de dirección con CVD o delta acumulado."
            )
        if "stagnation" in failures_text:
            instructions.append(
                "- **Estancamiento**: La equity curve se estanca. "
                "Mejorá la selectividad de las entradas con filtros de momentum."
            )

        if not instructions:
            instructions.append(
                "- Revisá la combinación de indicadores: probá diferentes timeframes.\n"
                "- Considerá cambiar el tipo de trailing o el RR ratio."
            )

        return "\n".join(instructions)
