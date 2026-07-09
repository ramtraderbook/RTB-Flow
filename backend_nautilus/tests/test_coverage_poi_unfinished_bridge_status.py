"""poi_* / unfinished_auction_* coverage honesty (finding #6 — RESOLVED).

History: these families were computed and published to the registry but absent
from both the LLM bridge (indicator_catalog.py) and semantic_catalog.yaml, so no
strategy could reference them — they were downgraded to "partial".

Now RESOLVED (change: indicator-debt): the 8 SCALAR keys per TF are bridged to
the LLM catalog, so the coverage entries are honestly "ready" again. The
poi_*_zones_{tf} LIST keys remain DELIBERATELY unbridged (sentinel-bearing
DISPLAY-ONLY `ratio`), which is a per-key exclusion, not a family-level downgrade.
"""
from __future__ import annotations

from backend_nautilus.backtest.coverage_matrix import COVERAGE_ENTRIES


def _find(family: str):
    for e in COVERAGE_ENTRIES:
        if e.family == family:
            return e
    return None


def test_poi_is_ready_after_bridge() -> None:
    e = _find("poi_*")
    assert e is not None, "poi_* entry missing"
    assert e.status == "ready", (
        f"poi_* scalars are now bridged to the LLM catalog -> expected 'ready', "
        f"got {e.status!r}"
    )
    # The zone LISTS must stay called out as unbridged-by-design in the notes.
    assert "zones" in e.notes.lower() or "list" in e.notes.lower(), (
        "poi_* notes must document that the zone LISTS remain unbridged by design"
    )


def test_unfinished_auction_is_ready_after_bridge() -> None:
    e = _find("unfinished_auction_*")
    assert e is not None, "unfinished_auction_* entry missing"
    assert e.status == "ready", (
        f"unfinished_auction_* is now bridged -> expected 'ready', got {e.status!r}"
    )
