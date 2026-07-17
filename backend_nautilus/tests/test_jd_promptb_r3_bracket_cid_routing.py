"""JD PROMPT B r3 — fix N1/N2: `_handle_exit_rejection` must route a
venue-initiated terminal event by CLIENT ORDER ID FIRST, before deciding
what kind of event this is.

Defect (verified against code, backend_nautilus/signals/yaml_signal_strategy.py
`_handle_exit_rejection`, ~4171-4238): the F2 bracket-id clearing (lines 4207/
4223) lives INSIDE `if self._pending_native_exit is None:`. When a bracket
TP1 partial fill has already set `_pending_native_exit` (source=
"bracket_fill") and the venue THEN kills the bracket SL/TP order, the clear
is skipped entirely — the handler falls through to the retry-counter
increment instead.

  N1 — `_bracket_sl_id`/`_bracket_tp1_id`/`_bracket_tp2_id` stays STALE.
       `_liq_bracket_sl_stands_down` (gated on `_bracket_sl_id is not None`)
       then defers to the dead order and SUPPRESSES a real liquidation halt
       on an now-UNPROTECTED position — inflating backtest PnL.
  N2 — the bracket leg's death instead burns a retry against the UNRELATED
       pending exit (`_native_exit_rejection_count += 1`), and can trigger a
       spurious resubmit of an exit the venue never rejected.

Fix: route by client_order_id match against the tracked bracket ids FIRST,
regardless of `_pending_native_exit`'s state. Only if the cid does not match
any bracket leg do we fall through to the pending-exit-state decision (None
-> entry-rollback/no-op; non-None -> retry).

Each test below is written to FAIL against the CURRENT (buggy) code — not
merely when the F2 clearing lines are deleted, but with the wrapping `if
self._pending_native_exit is None:` guard fully IN PLACE (that guard is
itself the defect: a non-None `_pending_native_exit` must never skip the
bracket-id routing).

MUST run under .venv-nautilus:
    ./.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_jd_promptb_r3_bracket_cid_routing.py -v

Collection isolation: pytest.ini sets testpaths = backend/tests, so this file
(under backend_nautilus/tests/) is NOT collected by a bare `pytest` run —
pass the path explicitly.
"""
from __future__ import annotations

from types import SimpleNamespace

from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

from backend_nautilus.tests.test_liquidation_halt_golden import _bare_liquidation_strategy
from backend_nautilus.tests.test_native_exit_rejection import _CidRejectedEvent


def _pending_bracket_fill_exit(intended_price: float = 100.0) -> dict:
    """Shape a `_pending_native_exit` dict as set by a bracket TP1 partial
    fill (source="bracket_fill") — the exact seam N1/N2 exploit."""
    return {
        "reason": "bracket_fill",
        "intended_price": intended_price,
        "close_pct": 50.0,
        "direction": "LONG",
        "quantity": 0.5,
    }


# ═══════════════════════════════════════════════════════════════════════
# N1 — bracket-id clearing must fire regardless of `_pending_native_exit`.
# ═══════════════════════════════════════════════════════════════════════


class TestN1BracketIdClearedEvenWithPendingExitActive:
    def test_venue_rejected_sl_clears_id_with_pending_exit_active(self) -> None:
        """RED against current code: with `_pending_native_exit` non-None,
        the wrapping guard at line 4171 skips the F2 clear entirely and
        `_bracket_sl_id` stays stale."""
        strat = _bare_liquidation_strategy(side="LONG")
        strat._pending_native_entry = None
        strat._bracket_sl_id = "SL-CID-1"
        strat._pending_native_exit = _pending_bracket_fill_exit()
        strat._native_exit_rejection_count = 0

        YAMLSignalStrategy.on_order_rejected(strat, _CidRejectedEvent("SL-CID-1"))

        assert strat._bracket_sl_id is None

    def test_venue_canceled_tp1_clears_id_with_pending_exit_active(self) -> None:
        strat = _bare_liquidation_strategy(side="LONG")
        strat._pending_native_entry = None
        strat._bracket_sl_id = None
        strat._bracket_tp1_id = "TP1-CID-1"
        strat._pending_native_exit = _pending_bracket_fill_exit()
        strat._native_exit_rejection_count = 0

        YAMLSignalStrategy.on_order_canceled(strat, _CidRejectedEvent("TP1-CID-1"))

        assert strat._bracket_tp1_id is None

    def test_standdown_refuses_after_bracket_terminal_event_with_pending_exit_active(
        self,
    ) -> None:
        """End-to-end lock (the consequence that actually matters): WITH a
        working `_bracket_sl_id` the breached SL stands the liquidation halt
        down. After the venue kills that SL order WHILE a pending exit is
        active (the exact N1 seam), the SAME snapshot/bar must NO LONGER
        stand down — a real liquidation on the now-unprotected position must
        be allowed to fire.

        RED against current code: the stale id survives the terminal event
        (guard skipped), so stand-down keeps incorrectly returning True."""
        strat = _bare_liquidation_strategy(
            side="LONG", entry_price=50_000.0, entry_quantity=1.0,
            entry_fee=20.0, equity=2_000.0,
        )
        strat._pending_native_entry = None
        strat._native_bracket_exits = True
        snapshot = strat._compute_liq_snapshot()
        liq = snapshot["liq"]
        sl = liq + 500.0
        strat._current_position = SimpleNamespace(current_sl=sl, tp1_price=None)
        strat._bracket_sl_id = "SL-CID-2"

        assert strat._liq_bracket_sl_stands_down(
            snapshot, bar_low=liq - 1.0, bar_high=50_100.0
        ) is True

        # A bracket TP1 partial fill has already set the pending exit — this
        # is the state under which N1 previously suppressed the clear.
        strat._pending_native_exit = _pending_bracket_fill_exit(intended_price=sl)
        strat._native_exit_rejection_count = 0

        YAMLSignalStrategy.on_order_rejected(strat, _CidRejectedEvent("SL-CID-2"))

        assert strat._bracket_sl_id is None
        assert strat._liq_bracket_sl_stands_down(
            snapshot, bar_low=liq - 1.0, bar_high=50_100.0
        ) is False


# ═══════════════════════════════════════════════════════════════════════
# N2 — a bracket leg's terminal event must not burn the UNRELATED pending
# exit's retry budget nor trigger its resubmit.
# ═══════════════════════════════════════════════════════════════════════


class TestN2BracketLegDoesNotBurnPendingExitRetry:
    def test_bracket_sl_rejected_does_not_increment_retry_count(self) -> None:
        """RED against current code: with `_pending_native_exit` set, the
        current handler falls through past the (guarded, thus skipped)
        bracket-id branch straight into `self._native_exit_rejection_count
        += 1` — burning a retry that belongs to an unrelated pending exit."""
        strat = _bare_liquidation_strategy(side="LONG")
        strat._pending_native_entry = None
        strat._bracket_sl_id = "SL-CID-3"
        strat._pending_native_exit = _pending_bracket_fill_exit()
        strat._native_exit_rejection_count = 0
        strat._instrument_id = "BTCUSDT-PERP.BINANCE"

        close_calls: list = []
        strat.close_all_positions = lambda iid: close_calls.append(iid)
        resubmit_calls: list = []
        strat._resubmit_pending_partial_exit = (
            lambda *a, **k: resubmit_calls.append((a, k))
        )

        YAMLSignalStrategy.on_order_rejected(strat, _CidRejectedEvent("SL-CID-3"))

        assert strat._native_exit_rejection_count == 0, (
            "a bracket leg's terminal event must not burn the pending "
            "exit's retry budget"
        )
        assert close_calls == [], "must not re-assert close on an unrelated bracket-leg event"
        assert resubmit_calls == [], "must not resubmit the unrelated pending exit"

    def test_bracket_tp2_expired_does_not_increment_retry_count_or_resubmit(self) -> None:
        strat = _bare_liquidation_strategy(side="LONG")
        strat._pending_native_entry = None
        strat._bracket_tp2_id = "TP2-CID-3"
        strat._pending_native_exit = _pending_bracket_fill_exit()
        strat._native_exit_rejection_count = 0
        strat._instrument_id = "BTCUSDT-PERP.BINANCE"

        close_calls: list = []
        strat.close_all_positions = lambda iid: close_calls.append(iid)
        resubmit_calls: list = []
        strat._resubmit_pending_partial_exit = (
            lambda *a, **k: resubmit_calls.append((a, k))
        )

        YAMLSignalStrategy.on_order_expired(strat, _CidRejectedEvent("TP2-CID-3"))

        assert strat._native_exit_rejection_count == 0
        assert close_calls == []
        assert resubmit_calls == []
        assert strat._bracket_tp2_id is None


# ═══════════════════════════════════════════════════════════════════════
# Routine-cancel guard must still short-circuit BEFORE the new bracket-cid
# routing — our own `_cancel_bracket_orders` cancels are never
# venue-initiated, regardless of `_pending_native_exit` state.
# ═══════════════════════════════════════════════════════════════════════


class TestRoutineCancelStillShortCircuitsFirst:
    def test_routine_bracket_cancel_ignored_even_with_pending_exit_active(self) -> None:
        strat = _bare_liquidation_strategy(side="LONG")
        strat._pending_native_entry = None
        strat._bracket_sl_id = "SL-CID-4"
        strat._native_routine_cancel_ids = {"SL-CID-4"}
        strat._pending_native_exit = _pending_bracket_fill_exit()
        strat._native_exit_rejection_count = 0
        strat._instrument_id = "BTCUSDT-PERP.BINANCE"

        close_calls: list = []
        strat.close_all_positions = lambda iid: close_calls.append(iid)

        YAMLSignalStrategy.on_order_canceled(strat, _CidRejectedEvent("SL-CID-4"))

        # Routine guard fires first and returns — id untouched by THIS path
        # (real-world eager clearing happens in `_cancel_bracket_orders`
        # itself, not here), no retry burned, no re-assert.
        assert strat._bracket_sl_id == "SL-CID-4"
        assert strat._native_exit_rejection_count == 0
        assert close_calls == []
        assert "SL-CID-4" not in strat._native_routine_cancel_ids


# ═══════════════════════════════════════════════════════════════════════
# Regression — the pre-existing pending-is-None path (F2) must keep
# behaving identically. Direct duplication kept minimal; the authoritative
# lock is TestF2BracketIdClearedOnTerminalEvent in
# test_jd_promptb_r2_regression_locks.py, re-asserted here as a smoke check.
# ═══════════════════════════════════════════════════════════════════════


class TestF2StillHoldsWithPendingExitNone:
    def test_venue_rejected_sl_clears_id_with_no_pending_exit(self) -> None:
        strat = _bare_liquidation_strategy(side="LONG")
        strat._pending_native_entry = None
        strat._bracket_sl_id = "SL-CID-5"
        strat._pending_native_exit = None

        YAMLSignalStrategy.on_order_rejected(strat, _CidRejectedEvent("SL-CID-5"))

        assert strat._bracket_sl_id is None


# ═══════════════════════════════════════════════════════════════════════
# W1 (JD PROMPT B r3, round-2 blind judge) — a bracket leg that is ALSO the
# pending exit's OWN order must, after the id-clear above, still re-assert
# close_all_positions when its close_pct >= 100 (mirrors the retry path's
# exact decision at the bottom of `_handle_exit_rejection`). The N1 fix
# correctly restored the liquidation-arming id clear but, by returning
# unconditionally, dropped the close re-assert the OLD (pre-N1) code used
# to perform via fallthrough into the retry/ceiling machinery for this
# exact related case. This must NOT regress the N2 fix: an UNRELATED
# bracket leg (pending's own exit_client_order_id differs from the
# terminal cid, or is absent) must still return immediately with no
# re-assert and no retry-count increment — see TestN2 above, unchanged.
# ═══════════════════════════════════════════════════════════════════════


def _pending_full_close_exit_for_leg(cid: str, close_pct: float = 100.0) -> dict:
    """Shape a `_pending_native_exit` dict as set by a bracket SL/TP2
    terminal-close fill (source="bracket_fill") whose OWN order is the
    exact leg identified by `cid` — the precise W1 seam."""
    return {
        "reason": "stop_loss",
        "intended_price": 100.0,
        "close_pct": close_pct,
        "direction": "LONG",
        "quantity": 1.0,
        "source": "bracket_fill",
        "exit_client_order_id": cid,
    }


class TestW1CloseReassertedWhenTerminalLegIsThePendingExitItself:
    def test_sl_rejected_full_close_pending_reasserts_close(self) -> None:
        """RED against current code: even though the SL leg IS the pending
        exit's own order (close_pct=100), the current code returns right
        after the id-clear and NEVER calls close_all_positions."""
        strat = _bare_liquidation_strategy(side="LONG")
        strat._pending_native_entry = None
        strat._bracket_sl_id = "SL-CID-W1"
        strat._pending_native_exit = _pending_full_close_exit_for_leg("SL-CID-W1")
        strat._native_exit_rejection_count = 0
        strat._instrument_id = "BTCUSDT-PERP.BINANCE"

        close_calls: list = []
        strat.close_all_positions = lambda iid: close_calls.append(iid)

        YAMLSignalStrategy.on_order_rejected(strat, _CidRejectedEvent("SL-CID-W1"))

        assert strat._bracket_sl_id is None, "id must still be cleared (N1 must not regress)"
        assert close_calls == ["BTCUSDT-PERP.BINANCE"], (
            "a terminal full-close leg that IS the pending exit's own order "
            "must still re-assert close_all_positions"
        )

    def test_sl_rejected_full_close_pending_leaves_liq_standdown_disarmed(self) -> None:
        """End-to-end: the id clear must still correctly disarm
        `_liq_bracket_sl_stands_down`, exactly like the N1 test above, even
        though this case ALSO re-asserts the close."""
        strat = _bare_liquidation_strategy(
            side="LONG", entry_price=50_000.0, entry_quantity=1.0,
            entry_fee=20.0, equity=2_000.0,
        )
        strat._pending_native_entry = None
        strat._native_bracket_exits = True
        snapshot = strat._compute_liq_snapshot()
        liq = snapshot["liq"]
        sl = liq + 500.0
        strat._current_position = SimpleNamespace(current_sl=sl, tp1_price=None)
        strat._bracket_sl_id = "SL-CID-W1B"

        assert strat._liq_bracket_sl_stands_down(
            snapshot, bar_low=liq - 1.0, bar_high=50_100.0
        ) is True

        strat._pending_native_exit = _pending_full_close_exit_for_leg("SL-CID-W1B")
        strat._native_exit_rejection_count = 0
        strat.close_all_positions = lambda iid: None

        YAMLSignalStrategy.on_order_rejected(strat, _CidRejectedEvent("SL-CID-W1B"))

        assert strat._bracket_sl_id is None
        assert strat._liq_bracket_sl_stands_down(
            snapshot, bar_low=liq - 1.0, bar_high=50_100.0
        ) is False

    def test_tp2_canceled_full_close_pending_reasserts_close(self) -> None:
        """Same fix, TP2 leg (also a full-close leg by design)."""
        strat = _bare_liquidation_strategy(side="LONG")
        strat._pending_native_entry = None
        strat._bracket_tp2_id = "TP2-CID-W1"
        strat._pending_native_exit = _pending_full_close_exit_for_leg("TP2-CID-W1")
        strat._native_exit_rejection_count = 0
        strat._instrument_id = "BTCUSDT-PERP.BINANCE"

        close_calls: list = []
        strat.close_all_positions = lambda iid: close_calls.append(iid)

        YAMLSignalStrategy.on_order_canceled(strat, _CidRejectedEvent("TP2-CID-W1"))

        assert strat._bracket_tp2_id is None
        assert close_calls == ["BTCUSDT-PERP.BINANCE"]

    def test_partial_leg_close_pct_below_100_does_not_reassert_close(self) -> None:
        """The candidate condition explicitly requires close_pct >= 100 — a
        TP1 partial leg that is also (unusually) the pending exit's own cid
        but with close_pct < 100 must NOT trigger this close re-assert path
        (out of W1's scope; must behave exactly as before: clear + return)."""
        strat = _bare_liquidation_strategy(side="LONG")
        strat._pending_native_entry = None
        strat._bracket_tp1_id = "TP1-CID-W1"
        strat._pending_native_exit = _pending_full_close_exit_for_leg(
            "TP1-CID-W1", close_pct=50.0
        )
        strat._native_exit_rejection_count = 0
        strat._instrument_id = "BTCUSDT-PERP.BINANCE"

        close_calls: list = []
        strat.close_all_positions = lambda iid: close_calls.append(iid)
        resubmit_calls: list = []
        strat._resubmit_pending_partial_exit = (
            lambda *a, **k: resubmit_calls.append((a, k))
        )

        YAMLSignalStrategy.on_order_rejected(strat, _CidRejectedEvent("TP1-CID-W1"))

        assert strat._bracket_tp1_id is None
        assert close_calls == []
        assert resubmit_calls == []


# ═══════════════════════════════════════════════════════════════════════
# W3 (JD PROMPT B r3, round-2 blind judge) — a terminal event whose cid
# matches NOTHING we track (not comp-flatten, not routine-cancel, not any
# bracket leg id, and NOT the pending exit's own order) must not burn the
# UNRELATED pending exit's retry budget nor trigger a resubmit/re-assert
# for an exit the venue never actually rejected.
# ═══════════════════════════════════════════════════════════════════════


def _pending_plain_exit(cid: str = "REAL-EXIT-CID") -> dict:
    """Shape a `_pending_native_exit` dict as set by a genuine (non-bracket)
    exit order submitted via `_submit_native_exit`, already P3-stamped with
    its OWN client_order_id."""
    return {
        "reason": "condition_exit",
        "intended_price": 100.0,
        "close_pct": 100.0,
        "direction": "LONG",
        "quantity": 1.0,
        "exit_client_order_id": cid,
    }


class TestW3UnmatchedCidDoesNotBurnUnrelatedPendingExitRetryBudget:
    def test_unknown_cid_with_active_pending_exit_does_not_increment_retry_count(
        self,
    ) -> None:
        """RED against current code: an unrelated stray cid (matches no
        bracket id, no comp-flatten id, no routine-cancel id, and is NOT the
        pending exit's own cid) still falls straight into
        `self._native_exit_rejection_count += 1` and re-asserts
        close_all_positions for an exit the venue never rejected."""
        strat = _bare_liquidation_strategy(side="LONG")
        strat._pending_native_entry = None
        strat._pending_native_exit = _pending_plain_exit("REAL-EXIT-CID")
        strat._native_exit_rejection_count = 0
        strat._instrument_id = "BTCUSDT-PERP.BINANCE"

        close_calls: list = []
        strat.close_all_positions = lambda iid: close_calls.append(iid)
        resubmit_calls: list = []
        strat._resubmit_pending_partial_exit = (
            lambda *a, **k: resubmit_calls.append((a, k))
        )

        YAMLSignalStrategy.on_order_rejected(strat, _CidRejectedEvent("STRAY-UNKNOWN-CID"))

        assert strat._native_exit_rejection_count == 0, (
            "an unmatched cid must not consume the unrelated pending exit's "
            "retry budget"
        )
        assert close_calls == []
        assert resubmit_calls == []

    def test_stale_already_cleared_bracket_id_does_not_burn_retry_budget(self) -> None:
        """Same guard: a cid that USED TO be a bracket leg id but was already
        cleared by an earlier terminal event (so it matches nothing tracked
        NOW) must not burn an unrelated pending exit's retry either."""
        strat = _bare_liquidation_strategy(side="LONG")
        strat._pending_native_entry = None
        strat._bracket_sl_id = None  # already cleared earlier
        strat._pending_native_exit = _pending_plain_exit("REAL-EXIT-CID")
        strat._native_exit_rejection_count = 0
        strat._instrument_id = "BTCUSDT-PERP.BINANCE"

        close_calls: list = []
        strat.close_all_positions = lambda iid: close_calls.append(iid)

        YAMLSignalStrategy.on_order_expired(strat, _CidRejectedEvent("SL-CID-ALREADY-DEAD"))

        assert strat._native_exit_rejection_count == 0
        assert close_calls == []

    def test_matching_cid_still_retries_normally(self) -> None:
        """Sanity/non-regression: when the terminal event's cid DOES match
        the pending exit's own order, the normal retry path must still
        fire exactly as before (this is the legitimate case W3 must not
        break)."""
        strat = _bare_liquidation_strategy(side="LONG")
        strat._pending_native_entry = None
        strat._pending_native_exit = _pending_plain_exit("REAL-EXIT-CID")
        strat._native_exit_rejection_count = 0
        strat._instrument_id = "BTCUSDT-PERP.BINANCE"

        close_calls: list = []
        strat.close_all_positions = lambda iid: close_calls.append(iid)

        YAMLSignalStrategy.on_order_rejected(strat, _CidRejectedEvent("REAL-EXIT-CID"))

        assert strat._native_exit_rejection_count == 1
        assert close_calls == ["BTCUSDT-PERP.BINANCE"]

    def test_missing_client_order_id_stays_fail_closed_unchanged(self) -> None:
        """Deliberate NON-fix: an event with NO client_order_id at all
        cannot be attributed either way, so the existing fail-closed
        behavior (treat as possibly-ours, keep retrying) must be preserved
        UNCHANGED — this is the pre-existing `_FakeRejectedEvent` path
        already covered extensively in test_native_exit_rejection.py,
        re-asserted here for locality with the other W3 cases."""
        from backend_nautilus.tests.test_native_exit_rejection import _FakeRejectedEvent

        strat = _bare_liquidation_strategy(side="LONG")
        strat._pending_native_entry = None
        strat._pending_native_exit = _pending_plain_exit("REAL-EXIT-CID")
        strat._native_exit_rejection_count = 0
        strat._instrument_id = "BTCUSDT-PERP.BINANCE"

        close_calls: list = []
        strat.close_all_positions = lambda iid: close_calls.append(iid)

        YAMLSignalStrategy.on_order_rejected(strat, _FakeRejectedEvent("SOME_REASON"))

        assert strat._native_exit_rejection_count == 1
        assert close_calls == ["BTCUSDT-PERP.BINANCE"]
