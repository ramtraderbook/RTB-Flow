"""Drift guard: `PaperParityGate._LIVE_TRADE_HISTORY_CAP` vs the live
publisher's own truncation cap (judgment day round 2, Finding C).

`backend_nautilus/campaign/gates/live_gates.py::_LIVE_TRADE_HISTORY_CAP`
(`2000`) is a hand-copied mirror of `scripts/run_live_nautilus.py::
_PublisherThread._MAX_TRADE_HISTORY` (also `2000`) -- the live snapshot's
`trade_history` is truncated to that many most-recent entries, and
`PaperParityGate` uses its own copy of the number to detect that
truncation and refuse (`INCONCLUSIVE`) rather than compare a partial
ledger. It CANNOT simply import the real constant: `campaign/`'s own
import rule forbids importing `scripts/run_live_nautilus.py` (heavy,
`nautilus_trader`-dependent, not a `campaign/gates/*` module -- see
`live_gates.py`'s own "REGLA DE IMPORTS" docstring), so the two numbers
are two independent literals today. Before this test, nothing cross-checked
them: the only other test that touches `_LIVE_TRADE_HISTORY_CAP`
(`test_campaign_gate_verdicts.py`) imports it FROM the module under test
and uses it to size its OWN fixture, which can never catch a change on the
live side -- it would just silently size itself to whatever the constant
says, cap or no cap.

If the live cap changes without a matching edit here, the truncation
refusal in `PaperParityGate` silently becomes wrong -- too permissive if
the real cap shrinks (comparing a ledger that is actually truncated), or
needlessly strict if it grows (refusing perfectly complete evidence) -- with
zero failing test today.

This test mirrors the EXACT approach `test_campaign_sensitivity_dsr_
threshold.py` already established for `DSR_MIN` vs `robustnessVerdict.ts`:
PARSE the real source file (never hand-copy the number into a Python
literal a second time), so a value change on either side that is not
mirrored on the other side fails this test, not a human's memory of "what
the number currently is". Parsing (not importing) is deliberate here too,
for the same reason `campaign/` cannot import `scripts/run_live_nautilus.py`
directly.

Placement: `backend_nautilus/tests/` (NOT `backend/tests/`), matching the
existing convention already established by every other `test_campaign_*.py`
file in this package -- the whole campaign suite lives outside `pytest.ini`'s
default `testpaths = backend/tests` scope and is invoked explicitly, e.g.:
    .venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/ -q -k campaign

Wiring: registered in `scripts/run_fidelity_gates.py`'s `BASE_GATE_ARGS`
+ `GATE_BY_PATTERN` (gate name `campaign_live_cap_drift`, distinct from
`campaign_sensitivity_drift`) so a failure here is attributed to its own
gate rather than misattributed to every other gate in the summary (the
exact failure mode a prior round already fixed for the DSR guard).
"""

from __future__ import annotations

import re
from pathlib import Path

from backend_nautilus.campaign.gates.live_gates import _LIVE_TRADE_HISTORY_CAP

_REPO_ROOT = Path(__file__).resolve().parents[2]
_LIVE_SOURCE = _REPO_ROOT / "scripts" / "run_live_nautilus.py"

_MAX_TRADE_HISTORY_PATTERN = re.compile(
    r"_MAX_TRADE_HISTORY\s*=\s*([0-9]+)"
)

_BLOCK_COMMENT_PATTERN = re.compile(r"'''.*?'''|\"\"\".*?\"\"\"", re.DOTALL)


def _extract_max_trade_history(text: str) -> int | None:
    """Extracts the integer literal bound to the LIVE (non-commented)
    `_MAX_TRADE_HISTORY = <int>` class attribute -- `None` if none is
    found. Mirrors `test_campaign_sensitivity_dsr_threshold.py::
    _extract_dsr_min`'s decoy-resistant approach: strips triple-quoted
    docstrings first, then strips any `#` line-comment suffix from each
    remaining line, so a commented-out decoy never wins over the live
    declaration."""

    text = _BLOCK_COMMENT_PATTERN.sub("", text)
    for line in text.splitlines():
        code = line.split("#", 1)[0]  # never search inside a `#` comment
        match = _MAX_TRADE_HISTORY_PATTERN.search(code)
        if match is not None:
            return int(match.group(1))
    return None


def _parse_live_max_trade_history() -> int:
    """Extracts `_MAX_TRADE_HISTORY`'s value from the real live-runner
    source, failing loudly (never silently defaulting) if the source file
    is missing or its shape no longer matches `_MAX_TRADE_HISTORY = <int>`."""

    assert _LIVE_SOURCE.is_file(), (
        f"live source not found at {_LIVE_SOURCE} -- cannot verify "
        f"_MAX_TRADE_HISTORY sync; this test refuses rather than skip "
        f"silently"
    )
    text = _LIVE_SOURCE.read_text(encoding="utf-8")
    value = _extract_max_trade_history(text)
    assert value is not None, (
        f"could not find a live (non-commented) '_MAX_TRADE_HISTORY = "
        f"<int>' in {_LIVE_SOURCE} -- the live-runner source shape changed "
        f"and this parser needs updating (never silently assume a stale "
        f"value)"
    )
    return value


def test_paper_gate_cap_matches_live_publisher_cap():
    """`PaperParityGate._LIVE_TRADE_HISTORY_CAP` MUST equal
    `_PublisherThread._MAX_TRADE_HISTORY` -- same truncation contract, two
    hand-copied literals (campaign/'s import rule forbids importing
    `scripts/run_live_nautilus.py` directly). A mismatch here means someone
    changed one without updating the other, silently making the truncation
    refusal in `PaperParityGate` too permissive or too strict."""

    live_cap = _parse_live_max_trade_history()
    assert _LIVE_TRADE_HISTORY_CAP == live_cap, (
        f"campaign gate cap={_LIVE_TRADE_HISTORY_CAP!r} != live publisher "
        f"cap={live_cap!r} ({_LIVE_SOURCE}) -- PaperParityGate's truncated-"
        f"evidence refusal and the live snapshot's own trade_history cap "
        f"must share the same value, never drift independently"
    )


def test_commented_out_decoy_does_not_satisfy_the_guard():
    """A commented-out `# _MAX_TRADE_HISTORY = <stale>` left above the live
    declaration must NOT be what the parser validates against -- only the
    live (non-commented) line counts, even when the decoy appears FIRST in
    the file."""

    decoy_then_live = (
        "    # _MAX_TRADE_HISTORY = 500  # stale decoy, should be ignored\n"
        "    _MAX_TRADE_HISTORY = 2000\n"
    )
    assert _extract_max_trade_history(decoy_then_live) == 2000


def test_docstring_decoy_does_not_satisfy_the_guard():
    """A decoy wrapped in a triple-quoted docstring must NOT be what the
    parser validates against either -- same residual vector as the
    line-comment case, different comment syntax."""

    decoy_then_live = (
        '"""\n'
        "    _MAX_TRADE_HISTORY = 500\n"
        '"""\n'
        "    _MAX_TRADE_HISTORY = 2000\n"
    )
    assert _extract_max_trade_history(decoy_then_live) == 2000

    only_decoy = '"""_MAX_TRADE_HISTORY = 500"""\n'
    assert _extract_max_trade_history(only_decoy) is None
