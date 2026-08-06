"""Drift guard: `SensitivityGate`'s DSR threshold vs the frontend's own
DSR gate (Phase 7, calibration of the `SENSITIVITY_PASSED` seam).

The launch prompt for this phase is explicit: "THE DECISION IS ALREADY MADE
BY THE PROJECT" -- `backend_nautilus/campaign/gates/analysis_gates.py::
DSR_MIN` is meant to always equal `frontend/src/utils/robustnessVerdict.ts::
DSR_MIN` (both currently `0.6`), because they are literally the same
promotion policy (DSR is the sole robustness gate; PBO was removed from
gating entirely by a prior Judgment Day root fix, H4) expressed on two
different sides of the stack. If a future edit changes one without the
other, that is a silent policy split between the Robustness UI (Paso 6) and
the Campaign Governance Layer -- exactly the kind of drift this test exists
to catch.

This test PARSES the actual frontend TypeScript source (never hand-copies
the number into a Python literal a second time) -- so a value change on
either side that is not mirrored on the other side fails this test, not a
human's memory of "what the number currently is".

Placement: `backend_nautilus/tests/` (NOT `backend/tests/`), matching the
existing convention already established by every other `test_campaign_*.py`
file in this package -- the whole campaign suite lives outside `pytest.ini`'s
default `testpaths = backend/tests` scope and is invoked explicitly, e.g.:
    .venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/ -q -k campaign
"""

from __future__ import annotations

import re
from pathlib import Path

from backend_nautilus.campaign.gates.analysis_gates import DSR_MIN

_REPO_ROOT = Path(__file__).resolve().parents[2]
_FRONTEND_SOURCE = _REPO_ROOT / "frontend" / "src" / "utils" / "robustnessVerdict.ts"

_DSR_MIN_PATTERN = re.compile(r"export\s+const\s+DSR_MIN\s*=\s*([0-9]*\.?[0-9]+)")


_BLOCK_COMMENT_PATTERN = re.compile(r"/\*.*?\*/", re.DOTALL)


def _extract_dsr_min(text: str) -> float | None:
    """Extracts the numeric literal bound to the LIVE (non-commented)
    `export const DSR_MIN = <num>` declaration -- `None` if none is found.

    Finding C (judgment day round 1 de fix -- SUGGESTION): the previous
    version ran `_DSR_MIN_PATTERN.search` over the WHOLE file and took the
    FIRST match with no regard for `//` line comments -- a commented-out
    decoy (`// export const DSR_MIN = 0.6`) left above a changed real
    constant would validate against the STALE decoy value instead of the
    live one, passing silently while the two surfaces actually diverged.
    This now strips any `//` line-comment suffix from EACH line before
    searching it, so a fully-commented decoy line never contributes a
    match, and only the first LIVE line wins.

    Finding D (judgment day round 2 de fix -- SUGGESTION): the `//`-only
    strip left a residual decoy vector open -- a `/* ... */` block comment
    wrapping a stale declaration would survive the line-comment strip
    untouched and still match. Block comments are now stripped from the
    WHOLE text first (a `/\\*.*?\\*/` non-greedy, DOTALL match so the
    comment body may span multiple lines), before the per-line `//` strip
    and search run on what remains."""

    text = _BLOCK_COMMENT_PATTERN.sub("", text)
    for line in text.splitlines():
        code = line.split("//", 1)[0]  # never search inside a `//` comment
        match = _DSR_MIN_PATTERN.search(code)
        if match is not None:
            return float(match.group(1))
    return None


def _parse_frontend_dsr_min() -> float:
    """Extracts the numeric literal bound to `DSR_MIN` from the frontend
    source, failing loudly (never silently defaulting) if the source file
    is missing or its shape no longer matches `export const DSR_MIN = <num>`."""

    assert _FRONTEND_SOURCE.is_file(), (
        f"frontend source not found at {_FRONTEND_SOURCE} -- cannot verify "
        f"DSR_MIN sync; this test refuses rather than skip silently"
    )
    text = _FRONTEND_SOURCE.read_text(encoding="utf-8")
    value = _extract_dsr_min(text)
    assert value is not None, (
        f"could not find a live (non-commented) 'export const DSR_MIN = "
        f"<number>' in {_FRONTEND_SOURCE} -- the frontend source shape "
        f"changed and this parser needs updating (never silently assume a "
        f"stale value)"
    )
    return value


def test_backend_dsr_min_matches_frontend_robustness_verdict():
    """`backend_nautilus/campaign/gates/analysis_gates.py::DSR_MIN` MUST
    equal the frontend's `robustnessVerdict.ts::DSR_MIN` -- same promotion
    policy, two call sites. A mismatch here means someone changed one
    without updating the other."""

    frontend_dsr_min = _parse_frontend_dsr_min()
    assert DSR_MIN == frontend_dsr_min, (
        f"backend DSR_MIN={DSR_MIN!r} != frontend DSR_MIN={frontend_dsr_min!r} "
        f"({_FRONTEND_SOURCE}) -- the campaign SENSITIVITY_PASSED gate and "
        f"the Robustness UI verdict must share the same DSR threshold, "
        f"never drift independently"
    )


def test_commented_out_decoy_does_not_satisfy_the_guard():
    """Finding C (judgment day round 1 de fix -- SUGGESTION): a commented-out
    `// export const DSR_MIN = <stale>` left above the live declaration must
    NOT be what the parser validates against -- only the live (non-commented)
    line counts, even when the decoy appears FIRST in the file."""

    decoy_then_live = (
        "// export const DSR_MIN = 0.9  // stale decoy, should be ignored\n"
        "export const DSR_MIN = 0.6;\n"
    )
    assert _extract_dsr_min(decoy_then_live) == 0.6


def test_block_commented_out_decoy_does_not_satisfy_the_guard():
    """Finding D (judgment day round 2 de fix -- SUGGESTION): a decoy wrapped
    in a `/* ... */` block comment (rather than a `//` line comment) must
    NOT be what the parser validates against either -- same residual vector
    as Finding C, different comment syntax."""

    decoy_then_live = (
        "/* export const DSR_MIN = 0.9 -- stale decoy, should be ignored */\n"
        "export const DSR_MIN = 0.6;\n"
    )
    assert _extract_dsr_min(decoy_then_live) == 0.6

    multiline_block_decoy = (
        "/*\n"
        "export const DSR_MIN = 0.9;\n"
        "*/\n"
        "export const DSR_MIN = 0.6;\n"
    )
    assert _extract_dsr_min(multiline_block_decoy) == 0.6

    only_block_decoy = "/* export const DSR_MIN = 0.9 */\n"
    assert _extract_dsr_min(only_block_decoy) is None

    only_decoy = "// export const DSR_MIN = 0.9\n"
    assert _extract_dsr_min(only_decoy) is None
