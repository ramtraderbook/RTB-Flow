"""
OpenCode Zen provider — RTB-Flow v1.0.

AI gateway con 4 endpoints distintos segun la familia del modelo:

  GPT models    -> POST /responses          (OpenAI Responses API format)
  Claude models -> POST /messages           (Anthropic format)
  Gemini models -> POST /models/{id}        (Google format)
  OSS models    -> POST /chat/completions   (OpenAI-compatible format)

Auth: Bearer <OPENCODE_ZEN_API_KEY>
Docs: https://opencode.ai/docs/es/zen
Catalog actualizado: 2026-07-17
"""

from __future__ import annotations

import time
from typing import Any

import httpx

from backend.llm.base import (
    LLMProvider, LLMRequest, LLMResponse, LLMUsage, LLMRole, ResponseFormat
)
from backend.llm.catalog import get_provider_info, get_model_info, get_endpoint_for_model
from backend.llm.cost_tracker import calculate_cost, cost_tracker
from backend.llm.exceptions import (
    LLMConfigError, LLMAPIError, LLMRateLimitError, LLMTimeoutError,
    LLMConnectionError, LLMInvalidResponseError,
)
from backend.llm.retry import retry_llm
from backend.utils.logger import get_logger

logger = get_logger(__name__)

_CHARS_PER_TOKEN = 4


class OpenCodeZenProvider(LLMProvider):
    """Proveedor OpenCode Zen — gateway que rutea a GPT, Claude, Gemini y OSS.

    El dispatch de endpoint se hace internamente segun la familia del modelo
    tal como esta definida en catalog.yaml. El caller solo pasa model_id.
    """

    provider_name = "opencode_zen"

    def __init__(
        self,
        api_key: str,
        base_url: str | None = None,
        timeout: int = 120,
        max_retries: int = 3,
        default_model: str | None = None,
        **kwargs: Any,
    ) -> None:
        if not api_key:
            raise LLMConfigError(
                "OPENCODE_ZEN_API_KEY no configurada. "
                "Agrega OPENCODE_ZEN_API_KEY=... al archivo .env"
            )
        info = get_provider_info("opencode_zen")
        self._catalog_info = info
        self.base_url = (base_url or info.base_url).rstrip("/")
        self._default_model = default_model or info.default_model
        self._max_retries = max_retries
        self._available_models = [m for m, mi in info.models.items() if not mi.deprecated]

        # OpenCode Zen tiene endpoints HETEROGÉNEOS por familia:
        #   /chat/completions (oss, gpt)  → autentica con Authorization: Bearer
        #   /messages         (claude)    → autentica con x-api-key (Anthropic-style)
        #   /generateContent  (gemini)    → autentica con Authorization: Bearer
        # Verificado empíricamente 2026-04-26: /messages con Bearer devuelve 401
        # "Missing API key", mientras que con x-api-key devuelve 200.
        # Guardamos la api_key cruda y ponemos los headers correctos por request
        # (ver _build_request_headers más abajo).
        self._api_key = api_key
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(float(timeout)),
            headers={
                "Content-Type": "application/json",
                "User-Agent": "RTB-Flow-LLM-Generator/1.0",
            },
        )

    def _build_request_headers(self, family: str) -> dict[str, str]:
        """Headers de auth correctos según la familia del modelo.

        El cliente httpx ya trae Content-Type y User-Agent en el constructor;
        acá solo agregamos los headers específicos de auth por familia.
        """
        if family == "claude":
            # Anthropic-native: x-api-key + anthropic-version (compat AWS Bedrock-style).
            return {
                "x-api-key": self._api_key,
                "anthropic-version": "2023-06-01",
            }
        if family == "gemini":
            # Google-native: x-goog-api-key. Verificado 2026-05-06:
            # Authorization: Bearer devuelve 401 "Missing API key".
            # x-goog-api-key devuelve 200.
            return {"x-goog-api-key": self._api_key}
        # oss, gpt → OpenAI-compatible style
        return {"Authorization": f"Bearer {self._api_key}"}

    @property
    def default_model(self) -> str:
        return self._default_model

    def list_models(self) -> list[str]:
        return list(self._available_models)

    def validate_model(self, model: str) -> bool:
        return model in self._catalog_info.models

    def count_tokens(self, text: str, model: str | None = None) -> int:
        """Estimacion aproximada sin tokenizer nativo: len(text) / 4."""
        return max(1, len(text) // _CHARS_PER_TOKEN)

    def estimate_cost(self, prompt_tokens: int, completion_tokens: int, model: str | None = None) -> float:
        return calculate_cost(model or self._default_model, prompt_tokens, completion_tokens)

    @retry_llm(caller="opencode_zen")
    async def generate(self, request: LLMRequest) -> LLMResponse:
        """Ejecuta la solicitud rutando al endpoint correcto segun la familia del modelo."""
        model_id = request.model or self._default_model
        model_info = get_model_info("opencode_zen", model_id)
        family = model_info.family

        # Construir endpoint con base_url local (puede diferir del catalog si hay override)
        catalog_endpoint = get_endpoint_for_model("opencode_zen", model_id)
        # Reemplazar el base_url del catalogo por el base_url de esta instancia
        catalog_base = self._catalog_info.base_url.rstrip("/")
        endpoint = self.base_url + catalog_endpoint[len(catalog_base):]

        # Algunos modelos de razonamiento (claude-sonnet-5, claude-opus-4-8,
        # gpt-5.6-*) rechazan `temperature` con HTTP 400. El catálogo lo marca
        # via supports_temperature=false y acá omitimos el campo del body.
        supports_temp = getattr(model_info, "supports_temperature", True)

        # Dispatch por familia
        if family == "gpt":
            body = self._build_openai_responses_body(request, model_id, supports_temp)
            parser = self._parse_openai_responses
        elif family == "claude":
            body = self._build_anthropic_body(request, model_id, supports_temp)
            parser = self._parse_anthropic
        elif family == "gemini":
            body = self._build_gemini_body(request, model_id, supports_temp)
            parser = self._parse_gemini
        elif family == "oss":
            body = self._build_openai_chat_body(request, model_id, supports_temp)
            parser = self._parse_openai_chat
        else:
            raise LLMConfigError(f"Familia '{family}' no soportada en opencode_zen")

        t0 = time.perf_counter()
        try:
            resp = await self._client.post(
                endpoint, json=body, headers=self._build_request_headers(family),
            )
        except httpx.TimeoutException as exc:
            raise LLMTimeoutError(
                f"opencode_zen: timeout en {endpoint}", provider="opencode_zen"
            ) from exc
        except httpx.ConnectError as exc:
            raise LLMConnectionError(
                f"opencode_zen: error de conexion: {exc}", provider="opencode_zen"
            ) from exc

        latency_ms = int((time.perf_counter() - t0) * 1000)
        self._raise_for_status(resp)

        try:
            data = resp.json()
        except Exception as exc:
            raise LLMInvalidResponseError(
                f"opencode_zen: respuesta no-JSON desde {endpoint}: {exc}"
            ) from exc

        # Los parsers ahora devuelven 4-tupla con reasoning_content opcional.
        # Compat: si el parser devuelve 3-tupla, reasoning queda "".
        _parsed = parser(data)
        if len(_parsed) == 4:
            content, usage_data, finish_reason, reasoning = _parsed
        else:
            content, usage_data, finish_reason = _parsed
            reasoning = ""

        usage = LLMUsage(
            prompt_tokens=usage_data.get("prompt_tokens", 0),
            completion_tokens=usage_data.get("completion_tokens", 0),
            total_tokens=usage_data.get("total_tokens", 0),
            estimated_cost_usd=calculate_cost(
                model_id,
                usage_data.get("prompt_tokens", 0),
                usage_data.get("completion_tokens", 0),
            ),
        )

        cost_tracker.record(
            usage,
            model_id,
            provider=self.provider_name,
            caller=str(request.metadata.get("caller", "llm")),
            latency_ms=latency_ms,
        )

        logger.info(
            "LLM request provider=%s model=%s family=%s input_tokens=%d output_tokens=%d latency_ms=%d cost_usd=%.6f",
            self.provider_name, model_id, family,
            usage.prompt_tokens, usage.completion_tokens,
            latency_ms, usage.estimated_cost_usd,
        )

        return LLMResponse(
            content=content,
            model=model_id,
            provider=self.provider_name,
            usage=usage,
            raw_response=data,
            finish_reason=finish_reason,
            latency_ms=float(latency_ms),
            reasoning=reasoning,
        )

    # ── Builders por familia ──────────────────────────────────────────────────

    def _build_openai_responses_body(self, req: LLMRequest, model: str, supports_temperature: bool = True) -> dict:
        """POST /responses — OpenAI Responses API. Usa 'input' en lugar de 'messages'."""
        messages = self._messages_to_openai_format(req)
        body: dict = {
            "model": model,
            "input": messages,
            "max_output_tokens": req.max_tokens,
        }
        if supports_temperature:
            body["temperature"] = req.temperature
        if req.response_format == ResponseFormat.JSON:
            body["response_format"] = {"type": "json_object"}
        if req.stop_sequences:
            body["stop"] = req.stop_sequences
        return body

    def _build_openai_chat_body(self, req: LLMRequest, model: str, supports_temperature: bool = True) -> dict:
        """POST /chat/completions — OpenAI Chat Completions (OSS models)."""
        messages = self._messages_to_openai_format(req)
        body: dict = {
            "model": model,
            "messages": messages,
            "max_tokens": req.max_tokens,
        }
        if supports_temperature:
            body["temperature"] = req.temperature
        if req.response_format == ResponseFormat.JSON:
            body["response_format"] = {"type": "json_object"}
        if req.stop_sequences:
            body["stop"] = req.stop_sequences
        return body

    def _build_anthropic_body(self, req: LLMRequest, model: str, supports_temperature: bool = True) -> dict:
        """POST /messages — formato Anthropic Messages API."""
        messages = []
        for m in req.messages:
            if m.role == LLMRole.SYSTEM:
                continue
            messages.append({"role": m.role.value, "content": m.content})

        # Fallback si no hay mensajes de usuario
        if not messages:
            messages = [{"role": "user", "content": req.system_prompt or "ping"}]

        body: dict = {
            "model": model,
            "messages": messages,
            "max_tokens": req.max_tokens,
        }
        if supports_temperature:
            body["temperature"] = req.temperature

        system_text = req.system_prompt
        if not system_text:
            for m in req.messages:
                if m.role == LLMRole.SYSTEM:
                    system_text = m.content
                    break
        if system_text:
            body["system"] = system_text

        if req.stop_sequences:
            body["stop_sequences"] = req.stop_sequences

        # JSON mode: prefill con "{" para forzar respuesta JSON
        if req.response_format == ResponseFormat.JSON:
            body["messages"] = messages + [{"role": "assistant", "content": "{"}]

        return body

    def _build_gemini_body(self, req: LLMRequest, model: str, supports_temperature: bool = True) -> dict:
        """POST /models/{id} — formato Google Gemini."""
        contents = []
        for m in req.messages:
            if m.role == LLMRole.SYSTEM:
                continue
            role = "user" if m.role == LLMRole.USER else "model"
            contents.append({"role": role, "parts": [{"text": m.content}]})

        if not contents:
            contents = [{"role": "user", "parts": [{"text": req.system_prompt or "ping"}]}]

        gen_config: dict = {"maxOutputTokens": req.max_tokens}
        if supports_temperature:
            gen_config["temperature"] = req.temperature
        body: dict = {
            "contents": contents,
            "generationConfig": gen_config,
        }

        system_text = req.system_prompt
        if not system_text:
            for m in req.messages:
                if m.role == LLMRole.SYSTEM:
                    system_text = m.content
                    break
        if system_text:
            body["systemInstruction"] = {"parts": [{"text": system_text}]}

        if req.response_format == ResponseFormat.JSON:
            body["generationConfig"]["responseMimeType"] = "application/json"

        if req.stop_sequences:
            body["generationConfig"]["stopSequences"] = req.stop_sequences

        return body

    def _messages_to_openai_format(self, req: LLMRequest) -> list[dict]:
        messages = []
        if req.system_prompt:
            messages.append({"role": "system", "content": req.system_prompt})
        for m in req.messages:
            if m.role == LLMRole.SYSTEM:
                # Si ya agregamos system_prompt, saltear duplicados
                if not req.system_prompt:
                    messages.append({"role": "system", "content": m.content})
            else:
                messages.append({"role": m.role.value, "content": m.content})
        return messages

    # ── Parsers por familia ───────────────────────────────────────────────────

    def _parse_openai_responses(self, data: dict) -> tuple[str, dict, str]:
        """Parse OpenAI Responses API: data.output[] con content."""
        content = ""
        output = data.get("output", [])
        if output:
            first = output[0]
            for c in first.get("content", []):
                if c.get("type") == "output_text":
                    content += c.get("text", "")

        if not content:
            # Log raw para diagnosticar estructura inesperada
            logger.warning("_parse_openai_responses: content vacío. output=%s keys=%s", output, list(data.keys()))

        usage = data.get("usage", {})
        usage_data = {
            "prompt_tokens": usage.get("input_tokens", 0),
            "completion_tokens": usage.get("output_tokens", 0),
            "total_tokens": usage.get("input_tokens", 0) + usage.get("output_tokens", 0),
        }
        finish_reason = output[0].get("status", "stop") if output else "stop"
        return content, usage_data, finish_reason

    def _parse_openai_chat(self, data: dict) -> tuple[str, dict, str, str]:
        """Parse OpenAI Chat Completions format.

        Modelos OSS de OpenCode Zen (minimax, qwen, glm, deepseek-r1) devuelven
        reasoning_content junto al content — el "borrador" interno donde el
        modelo razona antes de emitir la respuesta. Lo capturamos para
        observabilidad y para inyectarlo como contexto en la próxima iteración.
        """
        choice = data.get("choices", [{}])[0]
        message = choice.get("message", {}) or {}
        content = message.get("content", "") or ""
        reasoning = message.get("reasoning_content", "") or ""
        finish_reason = choice.get("finish_reason", "stop") or "stop"
        usage = data.get("usage", {})
        usage_data = {
            "prompt_tokens": usage.get("prompt_tokens", 0),
            "completion_tokens": usage.get("completion_tokens", 0),
            "total_tokens": usage.get("total_tokens", 0),
        }
        return content, usage_data, finish_reason, reasoning

    def _parse_anthropic(self, data: dict) -> tuple[str, dict, str, str]:
        """Parse Anthropic Messages format.

        Claude con extended thinking devuelve bloques de tipo 'thinking' antes
        del bloque 'text'. Capturamos thinking → reasoning, text → content.
        """
        content = ""
        reasoning_parts: list[str] = []
        for block in data.get("content", []):
            btype = block.get("type")
            if btype == "text":
                content += block.get("text", "")
            elif btype == "thinking":
                # Claude extended thinking: el campo es 'thinking' (texto plano)
                reasoning_parts.append(block.get("thinking", ""))
        reasoning = "\n".join(p for p in reasoning_parts if p)
        usage = data.get("usage", {})
        usage_data = {
            "prompt_tokens": usage.get("input_tokens", 0),
            "completion_tokens": usage.get("output_tokens", 0),
            "total_tokens": usage.get("input_tokens", 0) + usage.get("output_tokens", 0),
        }
        finish_reason = data.get("stop_reason", "stop") or "stop"
        return content, usage_data, finish_reason, reasoning

    def _parse_gemini(self, data: dict) -> tuple[str, dict, str]:
        """Parse Google Gemini format."""
        content = ""
        candidates = data.get("candidates", [])
        if candidates:
            parts = candidates[0].get("content", {}).get("parts", [])
            for p in parts:
                content += p.get("text", "")
        usage = data.get("usageMetadata", {})
        usage_data = {
            "prompt_tokens": usage.get("promptTokenCount", 0),
            "completion_tokens": usage.get("candidatesTokenCount", 0),
            "total_tokens": usage.get("totalTokenCount", 0),
        }
        finish_reason = candidates[0].get("finishReason", "stop") if candidates else "stop"
        return content, usage_data, finish_reason

    # ── Error handling ────────────────────────────────────────────────────────

    def _raise_for_status(self, resp: httpx.Response) -> None:
        if resp.status_code < 400:
            return
        try:
            body = resp.json()
            err = body.get("error", {})
            msg = err.get("message") if isinstance(err, dict) else str(body)
        except Exception:
            msg = resp.text[:500]

        if resp.status_code == 401:
            # Zen devuelve 401 tanto para key inválida como para "Model is disabled"
            # (modelo apagado en la cuenta, key OK). Diagnóstico honesto según el body.
            if msg and "disabled" in msg.lower():
                raise LLMConfigError(
                    f"opencode_zen: modelo deshabilitado en OpenCode Zen "
                    f"(habilitalo en el dashboard o elegí otro modelo). {msg}"
                )
            raise LLMConfigError(f"opencode_zen: API key invalida. {msg}")
        if resp.status_code == 429:
            retry_after = resp.headers.get("Retry-After")
            retry_after_s = int(retry_after) if retry_after and retry_after.isdigit() else None
            raise LLMRateLimitError(
                f"opencode_zen: rate limit alcanzado. {msg}",
                retry_after=retry_after_s,
                provider="opencode_zen",
                status_code=429,
            )
        if resp.status_code >= 500:
            raise LLMAPIError(
                f"opencode_zen: error de servidor {resp.status_code}. {msg}",
                status_code=resp.status_code,
                provider="opencode_zen",
            )
        raise LLMAPIError(
            f"opencode_zen: HTTP {resp.status_code}. {msg}",
            status_code=resp.status_code,
            provider="opencode_zen",
        )

    # ── LLMProvider interface ─────────────────────────────────────────────────

    async def health_check(self) -> dict[str, Any]:
        """Verifica conectividad llamando al endpoint de listado de modelos."""
        t0 = self._now_ms()
        try:
            resp = await self._client.get(f"{self.base_url}/models")
            latency = self._now_ms() - t0
            ok = resp.status_code == 200
            return {
                "ok": ok,
                "provider": self.provider_name,
                "model": self._default_model,
                "detail": "OK" if ok else f"HTTP {resp.status_code}",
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

    async def close(self) -> None:
        """Cierra el cliente httpx. Llamar al shutdown del backend."""
        await self._client.aclose()
