"""Classify Zen credit exhaustion without conflating transient errors."""
from backend.llm.exceptions import LLMAPIError, LLMConfigError, LLMRateLimitError


_EXHAUSTION_PHRASES = ("insufficient credit", "insufficient balance", "out of credits",
                       "credit balance is too low", "quota exceeded", "insufficient_quota",
                       "payment required", "credit exhausted", "credits exhausted", "quota depleted")


def is_quota_exhaustion(exc: BaseException) -> bool:
    """Identify non-transient exhaustion for any provider."""
    if isinstance(exc, LLMConfigError):
        return any(word in str(exc).lower() for word in _EXHAUSTION_PHRASES)
    if not isinstance(exc, LLMAPIError) or isinstance(exc, LLMRateLimitError):
        return False
    status = exc.status_code
    if not isinstance(status, int) or not 400 <= status < 500 or status == 408:
        return False
    if status == 402:
        return True
    if status == 429:
        return exc.provider == 'openai'
    return any(word in str(exc).lower() for word in _EXHAUSTION_PHRASES)


def is_credit_exhaustion(exc: BaseException) -> bool:
    """Return whether a Zen HTTP failure indicates exhausted credit."""
    words = _EXHAUSTION_PHRASES
    if isinstance(exc, LLMConfigError):
        message = str(exc).lower()
        return message.startswith("opencode_zen:") and any(word in message for word in words)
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
