"""Import-guard for the Setup Probability Engine presenter path.

Requirement "Signal Engine Isolation" (Merge-Blocking, spec.md): SPE must
never feed the Signal Engine, bots, or AI-to-signals through any code path,
and `backend/api/research_routes.py` MUST NOT transitively import
`nautilus_trader`.

Batch 5.5 hardening — this guard runs the import + `sys.modules` assertion
in a CLEAN SUBPROCESS instead of inline in the current pytest worker.

Why: the assertion inspects PROCESS-GLOBAL `sys.modules`. Running it inline
made the result depend on test ORDER within the whole `backend/tests/`
suite — a completely unrelated file that imports `nautilus_trader` earlier
in the SAME session (e.g. `test_publisher_snapshot.py`, which imports
`scripts.run_live_nautilus`, module-level-importing `nautilus_trader`)
permanently pollutes `sys.modules` for the rest of that pytest process, so
this guard could show red for a reason that has NOTHING to do with
`research_routes.py`'s own import graph — the exact failure mode observed
and documented (Batch 5 apply-progress) when running the full suite. A
subprocess gets a FRESH interpreter with an empty `sys.modules`, so the
result depends ONLY on what importing `backend.api.research_routes`
actually pulls in — deterministic whether this file runs alone, combined
with the rest of the probability/research suite, or inside a full
`pytest backend/tests` run alongside dozens of genuinely nautilus-touching
test files.
"""
from __future__ import annotations

import os
import subprocess
import sys

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.dirname(os.path.dirname(_TESTS_DIR))

_CHECK_SNIPPET = (
    "import sys\n"
    "import backend.api.research_routes\n"
    "leaked = sorted(\n"
    "    name for name in sys.modules\n"
    "    if name == 'nautilus_trader' or name.startswith('nautilus_trader.')\n"
    ")\n"
    "assert not leaked, (\n"
    "    'backend/api/research_routes.py leaked nautilus_trader into the '\n"
    "    'presenter path (default venv MUST stay nautilus-free): ' + repr(leaked)\n"
    ")\n"
)


def test_research_routes_does_not_import_nautilus_trader() -> None:
    env = {**os.environ, "PYTHONPATH": _PROJECT_ROOT}
    result = subprocess.run(
        [sys.executable, "-c", _CHECK_SNIPPET],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=_PROJECT_ROOT,
        env=env,
    )
    assert result.returncode == 0, (
        "backend.api.research_routes import-guard failed in a CLEAN "
        f"subprocess (nautilus_trader leaked into the presenter path):\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
