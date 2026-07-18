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

logger = logging.getLogger(__name__)

# ── Catálogo de modelos disponibles para el módulo AI ─────────────────────────
# Listado corto: modelos de frontera disponibles en OpenCode Zen.
# temp_recommended: temperatura sugerida para análisis técnico de mercado.
# temp_note: tooltip/hint para mostrar en la UI sin ser invasivo.

# Catálogo verificado empíricamente contra OpenCode Zen el 2026-07-17: solo se
# listan modelos que respondieron 200 a un generate real. Los IDs de la
# generación previa (claude-sonnet-4-6, claude-haiku-4-5, gpt-5.4-mini,
# gemini-3-flash, etc.) devuelven 401 "Model is disabled" y quedan FUERA del
# selector. Si Zen habilita otro modelo, agregarlo acá + en backend/llm/catalog.yaml
# (el provider lee familia/endpoint de ahí). Costos = estimación (Zen no publica
# tarifas por API); se usan solo para el estimado de costo en la UI, no facturan.
AI_ANALYSIS_MODELS: list[dict[str, Any]] = [
    {
        "id": "claude-sonnet-5",
        "label": "Claude Sonnet 5",
        "family": "claude",
        "provider": "opencode_zen",
        "input_cost": 3.00,
        "output_cost": 15.00,
        "context_window": 200000,
        "temp_recommended": 0.5,
        "temp_note": "Balance calidad/costo. Default del módulo AI",
    },
    {
        "id": "claude-opus-4-8",
        "label": "Claude Opus 4.8",
        "family": "claude",
        "provider": "opencode_zen",
        "input_cost": 5.00,
        "output_cost": 25.00,
        "context_window": 200000,
        "temp_recommended": 0.5,
        "temp_note": "Máxima calidad de razonamiento. El más caro — usar para lecturas profundas",
    },
    {
        "id": "gpt-5.6-sol",
        "label": "GPT 5.6 Sol",
        "family": "gpt",
        "provider": "opencode_zen",
        "input_cost": 2.00,
        "output_cost": 12.00,
        "context_window": 400000,
        "temp_recommended": 0.5,
        "temp_note": "Frontera GPT 5.6. Buen análisis, ventana de 400K",
    },
    {
        "id": "gpt-5.6-terra",
        "label": "GPT 5.6 Terra",
        "family": "gpt",
        "provider": "opencode_zen",
        "input_cost": 2.00,
        "output_cost": 12.00,
        "context_window": 400000,
        "temp_recommended": 0.5,
        "temp_note": "Variante GPT 5.6. Alternativa a Sol para contraste de lectura",
    },
    {
        "id": "gemini-3.1-pro",
        "label": "Gemini 3.1 Pro",
        "family": "gemini",
        "provider": "opencode_zen",
        "input_cost": 2.00,
        "output_cost": 12.00,
        "context_window": 1000000,
        "temp_recommended": 0.5,
        "temp_note": "Ventana de 1M tokens. Útil si el snapshot es muy grande",
    },
    {
        "id": "gemini-3.5-flash",
        "label": "Gemini 3.5 Flash",
        "family": "gemini",
        "provider": "opencode_zen",
        "input_cost": 0.50,
        "output_cost": 3.00,
        "context_window": 1000000,
        "temp_recommended": 0.6,
        "temp_note": "Rápido y económico, ventana de 1M. Bueno para contexto rápido",
    },
    {
        "id": "deepseek-v4-pro",
        "label": "DeepSeek V4 Pro",
        "family": "oss",
        "provider": "opencode_zen",
        "input_cost": 0.50,
        "output_cost": 2.00,
        "context_window": 131072,
        "temp_recommended": 0.6,
        "temp_note": "Económico y capaz. Bueno para contexto rápido",
    },
    {
        "id": "glm-5.2",
        "label": "GLM 5.2",
        "family": "oss",
        "provider": "opencode_zen",
        "input_cost": 1.50,
        "output_cost": 4.50,
        "context_window": 128000,
        "temp_recommended": 0.6,
        "temp_note": "Alternativa OSS de costo medio",
    },
]

# Índice rápido por model_id
_MODEL_INDEX: dict[str, dict] = {m["id"]: m for m in AI_ANALYSIS_MODELS}


def get_model_config(model_id: str) -> dict[str, Any] | None:
    """Retorna la configuración del modelo o None si no está en el catálogo."""
    return _MODEL_INDEX.get(model_id)


def get_default_model_id() -> str:
    """Retorna el model_id default desde settings (o claude-sonnet-5 como fallback)."""
    try:
        from backend.config import settings
        m = settings.ai_analysis_default_model
        if m and m in _MODEL_INDEX:
            return m
    except Exception:
        pass
    return "claude-sonnet-5"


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
                f"Modelos disponibles: {[m['id'] for m in AI_ANALYSIS_MODELS]}"
            )

        # Temperatura: usar la provista, o la recomendada del catálogo
        effective_temp = temperature if temperature is not None else model_cfg["temp_recommended"]
        effective_temp = max(0.0, min(1.0, effective_temp))  # clamp 0-1

        # Honestidad: los modelos de razonamiento marcados supports_temperature=false
        # en el catálogo descartan `temperature` (el provider la omite del body). En
        # ese caso NO reportamos un valor que nunca se envió — se persiste None.
        supports_temp = True
        try:
            from backend.llm.catalog import get_model_info
            supports_temp = get_model_info("opencode_zen", effective_model).supports_temperature
        except Exception:
            supports_temp = True
        reported_temp = effective_temp if supports_temp else None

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
