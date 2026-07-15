"""Unit tests for coverage_matrix.py — validates ported actor entries.

Tests:
  1. liq_* family is "partial" (LiquidationActor ported, PR1, but publishes
     None whenever no forceOrder Parquet exists for the range — and there is
     currently no historical forceOrder data) — NOT "ready" (COVERAGE-HONESTY,
     meta-audit R2).
  2. funding_* family is "partial" (FundingActor ported but its feed is
     unwired, so it publishes None) — NOT "ready" (COVERAGE-HONESTY).
  3. oi_squeeze_*/oi_alignment_*/oi_longs_*/oi_shorts_* family is "partial"
     (OISignalsActor ported, but keys are ABSENT before feb-13-2026/in poll
     gaps, and oi_*_entering/exiting emit directional False with no
     all-zero guard) — NOT "ready" (COVERAGE-HONESTY, meta-audit R2).
  4. net_* family is "ready" after NetPositionsActor port (PR3).
  5. Coverage summary count is internally consistent.
  6. Duplicate/redundant entries are not present.
"""
from __future__ import annotations

from backend_nautilus.backtest.actor_planner import (
    _DOM_ACTOR_KEYS,
    _EXHAUSTION_ACTOR_KEYS,
    _STACKING_ACTOR_KEYS,
    _WALL_ACTOR_KEYS,
)
from backend_nautilus.backtest.coverage_matrix import (
    COVERAGE_ENTRIES,
    CoverageEntry,
    get_coverage_summary,
    get_ready_families,
    get_unsupported_families,
)


class TestCoverageMatrixPortedActors:
    """Validate entries for PR1-3 ported actors are now 'ready'."""

    def test_liq_family_is_partial_not_ready(self):
        """COVERAGE-HONESTY (meta-audit R2): liq_* must NOT be 'ready'.

        The LiquidationActor is ported and parity-tested (PR1, 145-key), but
        it publishes None whenever no forceOrder Parquet exists for the
        range — and there is currently no historical forceOrder data
        recorded, so it is unusable today. Status is 'partial' (ported-but-
        feed-dependent), which excludes it from get_ready_families()/
        coverage_pct while keeping the real actor + parity-test references.
        This test locks in the HONEST state (mirrors the funding_* lock-in
        test) so a future edit cannot silently promote it back to 'ready'
        without the forceOrder feed guaranteed.
        """
        entry = _find_entry("liq_*")
        assert entry is not None, "liq_* entry missing from COVERAGE_ENTRIES"
        assert entry.status == "partial", (
            f"liq_* expected 'partial' (publishes None without forceOrder "
            f"data), got '{entry.status}' — do NOT promote to 'ready' until "
            f"the forceOrder feed is guaranteed"
        )
        assert entry.family not in get_ready_families(), (
            "liq_* must NOT appear in get_ready_families() while the "
            "forceOrder feed is not guaranteed (coverage-honesty invariant)"
        )
        assert entry.actor == "LiquidationActor", (
            f"liq_* actor expected 'LiquidationActor', got '{entry.actor}'"
        )
        assert entry.parity_test != "none", (
            "liq_* must have a parity test file"
        )

    def test_oi_signals_family_is_partial_not_ready(self):
        """COVERAGE-HONESTY (meta-audit R2): oi_squeeze_*/... must NOT be 'ready'.

        The OISignalsActor is ported and parity-tested, but oi_* keys are
        ABSENT before feb-13-2026/during poll gaps, and oi_*_entering/exiting
        (position_flow) have no all-zero guard and may still emit directional
        False. Status is 'partial' (ported-but-feed-window-dependent), which
        excludes it from get_ready_families()/coverage_pct. This test locks
        in the HONEST state (mirrors the funding_*/liq_* lock-in tests) so a
        future edit cannot silently promote it back to 'ready' without the
        OI feed guaranteed across the full backtest window.
        """
        entry = _find_entry("oi_squeeze_*, oi_alignment_*, oi_longs_*, oi_shorts_*")
        assert entry is not None, "oi_squeeze_* entry missing from COVERAGE_ENTRIES"
        assert entry.status == "partial", (
            f"oi_squeeze_* expected 'partial' (feed-window-dependent, "
            f"publishes None/degraded outside feb-13-2026+), got "
            f"'{entry.status}' — do NOT promote to 'ready' until the OI "
            f"feed is guaranteed"
        )
        assert entry.family not in get_ready_families(), (
            "oi_squeeze_* must NOT appear in get_ready_families() while the "
            "OI feed is window-dependent (coverage-honesty invariant)"
        )
        assert entry.actor == "OISignalsActor", (
            f"oi_squeeze_* actor expected 'OISignalsActor', got '{entry.actor}'"
        )
        assert entry.parity_test != "none", (
            "oi_squeeze_* must have a parity test file"
        )

    def test_funding_family_is_partial_not_ready(self):
        """COVERAGE-HONESTY (meta-audit): funding_* must NOT be 'ready'.

        The FundingActor is ported and parity-tested, but its markPrice feed
        is NOT wired (seed_mark_events never called) so it publishes None
        always — counting it 'ready' inflated coverage_pct for a permanently
        silent-dead family. Status is 'partial' (ported-but-unusable), which
        excludes it from get_ready_families()/coverage_pct while keeping the
        real actor + parity-test references. This test locks in the HONEST
        state so a future edit cannot silently promote it back to 'ready'
        without wiring the feed first.
        """
        entry = _find_entry("funding_*")
        assert entry is not None, "funding_* entry missing from COVERAGE_ENTRIES"
        assert entry.status == "partial", (
            f"funding_* expected 'partial' (feed unwired, publishes None), "
            f"got '{entry.status}' — do NOT promote to 'ready' until the "
            f"markPrice feed is wired"
        )
        assert entry.family not in get_ready_families(), (
            "funding_* must NOT appear in get_ready_families() while its feed "
            "is unwired (coverage-honesty invariant)"
        )
        assert entry.actor == "FundingActor", (
            f"funding_* actor expected 'FundingActor', got '{entry.actor}'"
        )
        assert entry.parity_test != "none", (
            "funding_* must have a parity test file"
        )

    def test_net_family_is_ready(self):
        """net_ls_ratio, net_* entry has status 'ready' with NetPositionsActor."""
        entry = _find_entry("net_ls_ratio, net_*")
        assert entry is not None, "net_* entry missing from COVERAGE_ENTRIES"
        assert entry.status == "ready", (
            f"net_* expected 'ready', got '{entry.status}'"
        )
        assert entry.actor == "NetPositionsActor", (
            f"net_* actor expected 'NetPositionsActor', got '{entry.actor}'"
        )
        assert entry.parity_test != "none", (
            "net_* must have a parity test file"
        )

    def test_coverage_summary_counts_are_consistent(self):
        """get_coverage_summary() counts are internally consistent."""
        summary = get_coverage_summary()
        total = summary["total_families"]
        ready = summary["ready"]
        unsupported = summary["unsupported"]
        partial = summary["partial"]

        assert ready + unsupported + partial == total, (
            f"ready({ready}) + unsupported({unsupported}) + partial({partial}) != total({total})"
        )

    def test_no_actor_present_in_unsupported(self):
        """No entry in unsupported families has a non-'unsupported' actor name."""
        unsupported_entries = [e for e in COVERAGE_ENTRIES if e.status == "unsupported"]
        for entry in unsupported_entries:
            assert entry.actor == "unsupported", (
                f"Unsupported entry '{entry.family}' has actor='{entry.actor}', "
                f"expected 'unsupported'"
            )

    def test_liq_not_in_unsupported_list(self):
        """liq_* prefix is NOT in the unsupported families list."""
        unsupported = get_unsupported_families()
        liq_entries = [f for f in unsupported if "liq_" in f]
        assert len(liq_entries) == 0, (
            f"liq_* should not be unsupported, found: {liq_entries}"
        )

    def test_funding_not_in_unsupported_list(self):
        """funding_* prefix is NOT in the unsupported families list."""
        unsupported = get_unsupported_families()
        funding_entries = [f for f in unsupported if "funding_" in f]
        assert len(funding_entries) == 0, (
            f"funding_* should not be unsupported, found: {funding_entries}"
        )

    def test_net_not_in_unsupported_list(self):
        """net_* prefix is NOT in the unsupported families list."""
        unsupported = get_unsupported_families()
        net_entries = [f for f in unsupported if "net_" in f]
        assert len(net_entries) == 0, (
            f"net_* should not be unsupported, found: {net_entries}"
        )


class TestCoverageMatrixDepthPartialActors:
    """Módulo 3.2 Depth: dom_*/walls_*/stacking_*/exhaustion_* son SCREENING-only
    (status='partial', nunca 'ready' — no VALIDATED/paper/real hasta P1.3 fills
    book-aware). Ancla la reconciliación para que no vuelva a driftear a
    'unsupported' (ya están portados con parity+determinism tests) ni escale
    sola a 'ready' (serían deshonestos: solo Cribado, no paper/real).
    """

    _PARTIAL_DEPTH_FAMILIES = ("dom_*", "walls_*", "stacking_*", "exhaustion_*")

    def test_depth_partial_families_have_partial_status(self):
        for family in self._PARTIAL_DEPTH_FAMILIES:
            entry = _find_entry(family)
            assert entry is not None, f"{family} entry missing from COVERAGE_ENTRIES"
            assert entry.status == "partial", (
                f"{family} expected status='partial' (SCREENING-only), got '{entry.status}'"
            )

    def test_depth_partial_families_have_real_actor(self):
        for family in self._PARTIAL_DEPTH_FAMILIES:
            entry = _find_entry(family)
            assert entry is not None
            assert entry.actor != "unsupported", (
                f"{family} has actor='unsupported' but is ported (SCREENING)"
            )
            assert entry.actor != "", f"{family} has empty actor"

    def test_depth_partial_families_have_parity_test(self):
        for family in self._PARTIAL_DEPTH_FAMILIES:
            entry = _find_entry(family)
            assert entry is not None
            assert entry.parity_test != "none", (
                f"{family} has parity_test='none' but is ported and parity-tested"
            )


class TestCoverageMatrixStructure:
    """Structure and integrity checks on COVERAGE_ENTRIES."""

    def test_no_duplicate_family_keys(self):
        """No two entries have the same family string."""
        families = [e.family for e in COVERAGE_ENTRIES]
        duplicates = [f for f in families if families.count(f) > 1]
        unique_dupes = set(duplicates)
        assert len(unique_dupes) == 0, (
            f"Duplicate family entries found: {unique_dupes}"
        )

    def test_all_ready_entries_have_actor(self):
        """Every 'ready' entry has a real actor name (not 'unsupported' or empty)."""
        ready_entries = [e for e in COVERAGE_ENTRIES if e.status == "ready"]
        for entry in ready_entries:
            assert entry.actor not in ("unsupported", "", "none"), (
                f"Ready entry '{entry.family}' has invalid actor '{entry.actor}'"
            )

    def test_parity_test_present_for_ready_entries(self):
        """Every 'ready' entry references a non-'none' parity test file."""
        ready_entries = [e for e in COVERAGE_ENTRIES if e.status == "ready"]
        for entry in ready_entries:
            assert entry.parity_test != "none", (
                f"Ready entry '{entry.family}' has parity_test='none'"
            )


class TestCoverageMatrixConsistencyWithActorPlanner:
    """C1 regression guard: any key that `actor_planner.py` routes to a REAL
    actor (DepthSnapshotActor/WallActor/StackingActor/ExhaustionActor) must
    NEVER be listed under an `unsupported` family in COVERAGE_ENTRIES.

    This is the exact class of bug found and fixed for `sat_on_bid`/
    `sat_on_offer`: the planner routed them to StackingActor (real, ported)
    while coverage_matrix.py still declared them `unsupported` ("Requiere
    BookTracker Nautilus") — a contradiction between the two sources of
    truth. This test walks every key actually published by the 4 depth
    actors and asserts none of them matches an `unsupported`-status family
    pattern here.
    """

    _ROUTED_ACTOR_KEYS: dict[str, frozenset[str]] = {
        "DepthSnapshotActor": _DOM_ACTOR_KEYS,
        "WallActor": _WALL_ACTOR_KEYS,
        "StackingActor": _STACKING_ACTOR_KEYS,
        "ExhaustionActor": _EXHAUSTION_ACTOR_KEYS,
    }

    def test_no_actor_routed_key_matches_an_unsupported_family(self):
        unsupported_entries = [e for e in COVERAGE_ENTRIES if e.status == "unsupported"]
        for actor_name, keys in self._ROUTED_ACTOR_KEYS.items():
            for key in keys:
                for entry in unsupported_entries:
                    assert not _family_matches(entry.family, key), (
                        f"'{key}' is routed by actor_planner.py to '{actor_name}' "
                        f"(a real, ported actor) but coverage_matrix.py's "
                        f"'{entry.family}' entry declares it 'unsupported' "
                        f"({entry.notes!r}) — the two sources of truth "
                        f"contradict each other (C1 class of bug)."
                    )

    def test_sat_on_bid_and_offer_are_partial_via_stacking_actor(self):
        """Anchors the C1 fix directly: sat_on_bid/sat_on_offer must be
        'partial' (SCREENING) with StackingActor, not 'unsupported'."""
        entry = _find_entry("sat_on_bid, sat_on_offer")
        assert entry is not None, "sat_on_bid, sat_on_offer entry missing from COVERAGE_ENTRIES"
        assert entry.status == "partial"
        assert entry.actor == "StackingActor"
        assert entry.parity_test == "test_stacking_parity.py"

    def test_passive_absorption_family_stays_unsupported(self):
        """passive_absorption_* (PassiveAbsorptionDetector) is genuinely not
        ported — must stay 'unsupported', unaffected by the sat_on_bid fix."""
        entry = _find_entry("passive_absorption_*")
        assert entry is not None, "passive_absorption_* entry missing from COVERAGE_ENTRIES"
        assert entry.status == "unsupported"
        assert entry.actor == "unsupported"


# ── Helpers ──────────────────────────────────────────────────────────────────

def _find_entry(family: str) -> CoverageEntry | None:
    for entry in COVERAGE_ENTRIES:
        if entry.family == family:
            return entry
    return None


def _family_matches(family: str, key: str) -> bool:
    """Expand a comma-separated, `*`-suffixed family string (as used in
    COVERAGE_ENTRIES) and check whether `key` matches any token."""
    for token in family.split(","):
        token = token.strip()
        if not token:
            continue
        if token.endswith("*"):
            if key.startswith(token[:-1]):
                return True
        elif key == token:
            return True
    return False
