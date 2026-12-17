"""Opt-in conservative FillModel helpers for the native Nautilus replay (WU4/H1).

Native bracket TP1/TP2 rest on the SimulatedExchange as reduce-only LIMIT
orders. Without a ``FillModel`` attached to the venue, Nautilus defaults to
``prob_fill_on_limit=1.0`` / ``prob_slippage=0.0`` -- every resting LIMIT that
is touched fills 100%, with NO queue-position model. That is optimistic on the
exit leg (real order-book queue position means a resting limit at the touch
price is not guaranteed to fill before the market moves away).

This module isolates the CLI-knob -> ``FillModel`` kwargs decision as PURE
PYTHON (no nautilus_trader import) so it is unit-testable under plain pytest,
mirroring ``backend_nautilus/backtest/latency.py``.

Default OFF: both knobs unset (``None``) -> ``fill_model_kwargs_from_probs``
returns ``None`` -> the caller attaches NO ``FillModel`` -> bit-identical to
today's behavior (goldens/determinism untouched). The maker replay's
``cross`` rule passes a zero touch probability and enables venue liquidity
consumption and queue tracking. Those use the replay feed, not the real
order book: neither the rule nor the opt-in stress knobs certify real fills.
"""

from __future__ import annotations

from typing import Optional


def fill_model_kwargs_from_probs(
    prob_fill_on_limit: Optional[float],
    prob_slippage: Optional[float],
    seed: int = 42,
) -> Optional[dict]:
    """Convert opt-in CLI knobs to ``nautilus_trader.backtest.models.FillModel`` kwargs.

    Args:
        prob_fill_on_limit: Probability [0-1] that a resting LIMIT order fills
            when touched. ``None`` = unset.
        prob_slippage: Probability [0-1] that a fill slips one tick against
            the order. ``None`` = unset.
        seed: Deterministic random seed for the FillModel (same seed -> same
            fills, preserving backtest determinism).

    Returns:
        A dict of kwargs ready to splat into ``FillModel(**kwargs)``, or
        ``None`` when BOTH knobs are unset -- signalling the caller to attach
        NO FillModel and keep the certain-fill default behavior.
    """
    if prob_fill_on_limit is None and prob_slippage is None:
        return None

    return {
        "prob_fill_on_limit": prob_fill_on_limit if prob_fill_on_limit is not None else 1.0,
        "prob_slippage": prob_slippage if prob_slippage is not None else 0.0,
        "random_seed": seed,
    }


def fill_model_metrics(
    prob_fill_on_limit: Optional[float],
    prob_slippage: Optional[float],
    seed: int = 42,
) -> dict | str:
    """Metrics-layer representation of the FillModel decision (auditability).

    Returns the literal string ``"default_certain_fill"`` when both knobs are
    unset (matching ``fill_model_kwargs_from_probs`` returning ``None``), else
    a dict recording exactly what was applied.
    """
    kwargs = fill_model_kwargs_from_probs(prob_fill_on_limit, prob_slippage, seed)
    if kwargs is None:
        return "default_certain_fill"
    return {
        "prob_fill_on_limit": kwargs["prob_fill_on_limit"],
        "prob_slippage": kwargs["prob_slippage"],
        "seed": kwargs["random_seed"],
    }
