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

from backend.generator.llm_designer.models import DesignerConfig, IterationResult, IterationOutcome
from backend.generator.llm_designer.indicator_catalog import (
    build_allowed_catalog_from_registry,
    serialize_catalog_for_prompt,
)
from backend.generator.models import LLMRunConfig
from backend.llm.base import LLMMessage, LLMRequest, LLMRole, ResponseFormat

if TYPE_CHECKING:
    from backend.indicators.base import IndicatorRegistry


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

        # Construir catálogo permitido y persistirlo en run_config para audit
        self._ensure_catalog_snapshot()

    # ── Interfaz pública ──────────────────────────────────────────────────────

    def build_request(
        self,
        iteration: int,
        history: list[LLMMessage],
        last_result: IterationResult | None = None,
    ) -> LLMRequest:
        """Construye el LLMRequest para la iteración dada.

        Args:
            iteration: Número de iteración (1-based).
            history:   Historial de mensajes previos (ya trimado por ContextManager).
            last_result: Resultado de la iteración anterior (None en la primera).
        """
        system = self._build_system_prompt()

        if iteration == 1 or last_result is None:
            user_text = self._build_first_user_prompt()
        else:
            user_text = self._build_iterate_user_prompt(iteration, last_result)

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
        """Construye el user prompt para la primera iteración."""
        run = self._run
        catalog_text = serialize_catalog_for_prompt(self._get_allowed_catalog())
        effective_direction = self._resolve_direction()
        return self._first_tpl.format(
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
        )

    def _build_iterate_user_prompt(self, iteration: int, last: IterationResult) -> str:
        """Construye el user prompt para iteraciones 2+."""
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
            result_detail = (
                f"La iteración anterior falló:\n"
                f"- Motivo: {last.outcome.value}\n"
                f"- Error: {last.error_msg}\n\n"
                f"Corregí el YAML y reemitilo."
            )
            effective_direction = self._resolve_direction()
            iteration_instructions = (
                "- module debe ser exactamente: `general`, `orderflow` o `depth`.\n"
                "- operator debe ser uno de: >, <, >=, <=, ==, !=, between.\n"
                "- Campos obligatorios: name, direction, required_conditions, exit_config.\n"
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
                "- module debe ser exactamente: `general`, `orderflow` o `depth`.\n"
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
        return "\n".join(lines) if lines else "(sin métricas relevantes)"

    def _build_fitness_guidance(self, last: IterationResult) -> str:
        """Genera instrucciones específicas basadas en los filtros que fallaron."""
        failures = set(f.split()[0].lower() for f in last.filter_failures)
        instructions = []

        if "pf" in failures or "profit" in failures.union({"pf"}):
            instructions.append(
                "- **Profit Factor bajo**: Mejora la relación ganancia/pérdida. "
                "Aumenta el RR ratio del TP o usa trailing para dejar correr las ganancias."
            )
        if "dd" in failures or "drawdown" in " ".join(last.filter_failures).lower():
            instructions.append(
                "- **Drawdown excesivo**: Reduce el SL o agrega filtros de contexto macro (4h) "
                "para evitar entrar contra la tendencia."
            )
        if "trades" in failures or "trade" in " ".join(last.filter_failures).lower():
            instructions.append(
                "- **Pocos trades**: Las condiciones son muy restrictivas. "
                "Reduce el número de required_conditions a 1-2, usa optional_conditions con min_required=1 y relaja los thresholds."
            )
            instructions.append(
                "- Evita umbrales absolutos agresivos de delta/volumen. Prefiere señales categóricas como `*_direction`, `*_regime`, `*_increasing`, `*_active` para producir más setups."
            )
        if "wr" in failures or "win" in " ".join(last.filter_failures).lower():
            instructions.append(
                "- **Win Rate bajo**: Las entradas no son lo suficientemente selectivas. "
                "Agrega confirmación de dirección con CVD o delta acumulado."
            )
        if "stagnation" in " ".join(last.filter_failures).lower():
            instructions.append(
                "- **Estancamiento**: La equity curve se estanca. "
                "Mejora la selectividad de las entradas con filtros de momentum."
            )

        if not instructions:
            instructions.append(
                "- Revisa la combinación de indicadores: prueba diferentes timeframes.\n"
                "- Considera cambiar el tipo de trailing o el RR ratio."
            )

        return "\n".join(instructions)
