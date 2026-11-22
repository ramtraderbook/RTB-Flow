"""Classify Zen credit exhaustion without conflating transient errors."""
from backend.llm.exceptions import LLMAPIError, LLMConfigError, LLMRateLimitError


def is_credit_exhaustion(exc: BaseException) -> bool:
    """Return whether a Zen HTTP failure indicates exhausted credit."""
    words = ("balance", "credit", "quota", "payment", "billing")
    if isinstance(exc, LLMConfigError):
        message = str(exc).lower()
        return message.startswith("opencode_zen: api key invalida.") and any(word in message for word in words)
    if not isinstance(exc, LLMAPIError) or isinstance(exc, LLMRateLimitError):
        return False
    status = exc.status_code
    if exc.provider != "opencode_zen" or not isinstance(status, int):
        return False
    if status == 402:
        return True
    if not 400 <= status < 500 or status in (408, 429):
        return False
    message = str(exc).lower()
    return any(word in message for word in words)
