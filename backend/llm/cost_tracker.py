"""Tracker de costos y tokens por sesion LLM — RTB-Flow v1.0."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from backend.utils.logger import get_logger

logger = get_logger(__name__)


# PRICING y PRICING_TABLE se mantienen como aliases vacios por backward-compat.
# El pricing real se lee dinamicamente del catalog.yaml via calculate_cost().
PRICING: dict[str, dict[str, float]] = {}
PRICING_TABLE = PRICING


def calculate_cost(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    """Calcula el costo estimado en USD consultando el catalog.yaml.

    Busca el modelo en todos los providers del catalog. Si el mismo model_id aparece
    en varios providers (ej. claude-sonnet-4-6 en anthropic y opencode_zen),
    usa el primero encontrado (orden de definicion en el catalog).

    Args:
        model: Nombre del modelo.
        prompt_tokens: Tokens de entrada.
        completion_tokens: Tokens de salida.

    Returns:
        Costo estimado en USD. 0.0 si el modelo no esta en el catalog.
    """
    try:
        from backend.llm.catalog import load_catalog
        catalog = load_catalog()
        for provider_info in catalog.values():
            model_info = provider_info.models.get(model)
            if model_info is not None:
                input_price = model_info.input_price_per_1m
                output_price = model_info.output_price_per_1m
                return (prompt_tokens * input_price + completion_tokens * output_price) / 1_000_000
    except Exception:
        pass
    return 0.0


def maximum_attempt_cost(models: list[Any], max_tokens: int, *, input_tokens: int | None = None) -> float | None:
    """Costo máximo por intento según ventanas y tarifas conocidas del catálogo.

    None indica que no se puede estimar. Una tarifa superior no documentada
    usa la tarifa base, de modo que no garantiza el costo del proveedor.
    """
    if not models or type(max_tokens) is not int or max_tokens <= 0:
        return None
    if input_tokens is not None and (type(input_tokens) is not int or input_tokens < 0):
        return None
    costs = []
    for model in models:
        if max_tokens >= model.context_window:
            return None
        estimated_input = model.context_window - max_tokens if input_tokens is None else input_tokens
        inp, out = model.pricing_max or (model.input_price_per_1m, model.output_price_per_1m)
        costs.append((estimated_input * inp + max_tokens * out) / 1_000_000)
    return max(costs)


# ── Dataclasses de sesion ─────────────────────────────────────────────────────

@dataclass
class UsageRecord:
    """Registro de una sola llamada LLM."""
    provider: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: float
    caller: str | None
    latency_ms: float
    timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


@dataclass
class ProviderBreakdown:
    """Resumen acumulado por proveedor/modelo."""
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    total_cost_usd: float = 0.0
    total_latency_ms: float = 0.0

    @property
    def avg_latency_ms(self) -> float:
        return self.total_latency_ms / self.calls if self.calls > 0 else 0.0


# ── SessionCostTracker ────────────────────────────────────────────────────────

class SessionCostTracker:
    """Rastrea tokens y costos por sesion del proceso.

    Uso:
        from backend.llm.cost_tracker import cost_tracker, calculate_cost

        cost_tracker.record(response.usage, response.model, provider="anthropic")
        print(cost_tracker.total_cost())
        print(cost_tracker.breakdown())
    """

    def __init__(self) -> None:
        self._records: list[UsageRecord] = []
        # { provider: { model: ProviderBreakdown } }
        self._breakdown: dict[str, dict[str, ProviderBreakdown]] = defaultdict(
            lambda: defaultdict(ProviderBreakdown)
        )

    def record(
        self,
        usage: Any,              # LLMUsage o cualquier objeto con prompt_tokens/completion_tokens
        model: str,
        *,
        provider: str = "unknown",
        caller: str | None = None,
        latency_ms: float = 0.0,
    ) -> float:
        """Registra el uso de una llamada LLM y retorna el costo calculado.

        Args:
            usage: Objeto LLMUsage o similar con prompt_tokens y completion_tokens.
            model: Nombre del modelo que genero la respuesta.
            provider: Nombre del proveedor.
            caller: Identificador del modulo que hizo la llamada.
            latency_ms: Latencia de la llamada en ms.

        Returns:
            Costo estimado en USD de esta llamada.
        """
        prompt_tok = getattr(usage, "prompt_tokens", 0) or 0
        completion_tok = getattr(usage, "completion_tokens", 0) or 0
        total_tok = getattr(usage, "total_tokens", None) or (prompt_tok + completion_tok)
        cost = calculate_cost(model, prompt_tok, completion_tok)

        rec = UsageRecord(
            provider=provider,
            model=model,
            prompt_tokens=prompt_tok,
            completion_tokens=completion_tok,
            total_tokens=total_tok,
            cost_usd=cost,
            caller=caller,
            latency_ms=latency_ms,
        )
        self._records.append(rec)

        bd = self._breakdown[provider][model]
        bd.calls += 1
        bd.prompt_tokens += prompt_tok
        bd.completion_tokens += completion_tok
        bd.total_tokens += total_tok
        bd.total_cost_usd += cost
        bd.total_latency_ms += latency_ms

        logger.debug(
            "LLM cost recorded — provider=%s model=%s in=%d out=%d "
            "cost=$%.6f latency=%.0fms caller=%s",
            provider, model, prompt_tok, completion_tok, cost, latency_ms, caller,
        )
        return cost

    def total_cost(self) -> float:
        """Retorna el costo total acumulado en USD en esta sesion."""
        return sum(r.cost_usd for r in self._records)

    def total_calls(self) -> int:
        """Retorna el numero total de llamadas registradas."""
        return len(self._records)

    def breakdown(self) -> dict[str, Any]:
        """Retorna el desglose completo de uso por proveedor y modelo."""
        result: dict[str, Any] = {}
        for provider, models in self._breakdown.items():
            result[provider] = {}
            for model, bd in models.items():
                result[provider][model] = {
                    "calls": bd.calls,
                    "prompt_tokens": bd.prompt_tokens,
                    "completion_tokens": bd.completion_tokens,
                    "total_tokens": bd.total_tokens,
                    "estimated_cost_usd": round(bd.total_cost_usd, 6),
                    "avg_latency_ms": round(bd.avg_latency_ms, 1),
                }
        return result

    def get_report(self) -> dict[str, Any]:
        """Retorna el reporte completo de la sesion."""
        return {
            "total_calls": self.total_calls(),
            "total_cost_usd": round(self.total_cost(), 6),
            "by_provider": self.breakdown(),
        }

    def reset(self) -> None:
        """Resetea todos los registros acumulados de la sesion."""
        self._records.clear()
        self._breakdown.clear()
        logger.info("SessionCostTracker reseteado.")


# ── Singleton global ──────────────────────────────────────────────────────────

#: Instancia global compartida entre todos los modulos.
cost_tracker = SessionCostTracker()
