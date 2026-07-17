"""JD PROMPT B r3 round-3 (dual-judge CRITICAL) — W1+W3 wedge fix.

Defect (verified against code, `backend_nautilus/signals/yaml_signal_strategy.py`
`_handle_exit_rejection`):

  W1 (~4310-4319) added a fall-through: when a terminal bracket leg IS the
  pending exit's own order (`_pending_exit_is_this_terminal_leg`,
  close_pct >= 100), the bracket id is cleared and control falls into the
  shared retry block, which for `close_pct >= 100` calls
  `self.close_all_positions(...)` (~4419-4421) WITHOUT ever re-stamping
  `pending["exit_client_order_id"]` to the newly-submitted close order (that
  order's cid is not even obtainable — `close_all_positions()` returns
  `None`/`void`, verified against
  `.venv-nautilus/Lib/site-packages/nautilus_trader/trading/strategy.pyx`
  line 1418).

  W3 (~4380-4393) added a guard: if `client_order_id is not None` AND
  `pending.get("exit_client_order_id")` is present AND differs from it, log
  a WARNING and `return` WITHOUT touching `_native_exit_rejection_count`.

  The wedge: after W1's first re-assert, `exit_client_order_id` STILL holds
  the ORIGINAL (now-dead) bracket leg's cid (never cleared/re-stamped). When
  the newly-submitted close order is ITSELF rejected/canceled/expired, its
  cid differs from that stale stamp -> W3's guard fires -> `return`s without
  incrementing the retry counter and without retrying. The retry ceiling and
  its terminal CRITICAL "manual intervention required" escalation become
  PERMANENTLY UNREACHABLE for this shape. The position is SL-unprotected
  (bracket id cleared) and OPEN, and the strategy silently stops trying to
  flatten it after attempt 1/3 — WORSE than pre-diff behavior, where every
  terminal event consumed budget and eventually escalated CRITICAL.

Fix: after a full-close (`close_pct >= 100`) re-assert via
`close_all_positions()`, CLEAR `pending["exit_client_order_id"]` (set it to
`None`) instead of leaving the stale dead-leg cid in place. `close_pct >= 100`
never routes through `_resubmit_pending_partial_exit`'s cache lookup (that
method is only invoked for `close_pct < 100`), so this clear cannot affect
that unrelated re-stamp-on-success pattern. With the stamp cleared, W3's
guard (`_pending_own_cid is not None and ...`) no longer fires for the
SUBSEQUENT terminal event of this close attempt — the existing fail-closed
default (an event with `pending["exit_client_order_id"] is None` is
ambiguous, not "provably unrelated", so it falls through into the retry
path) takes back over, restoring pre-diff safety: the event consumes budget,
and repeated failures still reach the ceiling + CRITICAL escalation.

Each test below is written to FAIL against the CURRENT (buggy) code.

Run via .venv-nautilus ONLY:
    ./.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_jd_promptb_r3_wedge_full_close_retry.py -v

Collection isolation: pytest.ini sets testpaths = backend/tests, so this file
(under backend_nautilus/tests/) is NOT collected by a bare `pytest` run —
pass the path explicitly.
"""
from __future__ import annotations

from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    _MAX_EXIT_REJECTION_RETRIES,
)

from backend_nautilus.tests.test_liquidation_halt_golden import _bare_liquidation_strategy
from backend_nautilus.tests.test_native_exit_rejection import _CidRejectedEvent


def _pending_full_close_exit_for_leg(cid: str, close_pct: float = 100.0) -> dict:
    """Shape a `_pending_native_exit` dict as set by a bracket SL/TP2
    terminal-close fill (source="bracket_fill") whose OWN order is the
    exact leg identified by `cid` — the precise W1 seam, mirrored from
    `test_jd_promptb_r3_bracket_cid_routing.py`."""
    return {
        "reason": "stop_loss",
        "intended_price": 100.0,
        "close_pct": close_pct,
        "direction": "LONG",
        "quantity": 1.0,
        "source": "bracket_fill",
        "exit_client_order_id": cid,
    }


class TestWedgeSecondTerminalEventAfterFullCloseReassertStillRetries:
    def test_second_terminal_event_with_reassert_own_new_cid_increments_and_reasserts(
        self,
    ) -> None:
        """The wedge, end to end: a W1-shaped terminal event re-asserts
        close_all_positions (attempt 1). The newly-submitted close order is
        itself rejected next (carrying a DIFFERENT cid than the original
        dead bracket leg — exactly what a real venue event would report).
        This SECOND terminal event must increment the retry count to 2 and
        re-assert close_all_positions again — NOT be swallowed by W3's
        mismatch guard.

        RED against current code: `exit_client_order_id` is never cleared
        after the first close_all_positions() re-assert, so it still holds
        "SL-CID-WEDGE" (the original dead leg). The second event's cid
        ("CLOSE-RETRY-CID-1") differs -> W3's guard fires -> `return`
        without incrementing the count and without a second close call.
        """
        strat = _bare_liquidation_strategy(side="LONG")
        strat._pending_native_entry = None
        strat._bracket_sl_id = "SL-CID-WEDGE"
        strat._pending_native_exit = _pending_full_close_exit_for_leg("SL-CID-WEDGE")
        strat._native_exit_rejection_count = 0
        strat._instrument_id = "BTCUSDT-PERP.BINANCE"

        close_calls: list = []
        strat.close_all_positions = lambda iid: close_calls.append(iid)

        # Terminal event #1: the SL leg itself dies (W1 shape). Re-asserts
        # close_all_positions (attempt 1/3), clears the bracket id.
        YAMLSignalStrategy.on_order_rejected(strat, _CidRejectedEvent("SL-CID-WEDGE"))

        assert strat._bracket_sl_id is None
        assert close_calls == ["BTCUSDT-PERP.BINANCE"]
        assert strat._native_exit_rejection_count == 1

        # Terminal event #2: the just-submitted close order itself is
        # rejected, carrying its OWN (different) cid — this is the wedge.
        YAMLSignalStrategy.on_order_rejected(
            strat, _CidRejectedEvent("CLOSE-RETRY-CID-1")
        )

        assert strat._native_exit_rejection_count == 2, (
            "a second terminal event for the SAME full-close attempt must "
            "still consume retry budget, not be swallowed by the stale-cid "
            "mismatch guard"
        )
        assert close_calls == [
            "BTCUSDT-PERP.BINANCE",
            "BTCUSDT-PERP.BINANCE",
        ], "the second terminal event must still re-assert close_all_positions"


class TestWedgeRetryCeilingStillReachable:
    def test_repeated_terminal_events_reach_ceiling_and_escalate_critical(
        self, caplog
    ) -> None:
        """Repeat the wedge shape until `_MAX_EXIT_REJECTION_RETRIES` is
        exceeded — the terminal CRITICAL "manual intervention required"
        escalation must fire. Before the fix this ceiling was permanently
        unreachable (every retry after the first was silently swallowed).
        """
        import logging

        strat = _bare_liquidation_strategy(side="LONG")
        strat._pending_native_entry = None
        strat._bracket_sl_id = "SL-CID-CEIL"
        strat._pending_native_exit = _pending_full_close_exit_for_leg("SL-CID-CEIL")
        strat._native_exit_rejection_count = 0
        strat._instrument_id = "BTCUSDT-PERP.BINANCE"

        close_calls: list = []
        strat.close_all_positions = lambda iid: close_calls.append(iid)

        # Event 1: the original bracket leg dies (W1 shape) -> attempt 1/3.
        YAMLSignalStrategy.on_order_rejected(strat, _CidRejectedEvent("SL-CID-CEIL"))
        assert strat._native_exit_rejection_count == 1

        # Events 2..N: each subsequent retry's own close order dies with a
        # freshly different cid, exactly like a real venue would report.
        for attempt in range(2, _MAX_EXIT_REJECTION_RETRIES + 1):
            YAMLSignalStrategy.on_order_rejected(
                strat, _CidRejectedEvent(f"CLOSE-RETRY-CID-{attempt}")
            )
            assert strat._native_exit_rejection_count == attempt

        assert strat._native_exit_rejection_count == _MAX_EXIT_REJECTION_RETRIES
        assert len(close_calls) == _MAX_EXIT_REJECTION_RETRIES

        # One more terminal event must push past the ceiling and escalate.
        with caplog.at_level(logging.CRITICAL, logger="backend_nautilus.signals.yaml_signal_strategy"):
            YAMLSignalStrategy.on_order_rejected(
                strat,
                _CidRejectedEvent(f"CLOSE-RETRY-CID-{_MAX_EXIT_REJECTION_RETRIES + 1}"),
            )

        assert strat._native_exit_rejection_count == _MAX_EXIT_REJECTION_RETRIES + 1
        assert any(
            "manual intervention required" in rec.message.lower()
            and "retry ceiling" in rec.message.lower()
            for rec in caplog.records
        ), "the retry ceiling CRITICAL escalation must fire once budget is exhausted"
        # The ceiling branch returns WITHOUT a further close_all_positions call.
        assert len(close_calls) == _MAX_EXIT_REJECTION_RETRIES


class TestW3StillRefusesGenuinelyUnrelatedCid:
    def test_unrelated_cid_against_still_valid_pending_stamp_is_still_refused(
        self,
    ) -> None:
        """W3 non-regression: a NON full-close-reassert pending exit (its own
        cid stamp is still valid/untouched — the ordinary `_submit_native_exit`
        shape, unrelated to the W1 wedge) must still have a genuinely
        mismatched stray cid refused WITHOUT burning retry budget. This
        proves the fix does not simply delete W3 — the guard still protects
        the ordinary (non-wedge) case where the stamp is legitimately fresh
        and still points at a real in-flight order."""
        strat = _bare_liquidation_strategy(side="LONG")
        strat._pending_native_entry = None
        strat._pending_native_exit = {
            "reason": "condition_exit",
            "intended_price": 100.0,
            "close_pct": 100.0,
            "direction": "LONG",
            "quantity": 1.0,
            "exit_client_order_id": "REAL-EXIT-CID",
        }
        strat._native_exit_rejection_count = 0
        strat._instrument_id = "BTCUSDT-PERP.BINANCE"

        close_calls: list = []
        strat.close_all_positions = lambda iid: close_calls.append(iid)

        YAMLSignalStrategy.on_order_rejected(
            strat, _CidRejectedEvent("STRAY-UNRELATED-CID")
        )

        assert strat._native_exit_rejection_count == 0
        assert close_calls == []
        # The still-valid pending stamp must be untouched by this refusal.
        assert strat._pending_native_exit["exit_client_order_id"] == "REAL-EXIT-CID"
