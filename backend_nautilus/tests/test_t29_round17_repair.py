"""T29 round-17 repairs: decimal daily loss and exit-leg row projection (S20/S24)."""
from __future__ import annotations

from decimal import Decimal
import math

import pytest

from backend_nautilus.live import episode_ledger as ledger
from backend_nautilus.live.execution_gate import ExecutionGate, daily_loss_reached
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R


def _cash(trades):
    return sum(
        (1 if o["S"] == "SELL" else -1) * Decimal(str(q)) * Decimal(str(px))
        - Decimal(str(q)) * Decimal(str(px)) * Decimal("0.0005")
        for _, _, o, q, px in trades
    )


def _filled(tid, cid, oid, side, qty, price, ts, *, fee=0.0, ccy="USDT",
            own=True, tags=()):
    return {
        "trade_id": tid, "cid": cid, "order_id": oid, "side": side,
        "qty": qty, "price": price, "commission": fee,
        "commission_currency": ccy, "ts": ts, "own": own,
        "synthetic": not str(tid).isdigit(), "tags": set(tags),
    }


# ── daily loss: decimals resolved towards tripping at 1e-8 USDT ───────────

@pytest.mark.parametrize(
    "loss,limit,trips",
    [
        (Decimal("34.985"), Decimal("34.985"), True),
        (Decimal("34.98499999999967"), Decimal("34.985"), True),
        (Decimal("34.98505"), Decimal("34.985"), True),
        (Decimal("34.98495"), Decimal("34.985"), False),
        (Decimal("34.98499999"), Decimal("34.985"), False),
        (Decimal("34.985000001"), Decimal("34.985"), True),
    ],
)
def test_daily_loss_boundary_every_reader(loss, limit, trips):
    start = 1000.0
    current = float(Decimal("1000") - loss)
    assert daily_loss_reached(start, current, float(limit)) is trips

    close_gate = ExecutionGate(
        enabled=True, dry_run=False, max_position_usdt=100000.0,
        max_daily_loss_usdt=float(limit), session_start_equity=start,
    )
    assert close_gate.check_daily_loss_and_maybe_trip(current) is trips
    assert close_gate._tripped is trips
    assert close_gate.enabled is (not trips)

    entry_gate = ExecutionGate(
        enabled=True, dry_run=False, max_position_usdt=100000.0,
        max_daily_loss_usdt=float(limit), session_start_equity=start,
    )
    allowed = entry_gate.allow_entry(
        symbol="BTCUSDT-PERP.BINANCE", notional_usdt=10.0, leverage=1,
        current_equity=current,
    )
    assert allowed is (not trips)
    assert entry_gate._tripped is trips


def test_10000_trades_exact_decimal_sum_no_drift():
    prices = ("50000.01", "50000.03", "49999.97")
    qty = "0.00002"
    trades = []
    for index in range(5000):
        trades.append(_filled(
            str(index + 1), "E", "100", "BUY", float(qty),
            float(prices[index % 3]), index + 1,
        ))
    for index in range(5000):
        trades.append(_filled(
            str(5001 + index), "X", "200", "SELL", float(qty),
            float(prices[(index + 1) % 3]), 5001 + index,
        ))
    exact = (
        sum(
            Decimal(qty) * Decimal(prices[(i + 1) % 3]) for i in range(5000)
        )
        - sum(Decimal(qty) * Decimal(prices[i % 3]) for i in range(5000))
    )
    result = ledger.build_ledger(
        [], [], trades=trades, venue_net=0.0, fee_rate=0.0,
    )
    assert len(result["episodes"]) == 1
    assert result["episodes"][0]["result"] == float(exact)
    assert result["result_total"] == float(exact)
    assert result["incomplete_reason"] is None


# ── rows: legs, order ids, quantities, flags ──────────────────────────────

def _project(trades, *, row=None):
    entry_side = "BUY"
    ep = {
        "entry_side": entry_side, "own": True, "intervened": False,
        "opened_ts": 10, "closed_ts": trades[-1]["ts"],
        "result": float(sum(
            (Decimal(str(t["qty"])) * Decimal(str(t["price"]))
             if t["side"] == "SELL" else -Decimal(str(t["qty"])) * Decimal(str(t["price"])))
            - Decimal(str(t["commission"])) for t in trades
        )),
        "trades": [
            dict(t, commission_account=Decimal(str(t["commission"])))
            for t in trades
        ],
    }
    rows, _counter, _prev = YAMLSignalStrategy._project_episode_rows(
        [ep], [row] if row else [], next_id=0,
    )
    return rows


def test_stop_replacement_slices_are_one_row_weighted_and_keep_ids():
    trades = [
        _filled("1", "E", "100", "BUY", .1, 50000, 10, fee=2.5,
                tags=("RTB-LEG:entry",)),
        _filled("2", "S1", "101", "SELL", .04, 49900, 20, fee=.998,
                tags=("RTB-LEG:stop_loss",)),
        _filled("3", "S2", "102", "SELL", .06, 49800, 30, fee=1.494,
                tags=("RTB-LEG:stop_loss",)),
    ]
    rows = _project(trades)
    assert len(rows) == 1
    row = rows[0]
    assert row["exit_reason"] == "stop_loss"
    assert row["opening_quantity"] == pytest.approx(.1)
    assert row["entry_quantity"] == pytest.approx(.1)
    assert row["exit_fill_quantity"] == pytest.approx(.1)
    assert row["exit_price"] == pytest.approx((.04 * 49900 + .06 * 49800) / .1)
    assert row["exit_fee"] == pytest.approx(2.492)
    assert row["exit_client_order_ids"] == ["S1", "S2"]
    assert row["exit_order_ids"] == ["101", "102"]
    assert row["exit_client_order_id"] == "S2"
    assert row["exit_order_id"] == "102"
    assert row["is_partial"] is False


def test_close_retries_merge_and_different_legs_order_by_last_execution():
    trades = [
        _filled("1", "E", "100", "BUY", .1, 50000, 10, fee=2.5,
                tags=("RTB-LEG:entry",)),
        _filled("2", "R1", "101", "SELL", .02, 50100, 20, fee=.501,
                tags=("RTB-LEG:exit:max_hold_time",)),
        _filled("3", "T1", "102", "SELL", .05, 50200, 30, fee=1.255,
                tags=("RTB-LEG:take_profit_1",)),
        _filled("4", "R2", "103", "SELL", .03, 50050, 40, fee=.75075,
                tags=("RTB-LEG:exit:max_hold_time",)),
    ]
    rows = _project(trades)
    assert [r["exit_reason"] for r in rows] == ["take_profit_1", "max_hold_time"]
    first, last = rows
    assert first["entry_quantity"] == pytest.approx(.05)
    assert first["is_partial"] is True
    assert last["entry_quantity"] == pytest.approx(.05)
    assert last["is_partial"] is False
    assert last["exit_fill_quantity"] == pytest.approx(.05)
    assert last["exit_price"] == pytest.approx((.02 * 50100 + .03 * 50050) / .05)
    assert last["exit_fee"] == pytest.approx(.501 + .75075)
    assert last["exit_client_order_ids"] == ["R1", "R2"]
    assert last["exit_order_ids"] == ["101", "103"]
    assert last["opening_quantity"] == pytest.approx(.1)
    assert first["opening_quantity"] == pytest.approx(.1)


def test_tp1_and_tp2_stay_separate_and_trailing_joins_stop_leg():
    trades = [
        _filled("1", "E", "100", "BUY", .1, 50000, 10, fee=2.5,
                tags=("RTB-LEG:entry",)),
        _filled("2", "TP1", "101", "SELL", .04, 50100, 20, fee=1.002,
                tags=("RTB-LEG:take_profit_1",)),
        _filled("3", "S1", "102", "SELL", .02, 49900, 30, fee=.499,
                tags=("RTB-LEG:stop_loss",)),
        _filled("4", "S2", "103", "SELL", .02, 49850, 40, fee=.4985,
                tags=("RTB-LEG:exit:trailing_stop",)),
        _filled("5", "TP2", "104", "SELL", .02, 50300, 50, fee=.503,
                tags=("RTB-LEG:take_profit_2",)),
    ]
    rows = _project(trades)
    assert [r["exit_reason"] for r in rows] == [
        "take_profit_1", "trailing_stop", "take_profit_2",
    ]
    assert [r["is_partial"] for r in rows] == [True, True, False]
    stop_row = rows[1]
    assert stop_row["exit_fill_quantity"] == pytest.approx(.04)
    assert stop_row["exit_price"] == pytest.approx((.02 * 49900 + .02 * 49850) / .04)
    assert stop_row["exit_client_order_ids"] == ["S1", "S2"]
    assert stop_row["exit_order_ids"] == ["102", "103"]
    assert [r["opening_quantity"] for r in rows] == pytest.approx([.1, .1, .1])


# ── row contract against master for the seven named sequences ────────────

MASTER_FIELDS = {
    "_partial_pnl_baseline", "accrued_funding", "capital_at_entry",
    "convergence_score", "entry_client_order_id", "entry_fee",
    "entry_intended_price", "entry_intended_time", "entry_order_id",
    "entry_position_id", "entry_price", "entry_quantity", "entry_side",
    "entry_submit_price", "entry_submit_time", "entry_time",
    "exit_client_order_id", "exit_fee", "exit_fill_price",
    "exit_fill_quantity", "exit_fill_time", "exit_intended_price",
    "exit_intended_time", "exit_order_id", "exit_price", "exit_reason",
    "exit_side", "exit_signal_price", "exit_source", "exit_time",
    "funding_quantity_after_exit", "funding_quantity_before_exit",
    "funding_windows", "id", "is_partial", "macro_entry_decision",
    "market_mode", "opening_quantity", "position_id", "realized_pnl",
    "remaining_quantity", "source", "status", "strategy_name",
    "limit_entry", "limit_tif_entry",
}
ADDED_FIELD_REASONS = {
    "direction": "right: explicit LONG/SHORT from the ledger side; master exported it from entry_side",
    "pnl_net": "right: per-row net equals the exact episode result share; master computed it in the exporter",
    "pnl_gross": "right: pnl_net + entry_fee + exit_fee; master computed it in the exporter",
    "intervened": "right: S24 intervened flag exposed on the row; master lacked it",
    "exit_client_order_ids": "repair: every client order id of the merged exit leg kept for evidence",
    "exit_order_ids": "repair: every venue order id of the merged exit leg kept for evidence",
}
KNOWN_DIFFERING_FIELDS = {
    "opening_quantity": "repaired: original opening quantity on every leg, as in master",
    "is_partial": "repaired: True only for partial legs, False on the terminal row, as in master",
    "entry_fee": "right: ledger splits entry fee by exit quantity so row sums equal venue cash; master put the full entry fee on the first leg",
    "realized_pnl": "right: ledger allocates the exact episode result across legs; row sum equals venue cash",
    "entry_side": "right: normalized BUY/SELL text; master raw row carried Nautilus enum values",
    "exit_side": "right: normalized BUY/SELL text; master raw row carried Nautilus enum values",
}


def _base(tmp_path, direction):
    s, v = R._make(
        tmp_path, direction, cool=10**7, eo="market",
        entry=[(5, .1)], lat=20, ack=20,
    )
    D.enter(s, v)
    R._run(s, v, 3000)
    assert abs(v.pos) > .09
    return s, v


def _one_exit(tmp_path, direction):
    s, v = _base(tmp_path, direction)
    s._submit_native_exit(D.ExitSignal("max_hold_time", 50000.), 50000., D.B + v.t)
    R._run(s, v, v.t + 3000, 50000.)
    return s, v


def _tp1_stop(tmp_path, direction):
    s, v = _base(tmp_path, direction)
    v.price(50000. + v.sign * 510.)
    R._run(s, v, 17500, 50000.)
    R._run(s, v, 18500, 50000. - v.sign * 300.)
    R._run(s, v, 19500)
    return s, v


def _tp1_tp2(tmp_path, direction):
    s, v = _base(tmp_path, direction)
    targets = sorted(R._targets(v), key=lambda o: o["p"] if v.sign > 0 else -o["p"])
    v.price(targets[0]["p"])
    R._run(s, v, v.t + 1000, 50000.)
    live = R._targets(v)
    if live:
        v.price(live[0]["p"])
    R._run(s, v, v.t + 1500, 50000.)
    return s, v


def _tp1_time(tmp_path, direction):
    s, v = _base(tmp_path, direction)
    v.price(50000. + v.sign * 510.)
    R._run(s, v, 17500, 50000.)
    s._submit_native_exit(D.ExitSignal("max_hold_time", 50000.), 50000., D.B + v.t)
    R._run(s, v, v.t + 3000, 50000.)
    return s, v


def _trailing(tmp_path, direction):
    s, v = R._make(tmp_path, direction, cool=3600)
    for strategy in s._strategies.values():
        cfg = strategy.exit_config
        cfg.trailing_enabled = True
        cfg.trailing_type = "percentage"
        cfg.trailing_activation_rr = 0.1
        cfg.trailing_pct = 0.5
        cfg.tp1_close_pct = 100.0
        cfg.context_invalidation = False
        cfg.max_hold_seconds = 0
    D.enter(s, v, 1000)
    D.run(s, v, 1010, 2000, 50000., 50)
    sign = 1 if direction == "LONG" else -1
    D.tick(s, v, 2100, 50000. + sign * 400.)
    D.tick(s, v, 2200, 50000. + sign * 50.)
    D.tick(s, v, 2600, 50000. + sign * 50.)
    D.run(s, v, v.t, v.t + 1000, 50000. + sign * 50., 50)
    return s, v


def _intervened(tmp_path, direction):
    s, v = _base(tmp_path, direction)
    sell = "SELL" if v.sign > 0 else "BUY"
    order = dict(
        c="web_hand", S=sell, k="MARKET", q=.04, r=False, p=None,
        f="GTC", z=0.0, oid=next(v.oid), live=True,
    )
    v.o["web_hand"] = order
    v.otu(order, "NEW", "NEW")
    v.at(5, lambda: v.fill(order, .04))
    v.px = 50000. + v.sign * 40.
    R._run(s, v, v.t + 15000, v.px)
    s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, D.B + v.t)
    R._run(s, v, v.t + 15000, v.px)
    return s, v


def _shutdown(tmp_path, direction):
    s, v = _base(tmp_path, direction)
    s.stop()
    v.pump()
    end = v.t + 3000
    while v.t < end:
        v.run_to(v.t + 50)
        v.pump()
    done = s.reconcile_shutdown_close_from_cache()
    for _ in range(50):
        if done:
            break
        v.run_to(v.t + 50)
        v.pump()
        done = s.reconcile_shutdown_close_from_cache()
    assert done
    return s, v


SCENARIOS = {
    "one_exit": _one_exit,
    "tp1_stop": _tp1_stop,
    "tp1_tp2": _tp1_tp2,
    "tp1_time": _tp1_time,
    "trailing": _trailing,
    "intervened": _intervened,
    "shutdown_close": _shutdown,
}


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_row_contract_against_master_with_documented_differences(
    tmp_path, scenario, direction,
):
    s, v = SCENARIOS[scenario](tmp_path, direction)
    rows = [
        r for r in s.native_trade_history
        if isinstance(r, dict) and r.get("status") == "CLOSED"
    ]
    assert rows
    assert v.pos == pytest.approx(0.0, abs=1e-9)
    assert sum(r["realized_pnl"] for r in rows) == pytest.approx(
        float(_cash(v.trades)), abs=1e-8,
    )
    assert all(r["opening_quantity"] == pytest.approx(.1) for r in rows)
    assert all(r["direction"] == direction for r in rows)
    for row in rows:
        for field in set(row) - MASTER_FIELDS:
            assert field in ADDED_FIELD_REASONS, (scenario, field)
            print("FIELD_DIFF", scenario, direction, field,
                  "->", ADDED_FIELD_REASONS[field])

    if scenario == "one_exit":
        assert len(rows) == 1
        assert rows[0]["exit_reason"] == "max_hold_time"
        assert rows[0]["is_partial"] is False
        assert rows[0]["exit_fill_quantity"] == pytest.approx(.1)
    elif scenario in ("tp1_stop", "tp1_tp2", "tp1_time"):
        expected = {
            "tp1_stop": ["take_profit_1", "stop_loss"],
            "tp1_tp2": ["take_profit_1", "take_profit_2"],
            "tp1_time": ["take_profit_1", "max_hold_time"],
        }[scenario]
        assert len(rows) == 2
        assert [r["exit_reason"] for r in rows] == expected
        assert [r["is_partial"] for r in rows] == [True, False]
        assert [r["entry_quantity"] for r in rows] == pytest.approx([.05, .05])
        assert [r["exit_fill_quantity"] for r in rows] == pytest.approx([.05, .05])
        assert [r["opening_quantity"] for r in rows] == pytest.approx([.1, .1])
        print("FIELD_DIFF", scenario, direction, "entry_fee/realized_pnl ->",
              KNOWN_DIFFERING_FIELDS["entry_fee"])
    elif scenario == "trailing":
        assert len(rows) == 1
        assert rows[0]["exit_reason"] == "trailing_stop"
        assert rows[0]["is_partial"] is False
        assert rows[0]["exit_fill_quantity"] == pytest.approx(.1)
    elif scenario == "intervened":
        assert len(rows) == 2
        assert all(r["intervened"] is True for r in rows)
        assert [r["is_partial"] for r in rows] == [True, False]
        assert sum(r["exit_fill_quantity"] for r in rows) == pytest.approx(.1)
        all_cids = {cid for r in rows for cid in r["exit_client_order_ids"]}
        assert "web_hand" in all_cids
        print("FIELD_DIFF", scenario, direction, "split rows ->",
              "right: one row per exit leg preserves the hand exit quantity/order id; master's single row counted its PnL but showed only the bot close quantity")
    elif scenario == "shutdown_close":
        assert len(rows) == 1
        assert rows[0]["exit_reason"] == "end_of_data_force_close"
        assert rows[0]["is_partial"] is False
        assert rows[0]["exit_fill_quantity"] == pytest.approx(.1)


def test_conflicting_venue_order_id_keeps_second_client_proof_and_incomplete():
    a = _filled("1", "A", "10", "BUY", .03, 50000, 10)
    b = _filled("lookup", "B", "10", "BUY", .02, 50100, 20, ccy=None)
    hand = _filled("2", "HAND", "11", "SELL", .05, 50200, 30, own=False)
    result = ledger.build_ledger(
        [a, b], [hand], venue_net=0, fee_rate=.0005,
        order_filled_qty={"A": .03, "B": .02, "10": .03},
    )
    assert result["episodes"][0]["intervened"]
    assert result["episodes"][0]["incomplete"]
    assert sum(
        t["qty"] for t in result["trades"] if t["cid"] == "B"
    ) == pytest.approx(.02)


def test_empty_journal_restart_keeps_persisted_incomplete_mark(tmp_path):
    from scripts.run_live_nautilus import _reconcile_paper_state
    s, _ = R._make(tmp_path, "LONG")
    reason = "synthetic_fill_used; residual_fee_unknown"
    persisted = {
        "capital": 99_997., "position": None,
        "result_incomplete_reason": reason,
    }
    outcome = _reconcile_paper_state(s, persisted, portfolio_position=None)
    assert outcome["prior_result_incomplete_reason"] == reason
    assert s._native_result_incomplete_reason == reason
    YAMLSignalStrategy._reconcile_native_ledger_on_close(
        s, {"ts_event": 0}, force=True,
    )
    assert s._native_result_incomplete_reason == reason
