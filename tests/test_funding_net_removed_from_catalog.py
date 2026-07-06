"""Module 3.0 forensic audit — funding/net silent-dead (finding #1).

FundingActor and NetPositionsActor publish None for all funding_*/net_* keys in
both backtest and live: the seed_mark_events()/seed_events() injection seam is
never called anywhere in the engine or live build paths. Yet the keys were
advertised in the semantic catalog, so a generated strategy referencing them
would silently never fire (condition -> None -> False), not fail loud.

They were removed from the catalog until their data feed is wired (funding via
markPrice WS, net via topLongShort REST) with a sim-time as-of lookup to avoid
look-ahead — a separate feature. This locks the removal.
"""
from __future__ import annotations

from backend.signals.semantic_validator import load_semantic_catalog

_DEAD_PREFIXES = ("funding_", "next_funding_", "net_")


def test_funding_and_net_keys_absent_from_catalog() -> None:
    catalog = load_semantic_catalog()
    dead = sorted(n for n in catalog if n.startswith(_DEAD_PREFIXES))
    assert dead == [], (
        f"funding_/net_ keys must not be advertised while their data feed is "
        f"unwired (silent-dead); found: {dead}"
    )


def test_oi_keys_still_present() -> None:
    # OI is fed correctly (OITracker with sim-time lookup) — must stay in the catalog.
    catalog = load_semantic_catalog()
    assert "oi_current" in catalog
