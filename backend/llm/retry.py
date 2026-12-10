"""Helper de reintentos con backoff exponencial + jitter — RTB-Flow v1.0."""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import TypeVar

import httpx

from backend.llm.exceptions import NON_RETRYABLE_ERRORS, RETRYABLE_ERRORS, LLMAPIError, LLMError, LLMTimeoutError, LLMRateLimitError, LLMConfigError
from backend.llm.budget_guard import BudgetGuard
from backend.utils.logger import get_logger

logger = get_logger(__name__)

T = TypeVar("T")

# Opt-in observer for the current call chain; never changes retry behavior.
retry_timeout_observer: ContextVar[Callable[[], None] | None] = ContextVar("retry_timeout_observer", default=None)
# The owner of run accounting may charge an unpriced failed attempt immediately.
budget_unpriced_attempt_observer: ContextVar[Callable[[float, BaseException], None] | None] = ContextVar(
    "budget_unpriced_attempt_observer", default=None,
)
budget_billed_retry_observer: ContextVar[Callable[[object], None] | None] = ContextVar(
    "budget_billed_retry_observer", default=None,
)
# Durable per-attempt settlement hook, awaited before control returns to the caller.
budget_settlement_observer: ContextVar[Callable[[float, object | None], Awaitable[None]] | None] = ContextVar(
    "budget_settlement_observer", default=None,
)
# Run-local guard and pricing callback; inherited by child asyncio tasks.
current_budget_guard: ContextVar[tuple[BudgetGuard, Callable[..., float]] | None] = ContextVar(
    "current_budget_guard", default=None,
)


def _clearly_unbilled(exc: BaseException) -> bool:
    if isinstance(exc, (LLMConfigError, LLMRateLimitError)):
        return True
    if isinstance(exc, LLMAPIError) and exc.status_code in (401, 402, 403, 429):
        return True
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, (httpx.ConnectError, httpx.PoolTimeout)):
            return True
        exc = exc.__cause__
    return False


def _is_retryable_api_error(exc: LLMAPIError) -> bool:
    """Indica si un error HTTP genérico del proveedor es transitorio."""
    status_code = getattr(exc, "status_code", None)
    return isinstance(status_code, int) and status_code >= 500


async def with_retry(
    fn: Callable[[], Awaitable[T]],
    *,
    max_retries: int = 3,
    base_delay: float = 1.0,
    backoff_multiplier: float = 2.0,
    max_delay: float = 60.0,
    jitter: bool = True,
    caller: str = "llm",
    guard: BudgetGuard | None = None,
    worst_case: Callable[[], float] | None = None,
) -> T:
    """Ejecuta fn con backoff exponencial + jitter para errores transitorios.

    Estrategia:
    - Reintenta solo errores en RETRYABLE_ERRORS (RateLimit, Timeout, Connection).
    - Falla inmediatamente para NON_RETRYABLE_ERRORS (Config, ContentFilter,
      InvalidResponse, TokenLimit).
    - Para LLMRateLimitError con retry_after, respeta ese valor como delay minimo.
    - Jitter aleatorio del 20% para evitar thundering herd.
    - Errores no-LLM se propagan inmediatamente sin reintentar.

    Args:
        fn: Coroutine factory sin argumentos que sera invocada en cada intento.
        max_retries: Numero total de intentos (1 = sin reintentos).
        base_delay: Delay base en segundos para el primer reintento.
        backoff_multiplier: Factor multiplicador del backoff exponencial (default 2.0).
        max_delay: Techo del delay entre reintentos (segundos).
        jitter: Si True, agrega jitter +-20% al delay calculado.
        caller: Identificador del llamador para logs.

    Returns:
        Resultado de fn en el primer intento exitoso.

    Raises:
        El ultimo error reintentable si se agotaron los intentos.
        El error inmediato si no es reintentable.
    """
    if (guard is None) != (worst_case is None):
        raise ValueError('guard and worst_case must be provided together')
    last_exc: LLMError | None = None

    for attempt in range(1, max_retries + 1):
        estimate = worst_case() if guard is not None and worst_case is not None else None
        reservation = guard.reserve(estimate) if guard is not None else None
        try:
            try:
                try:
                    response = await fn()
                except Exception as exc:
                    if guard is not None:
                        observer = budget_unpriced_attempt_observer.get()
                        usage = getattr(exc, 'usage', None)
                        clearly_unbilled = _clearly_unbilled(exc)
                        amount = usage.estimated_cost_usd if usage is not None else (0 if clearly_unbilled else estimate)
                        if observer is not None and usage is None and not clearly_unbilled:
                            observer(estimate, exc)
                        settled = budget_settlement_observer.get()
                        if settled is not None and amount:
                            await settled(amount, usage)
                    raise
                else:
                    if guard is not None:
                        usage = getattr(response, 'usage', None)
                        settled = budget_settlement_observer.get()
                        if settled is not None and usage is not None:
                            await settled(usage.estimated_cost_usd, usage)
                    return response
            finally:
                if guard is not None:
                    guard.settle(reservation)

        except NON_RETRYABLE_ERRORS:
            # Propagar inmediatamente — no hay punto en reintentar
            raise

        except RETRYABLE_ERRORS as exc:
            observer = retry_timeout_observer.get()
            if observer is not None and isinstance(exc, LLMTimeoutError) and (guard is None or getattr(exc, 'usage', None) is None):
                observer()
            last_exc = exc

            if attempt >= max_retries:
                logger.warning(
                    "[retry][%s] Intento %d/%d agotado (%s): %s",
                    caller, attempt, max_retries, type(exc).__name__, exc,
                )
                raise

            billed_observer = budget_billed_retry_observer.get()
            if guard is not None and billed_observer is not None:
                billed = getattr(exc, 'usage', None)
                if billed is not None:
                    billed_observer(billed)

            # Calcular delay: respetar retry_after si el proveedor lo indica
            retry_after: float | None = getattr(exc, "retry_after", None)
            if retry_after and retry_after > 0:
                raw_delay = float(retry_after)
            else:
                raw_delay = min(base_delay * (backoff_multiplier ** (attempt - 1)), max_delay)

            if jitter:
                raw_delay *= 1.0 + random.uniform(-0.2, 0.2)

            delay = max(0.1, min(raw_delay, max_delay))

            logger.warning(
                "[retry][%s] Intento %d/%d fallido (%s). Reintentando en %.2fs...",
                caller, attempt, max_retries, type(exc).__name__, delay,
            )
            await asyncio.sleep(delay)

        except LLMAPIError as exc:
            # LLMRateLimitError ya fue capturado arriba. Aquí solo reintentamos
            # HTTP 5xx genéricos del proveedor; 4xx no config/content suelen ser
            # errores contractuales de request y no se arreglan con backoff.
            if not _is_retryable_api_error(exc):
                raise

            last_exc = exc

            if attempt >= max_retries:
                logger.warning(
                    "[retry][%s] Intento %d/%d agotado (%s): %s",
                    caller, attempt, max_retries, type(exc).__name__, exc,
                )
                raise

            billed_observer = budget_billed_retry_observer.get()
            if guard is not None and billed_observer is not None:
                billed = getattr(exc, 'usage', None)
                if billed is not None:
                    billed_observer(billed)
            raw_delay = min(base_delay * (backoff_multiplier ** (attempt - 1)), max_delay)
            if jitter:
                raw_delay *= 1.0 + random.uniform(-0.2, 0.2)
            delay = max(0.1, min(raw_delay, max_delay))

            logger.warning(
                "[retry][%s] Intento %d/%d fallido (%s HTTP %s). Reintentando en %.2fs...",
                caller, attempt, max_retries, type(exc).__name__, getattr(exc, "status_code", None), delay,
            )
            await asyncio.sleep(delay)

        except LLMError:
            # Otros LLMError no clasificados — propagar inmediatamente
            raise

        except Exception as exc:
            # Errores del sistema no-LLM — propagar siempre inmediatamente
            logger.error("[retry][%s] Error inesperado no reintentable: %s", caller, exc)
            raise

    # Nunca se alcanza, pero satisface al type checker
    raise last_exc  # type: ignore[misc]


def retry_llm(
    *,
    max_retries: int = 3,
    base_delay: float = 1.0,
    backoff_multiplier: float = 2.0,
    max_delay: float = 60.0,
    jitter: bool = True,
    caller: str = "llm",
    guard: BudgetGuard | None = None,
    worst_case: Callable[..., float] | None = None,
) -> Callable[[Callable[..., Awaitable[T]]], Callable[..., Awaitable[T]]]:
    """Decorator async para aplicar with_retry() a metodos LLM."""

    def _decorator(fn: Callable[..., Awaitable[T]]) -> Callable[..., Awaitable[T]]:
        async def _wrapped(*args, **kwargs):
            context = current_budget_guard.get() if guard is None and worst_case is None else None
            active_guard = context[0] if context is not None else guard
            active_worst_case = context[1] if context is not None else worst_case
            return await with_retry(
                lambda: fn(*args, **kwargs),
                max_retries=max_retries,
                base_delay=base_delay,
                backoff_multiplier=backoff_multiplier,
                max_delay=max_delay,
                jitter=jitter,
                caller=caller,
                guard=active_guard,
                worst_case=(lambda: active_worst_case(*args, **kwargs)) if active_worst_case is not None else None,
            )

        return _wrapped

    return _decorator
