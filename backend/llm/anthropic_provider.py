"""Proveedor Anthropic — RTB-Flow v1.0."""

from __future__ import annotations

import time
from typing import Any

from backend.llm.base import LLMProvider, LLMRequest, LLMResponse, LLMUsage, ResponseFormat
from backend.llm.catalog import get_provider_info, get_model_info
from backend.llm.cost_tracker import calculate_cost, cost_tracker
from backend.llm.exceptions import (
    LLMAPIError,
    LLMConfigError,
    LLMConnectionError,
    LLMContentFilterError,
    LLMResponseError,
    LLMRateLimitError,
    LLMTimeoutError,
    LLMTokenLimitError,
)
from backend.llm.retry import retry_llm
from backend.utils.logger import get_logger

logger = get_logger(__name__)

# Aproximacion: 1 token ~ 4 caracteres para Claude
_CHARS_PER_TOKEN = 4

_JSON_ONLY_INSTRUCTION = (
    "Respond with a single valid JSON object only: no prose, no explanations, no code fences."
)

# Modelos Anthropic que NO soportan assistant prefill.
# Error: "This model does not support assistant message prefill.
# The conversation must end with a user message."
# Cuando un modelo está en esta lista, YAML_STRATEGY omite el mensaje prefill
# y en su lugar añade una instrucción en el último mensaje de usuario.
_MODELS_NO_PREFILL: frozenset[str] = frozenset(
    [
        "claude-sonnet-4-6",
        # Full designer prompts have returned empty output with Haiku 4.5 prefill;
        # short prefill requests work, so this is a targeted mitigation.
        "claude-haiku-4-5",
        # Claude 5 family (added 2026-11-12, not yet called live): ending on a
        # user message is valid for every model, so no-prefill is the safe side.
        "claude-sonnet-5-5",
        "claude-opus-5-5",
        "claude-fable-5-2",
        "claude-haiku-5-5",
    ]
)


class AnthropicProvider(LLMProvider):
    """Proveedor LLM usando AsyncAnthropic (lazy import).

    Soporta:
    - Texto libre (ResponseFormat.TEXT)
    - JSON por instrucción de sistema (ResponseFormat.JSON)
    - YAML prefill para ResponseFormat.YAML_STRATEGY
    - Timeout por request desde request.timeout_seconds

    Los modelos disponibles y pricing se leen de catalog.yaml.
    """

    def __init__(self, api_key: str, default_model: str | None = None) -> None:
        """
        Args:
            api_key: ANTHROPIC_API_KEY. Nunca se loguea.
            default_model: Modelo por defecto. Si None, usa el del catalogo.
        """
        if not api_key:
            raise LLMConfigError(
                "ANTHROPIC_API_KEY no configurada. "
                "Agrega ANTHROPIC_API_KEY=sk-ant-... al archivo .env"
            )
        self._api_key = api_key
        self._catalog_info = get_provider_info("anthropic")
        self._default_model = default_model or self._catalog_info.default_model
        self._client: Any = None  # lazy init

    @property
    def provider_name(self) -> str:
        return "anthropic"

    @property
    def default_model(self) -> str:
        return self._default_model

    def list_models(self) -> list[str]:
        return [m for m, info in self._catalog_info.models.items() if not info.deprecated]

    def validate_model(self, model: str) -> bool:
        return model in self._catalog_info.models

    def count_tokens(self, text: str, model: str | None = None) -> int:
        """Estimacion aproximada: len(text) / 4 caracteres por token."""
        return max(1, len(text) // _CHARS_PER_TOKEN)

    def estimate_cost(self, prompt_tokens: int, completion_tokens: int, model: str | None = None) -> float:
        return calculate_cost(model or self._default_model, prompt_tokens, completion_tokens)

    def _get_client(self) -> Any:
        """Lazy init del cliente AsyncAnthropic."""
        if self._client is None:
            try:
                import anthropic
                # retry_llm owns retries: SDK-internal ones would hide timeouts from its observer.
                self._client = anthropic.AsyncAnthropic(api_key=self._api_key, max_retries=0)
            except ImportError as exc:
                raise LLMConfigError(
                    "Libreria 'anthropic' no instalada. "
                    "Ejecuta: pip install anthropic>=0.40.0"
                ) from exc
        return self._client

    def _build_api_kwargs(
        self, request: LLMRequest, target_model: str
    ) -> dict[str, Any]:
        """Construye el dict de kwargs para client.messages.create()."""
        messages = request.get_effective_messages()

        # Extraer system y messages de usuario
        system_text: str | None = None
        chat_messages: list[dict[str, str]] = []
        for msg in messages:
            from backend.llm.base import LLMRole
            if msg.role == LLMRole.SYSTEM:
                system_text = msg.content
            else:
                chat_messages.append({"role": msg.role.value, "content": msg.content})

        if not chat_messages:
            # Fallback: crear mensaje de usuario desde system_prompt o vacio
            chat_messages = [{"role": "user", "content": request.system_prompt or "ping"}]

        kwargs: dict[str, Any] = {
            "model": target_model,
            "max_tokens": request.max_tokens,
            "messages": chat_messages,
        }
        # Claude 5.5 rejects `temperature` ("deprecated for this model"): the catalog decides.
        model_info = self._catalog_info.models.get(target_model)
        if model_info is None or model_info.supports_temperature:
            kwargs["temperature"] = request.temperature
        else:
            logger.debug("anthropic: temperature no soportada por %s; se omite.", target_model)

        if system_text:
            kwargs["system"] = system_text

        # Stop sequences
        if request.stop_sequences:
            kwargs["stop_sequences"] = request.stop_sequences

        # JSON mode: the Messages API has no JSON switch (and messages.create() rejects a
        # `betas` kwarg), so ask for a bare JSON object; callers extract the object.
        if request.response_format == ResponseFormat.JSON:
            kwargs["system"] = (kwargs.get("system", "").rstrip() + "\n\n" + _JSON_ONLY_INSTRUCTION).lstrip()

        # YAML prefill: fuerza que la respuesta comience con "---".
        # NOTA: claude-sonnet-4-6 y otros modelos recientes rechazan el prefill
        # con HTTP 400 "This model does not support assistant message prefill."
        # Para esos modelos, inyectamos la instrucción directamente en el último
        # mensaje de usuario en lugar de usar un mensaje de asistente prefill.
        if request.response_format == ResponseFormat.YAML_STRATEGY:
            if target_model in _MODELS_NO_PREFILL:
                # Sin prefill: añadir la instrucción al último mensaje de usuario.
                if chat_messages and chat_messages[-1]["role"] == "user":
                    last_user = chat_messages[-1]["content"]
                    if not last_user.rstrip().endswith("---"):
                        chat_messages = list(chat_messages)
                        chat_messages[-1] = {
                            "role": "user",
                            "content": last_user.rstrip() + "\n\nBegin your response with '---' (YAML document start).",
                        }
                kwargs["messages"] = chat_messages
            else:
                # Prefill clásico: añadir mensaje de asistente con "---".
                # Anthropic rechaza trailing whitespace, usamos "---" sin \n.
                kwargs["messages"] = chat_messages + [
                    {"role": "assistant", "content": "---"}
                ]

        # Timeout por request (la SDK acepta timeout como parametro directo)
        timeout = request.timeout_seconds
        if timeout and timeout > 0:
            kwargs["timeout"] = timeout

        return kwargs

    @retry_llm(caller="anthropic")
    async def generate(self, request: LLMRequest) -> LLMResponse:
        """Ejecuta la solicitud contra la API de Anthropic."""
        import anthropic

        target_model = request.model or self._default_model
        client = self._get_client()
        kwargs = self._build_api_kwargs(request, target_model)

        t0 = self._now_ms()
        try:
            response = await client.messages.create(**kwargs)
        except anthropic.AuthenticationError as exc:
            raise LLMConfigError("API key de Anthropic invalida.") from exc
        except anthropic.PermissionDeniedError as exc:
            raise LLMConfigError(f"Acceso denegado por Anthropic: {exc}") from exc
        except anthropic.RateLimitError as exc:
            raise LLMRateLimitError(
                "Rate limit de Anthropic alcanzado. Espera unos minutos.",
                provider="anthropic",
            ) from exc
        except anthropic.APITimeoutError as exc:
            raise LLMTimeoutError("Timeout en la conexion con Anthropic.") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMConnectionError(
                "Error de conexion con Anthropic. Verifica la red."
            ) from exc
        except anthropic.BadRequestError as exc:
            msg = str(exc).lower()
            if "token" in msg and ("limit" in msg or "exceed" in msg):
                raise LLMTokenLimitError(
                    f"Prompt supera el limite de tokens del modelo {target_model}."
                ) from exc
            raise LLMAPIError(
                f"Solicitud invalida a Anthropic: {exc}",
                status_code=400,
                provider="anthropic",
            ) from exc
        except anthropic.APIStatusError as exc:
            raise LLMAPIError(
                f"Error de API Anthropic (HTTP {exc.status_code}): {exc.message}",
                status_code=exc.status_code,
                provider="anthropic",
            ) from exc
        except Exception as exc:
            logger.error("[anthropic] Error inesperado: %s", exc)
            raise LLMAPIError(f"Error inesperado con Anthropic: {exc}", provider="anthropic") from exc

        latency = self._now_ms() - t0

        finish_reason = response.stop_reason
        if finish_reason == "max_tokens":
            logger.warning(
                "[anthropic] Respuesta truncada por max_tokens=%d model=%s",
                request.max_tokens, target_model,
            )

        usage = LLMUsage.from_counts(
            prompt=response.usage.input_tokens if response.usage else None,
            completion=response.usage.output_tokens if response.usage else None,
            estimated_cost_usd=self.estimate_cost(
                response.usage.input_tokens if response.usage else 0,
                response.usage.output_tokens if response.usage else 0,
                response.model or target_model,
            ),
        )

        cost_tracker.record(
            usage,
            response.model or target_model,
            provider=self.provider_name,
            caller=str(request.metadata.get("caller", "llm")),
            latency_ms=latency,
        )

        # Claude 5.5 can return thinking blocks before the answer: keep only text blocks.
        text_parts = [
            block.text for block in (response.content or [])
            if getattr(block, "type", "text") == "text" and getattr(block, "text", None) is not None
        ]
        if not text_parts:
            raise LLMResponseError(
                f"Anthropic retorno una respuesta sin bloques de texto (stop_reason={finish_reason}).",
                usage=usage,
                reason="incomplete" if finish_reason == "max_tokens" else "empty_output",
                provider=self.provider_name,
            )
        content = "".join(text_parts)

        logger.info(
            "LLM request provider=%s model=%s input_tokens=%d output_tokens=%d latency_ms=%.1f cost_usd=%.6f",
            self.provider_name,
            response.model or target_model,
            usage.prompt_tokens,
            usage.completion_tokens,
            latency,
            usage.estimated_cost_usd,
        )

        return LLMResponse(
            content=content,
            model=response.model or target_model,
            provider=self.provider_name,
            usage=usage,
            finish_reason=finish_reason,
            latency_ms=latency,
            raw_response={
                "stop_reason": finish_reason,
                "model": response.model,
                "usage": {"input": usage.prompt_tokens, "output": usage.completion_tokens},
            },
        )

    async def health_check(self) -> dict[str, Any]:
        """Verifica conectividad enviando un mensaje minimo."""
        t0 = self._now_ms()
        try:
            client = self._get_client()
            await client.messages.create(
                model=self._default_model,
                max_tokens=10,
                messages=[{"role": "user", "content": "ping"}],
            )
            latency = self._now_ms() - t0
            return {
                "ok": True,
                "provider": self.provider_name,
                "model": self._default_model,
                "detail": "OK",
                "latency_ms": round(latency, 1),
            }
        except Exception as exc:
            return {
                "ok": False,
                "provider": self.provider_name,
                "model": self._default_model,
                "detail": str(exc),
                "latency_ms": round(self._now_ms() - t0, 1),
            }
