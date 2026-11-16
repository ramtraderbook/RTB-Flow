"""Proveedor OpenAI directo (Responses API) — RTB-Flow v1.0.

Llama a ``POST {base_url}/responses`` con la API key propia del usuario
(``OPENAI_API_KEY``). Solo cubre la Responses API: no hace dispatch por familia
como el gateway OpenCode Zen.

Las API keys nunca se loguean ni se incluyen en mensajes de error.
"""

from __future__ import annotations

import re
import time
from typing import Any

import httpx

from backend.llm.base import (
    LLMProvider, LLMRequest, LLMResponse, LLMUsage, LLMRole, ResponseFormat,
)
from backend.llm.catalog import get_model_info, get_provider_info
from backend.llm.cost_tracker import cost_tracker
from backend.llm.exceptions import (
    LLMAPIError, LLMConfigError, LLMConnectionError, LLMInvalidResponseError,
    LLMRateLimitError, LLMTimeoutError, LLMResponseError,
)
from backend.llm.retry import retry_llm
from backend.utils.logger import get_logger

logger = get_logger(__name__)

_PROVIDER = "openai"
_CHARS_PER_TOKEN = 4
_REDACTED = "[REDACTED]"
_BEARER_RE = re.compile(r"(?i)(bearer)\s+\S+")


class OpenAIProvider(LLMProvider):
    """Proveedor OpenAI directo sobre la Responses API."""

    provider_name = _PROVIDER

    def __init__(
        self,
        api_key: str,
        base_url: str | None = None,
        timeout: int = 120,
        default_model: str | None = None,
        **kwargs: Any,
    ) -> None:
        if not api_key:
            raise LLMConfigError(
                "OPENAI_API_KEY no configurada. "
                "Agrega OPENAI_API_KEY=sk-... al archivo .env"
            )
        # Una key pegada con espacios/saltos rompe el header HTTP y la libreria
        # de transporte cita el valor ilegal en su error: se rechaza antes.
        if any(ch.isspace() or not ch.isprintable() for ch in api_key):
            raise LLMConfigError(
                "OPENAI_API_KEY tiene espacios o caracteres de control. "
                "Revisa el valor en el archivo .env"
            )
        self._api_key = api_key
        info = get_provider_info(_PROVIDER)
        self._catalog_info = info
        self.base_url = (base_url or info.base_url).rstrip("/")
        self._default_model = default_model or info.default_model
        self._available_models = [m for m, mi in info.models.items() if not mi.deprecated]
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(float(timeout)),
            headers={
                "Content-Type": "application/json",
                "User-Agent": "RTB-Flow-LLM-Generator/1.0",
                "Authorization": f"Bearer {api_key}",
            },
        )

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
        """Costo en USD con los precios de la seccion ``openai`` del catalogo.

        No usa ``calculate_cost`` global: ese helper toma el primer provider que
        declare el model_id, y varios IDs de OpenAI tambien existen bajo Zen.
        """
        info = get_model_info(_PROVIDER, model or self._default_model)
        return (
            prompt_tokens * info.input_price_per_1m
            + completion_tokens * info.output_price_per_1m
        ) / 1_000_000

    @retry_llm(caller=_PROVIDER)
    async def generate(self, request: LLMRequest) -> LLMResponse:
        """Ejecuta la solicitud contra ``/responses`` y normaliza la respuesta."""
        model_id = request.model or self._default_model
        # Modelo fuera del catalogo -> LLMConfigError antes de gastar un request.
        model_info = get_model_info(_PROVIDER, model_id)
        body = self._build_body(request, model_id, model_info.supports_temperature)
        endpoint = f"{self.base_url}/responses"

        t0 = time.perf_counter()
        try:
            resp = await self._client.post(endpoint, json=body)
        except httpx.TimeoutException as exc:
            raise LLMTimeoutError(f"openai: timeout en {endpoint}", provider=_PROVIDER) from exc
        except httpx.RequestError as exc:
            # Red, proxy o protocolo (ConnectError, ReadError, RemoteProtocolError...).
            # Solo el tipo: el texto de la excepcion no es un limite de confidencialidad.
            raise LLMConnectionError(
                f"openai: error de conexion ({type(exc).__name__})", provider=_PROVIDER
            ) from exc
        latency_ms = int((time.perf_counter() - t0) * 1000)

        self._raise_for_status(resp)
        try:
            data = self._redact_json(resp.json())
        except Exception as exc:
            raise LLMInvalidResponseError(
                f"openai: respuesta no-JSON desde {endpoint} ({type(exc).__name__})"
            ) from exc
        if not isinstance(data, dict):
            raise LLMInvalidResponseError("openai: respuesta JSON inesperada (no es un objeto)")

        usage_raw = data.get("usage") or {}
        prompt_tokens = int(usage_raw.get("input_tokens", 0) or 0)
        completion_tokens = int(usage_raw.get("output_tokens", 0) or 0)
        usage = LLMUsage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
            estimated_cost_usd=self.estimate_cost(prompt_tokens, completion_tokens, model_id),
        )
        cost_tracker.record(
            usage,
            model_id,
            provider=self.provider_name,
            caller=str(request.metadata.get("caller", "llm")),
            latency_ms=latency_ms,
        )
        logger.info(
            "LLM request provider=%s model=%s input_tokens=%d output_tokens=%d latency_ms=%d cost_usd=%.6f",
            self.provider_name, model_id, prompt_tokens, completion_tokens,
            latency_ms, usage.estimated_cost_usd,
        )
        # El costo existe aunque la respuesta no pueda usarse como estrategia.
        if data.get("status") == "incomplete":
            details = data.get("incomplete_details") or {}
            reason = details.get("reason") if isinstance(details, dict) else None
            raise LLMResponseError(
                f"openai: respuesta incompleta (status=incomplete, reason={reason}); "
                "max_tokens incluye razonamiento, subi el limite si se agoto.",
                usage=usage, reason="incomplete", provider=_PROVIDER,
            )
        if any(
            isinstance(block, dict) and block.get("type") == "refusal"
            for item in data.get("output") or [] if isinstance(item, dict)
            for block in item.get("content") or []
        ):
            raise LLMResponseError(
                "openai: respuesta rechazada por el proveedor (refusal).",
                usage=usage, reason="refusal", provider=_PROVIDER,
            )
        try:
            content = self._extract_text(data)
        except LLMInvalidResponseError as exc:
            raise LLMResponseError(
                str(exc), usage=usage, reason="empty_output", provider=_PROVIDER,
            ) from exc
        return LLMResponse(
            content=content,
            model=model_id,
            provider=self.provider_name,
            usage=usage,
            raw_response=data,
            finish_reason=str(data.get("status") or "completed"),
            latency_ms=float(latency_ms),
        )

    # ── Request ───────────────────────────────────────────────────────────────

    def _build_body(self, req: LLMRequest, model: str, supports_temperature: bool) -> dict[str, Any]:
        """Body de la Responses API.

        ``max_output_tokens`` incluye los tokens de razonamiento del modelo. La
        Responses API no acepta ``stop``: se rechaza en vez de ignorarlo, para
        no devolver texto mas alla del corte que pidio el caller.
        """
        if req.stop_sequences:
            raise LLMConfigError(
                "openai: stop_sequences no esta soportado por la Responses API; "
                "quitalo de la solicitud o usa otro provider"
            )
        messages: list[dict[str, str]] = []
        if req.system_prompt:
            messages.append({"role": "system", "content": req.system_prompt})
        for message in req.messages:
            if message.role == LLMRole.SYSTEM:
                if not req.system_prompt:
                    messages.append({"role": "system", "content": message.content})
            else:
                messages.append({"role": message.role.value, "content": message.content})

        body: dict[str, Any] = {
            "model": model,
            "input": messages,
            "max_output_tokens": req.max_tokens,
        }
        if supports_temperature:
            body["temperature"] = req.temperature
        else:
            logger.warning("openai: temperature no soportada por %s; se omite.", model)
        if req.response_format == ResponseFormat.JSON:
            body["text"] = {"format": {"type": "json_object"}}
        return body

    # ── Response ──────────────────────────────────────────────────────────────

    @staticmethod
    def _extract_text(data: dict[str, Any]) -> str:
        """Concatena los ``output_text`` de todos los items ``message``.

        Los modelos de razonamiento emiten un item ``reasoning`` antes del
        mensaje, asi que no alcanza con mirar ``output[0]``. Sin texto (por
        ejemplo ``status=incomplete`` porque el razonamiento consumio
        ``max_output_tokens``) se levanta error en vez de devolver vacio.
        """
        parts: list[str] = []
        for item in data.get("output") or []:
            if not isinstance(item, dict) or item.get("type") != "message":
                continue
            for block in item.get("content") or []:
                if isinstance(block, dict) and block.get("type") == "output_text":
                    parts.append(str(block.get("text") or ""))
        content = "".join(parts)
        if content:
            return content
        details = data.get("incomplete_details")
        reason = details.get("reason") if isinstance(details, dict) else None
        raise LLMInvalidResponseError(
            f"openai: respuesta sin texto de salida (status={data.get('status')}, "
            f"incomplete_reason={reason}). Si el motivo es max_output_tokens, "
            "subi max_tokens: el limite incluye los tokens de razonamiento."
        )

    # ── Errores ───────────────────────────────────────────────────────────────

    def _redact(self, text: Any) -> str:
        """Quita la API key y cualquier ``Bearer <token>`` de texto ajeno.

        Un proxy o el propio upstream pueden devolver la credencial en el cuerpo
        del error; ese texto termina en excepciones, logs y la DB del Generator.
        """
        cleaned = _BEARER_RE.sub(rf"\1 {_REDACTED}", str(text))
        return cleaned.replace(self._api_key, _REDACTED)

    def _redact_json(self, value: Any) -> Any:
        """Aplica ``_redact`` a todos los strings de una respuesta JSON."""
        if isinstance(value, str):
            return self._redact(value)
        if isinstance(value, list):
            return [self._redact_json(item) for item in value]
        if isinstance(value, dict):
            return {key: self._redact_json(item) for key, item in value.items()}
        return value

    def _raise_for_status(self, resp: httpx.Response) -> None:
        if resp.status_code < 400:
            return
        code: str | None = None
        try:
            err = resp.json().get("error", {})
            if isinstance(err, dict):
                msg = err.get("message")
                code = err.get("code") or err.get("type")
            else:
                msg = str(err)
        except Exception:
            msg = resp.text[:500]
        msg = self._redact(msg)

        status = resp.status_code
        if status in (401, 403):
            raise LLMConfigError(
                f"openai: API key invalida o sin permisos (HTTP {status}). {msg}"
            )
        if status == 429:
            # OpenAI usa 429 tanto para rate limit (reintentable) como para
            # cuenta sin saldo/cuota, que no se arregla reintentando.
            if code == "insufficient_quota":
                raise LLMAPIError(
                    f"openai: sin saldo o cuota (HTTP 429). {msg}",
                    status_code=429,
                    provider=_PROVIDER,
                )
            retry_after = resp.headers.get("Retry-After")
            raise LLMRateLimitError(
                f"openai: rate limit alcanzado. {msg}",
                retry_after=int(retry_after) if retry_after and retry_after.isdigit() else None,
                provider=_PROVIDER,
                status_code=429,
            )
        if status >= 500:
            raise LLMAPIError(
                f"openai: error de servidor {status}. {msg}",
                status_code=status,
                provider=_PROVIDER,
            )
        raise LLMAPIError(f"openai: HTTP {status}. {msg}", status_code=status, provider=_PROVIDER)

    # ── LLMProvider interface ─────────────────────────────────────────────────

    async def health_check(self) -> dict[str, Any]:
        """Valida credenciales con ``GET /models`` (no genera ni factura tokens)."""
        t0 = time.perf_counter()
        try:
            resp = await self._client.get(f"{self.base_url}/models")
            ok = resp.status_code == 200
            detail = "OK" if ok else f"HTTP {resp.status_code}"
        except Exception as exc:
            ok, detail = False, type(exc).__name__
        return {
            "ok": ok,
            "provider": self.provider_name,
            "model": self._default_model,
            "detail": detail,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

    async def close(self) -> None:
        """Cierra el cliente httpx. Llamar al shutdown del backend."""
        await self._client.aclose()
