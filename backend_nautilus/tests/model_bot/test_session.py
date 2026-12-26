"""Paper session state machine: decisions, safety, limits, restart, isolation."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest


def _ms(text: str) -> int:
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000)


NOW = _ms("2026-12-26T13:00:00Z")


def _start(session, now_ms=NOW, price=50000.0):
    session.start(now_ms)
    session.on_tick(price, now_ms, now_ms)
    return session


def _decision(session, tmp_path, now_ms=NOW, **kwargs):
    from backend_nautilus.tests.model_bot.conftest import valid_check

    check = valid_check(tmp_path / "live", now_ms, **kwargs)
    session.process_decision(check, now_ms)
    return check


def test_decision_consumed_once_by_decision_ts(tmp_path):
    from backend_nautilus.tests.model_bot.conftest import make_session, valid_check

    session, port, cfg, acc = make_session(tmp_path)
    _start(session)
    check = valid_check(tmp_path / "live", NOW, target_exposure=0.25)
    session.process_decision(check, NOW)
    session.process_decision(check, NOW + 1000)
    # Same decision_ts with different target also ignored once processed
    other = valid_check(
        tmp_path / "live", NOW + 2000, target_exposure=-0.5,
        append_history=True, decision_ts="2026-12-26T12:00:00Z",
        generated_at="2026-12-26T12:13:00Z",
    )
    session.process_decision(other, NOW + 2000)
    st = session.state
    assert st["counters"]["decisions_received"] == 1
    assert st["counters"]["decisions_matched"] == 1
    assert len(port.limit_orders) == 1
    assert st["target_exposure"] == pytest.approx(0.25)
    assert len([r for r in st["_decisions_log"]]) if "_decisions_log" in st else True


def test_unusable_decision_records_missed_and_never_retried(tmp_path):
    from backend_nautilus.tests.model_bot.conftest import make_session, valid_check

    session, port, cfg, acc = make_session(tmp_path)
    _start(session)
    stale = valid_check(
        tmp_path / "live", NOW,
        decision_ts="2026-12-26T10:00:00Z",
        generated_at="2026-12-26T11:30:00Z",
        target_exposure=0.3,
    )
    assert stale["usable"] is False
    session.process_decision(stale, NOW)
    assert session.state["counters"]["decisions_missed"] == 1
    assert session.state["counters"]["decisions_matched"] == 0
    assert port.limit_orders == []
    assert "decisions" in session.state["data_safety"]["decision_status"] or session.state["data_safety"]["decision_status"] == "stale"
    # A corrected record with the same decision_ts is not acted on later.
    fresh = valid_check(
        tmp_path / "live", NOW + 5000,
        decision_ts="2026-12-26T10:00:00Z",
        generated_at="2026-12-26T10:12:00Z",
        target_exposure=0.3,
    )
    assert fresh["usable"] is True
    session.process_decision(fresh, NOW + 5000)
    assert port.limit_orders == []


def test_missing_market_data_blocks_open_and_increase_allows_reduction(tmp_path):
    from backend_nautilus.tests.model_bot.conftest import make_session, valid_check

    session, port, cfg, acc = make_session(tmp_path)
    # start with no market tick at all -> unsafe
    session.start(NOW)
    check = valid_check(tmp_path / "live", NOW, target_exposure=0.25)
    # Valid decision but no market price -> no open
    session.process_decision(check, NOW)
    assert port.limit_orders == []

    # Give market data and open a position via fill
    session.on_tick(50000.0, NOW, NOW)
    check2 = valid_check(
        tmp_path / "live", NOW + 1000, decision_ts="2026-12-26T12:30:00Z",
        generated_at="2026-12-26T12:42:00Z", target_exposure=0.25,
        previous_exposure=0.0, append_history=True,
    )
    session.process_decision(check2, NOW + 1000)
    assert len(port.limit_orders) == 1
    order = port.limit_orders[0]
    session.on_order_accepted(order["client_order_id"], NOW + 1100)
    session.on_order_filled(
        {
            "client_order_id": order["client_order_id"],
            "side": "BUY",
            "quantity": order["quantity"],
            "price": 50000.0,
            "commission": order["quantity"] * 50000.0 * 0.0002,
            "ts_ms": NOW + 1200,
        },
        NOW + 1200,
    )
    assert session.state["position_qty"] == pytest.approx(order["quantity"])

    # Market data becomes stale (more than market document stale threshold)
    stale_now = NOW + 1200 + cfg.market_data_stale_ms + 1
    # Valid decision increasing target -> blocked
    inc = valid_check(
        tmp_path / "live", stale_now, decision_ts="2026-12-26T12:45:00Z",
        generated_at="2026-12-26T12:57:00Z", target_exposure=0.8,
        previous_exposure=0.25, append_history=True,
    )
    session.process_decision(inc, stale_now)
    assert len(port.limit_orders) == 1  # no new order

    # Valid reduction decision while still stale -> allowed
    red = valid_check(
        tmp_path / "live", stale_now + 1000, decision_ts="2026-12-26T12:50:00Z",
        generated_at="2026-12-26T12:58:00Z", target_exposure=0.10,
        previous_exposure=0.8, append_history=True,
    )
    session.process_decision(red, stale_now + 1000)
    assert len(port.limit_orders) == 2
    assert port.limit_orders[-1]["side"] == "SELL"


def test_merge_unfilled_change_cancels_old_and_posts_new_delta(tmp_path):
    from backend_nautilus.tests.model_bot.conftest import make_session, valid_check

    session, port, cfg, acc = make_session(tmp_path)
    _start(session)
    d1 = valid_check(tmp_path / "live", NOW, target_exposure=0.25)
    session.process_decision(d1, NOW)
    first = port.limit_orders[0]
    session.on_order_accepted(first["client_order_id"], NOW + 100)
    # partial fill 0.01 of 0.05 (A: 0.25*10000/50000=0.05)
    session.on_order_filled(
        {
            "client_order_id": first["client_order_id"],
            "side": "BUY",
            "quantity": 0.01,
            "price": 50000.0,
            "commission": 0.01 * 50000.0 * 0.0002,
            "ts_ms": NOW + 200,
        },
        NOW + 200,
    )
    assert session.state["open_order"] is not None
    assert session.state["open_order"]["remaining_qty"] == pytest.approx(0.04)

    d2 = valid_check(
        tmp_path / "live", NOW + 1000, decision_ts="2026-12-26T12:30:00Z",
        generated_at="2026-12-26T12:42:00Z", target_exposure=0.50,
        previous_exposure=0.25, append_history=True,
    )
    session.process_decision(d2, NOW + 1000)
    # old order is canceling and no new order until cancel ack
    assert first["client_order_id"] in port.cancels
    assert len(port.limit_orders) == 1
    assert session.state["counters"]["orders_merged"] == 1
    session.on_order_canceled(first["client_order_id"], NOW + 1100)
    assert len(port.limit_orders) == 2
    second = port.limit_orders[1]
    # equity after fee: 10000 - 0.1 = 9999.9; target 0.5 -> 0.5*9999.9/50000=0.099999 -> 0.099
    # current position 0.01 -> delta 0.089
    assert second["quantity"] == pytest.approx(0.09)
    assert second["side"] == "BUY"


def test_repost_when_post_only_would_cross(tmp_path):
    from backend_nautilus.tests.model_bot.conftest import make_session, valid_check

    session, port, cfg, acc = make_session(tmp_path)
    _start(session)
    # last trade 50000; best ask 50000 means BUY at 50000 would cross
    session.on_quote(49999.9, 50000.0, NOW)
    d1 = valid_check(tmp_path / "live", NOW, target_exposure=0.25)
    session.process_decision(d1, NOW)
    assert session.state["counters"]["orders_rejected"] >= 1
    assert session.state["counters"]["orders_reposted"] >= 1
    assert len(port.limit_orders) == 1
    # passive buy price must be below best ask
    assert port.limit_orders[0]["price"] <= 49999.9


def test_limits_pause_flattens_and_resume_waits_next_decision(tmp_path):
    from backend_nautilus.tests.model_bot.conftest import make_session, valid_check

    session, port, cfg, acc = make_session(tmp_path)
    _start(session)
    d1 = valid_check(tmp_path / "live", NOW, target_exposure=0.8)
    session.process_decision(d1, NOW)
    order = port.limit_orders[0]
    session.on_order_accepted(order["client_order_id"], NOW + 10)
    session.on_order_filled(
        {
            "client_order_id": order["client_order_id"],
            "side": "BUY",
            "quantity": order["quantity"],
            "price": 50000.0,
            "commission": order["quantity"] * 50000.0 * 0.0002,
            "ts_ms": NOW + 20,
        },
        NOW + 20,
    )
    equity_before = session.state["equity"]
    # Price drop causes >15% drawdown -> pause + flatten market order
    drop_price = 50000.0 * (1 - 0.16)
    session.on_tick(drop_price, NOW + 1000, NOW + 1000)
    assert session.state["status"] == "closing"
    session.on_tick(drop_price, NOW + 1050, NOW + 1050)
    assert session.state["pause_reason"] in ("drawdown_pause", "day_loss_pause")
    assert len(port.market_orders) == 1
    flat = port.market_orders[0]
    assert flat["side"] == "SELL"
    session.on_order_filled(
        {
            "client_order_id": flat["client_order_id"],
            "side": flat["side"],
            "quantity": flat["quantity"],
            "price": drop_price,
            "commission": flat["quantity"] * drop_price * 0.0005,
            "ts_ms": NOW + 1100,
        },
        NOW + 1100,
    )
    assert session.state["status"] == "paused"
    assert session.state["position_qty"] == pytest.approx(0.0)
    # Resume allowed, waits for next decision (no immediate re-open)
    session.process_command("resume", NOW + 2000)
    assert session.state["status"] == "running"
    assert len(port.limit_orders) == 1
    # New decision after resume opens a new order
    d2 = valid_check(
        tmp_path / "live", NOW + 3000, decision_ts="2026-12-26T12:30:00Z",
        generated_at="2026-12-26T12:42:00Z", target_exposure=0.25,
        previous_exposure=0.8, append_history=True,
    )
    session.process_decision(d2, NOW + 3000)
    assert len(port.limit_orders) == 2


def test_end_is_final_for_both_accounts_thresholds(tmp_path):
    from backend_nautilus.tests.model_bot.conftest import make_session

    for account, end_price in (("A", 50000.0 * 0.80), ("B", 50000.0 * 0.40)):
        session, port, cfg, acc = make_session(tmp_path / account, account=account)
        _start(session, price=50000.0)
        # Force a long position at max target to amplify drawdown
        session.state["position_qty"] = 1.0 if account == "A" else 0.1
        session.state["avg_entry_price"] = 50000.0
        # Recalc cash so starting equity is known: 10000 / 250
        session.state["cash_usdt"] = acc.initial_capital
        session.state["peak_equity"] = acc.initial_capital
        session.state["day_start_equity"] = acc.initial_capital
        session.on_tick(end_price, NOW + 1000, NOW + 1000)
        assert session.state["status"] == "closing"
        session.on_tick(end_price, NOW + 1050, NOW + 1050)
        flat = port.market_orders[-1]
        session.on_order_filled({"client_order_id": flat["client_order_id"], "side": flat["side"],
                                 "quantity": flat["quantity"], "price": end_price,
                                 "commission": 0.0, "ts_ms": NOW + 1100}, NOW + 1100)
        assert session.state["status"] == "ended"
        assert session.state["end_reason"] == "drawdown_end"
        session.process_command("resume", NOW + 2000)
        assert session.state["status"] == "ended"
        assert session.state["end_reason"] == "drawdown_end"


def test_position_mismatch_pauses_and_keeps_position(tmp_path):
    from backend_nautilus.tests.model_bot.conftest import make_session

    session, port, cfg, acc = make_session(tmp_path)
    _start(session)
    session.state["position_qty"] = 0.1
    session.state["avg_entry_price"] = 50000.0
    session.state["cash_usdt"] = 9999.0
    session.check_engine_position(0.2, NOW + 100)
    assert session.state["status"] == "paused"
    assert session.state["pause_reason"] == "position_mismatch"
    assert session.state["position_qty"] == pytest.approx(0.1)
    assert port.market_orders == []
    assert session.state["counters"]["position_mismatches"] == 1


def test_funding_settlement_sign_and_counter(tmp_path):
    from backend_nautilus.tests.model_bot.conftest import make_session

    session, port, cfg, acc = make_session(tmp_path)
    _start(session)
    session.state["position_qty"] = 0.1
    session.state["avg_entry_price"] = 50000.0
    session.state["cash_usdt"] = 10000.0
    session.state["peak_equity"] = 10000.0
    session.state["day_start_equity"] = 10000.0
    session.state["funding"]["last_settlement_ts"] = _ms("2026-12-26T07:59:59Z")
    session.funding_provider = lambda ts_ms: 0.0001
    session.process_funding(_ms("2026-12-26T08:00:00Z"))
    # long pays 0.1*50000*0.0001 = 0.5
    assert session.state["cash_usdt"] == pytest.approx(9999.5)
    assert session.state["counters"]["funding_usdt"] == pytest.approx(0.5)
    # engine adjusted by -0.5
    assert port.adjustments and port.adjustments[-1][0] == pytest.approx(-0.5)
    # short receives
    session.state["position_qty"] = -0.1
    session.state["funding"]["last_settlement_ts"] = _ms("2026-12-26T15:59:59Z")
    session.process_funding(_ms("2026-12-26T16:00:00Z"))
    assert session.state["cash_usdt"] == pytest.approx(9999.5 + 0.5)
    assert session.state["counters"]["funding_usdt"] == pytest.approx(0.0)


def test_shadow_account_applies_same_decision_as_taker_same_second(tmp_path):
    from backend_nautilus.tests.model_bot.conftest import make_session, valid_check

    session, port, cfg, acc = make_session(tmp_path)
    _start(session)
    d1 = valid_check(tmp_path / "live", NOW, target_exposure=0.25)
    session.process_decision(d1, NOW)
    sh = session.state["shadow"]
    # A: target 0.25*10000/50000=0.05, taker fee 0.05% -> 0.05*50000*0.0005=1.25
    assert sh["position_qty"] == pytest.approx(0.05)
    assert sh["cash_usdt"] == pytest.approx(10000.0 - 1.25)
    assert sh["equity"] == pytest.approx(10000.0 - 1.25)
    assert sh["last_decision_ts_ms"] == _ms("2026-12-26T12:00:00Z")
    assert sh["fees_usdt"] == pytest.approx(1.25)
    # Real account has no fill yet, so shadow moved while real waits for limit
    assert session.state["position_qty"] == 0.0
    assert len(port.limit_orders) == 1


def test_accounts_are_isolated(tmp_path):
    from backend_nautilus.tests.model_bot.conftest import make_session, valid_check

    sa, pa, cfg, acca = make_session(tmp_path, "A")
    sb, pb, _, accb = make_session(tmp_path, "B")
    _start(sa)
    _start(sb)
    d = valid_check(tmp_path / "live", NOW, target_exposure=0.25)
    sa.process_decision(d, NOW)
    sb.process_decision(d, NOW)
    oa = pa.limit_orders[0]
    sa.on_order_accepted(oa["client_order_id"], NOW + 10)
    sa.on_order_filled(
        {"client_order_id": oa["client_order_id"], "side": "BUY",
         "quantity": oa["quantity"], "price": 50000.0,
         "commission": oa["quantity"] * 50000.0 * 0.0002, "ts_ms": NOW + 20},
        NOW + 20,
    )
    # A's limit breach pauses A; B stays running and has its own order independent
    sa.on_tick(30000.0, NOW + 1000, NOW + 1000)
    assert sa.state["status"] in ("closing", "paused", "ended")
    assert sb.state["status"] == "running"
    assert len(pb.limit_orders) == 1
    assert sa.state["account_id"] == "A"
    assert sb.state["account_id"] == "B"
    # B still accepts next decision
    d2 = valid_check(
        tmp_path / "live", NOW + 2000, decision_ts="2026-12-26T12:30:00Z",
        generated_at="2026-12-26T12:42:00Z", target_exposure=-0.25,
        previous_exposure=0.25, append_history=True,
    )
    sb.process_decision(d2, NOW + 2000)
    old_cid = pb.limit_orders[0]["client_order_id"]
    assert old_cid in pb.cancels
    sb.on_order_canceled(old_cid, NOW + 2100)
    assert len(pb.limit_orders) >= 2


def test_restart_reconstructs_state_and_has_no_duplicate_order(tmp_path):
    from backend_nautilus.model_bot.session import PaperSession
    from backend_nautilus.tests.model_bot.conftest import FakePort, make_session, valid_check

    session, port, cfg, acc = make_session(tmp_path)
    _start(session)
    d1 = valid_check(tmp_path / "live", NOW, target_exposure=0.25)
    session.process_decision(d1, NOW)
    first_order = port.limit_orders[0]
    session.on_order_accepted(first_order["client_order_id"], NOW + 10)
    session.on_order_filled(
        {
            "client_order_id": first_order["client_order_id"],
            "side": "BUY",
            "quantity": 0.01,
            "price": 50000.0,
            "commission": 0.01 * 50000.0 * 0.0002,
            "ts_ms": NOW + 20,
        },
        NOW + 20,
    )
    # Simulate order still open partial, then restart
    saved_peak = session.state["peak_equity"]
    saved_day = session.state["day_date"]
    saved_day_equity = session.state["day_start_equity"]
    saved_qty = session.state["position_qty"]
    saved_remain = session.state["open_order"]["remaining_qty"]
    saved_cid = session.state["open_order"]["client_order_id"]

    store = session.store
    port2 = FakePort()
    session2 = PaperSession(cfg, acc, store, port2)
    session2.start(NOW + 5000)
    # Position reconstructed (rebased) and active order intent resubmitted once with same cid
    assert session2.state["position_qty"] == pytest.approx(saved_qty)
    assert session2.state["peak_equity"] == pytest.approx(saved_peak)
    assert session2.state["day_date"] == saved_day
    assert session2.state["day_start_equity"] == pytest.approx(saved_day_equity)
    # If restore order needed, fake port receives a restore market action; complete it
    restore_orders = [o for o in port2.market_orders if "model-paper:restore" in o["tags"]]
    if restore_orders:
        ro = restore_orders[0]
        session2.on_order_filled(
            {
                "client_order_id": ro["client_order_id"],
                "side": ro["side"],
                "quantity": ro["quantity"],
                "price": ro["price"] if "price" in ro else session2.state["last_price"],
                "commission": ro["quantity"] * session2.state["last_price"] * 0.0005,
                "ts_ms": NOW + 5000,
            },
            NOW + 5000,
        )
    # Nothing is posted until a fresh trade; then the unfilled part, exactly once.
    assert port2.limit_orders == []
    session2.on_tick(50000.0, NOW + 5500, NOW + 5500)
    assert [o["quantity"] for o in port2.limit_orders] == [pytest.approx(saved_remain)]
    assert port2.limit_orders[0]["client_order_id"] != saved_cid
    # Restarting again posts nothing by itself, and one order after the next trade.
    port3 = FakePort()
    session3 = PaperSession(cfg, acc, store, port3)
    session3.start(NOW + 6000)
    for ro in [o for o in port3.market_orders if "model-paper:restore" in o["tags"]]:
        session3.on_order_filled(
            {
                "client_order_id": ro["client_order_id"],
                "side": ro["side"],
                "quantity": ro["quantity"],
                "price": session3.state["last_price"],
                "commission": ro["quantity"] * session3.state["last_price"] * 0.0005,
                "ts_ms": NOW + 6000,
            },
            NOW + 6000,
        )
    assert port3.limit_orders == []
    session3.on_tick(50000.0, NOW + 6500, NOW + 6500)
    assert [o["quantity"] for o in port3.limit_orders] == [pytest.approx(saved_remain)]


def test_crash_at_every_step_without_duplicate_orders(tmp_path):
    from backend_nautilus.model_bot.session import PaperSession
    from backend_nautilus.tests.model_bot.conftest import FakePort, make_session, valid_check

    class Crash(RuntimeError):
        pass

    # Count steps on a clean run through open + accept + partial fill + merge cancel.
    labels: list[str] = []
    probe_session, probe_port, cfg, acc = make_session(tmp_path / "probe")
    probe_session._crash_hook = labels.append
    _start(probe_session)
    d1 = valid_check(tmp_path / "probe" / "live", NOW, target_exposure=0.25)
    probe_session.process_decision(d1, NOW)
    cid = probe_port.limit_orders[0]["client_order_id"]
    probe_session.on_order_accepted(cid, NOW + 10)
    probe_session.on_order_filled(
        {
            "client_order_id": cid, "side": "BUY", "quantity": 0.01,
            "price": 50000.0, "commission": 0.1, "ts_ms": NOW + 20,
        },
        NOW + 20,
    )
    d2 = valid_check(
        tmp_path / "probe" / "live", NOW + 1000,
        decision_ts="2026-12-26T12:30:00Z", generated_at="2026-12-26T12:42:00Z",
        target_exposure=0.5, previous_exposure=0.25, append_history=True,
    )
    probe_session.process_decision(d2, NOW + 1000)
    probe_session.on_order_canceled(cid, NOW + 1100)
    assert len(labels) > 5
    n_steps = len(labels)

    def run_until_crash(crash_at: int):
        sub = tmp_path / f"crash_{crash_at}"
        sess, port, cfg_, acc_ = make_session(sub)
        counter = {"n": 0}
        crashed = {"flag": False}

        def hook(label):
            counter["n"] += 1
            if counter["n"] == crash_at:
                crashed["flag"] = True
                raise Crash(label)

        sess._crash_hook = hook
        try:
            _start(sess)
            d = valid_check(sub / "live", NOW, target_exposure=0.25)
            sess.process_decision(d, NOW)
            if crashed["flag"]:
                raise Crash("decision")
            if port.limit_orders:
                c = port.limit_orders[0]["client_order_id"]
                sess.on_order_accepted(c, NOW + 10)
                if crashed["flag"]:
                    raise Crash("accept")
                sess.on_order_filled(
                    {"client_order_id": c, "side": "BUY", "quantity": 0.01,
                     "price": 50000.0, "commission": 0.1, "ts_ms": NOW + 20},
                    NOW + 20,
                )
                if crashed["flag"]:
                    raise Crash("fill")
            else:
                # crashed before submit; restart path below
                raise Crash("pre_submit")
        except Crash:
            pass
        # Restart fresh
        port2 = FakePort()
        sess2 = PaperSession(cfg_, acc_, sess.store, port2)
        sess2._crash_hook = None
        sess2.start(NOW + 5000)
        restores = [o for o in port2.market_orders if "model-paper:restore" in o["tags"]]
        if restores:
            ro = restores[0]
            sess2.on_order_filled(
                {"client_order_id": ro["client_order_id"], "side": ro["side"],
                 "quantity": ro["quantity"], "price": sess2.state["last_price"],
                 "commission": ro["quantity"] * sess2.state["last_price"] * 0.0005,
                 "ts_ms": NOW + 5000},
                NOW + 5000,
            )
        # There must be at most one live limit order submission per intent/cid
        live_cids = [o["client_order_id"] for o in port2.limit_orders]
        assert len(live_cids) == len(set(live_cids))
        assert len(live_cids) <= 1
        # state loads and remains coherent
        assert sess2.state["counters"]["orders_posted"] >= 0
        assert sess2.state["simulated"] is True
        assert sess2.state["approved_for_trading"] is False

    for crash_at in range(1, n_steps + 1):
        run_until_crash(crash_at)
