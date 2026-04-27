"""Contratos base del modulo LLM — RTB-Flow v1.0.

Define los dataclasses normalizados y el ABC que deben implementar
todos los proveedores. El modulo es completamente domain-agnostic.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


# ── Enums ─────────────────────────────────────────────────────────────────────

class LLMRole(str, Enum):
    """Roles validos para un mensaje en la conversacion."""
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"


class ResponseFormat(str, Enum):
    """Formato de salida solicitado al proveedor."""
    TEXT = "text"          # Texto libre (default)
    JSON = "json"          # JSON valido (activa json_mode del proveedor)
    YAML_STRATEGY = "yaml_strategy"  # YAML de estrategia — texto plano con prefill


# ── Dataclasses de solicitud ──────────────────────────────────────────────────

@dataclass
class LLMMessage:
    """Mensaje individual en una conversacion multi-turno."""
    role: LLMRole
    content: str


@dataclass
class LLMRequest:
    """Solicitud normalizada enviada a cualquier proveedor.

    Los proveedores consumen este contrato y lo traducen a su API nativa.

    Campos principales:
        messages: Historial de mensajes. Si se provee system_prompt, se
                  antepone automaticamente como LLMMessage(SYSTEM, ...).
        system_prompt: Atajo para el mensaje de sistema. Se usa cuando no
                       se necesita historial multi-turno.
        model: Modelo a usar. Si None, el proveedor usa su default_model.
        temperature: Creatividad (0.0 = determinista, 1.0 = creativo).
        max_tokens: Maximo de tokens de salida.
        response_format: Formato de respuesta solicitado.
        stop_sequences: Secuencias que detienen la generacion.
        timeout_seconds: Override del timeout global para esta request.
                         Si None, se usa llm_timeout_seconds de settings.
        metadata: Datos adicionales para logging/tracing. No se envian al proveedor.
    """

    # Contenido del prompt
    messages: list[LLMMessage] = field(default_factory=list)
    system_prompt: str = ""

    # Parametros de generacion
    model: str | None = None
    temperature: float = 0.7
    max_tokens: int = 4096
    response_format: ResponseFormat = ResponseFormat.TEXT
    stop_sequences: list[str] = field(default_factory=list)

    # Control de request
    timeout_seconds: float | None = None

    # Metadatos opcionales (no se envian al proveedor)
    metadata: dict[str, Any] = field(default_factory=dict)

    def get_effective_messages(self) -> list[LLMMessage]:
        """Retorna la lista completa de mensajes incluyendo system_prompt si existe."""
        if self.system_prompt and not any(m.role == LLMRole.SYSTEM for m in self.messages):
            return [LLMMessage(role=LLMRole.SYSTEM, content=self.system_prompt)] + self.messages
        return list(self.messages)

    def get_user_text(self) -> str:
        """Atajo: retorna el contenido del primer mensaje USER, o string vacio."""
        for msg in self.messages:
            if msg.role == LLMRole.USER:
                return msg.content
        return ""


# ── Dataclasses de respuesta ──────────────────────────────────────────────────

@dataclass
class LLMUsage:
    """Uso de tokens reportado por el proveedor."""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated_cost_usd: float = 0.0

    @classmethod
    def from_counts(
        cls,
        prompt: int | None,
        completion: int | None,
        estimated_cost_usd: float = 0.0,
    ) -> "LLMUsage":
        """Construye un LLMUsage desde conteos individuales (None = 0)."""
        p = prompt or 0
        c = completion or 0
        return cls(
            prompt_tokens=p,
            completion_tokens=c,
            total_tokens=p + c,
            estimated_cost_usd=estimated_cost_usd,
        )


@dataclass
class LLMResponse:
    """Respuesta normalizada de cualquier proveedor.

    Attributes:
        content: Texto de la respuesta generada.
        model: Modelo que genero la respuesta (puede diferir del solicitado).
        provider: Identificador del proveedor ('anthropic', 'openai', 'google').
        usage: Conteo de tokens usados.
        finish_reason: Razon de finalizacion normalizada del proveedor.
        latency_ms: Latencia de la llamada en milisegundos.
        raw_response: Objeto de respuesta original del proveedor (para debugging).
    """
    content: str
    model: str
    provider: str
    usage: LLMUsage = field(default_factory=LLMUsage)
    finish_reason: str | None = None
    latency_ms: float = 0.0
    raw_response: dict[str, Any] = field(default_factory=dict)
    reasoning: str = ""
    """Chain-of-thought / reasoning trace expuesto por el modelo (Claude extended
    thinking, OSS reasoning_content, OpenAI o1 reasoning). Vacío si el modelo
    no lo devolvió. NO confundir con `content`: el reasoning es el "borrador"
    interno donde el modelo explora alternativas; el content es la respuesta
    final. Lo facturamos en output_tokens igual — capturarlo cuesta cero extra."""


# ── ABC del proveedor ─────────────────────────────────────────────────────────

class LLMProvider(ABC):
    """Contrato que deben implementar todos los proveedores LLM.

    Domain-agnostic: no sabe nada de trading.
    Solo traduce LLMRequest → LLMResponse.
    """

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Identificador lowercase del proveedor ('anthropic', 'openai', 'google')."""

    @property
    @abstractmethod
    def default_model(self) -> str:
        """Modelo por defecto del proveedor."""

    @abstractmethod
    async def generate(self, request: LLMRequest) -> LLMResponse:
        """Ejecuta la solicitud y retorna la respuesta normalizada.

        Args:
            request: Solicitud normalizada. El modelo a usar proviene de
                     request.model, o default_model si es None.

        Returns:
            LLMResponse normalizada con usage y latency_ms.

        Raises:
            LLMConfigError: API key invalida o modelo no soportado.
            LLMRateLimitError: Rate limit alcanzado (reintentable).
            LLMTimeoutError: Timeout de conexion (reintentable).
            LLMConnectionError: Error de red (reintentable).
            LLMContentFilterError: Contenido bloqueado.
            LLMInvalidResponseError: Respuesta inesperada del proveedor.
            LLMTokenLimitError: Prompt supera el limite del modelo.
            LLMAPIError: Otro error HTTP del proveedor.
        """

    @abstractmethod
    def count_tokens(self, text: str, model: str | None = None) -> int:
        """Estima el numero de tokens de un texto para el modelo dado.

        Implementacion aproximada aceptable — no tiene que ser exacta.
        Puede usar tiktoken, heuristica (chars/4), o la SDK si la expone.

        Args:
            text: Texto a tokenizar.
            model: Modelo de referencia. Si None usa default_model.

        Returns:
            Numero estimado de tokens.
        """

    @abstractmethod
    def estimate_cost(self, prompt_tokens: int, completion_tokens: int, model: str | None = None) -> float:
        """Estima el costo en USD de una llamada con los tokens dados.

        Args:
            prompt_tokens: Tokens de entrada.
            completion_tokens: Tokens de salida.
            model: Modelo de referencia. Si None usa default_model.

        Returns:
            Costo estimado en USD. 0.0 si el modelo no esta en la tabla.
        """

    @abstractmethod
    def validate_model(self, model: str) -> bool:
        """Retorna True si el modelo es soportado por este proveedor."""

    @abstractmethod
    async def health_check(self) -> dict[str, Any]:
        """Verifica conectividad con el proveedor.

        Returns:
            {'ok': bool, 'provider': str, 'model': str, 'detail': str,
             'latency_ms': float}
        """

    def list_models(self) -> list[str]:
        """Lista de modelos soportados. Puede ser sobreescrito."""
        return [self.default_model]

    # ── Helper interno de tiempo ──────────────────────────────────────────────

    @staticmethod
    def _now_ms() -> float:
        """Timestamp actual en milisegundos."""
        return time.monotonic() * 1000
