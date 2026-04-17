"""Modulo LLM — Abstraccion multi-proveedor para RTB-Flow v1.0.

Proveedores soportados: Anthropic (directo) y OpenCode Zen (AI gateway).

Uso rapido:
    from backend.llm import get_provider, LLMRequest, LLMRole

    provider = get_provider("anthropic")
    request = LLMRequest(system_prompt="Eres un asistente.", model="claude-sonnet-4-6")
    request.messages.append(LLMMessage(role=LLMRole.USER, content="Hola"))
    response = await provider.generate(request)
    print(response.content)

    # OpenCode Zen (AI gateway — GPT, Claude, Gemini, OSS)
    provider = get_provider("opencode_zen")
    request = LLMRequest(system_prompt="Eres un asistente.", model="qwen3.6-plus")
    ...
"""

from backend.llm.base import (
    LLMMessage,
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMRole,
    LLMUsage,
    ResponseFormat,
)
from backend.llm.cost_tracker import (
    SessionCostTracker,
    calculate_cost,
    cost_tracker,
)
from backend.llm.exceptions import (
    LLMAPIError,
    LLMConfigError,
    LLMConnectionError,
    LLMContentFilterError,
    LLMError,
    LLMInvalidResponseError,
    LLMRateLimitError,
    LLMTimeoutError,
    LLMTokenLimitError,
    NON_RETRYABLE_ERRORS,
    RETRYABLE_ERRORS,
)
from backend.llm.factory import (
    clear_cache,
    get_provider,
    get_provider_info,
    list_available_models,
    list_available_providers,
    list_providers,
)
from backend.llm.retry import retry_llm, with_retry

__all__ = [
    # Enums y dataclasses base
    "LLMRole",
    "LLMMessage",
    "ResponseFormat",
    "LLMRequest",
    "LLMUsage",
    "LLMResponse",
    "LLMProvider",
    # Factory
    "get_provider",
    "list_providers",
    "list_available_providers",
    "list_available_models",
    "get_provider_info",
    "clear_cache",
    # Cost tracker
    "SessionCostTracker",
    "calculate_cost",
    "cost_tracker",
    # Retry
    "with_retry",
    "retry_llm",
    # Exceptions
    "LLMError",
    "LLMConfigError",
    "LLMAPIError",
    "LLMRateLimitError",
    "LLMTimeoutError",
    "LLMConnectionError",
    "LLMContentFilterError",
    "LLMInvalidResponseError",
    "LLMTokenLimitError",
    "RETRYABLE_ERRORS",
    "NON_RETRYABLE_ERRORS",
]
