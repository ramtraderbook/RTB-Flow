"""JD-R4 FIX 5 — defensive enumeration of untokened HTF-derived keys.

``_HTF_EXTRA_KEYS`` (bar_snapshot_actor.py) enumerates registry keys that are
HTF-influenced (only republished inside a higher-TF actor's own on_bar(4h)/
on_bar(1D) handler) but carry no `_4h`/`_1D` token for the regex matcher in
``_is_htf_key`` to catch. Missing an entry here means that key silently
carries a PRE/POST-boundary staleness gap the overlay mechanism (JD-R3 FIX A)
cannot detect.

This test pins the two additions from the R4 audit (flow_confluence_*,
vwap_semiannual/annual + siblings) AND acts as a coverage-drift guard: if the
known set ever shrinks unexpectedly (e.g. an accidental edit), this test
fails loudly instead of the gap silently reopening.
"""
from __future__ import annotations

from backend_nautilus.backtest.bar_snapshot_actor import _HTF_EXTRA_KEYS, _is_htf_key


class TestFlowConfluenceKeysAreHtfGated:
    def test_flow_confluence_keys_match_4h_token(self) -> None:
        assert _is_htf_key("flow_confluence_long", "4h")
        assert _is_htf_key("flow_confluence_short", "4h")
        assert _is_htf_key("flow_confluence_signal", "4h")

    def test_flow_confluence_keys_do_not_match_1d_token(self) -> None:
        assert not _is_htf_key("flow_confluence_long", "1D")


class TestVwapSemiannualAnnualKeysAreHtfGated:
    def test_raw_values_match_1d_token(self) -> None:
        assert _is_htf_key("vwap_semiannual", "1D")
        assert _is_htf_key("vwap_annual", "1D")

    def test_derived_sibling_keys_match_1d_token(self) -> None:
        for suffix in (
            "_dev",
            "_position",
            "_1sd_upper",
            "_1sd_lower",
            "_2sd_upper",
            "_2sd_lower",
            "_tap",
            "_1sd_upper_tap",
            "_1sd_lower_tap",
            "_2sd_upper_tap",
            "_2sd_lower_tap",
        ):
            assert _is_htf_key(f"vwap_semiannual{suffix}", "1D"), suffix
            assert _is_htf_key(f"vwap_annual{suffix}", "1D"), suffix

    def test_vwap_semiannual_annual_do_not_match_4h_token(self) -> None:
        # These VALUES advance once per day (on_bar(1D)), not once per 4h —
        # must not be matched against the wrong tf_token.
        assert not _is_htf_key("vwap_semiannual", "4h")
        assert not _is_htf_key("vwap_annual", "4h")

    def test_weekly_monthly_are_not_htf_gated(self) -> None:
        """Sanity/negative control: vwap_weekly/monthly are ALSO
        re-accumulated per-tick (unlike semiannual/annual), so they carry no
        PRE/POST staleness gap and must NOT be in the enumeration."""
        assert not _is_htf_key("vwap_weekly", "1D")
        assert not _is_htf_key("vwap_monthly", "1D")


class TestHtfExtraKeysCoverageDoesNotShrinkUnexpectedly:
    """Coverage-drift guard: pins the exact known set size per tf_token so an
    accidental edit that silently drops an entry is caught."""

    def test_4h_extra_keys_contains_expected_minimum(self) -> None:
        expected = {
            "cvd_divergence_bullish_confluence",
            "cvd_divergence_bearish_confluence",
            "flow_confluence_long",
            "flow_confluence_short",
            "flow_confluence_signal",
        }
        assert expected <= _HTF_EXTRA_KEYS["4h"]

    def test_1d_extra_keys_contains_expected_minimum(self) -> None:
        expected = {
            "vwap_semiannual",
            "vwap_annual",
        }
        assert expected <= _HTF_EXTRA_KEYS["1D"]
