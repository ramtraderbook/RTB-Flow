"""Setup Probability Engine (SPE) — read-only research layer.

Mines historical BTCUSDT structure into versioned, deterministic Probability
Books (P-hat + N + Wilson CI per conditional auction-market scenario) and
classifies live session context. NEVER feeds the Signal Engine, bots, or
AI-to-signals through any code path (see `docs/SETUP_PROBABILITY_ENGINE.md`,
spec.md Requirement "Signal Engine Isolation").

Import boundary (design.md §3, enforced by
`backend/tests/test_research_routes_import_guard.py`): the miner path
(`runner.py` + `scripts/build_probability_book.py`) may lazily import
`backend_nautilus` to read the finished Cribado cache; the presenter path
(`book_store.py`, `live_context.py`, `stats/`, `calendar.py`,
`backend/api/research_routes.py`) MUST stay pure stdlib/pandas and MUST NEVER
import `nautilus_trader`, directly or transitively.
"""
from __future__ import annotations
