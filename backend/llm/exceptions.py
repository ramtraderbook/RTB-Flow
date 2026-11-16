"""Jerarquia de excepciones del modulo LLM — RTB-Flow v1.0."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from backend.llm.base import LLMUsage


# ── Base ──────────────────────────────────────────────────────────────────────

class LLMError(Exception):
    """Error base del modulo LLM. Todos los errores LLM heredan de este."""


# ── Configuracion / setup ──────────────────────────────────────────────────────

class LLMConfigError(LLMError):
    """Configuracion invalida: API key ausente, proveedor desconocido, modelo
    no soportado. NO reintentable — requiere accion del usuario."""


# ── Errores de la API del proveedor ──────────────────────────────────────────

class LLMAPIError(LLMError):
    """Error generico retornado por la API del proveedor con codigo HTTP.

    Attributes:
        status_code: Codigo HTTP de la respuesta (puede ser None).
        provider: Nombre del proveedor que emitio el error.
        retry_after: Segundos sugeridos de espera (de cabecera Retry-After).
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        provider: str | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.provider = provider
        self.retry_after = retry_after


class LLMResponseError(LLMAPIError):
    """Respuesta facturada pero inutilizable; conserva uso para el presupuesto."""

    def __init__(self, message: str, *, usage: LLMUsage, reason: str, provider: str) -> None:
        super().__init__(message, provider=provider)
        self.usage = usage
        self.reason = reason


class LLMRateLimitError(LLMAPIError):
    """Rate limit alcanzado (HTTP 429). REINTENTABLE con backoff."""


class LLMTimeoutError(LLMError):
    """Timeout de conexion o de espera de respuesta. REINTENTABLE.

    Attributes:
        provider: Nombre del proveedor que originó el timeout (opcional).
    """

    def __init__(self, message: str, *, provider: str | None = None) -> None:
        super().__init__(message)
        self.provider = provider


class LLMConnectionError(LLMError):
    """Error de red o conexion al proveedor. REINTENTABLE.

    Attributes:
        provider: Nombre del proveedor que originó el error (opcional).
    """

    def __init__(self, message: str, *, provider: str | None = None) -> None:
        super().__init__(message)
        self.provider = provider


class LLMContentFilterError(LLMError):
    """Respuesta bloqueada por filtros de contenido del proveedor.
    NO reintentable — el contenido no pasara el filtro aunque se reintente."""


class LLMInvalidResponseError(LLMError):
    """Respuesta del proveedor mal formada o inesperada.
    NO reintentable — indica un cambio de contrato en la API."""


class LLMTokenLimitError(LLMError):
    """La solicitud supera el limite de tokens del contexto del modelo.
    NO reintentable — requiere acortar el prompt."""


# ── Coleccion de errores reintentables ────────────────────────────────────────

#: Tupla de tipos de error que el retry helper debe reintentar.
RETRYABLE_ERRORS: tuple[type[LLMError], ...] = (
    LLMRateLimitError,
    LLMTimeoutError,
    LLMConnectionError,
)

#: Errores que el retry helper NO debe reintentar nunca.
NON_RETRYABLE_ERRORS: tuple[type[LLMError], ...] = (
    LLMConfigError,
    LLMContentFilterError,
    LLMInvalidResponseError,
    LLMTokenLimitError,
)
