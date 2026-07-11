"""Unit tests for coverage_matrix.py — validates ported actor entries.

Tests:
  1. liq_* family is "ready" after LiquidationActor port (PR1).
  2. funding_* family is "ready" after FundingActor port (PR2).
  3. net_* family is "ready" after NetPositionsActor port (PR3).
  4. Coverage summary count is internally consistent.
  5. Duplicate/redundant entries are not present.
"""
from __future__ import annotations

from backend_nautilus.backtest.coverage_matrix import (
    COVERAGE_ENTRIES,
    CoverageEntry,
    get_coverage_summary,
    get_ready_families,
    get_unsupported_families,
)


class TestCoverageMatrixPortedActors:
    """Validate entries for PR1-3 ported actors are now 'ready'."""

    def test_liq_family_is_ready(self):
        """liq_* entry has status 'ready' with LiquidationActor."""
        entry = _find_entry("liq_*")
        assert entry is not None, "liq_* entry missing from COVERAGE_ENTRIES"
        assert entry.status == "ready", (
            f"liq_* expected 'ready', got '{entry.status}'"
        )
        assert entry.actor == "LiquidationActor", (
            f"liq_* actor expected 'LiquidationActor', got '{entry.actor}'"
        )
        assert entry.parity_test != "none", (
            "liq_* must have a parity test file"
        )

    def test_funding_family_is_ready(self):
        """funding_* entry has status 'ready' with FundingActor."""
        entry = _find_entry("funding_*")
        assert entry is not None, "funding_* entry missing from COVERAGE_ENTRIES"
        assert entry.status == "ready", (
            f"funding_* expected 'ready', got '{entry.status}'"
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


# ── Helpers ──────────────────────────────────────────────────────────────────

def _find_entry(family: str) -> CoverageEntry | None:
    for entry in COVERAGE_ENTRIES:
        if entry.family == family:
            return entry
    return None
