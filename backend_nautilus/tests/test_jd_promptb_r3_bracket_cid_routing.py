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
