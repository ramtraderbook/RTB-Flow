"""Module 3.0 forensic audit — funding stays silent-dead; net_ un-gated (net-positions-backtest-feed).

FundingActor still publishes None for all funding_*/next_funding_* keys in both
backtest and live: the seed_mark_events() injection seam is never called
anywhere in the engine or live build paths. funding_* stays removed from the
catalog until its data feed is wired (markPrice WS) with a sim-time as-of
lookup to avoid look-ahead — that is a separate, still-unscheduled feature.

NetPositionsActor's feed WAS wired in net-positions-backtest-feed: recorded
topLongShortPositionRatio Parquet rows are loaded passively and drained via a
sim-time as-of cursor (`_drain_up_to()`), scoped to `replay_start_ms` — no
lookahead. net_* keys are therefore genuinely usable now and were un-removed
from the catalog (see `backend/generator/combinator.py` and
`backend/llm/semantic_catalog.yaml`). This test locks BOTH halves of that
split: net_ present, funding_/next_funding_ still absent.
"""
from __future__ import annotations

from backend.signals.semantic_validator import load_semantic_catalog
from backend.generator.llm_designer.indicator_catalog import _should_skip_key

_FUNDING_DEAD_PREFIXES = ("funding_", "next_funding_")


def test_runtime_catalog_builder_skips_silent_dead_keys() -> None:
    """The LLM prompt catalog is built from the LEGACY runtime registry, which DOES
    publish funding_*/refreshing_*. Removing them from semantic_catalog.yaml is not
    enough — they must be filtered by the runtime builder (_should_skip_key) or they
    re-enter the LLM prompt, pass strict validation (registry membership), and die in
    Cribado (None). This locks the runtime-side gate.
    """
    silent_dead = [
        "funding_rate_current",
        "funding_direction",
        "next_funding_countdown_s",
        "refreshing_active",
        "refreshing_levels",
        "refreshing_side",
    ]
    for key in silent_dead:
        assert _should_skip_key(key, 0.0), (
            f"{key} is always-None in Nautilus Cribado and must be skipped by the "
            f"runtime catalog builder, not offered to the LLM."
        )
    # Sanity: a genuinely live key must NOT be skipped.
    for live_key in ("delta_current", "cvd_current", "vwap_session"):
        assert not _should_skip_key(live_key, 0.0), (
            f"{live_key} is a live indicator and must NOT be filtered."
        )


def test_funding_keys_absent_from_catalog() -> None:
    catalog = load_semantic_catalog()
    dead = sorted(n for n in catalog if n.startswith(_FUNDING_DEAD_PREFIXES))
    assert dead == [], (
        f"funding_/next_funding_ keys must not be advertised while their data "
        f"feed is unwired (silent-dead); found: {dead}"
    )


def test_net_keys_present_in_catalog() -> None:
    catalog = load_semantic_catalog()
    present = sorted(n for n in catalog if n.startswith("net_"))
    assert present, (
        "net_* keys must be advertised in the catalog now that NetPositionsActor "
        "feeds them via a sim-time as-of cursor (net-positions-backtest-feed) — "
        "found none."
    )
    expected = {
        "net_ls_ratio", "net_long_pct", "net_short_pct",
        "net_trend_1h", "net_trend_4h", "net_percentile_7d", "net_divergence",
    }
    missing = expected - set(present)
    assert not missing, f"Expected net_* keys missing from catalog: {sorted(missing)}"


def test_oi_keys_still_present() -> None:
    # OI is fed correctly (OITracker with sim-time lookup) — must stay in the catalog.
    catalog = load_semantic_catalog()
    assert "oi_current" in catalog
