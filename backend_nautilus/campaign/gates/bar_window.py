"""Bar-window comparator shared by `PaperParityGate` (`live_gates.py`) and
its CI-covered twin `backend_nautilus/tests/test_paper_parity.py` (judgment
day round 1, GRUPO A -- CRITICAL fix).

Before this fix, `PaperParityGate.evaluate()` LAZILY imported
`backend_nautilus.tests.test_paper_parity` at runtime to reuse this exact
logic byte-for-byte, "never a duplicated copy". That made pytest a RUNTIME
dependency of the promotion path, exposed the whole host process to
`test_paper_parity.py`'s global `sys.path` mutation at import time (it
removes and re-inserts the repo root at `sys.path[0]`, permanently
reordering import resolution for whoever imports it), and left the gate
one test-file rename away from an unhandled `ImportError` escaping
`evaluate()` instead of a `Verdict`/`CampaignError` -- violating the gate's
own contract.

The fix is to MOVE (not fork) the comparator into a PRODUCTION module: this
one. BOTH `PaperParityGate.evaluate()` and `test_paper_parity.py` import
`BAR_WINDOW_TOLERANCE`/`bar_index`/`NS_THRESHOLD` from HERE now -- there is
still exactly one implementation, just no longer living inside a test file.

REGLA DE IMPORTS: stdlib-only. This module lives inside `campaign/gates/`
(not `backend_nautilus/backtest/`) specifically so it stays importable
under this package's own "never import backend_nautilus/backtest/,
indicators/, signals/, nautilus_trader" rule (`base.py`'s module
docstring) -- an intra-package import is always allowed regardless of that
external-package restriction table.
"""

from __future__ import annotations

from typing import Any

# ── ±1 bar tolerance (shared -- single source of truth) ────────────────────
# Used by BOTH the production gate (`live_gates.py::PaperParityGate`) and
# the ±1/±2 CI guard tests in `test_paper_parity.py`. Widening this constant
# is NOT allowed (`test_paper_parity.py::test_bar_window_plus_two_fails`
# turns red immediately if it ever changes from 1 to 2).
BAR_WINDOW_TOLERANCE = 1

# Values above this threshold are nanoseconds (Nautilus native event
# convention, e.g. `1781078700000000000`); at/below, milliseconds
# (TradeSimulator / compat-lane convention).
NS_THRESHOLD = 10_000_000_000_000


def bar_index(entry_time_val: Any) -> int:
    """Convert entry_time to 5m bar index. Handles both ms and ns formats.

    Compat lane exports entry_time in milliseconds (TradeSimulator convention).
    Native lane exports entry_time in nanoseconds (Nautilus event convention).
    Normalize both to the same unit before computing the bar index.
    """
    raw = int(entry_time_val)
    if raw > NS_THRESHOLD:
        raw = raw // 1_000_000
    return raw // 300_000
