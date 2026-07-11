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
    ):
        self.matches = matches
        self.strategy_name = strategy_name
        self.only_in_cache = [] if matches else [1.0]
        self.only_in_fresh = []
        self.direction_mismatches = direction_mismatches or []
        self.price_mismatches = price_mismatches or []
        self.count_mismatches = count_mismatches or []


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
