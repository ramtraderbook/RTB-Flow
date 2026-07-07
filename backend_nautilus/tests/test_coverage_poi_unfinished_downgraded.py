"""poi_* / unfinished_auction_* coverage honesty (finding #6, Slice 2.3).

These families are computed and published to the registry but are absent from
both the LLM bridge (indicator_catalog.py) and semantic_catalog.yaml, so no
strategy can ever reference them. Advertising them as "ready" is dishonest; they
must be downgraded to a truthful tier ("partial" = computed but not exposed).
"""
from __future__ import annotations

from backend_nautilus.backtest.coverage_matrix import COVERAGE_ENTRIES


def _find(family: str):
    for e in COVERAGE_ENTRIES:
        if e.family == family:
            return e
    return None


def test_poi_downgraded_from_ready() -> None:
    e = _find("poi_*")
    assert e is not None, "poi_* entry missing"
    assert e.status != "ready", "poi_* must not be advertised 'ready' (unreachable by strategies)"
    assert e.status == "partial", f"poi_* expected 'partial', got {e.status!r}"


def test_unfinished_auction_downgraded_from_ready() -> None:
    e = _find("unfinished_auction_*")
    assert e is not None, "unfinished_auction_* entry missing"
    assert e.status != "ready", "unfinished_auction_* must not be 'ready'"
    assert e.status == "partial", f"unfinished_auction_* expected 'partial', got {e.status!r}"
