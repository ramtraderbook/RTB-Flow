"""
Engine selection policy — RTB-Flow v1.0

Shared, dependency-free module for the retired legacy-engine rejection rule.
Both the FastAPI routes (`backend/api/generator_routes.py`, request-time) and
the LLM worker subprocess (`backend/generator/worker.py`, run-time re-read of
persisted config) import this module so the "legacy engine requested -> fail
loud" rule stays in exactly one place.

No imports of routes/worker here — this module depends on nothing else in the
project to avoid a route <-> worker import cycle.
"""

from __future__ import annotations

LEGACY_ENGINE_RETIRED_MSG = (
    "Legacy engine retired: Nautilus (Cribado) is the only screening engine. "
    "use_nautilus=false is no longer a valid routing option. Remove the flag or "
    "set it to true. See docs/NAUTILUS_STATUS.md."
)


def is_legacy_engine_requested(use_nautilus: bool) -> bool:
    """True when the caller is asking for the retired legacy engine.

    Pure function — no I/O, no side effects. Kept separate from the raising
    guard so both HTTP (raises HTTPException) and subprocess (marks run
    failed) contexts can share the same predicate without duplicating the
    `not use_nautilus` check.
    """
    return not use_nautilus
