"""Network-latency modeling helpers for the native Nautilus replay.

The fidelity baseline of RTB-Flow is zero latency: a signal fired at sim-time T
submits an order that the SimulatedExchange matches at T. That is OPTIMISTIC —
in live trading the order travels recv -> process -> send before reaching the
matching engine, and the liquidity that triggered the signal may be gone by then.

NautilusTrader models this with a ``LatencyModel`` attached to the venue. This
module isolates the millisecond -> nanosecond conversion and the on/off decision
as PURE PYTHON (no nautilus_trader import) so it is unit-testable under plain
pytest, and so the caller can construct the actual ``LatencyModel`` only when
needed.

Determinism note: latencies are fixed sim-time offsets, so a run with latency is
still bit-exact reproducible. Latency defaults to ZERO everywhere — it is strictly
opt-in via CLI, preserving the existing zero-latency fidelity baseline and every
golden/determinism test. It applies ONLY to the replay venue, never to the Cribado
cache-build venues.
"""

from __future__ import annotations

from typing import Optional

_MS_TO_NS = 1_000_000


def latency_nanos_from_ms(
    base_ms: float,
    insert_ms: float = 0.0,
    update_ms: float = 0.0,
    cancel_ms: float = 0.0,
) -> Optional[dict[str, int]]:
    """Convert latency knobs (milliseconds) to Nautilus ``LatencyModel`` kwargs.

    Args:
        base_ms: Base wire latency applied to every order action (round-trip
            recv->send modeled as a single offset). The pragmatic single knob.
        insert_ms: Extra latency added specifically to order submissions.
        update_ms: Extra latency added to order modifications.
        cancel_ms: Extra latency added to order cancellations.

    Returns:
        A dict of ``*_latency_nanos`` ints ready to splat into ``LatencyModel``,
        or ``None`` when ALL latencies are non-positive — signalling the caller to
        attach NO latency model and keep the zero-latency baseline.

    Negative values are clamped to zero (a negative latency is meaningless and
    must never advance fills before the signal).
    """
    base_ms = max(base_ms, 0.0)
    insert_ms = max(insert_ms, 0.0)
    update_ms = max(update_ms, 0.0)
    cancel_ms = max(cancel_ms, 0.0)

    if base_ms == 0.0 and insert_ms == 0.0 and update_ms == 0.0 and cancel_ms == 0.0:
        return None

    return {
        "base_latency_nanos": int(round(base_ms * _MS_TO_NS)),
        "insert_latency_nanos": int(round(insert_ms * _MS_TO_NS)),
        "update_latency_nanos": int(round(update_ms * _MS_TO_NS)),
        "cancel_latency_nanos": int(round(cancel_ms * _MS_TO_NS)),
    }
