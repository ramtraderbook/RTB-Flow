"""Shared severity ordering for campaign gate verdicts."""

from backend_nautilus.campaign.contracts import Verdict

SEVERITY_ORDER = (Verdict.FAIL, Verdict.ENGINE_ERROR, Verdict.INCONCLUSIVE, Verdict.PASS)


def worst_verdict(verdicts):
    """Return the worst verdict, preserving the first on ties."""
    return min(verdicts, key=SEVERITY_ORDER.index)
