"""JD-A-R5 FIX M1b — the production build/range driver never runs the REAL
signal-parity gate (``compare_entry_times``), only the BLIND ``spot_check``
(snapshot-vs-snapshot, blind to evaluator-lane bugs). So production caches
are never certified by the real gate.

FIX: an OPTIONAL ``--verify-parity`` CLI flag on
``scripts/build_cache_nautilus.py`` (default OFF — keeps ordinary builds
fast), which, after building, runs ``compare_entry_times`` on a small set of
canary strategies over ONE built day and FAILS the build (raises /
non-zero exit) if any mismatch is found.
"""
from __future__ import annotations

import pytest

from scripts.build_cache_nautilus import _run_parity_canary


class _FakeMatchResult:
    def __init__(
        self,
        matches: bool,
        strategy_name: str = "fake",
        direction_mismatches: list | None = None,
        price_mismatches: list | None = None,
        count_mismatches: list | None = None,
        cache_entry_records: list | None = None,
        fresh_entry_records: list | None = None,
    ):
        self.matches = matches
        self.strategy_name = strategy_name
        self.only_in_cache = [] if matches else [1.0]
        self.only_in_fresh = []
        self.direction_mismatches = direction_mismatches or []
        self.price_mismatches = price_mismatches or []
        self.count_mismatches = count_mismatches or []
        # WU6 (cribado-r2-sibling-paths, C1): default to a non-empty entry so
        # pre-existing tests (written before the non-vacuity guard existed)
        # keep exercising a REAL parity pass/fail, not an accidental vacuous
        # short-circuit. Tests that specifically want to exercise C1 pass an
        # explicit empty list.
        self.cache_entry_records = (
            [(1000.0, "LONG", 80000.0)] if cache_entry_records is None else cache_entry_records
        )
        self.fresh_entry_records = (
            [(1000.0, "LONG", 80000.0)] if fresh_entry_records is None else fresh_entry_records
        )


class TestRunParityCanary:
    def test_raises_on_mismatch(self, monkeypatch):
        from backend_nautilus.backtest import cache_verify as cv

        def _fake_compare(strategy_name, **kwargs):
            return _FakeMatchResult(matches=False, strategy_name=strategy_name)

        monkeypatch.setattr(cv, "compare_entry_times", _fake_compare)

        with pytest.raises(cv.SignalParityError):
            _run_parity_canary(
                canary_strategies=["fake_strategy"],
                date="2026-03-10",
                cache_dir="/unused",
                data_dir="/unused",
                strategies_dir="/unused",
                symbol="btcusdt",
            )

    def test_passes_silently_on_full_match(self, monkeypatch):
        from backend_nautilus.backtest import cache_verify as cv

        def _fake_compare(strategy_name, **kwargs):
            return _FakeMatchResult(matches=True, strategy_name=strategy_name)

        monkeypatch.setattr(cv, "compare_entry_times", _fake_compare)

        # Must not raise.
        _run_parity_canary(
            canary_strategies=["fake_strategy_a", "fake_strategy_b"],
            date="2026-03-10",
            cache_dir="/unused",
            data_dir="/unused",
            strategies_dir="/unused",
            symbol="btcusdt",
        )

    def test_same_ts_direction_swap_is_diagnosable_in_failure_message(self, monkeypatch):
        """JD-A-004: a same-ts direction/price swap leaves only_in_cache AND
        only_in_fresh EMPTY (both timestamp lists match) — this is exactly
        the class M2's .matches was widened to catch. The failure message
        must still surface direction_mismatches/price_mismatches so the
        swap is diagnosable, not an empty-looking failure."""
        from backend_nautilus.backtest import cache_verify as cv

        def _fake_compare(strategy_name, **kwargs):
            return _FakeMatchResult(
                matches=False,
                strategy_name=strategy_name,
                direction_mismatches=[(1000.0, "LONG", "SHORT")],
                price_mismatches=[(1000.0, 80000.0, 80050.0)],
            )

        monkeypatch.setattr(cv, "compare_entry_times", _fake_compare)

        with pytest.raises(cv.SignalParityError) as exc_info:
            _run_parity_canary(
                canary_strategies=["swapped_strategy"],
                date="2026-03-10",
                cache_dir="/unused",
                data_dir="/unused",
                strategies_dir="/unused",
                symbol="btcusdt",
            )

        message = str(exc_info.value)
        assert "direction_mismatches=[(1000.0, 'LONG', 'SHORT')]" in message
        assert "price_mismatches=[(1000.0, 80000.0, 80050.0)]" in message

    def test_same_ts_unequal_count_is_diagnosable_in_failure_message(self, monkeypatch):
        """JD-A-001/JD-B-001: a same-ts UNEQUAL-COUNT divergence (cache=2,
        fresh=1) leaves only_in_cache/only_in_fresh/direction_mismatches/
        price_mismatches ALL empty -- count_mismatches is the ONLY diagnostic
        that names it. The failure message must surface it, or this failure
        class prints as a blank/undiagnosable message."""
        from backend_nautilus.backtest import cache_verify as cv

        def _fake_compare(strategy_name, **kwargs):
            result = _FakeMatchResult(
                matches=False,
                strategy_name=strategy_name,
                count_mismatches=[(1000.0, 2, 1)],
            )
            # Same-ts unequal-count leaves timestamp-diff lists empty too.
            result.only_in_cache = []
            result.only_in_fresh = []
            return result

        monkeypatch.setattr(cv, "compare_entry_times", _fake_compare)

        with pytest.raises(cv.SignalParityError) as exc_info:
            _run_parity_canary(
                canary_strategies=["count_mismatch_strategy"],
                date="2026-03-10",
                cache_dir="/unused",
                data_dir="/unused",
                strategies_dir="/unused",
                symbol="btcusdt",
            )

        message = str(exc_info.value)
        assert "count_mismatches=[(1000.0, 2, 1)]" in message

    def test_one_mismatch_among_several_still_raises(self, monkeypatch):
        from backend_nautilus.backtest import cache_verify as cv

        def _fake_compare(strategy_name, **kwargs):
            return _FakeMatchResult(
                matches=(strategy_name != "bad_one"), strategy_name=strategy_name
            )

        monkeypatch.setattr(cv, "compare_entry_times", _fake_compare)

        with pytest.raises(cv.SignalParityError, match="bad_one"):
            _run_parity_canary(
                canary_strategies=["good_one", "bad_one", "another_good_one"],
                date="2026-03-10",
                cache_dir="/unused",
                data_dir="/unused",
                strategies_dir="/unused",
                symbol="btcusdt",
            )

    # ── C1 (cribado-r2-sibling-paths, WU6): non-vacuous parity canary ──────

    def test_raises_vacuous_on_zero_entries_both_lanes(self, monkeypatch):
        """A canary strategy that matches (trivially, [] == []) but books
        ZERO entries in EITHER lane must fail loud by default — empty-vs-
        empty is not a real parity pass."""
        from backend_nautilus.backtest import cache_verify as cv

        def _fake_compare(strategy_name, **kwargs):
            return _FakeMatchResult(
                matches=True,
                strategy_name=strategy_name,
                cache_entry_records=[],
                fresh_entry_records=[],
            )

        monkeypatch.setattr(cv, "compare_entry_times", _fake_compare)

        with pytest.raises(cv.SignalParityError, match="VACUOUS"):
            _run_parity_canary(
                canary_strategies=["quiet_strategy"],
                date="2026-03-10",
                cache_dir="/unused",
                data_dir="/unused",
                strategies_dir="/unused",
                symbol="btcusdt",
            )

    def test_vacuous_check_passes_when_allow_vacuous_true(self, monkeypatch):
        """allow_vacuous=True acknowledges a deliberately-quiet canary day and
        must not raise even with zero entries in both lanes."""
        from backend_nautilus.backtest import cache_verify as cv

        def _fake_compare(strategy_name, **kwargs):
            return _FakeMatchResult(
                matches=True,
                strategy_name=strategy_name,
                cache_entry_records=[],
                fresh_entry_records=[],
            )

        monkeypatch.setattr(cv, "compare_entry_times", _fake_compare)

        # Must not raise.
        _run_parity_canary(
            canary_strategies=["quiet_strategy"],
            date="2026-03-10",
            cache_dir="/unused",
            data_dir="/unused",
            strategies_dir="/unused",
            symbol="btcusdt",
            allow_vacuous=True,
        )

    def test_non_vacuous_pass_with_default_allow_vacuous_off(self, monkeypatch):
        """Sanity: a canary with real entries in both lanes still passes with
        the default allow_vacuous=False — the guard must not over-trigger."""
        from backend_nautilus.backtest import cache_verify as cv

        def _fake_compare(strategy_name, **kwargs):
            return _FakeMatchResult(matches=True, strategy_name=strategy_name)

        monkeypatch.setattr(cv, "compare_entry_times", _fake_compare)

        # Must not raise — default _FakeMatchResult carries non-empty records.
        _run_parity_canary(
            canary_strategies=["normal_strategy"],
            date="2026-03-10",
            cache_dir="/unused",
            data_dir="/unused",
            strategies_dir="/unused",
            symbol="btcusdt",
        )

    def test_vacuous_check_only_trips_when_all_canaries_are_empty(self, monkeypatch):
        """When ONE of several canaries books real entries, total_entries > 0
        across the whole run — the vacuity guard must not trip."""
        from backend_nautilus.backtest import cache_verify as cv

        def _fake_compare(strategy_name, **kwargs):
            if strategy_name == "quiet_one":
                return _FakeMatchResult(
                    matches=True,
                    strategy_name=strategy_name,
                    cache_entry_records=[],
                    fresh_entry_records=[],
                )
            return _FakeMatchResult(matches=True, strategy_name=strategy_name)

        monkeypatch.setattr(cv, "compare_entry_times", _fake_compare)

        # Must not raise.
        _run_parity_canary(
            canary_strategies=["quiet_one", "active_one"],
            date="2026-03-10",
            cache_dir="/unused",
            data_dir="/unused",
            strategies_dir="/unused",
            symbol="btcusdt",
        )


class TestCliFlagWiring:
    def test_verify_parity_flag_exists_and_defaults_off(self):
        from scripts.build_cache_nautilus import parse_args
        import sys

        old_argv = sys.argv
        try:
            sys.argv = [
                "build_cache_nautilus.py",
                "--from", "2026-03-10", "--to", "2026-03-10",
            ]
            args = parse_args()
        finally:
            sys.argv = old_argv

        assert hasattr(args, "verify_parity")
        assert args.verify_parity is False

    def test_verify_parity_flag_can_be_enabled(self):
        from scripts.build_cache_nautilus import parse_args
        import sys

        old_argv = sys.argv
        try:
            sys.argv = [
                "build_cache_nautilus.py",
                "--from", "2026-03-10", "--to", "2026-03-10",
                "--verify-parity",
            ]
            args = parse_args()
        finally:
            sys.argv = old_argv

        assert args.verify_parity is True

    # ── JD-R2 FIX 3 (cribado-r2-sibling-paths): --allow-vacuous CLI flag ──

    def test_allow_vacuous_flag_exists_and_defaults_off(self):
        """The C1 escape hatch (allow_vacuous param on _run_parity_canary)
        was previously UNREACHABLE from the CLI — main()'s call site
        hardcoded it, and no argparse flag existed. --allow-vacuous must now
        be present in parse_args and default False."""
        from scripts.build_cache_nautilus import parse_args
        import sys

        old_argv = sys.argv
        try:
            sys.argv = [
                "build_cache_nautilus.py",
                "--from", "2026-03-10", "--to", "2026-03-10",
            ]
            args = parse_args()
        finally:
            sys.argv = old_argv

        assert hasattr(args, "allow_vacuous")
        assert args.allow_vacuous is False

    def test_allow_vacuous_flag_can_be_enabled(self):
        from scripts.build_cache_nautilus import parse_args
        import sys

        old_argv = sys.argv
        try:
            sys.argv = [
                "build_cache_nautilus.py",
                "--from", "2026-03-10", "--to", "2026-03-10",
                "--verify-parity", "--allow-vacuous",
            ]
            args = parse_args()
        finally:
            sys.argv = old_argv

        assert args.allow_vacuous is True
