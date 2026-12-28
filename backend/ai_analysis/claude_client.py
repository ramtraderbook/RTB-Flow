"""LLMAnalysisClient — Cliente del AI Analysis Engine vía OpenCode Zen.

Reemplaza el antiguo ClaudeAnalysisClient (Anthropic SDK directo) por el
LLMProvider genérico de backend/llm/, usando la API key AI_ANALYSIS_ZEN_API_KEY
dedicada al módulo AI — separada de la que usa el LLM Generator.

El nombre del módulo se mantiene como claude_client.py para no romper imports
existentes, pero la clase ahora es LLMAnalysisClient.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from backend.llm.catalog import ModelInfo, get_provider_info, list_models

logger = logging.getLogger(__name__)

# El selector comparte los modelos Zen vigentes del Generador. Las etiquetas
# existentes y las recomendaciones de temperatura siguen siendo propias de Analysis.
_ANALYSIS_LABELS = {
    "claude-opus-5-6": "Claude Opus 5.6",
    "claude-sonnet-5-6": "Claude Sonnet 5.6",
    "claude-sonnet-5-5": "Claude Sonnet 5.5",
    "claude-opus-5-5": "Claude Opus 5.5",
    "claude-fable-5-2": "Claude Fable 5.2",
    "claude-haiku-5-5": "Claude Haiku 5.5",
    "gpt-6.3-astra": "GPT 6.3 Astra",
    "gpt-6.2-astra": "GPT 6.2 Astra",
    "gpt-6.2-sol": "GPT 6.2 Sol",
    "gpt-5.6-sol": "GPT 5.6 Sol",
    "gpt-5.6-terra": "GPT 5.6 Terra",
    "gemini-3.6-flash": "Gemini 3.6 Flash",
    "gemini-3.7-flash": "Gemini 3.7 Flash",
    "gemini-3.8-flash": "Gemini 3.8 Flash",
    "gemini-4-hydrogen": "Gemini 4 Hydrogen",
    "gemini-4-neon": "Gemini 4 Neon",
    "gemini-4-argon": "Gemini 4 Argon",
    "gemini-4-carbon": "Gemini 4 Carbon",
    "gemini-helium": "Gemini Helium",
    "deepseek-v4.1-flash": "DeepSeek V4.1 Flash",
    "deepseek-v4-pro": "DeepSeek V4 Pro",
    "glm-5.3": "GLM 5.3",
    "qwen3.8-flash": "Qwen 3.8 Flash",
    "kimi-k3": "Kimi K3",
}
_ANALYSIS_TEMP_OVERRIDES = {"gemini-3.8-flash": 0.6, "deepseek-v4-pro": 0.6, "glm-5.3": 0.6}
_ANALYSIS_DEFAULT = "claude-sonnet-5-5"
_ZEN_PROVIDER = "opencode_zen"


def _model_payload(model: ModelInfo) -> dict[str, Any]:
    return {
        "id": model.id,
        "label": _ANALYSIS_LABELS.get(model.id, model.id),
        "family": model.family,
        "provider": _ZEN_PROVIDER,
        "input_cost": model.input_price_per_1m,
        "output_cost": model.output_price_per_1m,
        "context_window": model.context_window,
        "temp_recommended": _ANALYSIS_TEMP_OVERRIDES.get(model.id, 0.5),
        "temp_note": "Temperatura sugerida para análisis técnico de mercado" if model.supports_temperature else "",
        "supports_temperature": model.supports_temperature,
    }


def get_analysis_models() -> list[dict[str, Any]]:
    """Lee el catálogo al usar Analysis, no al importar sus rutas en Data."""
    return [_model_payload(model) for model in list_models(_ZEN_PROVIDER)]


def get_model_config(model_id: str) -> dict[str, Any] | None:
    """Retorna la configuración del modelo si sigue vigente en Zen."""
    model = get_provider_info(_ZEN_PROVIDER).models.get(model_id)
    return _model_payload(model) if model is not None and not model.deprecated else None


def get_default_model_id() -> str:
    """Usa la preferencia de Analysis o su fallback mientras estén vigentes."""
    from backend.config import settings

    provider = get_provider_info(_ZEN_PROVIDER)
    for model_id in (settings.ai_analysis_default_model, _ANALYSIS_DEFAULT, provider.default_model):
        model = provider.models.get(model_id)
        if model is not None and not model.deprecated:
            return model.id
    active_models = list_models(_ZEN_PROVIDER)
    if not active_models:
        raise AnalysisConfigError("No hay modelos vigentes en el catálogo de OpenCode Zen.")
    return active_models[0].id


# ── Excepción ─────────────────────────────────────────────────────────────────

class AnalysisError(Exception):
    """Excepción personalizada del módulo AI Analysis."""


class AnalysisConfigError(AnalysisError):
    """API key inválida, modelo no soportado o configuración faltante."""


class AnalysisRateLimitError(AnalysisError):
    """Rate limit del proveedor LLM alcanzado."""


class AnalysisTimeoutError(AnalysisError):
    """El proveedor LLM no respondió a tiempo."""


class AnalysisConnectionError(AnalysisError):
    """Error de red/conexión con el proveedor LLM."""


class AnalysisInProgressError(AnalysisError):
    """Ya hay un análisis en progreso — conflicto."""


# ── Cliente ───────────────────────────────────────────────────────────────────

@dataclass
class AnalysisResult:
    """Resultado enriquecido de una llamada al LLM de análisis."""
    text: str
    model: str
    provider: str
    input_tokens: int
    output_tokens: int
    total_tokens: int
    estimated_cost_usd: float
    latency_ms: float
    # None cuando el modelo descarta temperature (supports_temperature=false):
    # no reportar/persistir un valor que nunca se envió al modelo.
    temperature: float | None = 0.0


class LLMAnalysisClient:
    """Cliente async para el AI Analysis Engine usando OpenCode Zen.

    Usa la API key AI_ANALYSIS_ZEN_API_KEY, independiente del LLM Generator.
    Soporta selector de modelo y temperatura configurable.

    Uso:
        client = LLMAnalysisClient()
        result = await client.analyze(system_prompt, user_prompt, model_id, temperature)
    """

    # 12000: el bloque <razonamiento> previo consume output tokens antes de los
    # PASOS 1-5 + RESUMEN. Con 8000 el razonamiento truncaba tweets y resumen.
    MAX_TOKENS = 12000

    def __init__(self) -> None:
        from backend.config import settings
        api_key = settings.ai_analysis_zen_api_key
        if not api_key:
            raise ValueError(
                "AI_ANALYSIS_ZEN_API_KEY no encontrada en las variables de entorno. "
                "Agrégala al archivo .env como AI_ANALYSIS_ZEN_API_KEY=sk-..."
            )
        self._api_key = api_key
        self._base_url = getattr(settings, "opencode_zen_base_url", "https://opencode.ai/zen/v1")
        self._provider: Any = None  # lazy init

    def _get_provider(self):
        """Lazy init del OpenCodeZenProvider con la API key dedicada al módulo AI."""
        if self._provider is None:
            try:
                from backend.llm.opencode_zen_provider import OpenCodeZenProvider
                self._provider = OpenCodeZenProvider(
                    api_key=self._api_key,
                    base_url=self._base_url,
                    timeout=360,  # 6 min: Sonnet 4.6 puede tardar ~5min via OpenCode Zen en horas pico
                    max_retries=0,  # sin retry en AI Analysis — si falla, el usuario reintenta manual
                    default_model=get_default_model_id(),
                )
            except Exception as exc:
                raise AnalysisError(
                    f"No se pudo inicializar el proveedor OpenCode Zen para AI Analysis: {exc}"
                ) from exc
        return self._provider

    async def analyze(
        self,
        system_prompt: str,
        user_prompt: str,
        model_id: str | None = None,
        temperature: float | None = None,
    ) -> AnalysisResult:
        """Llama al LLM y retorna el texto del análisis con métricas de uso.

        Args:
            system_prompt: Prompt del sistema con el protocolo de trading.
            user_prompt: Prompt del usuario con los datos del mercado.
            model_id: ID del modelo a usar. Si None, usa el default de settings.
            temperature: Temperatura (0.0-1.0). Si None, usa temp_recommended del catálogo.

        Returns:
            AnalysisResult con texto, tokens, costo y latencia.

        Raises:
            AnalysisError: Si ocurre un error de API, auth o modelo no soportado.
        """
        from backend.llm.base import LLMMessage, LLMRequest, LLMRole

        effective_model = model_id or get_default_model_id()

        # Validar que el modelo está en el catálogo del módulo AI
        model_cfg = get_model_config(effective_model)
        if not model_cfg:
            raise AnalysisError(
                f"Modelo '{effective_model}' no está en el catálogo del módulo AI. "
                f"Modelos disponibles: {[m['id'] for m in get_analysis_models()]}"
            )

        # Temperatura: usar la provista, o la recomendada del catálogo
        effective_temp = temperature if temperature is not None else model_cfg["temp_recommended"]
        effective_temp = max(0.0, min(1.0, effective_temp))  # clamp 0-1

        # Honestidad: los modelos de razonamiento marcados supports_temperature=false
        # en el catálogo descartan `temperature` (el provider la omite del body). En
        # ese caso NO reportamos un valor que nunca se envió — se persiste None.
        reported_temp = effective_temp if model_cfg["supports_temperature"] else None

        provider = self._get_provider()

        request = LLMRequest(
            system_prompt=system_prompt,
            messages=[LLMMessage(role=LLMRole.USER, content=user_prompt)],
            model=effective_model,
            temperature=effective_temp,
            max_tokens=self.MAX_TOKENS,
            metadata={"caller": "ai_analysis"},
        )

        try:
            response = await provider.generate(request)
        except Exception as exc:
            # Traducir excepciones del LLM provider a AnalysisError tipadas
            from backend.llm.exceptions import (
                LLMConfigError, LLMRateLimitError, LLMTimeoutError,
                LLMConnectionError, LLMAPIError,
            )
            if isinstance(exc, LLMConfigError):
                raise AnalysisConfigError(f"API key inválida o modelo no soportado: {exc}") from exc
            if isinstance(exc, LLMRateLimitError):
                raise AnalysisRateLimitError("Rate limit alcanzado. Espera unos minutos antes de reintentar.") from exc
            if isinstance(exc, LLMTimeoutError):
                raise AnalysisTimeoutError("Timeout — el análisis tardó demasiado. Intenta con un modelo más rápido.") from exc
            if isinstance(exc, LLMConnectionError):
                raise AnalysisConnectionError("No se pudo conectar con OpenCode Zen. Verifica la conexión a internet.") from exc
            if isinstance(exc, LLMAPIError):
                raise AnalysisError(f"Error de la API ({exc}). Intenta de nuevo.") from exc
            raise AnalysisError(f"Error inesperado en el análisis: {exc}") from exc

        # Verificar stop_reason
        if response.finish_reason == "max_tokens":
            logger.warning(
                "LLM análisis alcanzó límite de tokens (%d). "
                "Respuesta puede estar truncada. model=%s",
                self.MAX_TOKENS, effective_model,
            )
        else:
            logger.info(
                "Análisis completado. model=%s finish_reason=%s input=%d output=%d cost=$%.4f latency=%.0fms",
                effective_model, response.finish_reason,
                response.usage.prompt_tokens, response.usage.completion_tokens,
                response.usage.estimated_cost_usd, response.latency_ms,
            )

        return AnalysisResult(
            text=response.content,
            model=effective_model,
            provider=response.provider,
            input_tokens=response.usage.prompt_tokens,
            output_tokens=response.usage.completion_tokens,
            total_tokens=response.usage.total_tokens,
            estimated_cost_usd=response.usage.estimated_cost_usd,
            latency_ms=response.latency_ms,
            temperature=reported_temp,
        )


# ── Alias de compatibilidad hacia atrás ───────────────────────────────────────
# module.py importa ClaudeAnalysisClient — redirigimos sin romper nada.
ClaudeAnalysisClient = LLMAnalysisClient
