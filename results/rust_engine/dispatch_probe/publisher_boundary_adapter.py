"""Research-only callable for the proposed publish_c captured-recipient hook.

No installed publisher invokes this callable. The experimental Rust pair handles
slot computation only: it cannot run each Actor.handle_trade_tick's indicator
updates, historical/RUNNING branch, and exception logging around its callback.
Therefore no registration can be admitted, even if identities and lifecycle
appear suitable. Never infer ownership from handler equality or topic.
"""

MISSING_FRAMEWORK_CONTINUATION = (
    'per-actor framework entry/exit continuation unavailable'
)


def cvd_delta_capability():
    """Strict negative admission until framework pre/post semantics are proven."""
    return False, MISSING_FRAMEWORK_CONTINUATION


def dispatch(recipients, msg):
    """Walk only this publication frame's already captured upstream tuple."""
    for subscription in recipients:
        subscription.handler(msg)
    return None
