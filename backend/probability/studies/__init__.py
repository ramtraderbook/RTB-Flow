"""Study registry + per-study `StudyDefinition` wiring (Decision J).
`registry.py` lands in Batch 1; Study B in Batch 2; Studies A/C/D/E/F in
Batch 5.

Importing this package registers every shipped study as a side effect —
`runner.py`/the CLI only need `import backend.probability.studies` (or any
submodule import that transitively imports this `__init__`) to have every
study available via `studies.registry.get_study()`. Adding a NEW study is
still zero core-runner edits (Decision J): the new module registers itself
at import time; only this file's import list grows — Study F (Batch 5) is
the concrete extensibility proof (a non-VP, non-cache data source that
still slots in as just one more line here)."""
from __future__ import annotations

from backend.probability.studies import vp_prior_day as _vp_prior_day  # noqa: F401
from backend.probability.studies import overnight as _overnight  # noqa: F401
from backend.probability.studies import initial_balance as _initial_balance  # noqa: F401
from backend.probability.studies import gap as _gap  # noqa: F401
from backend.probability.studies import volatility_regime as _volatility_regime  # noqa: F401
from backend.probability.studies import seasonal as _seasonal  # noqa: F401
from backend.probability.studies import session_va as _session_va  # noqa: F401
from backend.probability.studies import session_states as _session_states  # noqa: F401
from backend.probability.studies import session_null as _session_null  # noqa: F401
