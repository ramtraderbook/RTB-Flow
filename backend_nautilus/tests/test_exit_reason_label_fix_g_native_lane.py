"""FIX G R2 — on-fill lane label parity for a trailing-RAISED native SL.

The step-1 ExitManager rule ("a trailing-raised SL that is hit books trailing_stop,
not stop_loss") is covered by ``test_exit_reason_label_fix_g.py``. But in the
DEFAULT native-bracket execution mode (``nautilus_trade_fill``,
``price_levels_owned_externally``) ExitManager price exits are SKIPPED — the SL
fill is reported through ``YAMLSignalStrategy.on_order_filled``, which used to
HARDCODE ``reason="stop_loss"`` whenever the filled order == ``_bracket_sl_id``,
WITHOUT checking whether trailing had raised that SL. Because the trailing modify
reuses the SAME ``_bracket_sl_id`` (in-place trigger move), a trailing-raised SL
that fills intrabar was still booked "stop_loss" — the exact per-reason WR
divergence FIX G claimed to close, in the mode most runs use.

Fix: ``on_order_filled`` now labels a bracket-SL fill "trailing_stop" when
``_bracket_sl_trailing_raised`` is set (mirroring ExitManager step 1's rule), else
"stop_loss". Label-only: fill price/qty/pnl are untouched.

CRITICAL (judgment-day insight): drive the REAL ``on_order_filled`` on the native
lane, not the ExitManager mirror probe.

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_exit_reason_label_fix_g_native_lane.py -v
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
for _p in [_NAUTILUS_ROOT, _PROJECT_ROOT]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from nautilus_trader.model.identifiers import ClientOrderId  # noqa: E402

from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy  # noqa: E402


class _FakeOrder:
    def __init__(self, cid: str, is_closed: bool) -> None:
        self.client_order_id = cid
        self.is_closed = is_closed
        self.quantity = 0.010


class _FakeCache:
    """Enforces the REAL Cache.order() contract (Cython-typed
    `cpdef Order order(self, ClientOrderId client_order_id)`, cache.pyx:4632) —
    a bare str MUST raise TypeError there, so this fake must never be more
    permissive than the real dependency (a str-coercing fake hid a production
    dead-code bug for two full JD rounds)."""

    def __init__(self, orders: dict[str, _FakeOrder]) -> None:
        self._orders = orders

    def order(self, cid):
        if not isinstance(cid, ClientOrderId):
            raise TypeError(
                f"Cache.order() requires a ClientOrderId, got {type(cid).__name__} ({cid!r})"
            )
        return self._orders.get(str(cid))


def _build_strategy(*, trailing_raised: bool) -> YAMLSignalStrategy:
    """REAL YAMLSignalStrategy positioned at the exit-fill branch of on_order_filled
    with a single-leg SL bracket (SL=49_000). ``trailing_raised`` seeds the flag the
    trailing modify path sets when it moves the SL trigger toward profit."""
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._native_bracket_exits = True
    strat._sim = None
    strat._native_submitted_client_ids = {"SL-CID"}
    strat.native_orphan_fills = []
    strat._native_ledger = SimpleNamespace(
        record_order_event=Mock(), record_commission=Mock(), record_trade=Mock(),
    )
    strat._native_last_realized_pnl = 0.0
    strat._native_trade_counter = 1
    strat._native_exit_rejection_count = 0
    strat._native_partial_close_no_cache_warned_positions = set()
    strat._bracket_sl_id = "SL-CID"
    strat._bracket_tp1_id = None
    strat._bracket_tp2_id = None
    strat._bracket_sl_trailing_raised = trailing_raised
    strat._pending_native_exit = None
    strat._pending_native_exit_reason = None
    strat._current_position = SimpleNamespace(
        direction="LONG",
        current_sl=49_000.0, tp1_price=51_000.0, tp2_price=None,
        exit_config=SimpleNamespace(tp1_close_pct=100.0),
    )
    strat._native_open_trade = {
        "id": 1,
        "entry_side": "BUY",
        "position_id": "P-1",
        "entry_position_id": "P-1",
        "entry_quantity": 0.010,
        "status": "OPEN",
    }
    orders = {"SL-CID": _FakeOrder("SL-CID", is_closed=True)}
    strat._fake_cache = _FakeCache(orders)
    strat.cancel_order = Mock()
    return strat


def _sl_fill_event(*, qty: float, price: float, ts: int):
    return SimpleNamespace(
        ts_event=ts, client_order_id="SL-CID", order_id="O-SL",
        position_id="P-1", order_side="SELL", last_px=price, price=price,
        last_qty=qty, commission=0.05, realized_pnl=None,
        instrument_id="BTCUSDT-PERP.BINANCE",
    )


def _run_on_order_filled(strat, event):
    with patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as c:
        c.return_value = strat._fake_cache
        YAMLSignalStrategy.on_order_filled(strat, event)


def test_trailing_raised_bracket_sl_fill_labeled_trailing_stop():
    """A native SL whose trigger trailing RAISED, when it fills intrabar, books
    trailing_stop through on_order_filled — parity with ExitManager step 1."""
    strat = _build_strategy(trailing_raised=True)

    _run_on_order_filled(strat, _sl_fill_event(qty=0.010, price=49_000.0, ts=1_000))

    assert strat._pending_native_exit_reason == "trailing_stop", (
        "a trailing-raised bracket SL fill must label trailing_stop, got "
        f"{strat._pending_native_exit_reason}"
    )
    assert strat._pending_native_exit is not None
    assert strat._pending_native_exit["reason"] == "trailing_stop"


def test_non_trailing_bracket_sl_fill_still_labeled_stop_loss():
    """Control: an SL that trailing never moved (flag False) still books stop_loss."""
    strat = _build_strategy(trailing_raised=False)

    _run_on_order_filled(strat, _sl_fill_event(qty=0.010, price=49_000.0, ts=1_000))

    assert strat._pending_native_exit_reason == "stop_loss", (
        "an initial (non-trailing) bracket SL fill must stay stop_loss, got "
        f"{strat._pending_native_exit_reason}"
    )
    assert strat._pending_native_exit["reason"] == "stop_loss"


# ─────────────────────────────────────────────────────────────────────────────
# JD2A-001 residual — the REAL `_bracket_sl_trailing_raised` lifecycle.
#
# The tests above SEED the flag (``trailing_raised=`` kwarg), so they exercise
# only the CONSUMER (``on_order_filled``). The SET line (in
# ``_recompute_bracket_trailing``, fired when ``update_trailing_level`` moves
# ``current_sl``) and the RESET line (in ``_submit_protective_orders`` on every
# fresh arming) were UNTESTED: deleting either mutation still left the seeded
# tests green. The three tests below drive the ACTUAL production code that
# SETS and RESETS the flag — no manual seeding of the asserted flag — so a
# commented-out set/reset line goes RED. Deterministic: sim-time only.
# ─────────────────────────────────────────────────────────────────────────────

from backend_nautilus.signals.exit_manager import ExitManager, OpenPosition  # noqa: E402
from backend_nautilus.signals.models import ExitConfig  # noqa: E402


def _long_position(*, current_sl: float) -> OpenPosition:
    """A real LONG OpenPosition wired for `percentage` trailing (registry-free
    path), armed at entry 50_000 with initial SL 49_000 (R = 1_000)."""
    cfg = ExitConfig(
        trailing_enabled=True,
        trailing_type="percentage",
        trailing_activation_rr=1.0,
        trailing_pct=0.3,
        tp1_close_pct=100.0,
    )
    return OpenPosition(
        strategy_name="jd2a_lifecycle",
        direction="LONG",
        entry_price=50_000.0,
        entry_time_ms=0.0,
        initial_sl=49_000.0,
        current_sl=current_sl,
        tp1_price=51_000.0,
        tp2_price=None,
        highest_price=50_000.0,
        exit_config=cfg,
    )


def _build_trailing_strategy(pos: OpenPosition) -> YAMLSignalStrategy:
    """REAL YAMLSignalStrategy positioned at `_recompute_bracket_trailing` with a
    REAL ExitManager. `_instrument_id=None` makes the downstream `_modify_bracket_sl`
    a no-op so the test isolates the flag lifecycle (no order plumbing)."""
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._current_position = pos
    strat._pending_native_exit = None  # so _pending_native_exit_blocks_conditions() is False
    strat._exit_manager = ExitManager(registry=None)
    strat._exit_manager._backtest_mode = True  # sim-time only, no wall-clock
    strat._bracket_sl_id = "SL-CID"
    strat._instrument_id = None  # _modify_bracket_sl short-circuits → no order plumbing
    strat._bracket_sl_trailing_raised = False
    return strat


def test_recompute_bracket_trailing_SETS_flag_when_sl_raised():
    """SET path: when the bar's favorable extreme raises current_sl (via the REAL
    update_trailing_level), _recompute_bracket_trailing must set the flag True.
    NOT seeded — the flag is driven BY the production set line. Deleting that line
    makes this RED (mutation-proof)."""
    pos = _long_position(current_sl=49_000.0)
    strat = _build_trailing_strategy(pos)
    assert strat._bracket_sl_trailing_raised is False  # precondition

    # seg_high=52_000 → RR=2.0 activates trailing; new SL = 52_000*(1-0.003)=51_844,
    # up from 49_000. seg_close=51_900 is ABOVE the new SL → no same-bar breach, so
    # the branch falls to _modify_bracket_sl (a no-op here) after setting the flag.
    strat._recompute_bracket_trailing(
        seg_high=52_000.0, seg_low=50_000.0, seg_close=51_900.0, ts_last=1_000.0,
    )

    assert pos.current_sl > 49_000.0, "guard: trailing must actually have raised the SL"
    assert strat._bracket_sl_trailing_raised is True, (
        "trailing raised the SL — _recompute_bracket_trailing must set "
        "_bracket_sl_trailing_raised True (SET line mutation gap)"
    )


def test_recompute_bracket_trailing_LEAVES_flag_when_sl_unmoved():
    """No-op control: an extreme too small to activate trailing leaves current_sl
    unmoved, so the flag stays False (the set line is guarded by `current_sl moved`).
    Proves the flag is not set unconditionally."""
    pos = _long_position(current_sl=49_000.0)
    strat = _build_trailing_strategy(pos)

    # seg_high=50_500 → RR=0.5 < activation 1.0 → trailing never activates → SL unmoved.
    strat._recompute_bracket_trailing(
        seg_high=50_500.0, seg_low=49_500.0, seg_close=50_400.0, ts_last=1_000.0,
    )

    assert pos.current_sl == 49_000.0, "guard: SL must be unmoved on this path"
    assert strat._bracket_sl_trailing_raised is False, (
        "SL did not move — the flag must remain False"
    )


def _fresh_arming_strategy() -> YAMLSignalStrategy:
    """REAL YAMLSignalStrategy positioned at `_submit_protective_orders` with the
    flag left True by a PRIOR trade. The position carries NO sl/tp levels, so the
    method reaches the RESET line and then skips all order submission — isolating
    the reset. A fake cache returns a truthy instrument to clear the entry guard."""
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._current_position = SimpleNamespace(
        direction="LONG", current_sl=None, tp1_price=None, tp2_price=None,
        exit_config=SimpleNamespace(tp1_close_pct=100.0),
    )
    strat._instrument_id = "BTCUSDT-PERP.BINANCE"
    strat._bracket_sl_id = "OLD-SL"
    strat._bracket_tp1_id = "OLD-TP1"
    strat._bracket_tp2_id = None
    # Trade N left the flag True; trade N+1's fresh arming must clear it.
    strat._bracket_sl_trailing_raised = True
    strat._native_open_trade = None
    strat._pending_native_exit = None
    strat._pending_native_exit_reason = None
    strat._fake_cache = SimpleNamespace(instrument=lambda _id: SimpleNamespace())
    return strat


def test_submit_protective_orders_RESETS_flag_on_fresh_arming():
    """RESET path: a fresh bracket arming must clear a stale True flag so trade N's
    trailing cannot mislabel trade N+1's initial SL. NOT seeded to False — the reset
    is driven BY the production reset line. Deleting that line makes this RED."""
    strat = _fresh_arming_strategy()
    assert strat._bracket_sl_trailing_raised is True  # precondition (prior trade)

    with patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as c:
        c.return_value = strat._fake_cache
        YAMLSignalStrategy._submit_protective_orders(strat, {"quantity": 0.010})

    assert strat._bracket_sl_trailing_raised is False, (
        "a fresh bracket arming must RESET _bracket_sl_trailing_raised to False "
        "(RESET line mutation gap — trade N's trailing would mislabel trade N+1)"
    )
