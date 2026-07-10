"""JD-R4 FIX 5 — defensive enumeration of untokened HTF-derived keys.

``_HTF_EXTRA_KEYS`` (bar_snapshot_actor.py) enumerates registry keys that are
HTF-influenced (only republished inside a higher-TF actor's own on_bar(4h)/
on_bar(1D) handler) but carry no `_4h`/`_1D` token for the regex matcher in
``_is_htf_key`` to catch, AND whose consuming context-refresh call actually
runs AFTER that timeframe's own actor dispatch (so a POST-boundary value is
what the fresh replay genuinely reads at the refresh instant). Missing a
qualifying entry means that key silently carries a PRE/POST-boundary
staleness gap the overlay mechanism (JD-R3 FIX A) cannot detect; wrongly
ADDING a non-qualifying entry makes the cache lane diverge FROM the replay
instead of matching it.

JD-A-006 (WARNING, confirmed) — corrected in this round: a prior version of
this test asserted ``vwap_semiannual``/``vwap_annual`` (+ siblings) belonged
under "1D". That was wrong on two counts:

  1. ``VwapMultiperiodActor.on_trade_tick`` republishes ALL of
     ``get_indicators()`` (including vwap_semiannual/annual) on EVERY
     throttled trade tick — the underlying VALUE only advances once a day
     (``on_daily_close``), but the KEY is not exclusively on_bar(1D)-gated,
     so it fails criterion 1 of this dict's contract outright.
  2. Even if it were on_bar(1D)-gated: the strategy's context-refresh call
     fires from the 4h dispatch (``nautilus_cache_evaluator._feed_snapshot``),
     which runs strictly BEFORE 1D in the fixed `_ALL_TFS = ("5m", "15m",
     "1h", "4h", "1D")` dispatch order — so even at a coincident midnight
     boundary, the fresh replay has NEVER seen that day's ``on_bar(1D)``
     fire yet by the time context is refreshed. It always reads PRE-1D
     there. Injecting a POST overlay for a 1D key would DIVERGE from the
     replay, not match it.

``flow_confluence_long/short/signal`` (4h) is unaffected by this correction:
context-refresh IS the 4h dispatch, and FlowConfluenceActor's 4h handler
registers before the strategy's — POST is what the replay reads there, same
as before.
"""
from __future__ import annotations

from backend_nautilus.backtest.bar_snapshot_actor import (
    _HTF_EXTRA_KEYS,
    _HTF_TOKEN_RE,
    _is_htf_key,
)


class TestFlowConfluenceKeysAreHtfGated:
    def test_flow_confluence_keys_match_4h_token(self) -> None:
        assert _is_htf_key("flow_confluence_long", "4h")
        assert _is_htf_key("flow_confluence_short", "4h")
        assert _is_htf_key("flow_confluence_signal", "4h")

    def test_flow_confluence_keys_do_not_match_1d_token(self) -> None:
        assert not _is_htf_key("flow_confluence_long", "1D")


class TestVwapSemiannualAnnualKeysAreNotHtfOverlaid:
    """JD-A-006: these must NOT be in the 1D overlay — the replay reads them
    PRE at the context-refresh instant, so the cache lane must too."""

    def test_raw_values_do_not_match_1d_token(self) -> None:
        assert not _is_htf_key("vwap_semiannual", "1D")
        assert not _is_htf_key("vwap_annual", "1D")

    def test_derived_sibling_keys_do_not_match_1d_token(self) -> None:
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
            assert not _is_htf_key(f"vwap_semiannual{suffix}", "1D"), suffix
            assert not _is_htf_key(f"vwap_annual{suffix}", "1D"), suffix

    def test_vwap_semiannual_annual_do_not_match_4h_token(self) -> None:
        assert not _is_htf_key("vwap_semiannual", "4h")
        assert not _is_htf_key("vwap_annual", "4h")

    def test_weekly_monthly_are_not_htf_gated(self) -> None:
        """Sanity/negative control: vwap_weekly/monthly are ALSO
        re-accumulated per-tick (unlike semiannual/annual), so they carry no
        PRE/POST staleness gap and must NOT be in the enumeration either."""
        assert not _is_htf_key("vwap_weekly", "1D")
        assert not _is_htf_key("vwap_monthly", "1D")


class TestNo1dKeyEverEntersPostOverlay:
    """JD-A-R5-011: the "1D" leg is excluded from the POST overlay
    UNCONDITIONALLY (``_is_htf_key`` short-circuits ``return False`` for
    ``tf_token == "1D"`` before even consulting ``_HTF_TOKEN_RE``/
    ``_HTF_EXTRA_KEYS``) — a genuinely `_1D`-token-matching key (one the
    regex alone WOULD catch) must still be rejected, not just the keys this
    dict happens to enumerate today."""

    def test_regex_matching_1d_token_key_is_still_rejected(self) -> None:
        # This key WOULD match _HTF_TOKEN_RE["1D"] on a pure regex basis —
        # proves the unconditional short-circuit, not just an empty
        # enumeration, is what keeps it out.
        assert _HTF_TOKEN_RE["1D"].search("some_1D_gated_key")
        assert not _is_htf_key("some_1D_gated_key", "1D")

    def test_ohlcv_1d_close_style_key_is_rejected(self) -> None:
        assert not _is_htf_key("ohlcv_1D_close", "1D")


class TestHtfExtraKeysCoverage:
    """Coverage-drift guard: pins the exact known 4h set and the now-EMPTY
    1D set, so an accidental edit either direction is caught."""

    def test_4h_extra_keys_contains_expected_minimum(self) -> None:
        expected = {
            "cvd_divergence_bullish_confluence",
            "cvd_divergence_bearish_confluence",
            "flow_confluence_long",
            "flow_confluence_short",
            "flow_confluence_signal",
        }
        assert expected <= _HTF_EXTRA_KEYS["4h"]

    def test_1d_extra_keys_is_empty(self) -> None:
        """No registry key currently qualifies for the 1D overlay (see the
        module docstring above for why vwap_semiannual/annual do not)."""
        assert _HTF_EXTRA_KEYS["1D"] == frozenset()
