"""`_assert_layering_trust_tier_safe()` tests — JD round1 LIVE-RAIL fix #4.

Pure gate-function tests, mirrors the pattern in
`test_robustness_receipt_gate.py` (`import scripts.run_live_nautilus as
runner`) and `test_run_live_layering_wiring.py`. No Nautilus TradingNode,
no network, no subprocess.
"""
from __future__ import annotations

import logging

import pytest

import scripts.run_live_nautilus as runner


class TestLayeringTrustTierGate:
    def test_refuses_by_default_fail_closed(self, caplog):
        with caplog.at_level(logging.ERROR, logger="live.feed_coverage"):
            with pytest.raises(runner.LayeringTrustTierError) as excinfo:
                runner._assert_layering_trust_tier_safe(False)
        assert "SCREENING-TIER DEPTH BLOCK" in excinfo.value.message
        assert any("SCREENING-TIER DEPTH BLOCK" in r.getMessage() for r in caplog.records)

    def test_allows_with_explicit_override_and_logs_loud_warning(self, caplog):
        with caplog.at_level(logging.WARNING, logger="live.feed_coverage"):
            runner._assert_layering_trust_tier_safe(True)  # must not raise
        assert any(
            r.levelno == logging.WARNING and "OVERRIDE ACTIVE" in r.getMessage()
            for r in caplog.records
        )

    def test_error_is_a_systemexit_subclass(self):
        assert issubclass(runner.LayeringTrustTierError, SystemExit)


class TestCliFlagWiring:
    def test_allow_screening_depth_live_flag_defaults_false(self):
        # Parse a minimal argv and inspect the namespace attribute the gate
        # call site reads via getattr().
        import sys as _sys
        old_argv = _sys.argv
        try:
            _sys.argv = ["run_live_nautilus.py", "--strategy", "does_not_matter"]
            parsed = runner.parse_args()
        finally:
            _sys.argv = old_argv
        assert getattr(parsed, "allow_screening_depth_live", None) is False

    def test_allow_screening_depth_live_flag_can_be_set(self):
        import sys as _sys
        old_argv = _sys.argv
        try:
            _sys.argv = [
                "run_live_nautilus.py", "--strategy", "does_not_matter",
                "--allow-screening-depth-live",
            ]
            parsed = runner.parse_args()
        finally:
            _sys.argv = old_argv
        assert parsed.allow_screening_depth_live is True
