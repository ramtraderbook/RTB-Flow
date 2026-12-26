"""Round trips and the model line, checked by hand calculation."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from backend_nautilus.tests.model_bot.conftest import make_session, valid_check
from backend_nautilus.tests.model_bot.test_paper_status_api import NOW_MS, _make_service

HOUR = 3_600_000


def _iso(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write(svc, records, account="A", **state_values):
    from backend_nautilus.model_bot.config import PaperPaths, default_bot_config
    from backend_nautilus.model_bot.state import PaperStateStore, new_state

    cfg = default_bot_config()
    store = PaperStateStore(PaperPaths.from_config(cfg, account, state_root=svc.paper_root))
    state = new_state(cfg, cfg.accounts[account], NOW_MS)
    counters = state_values.pop("counters", {})
    state["counters"].update(counters)
    state.update(state_values)
    store.save(state)
    for kind, rows in records.items():
        for row in rows:
            store.append(kind, row)
    return store


def _get(app, path, **params):
    return TestClient(app).get(f"/api/hourly-flow/{path}", params={"account": "A", **params}).json()


def _fill(seq, ts, side, qty, price, fee, cid):
    return {"event": "fill", "seq": seq, "ts_ms": ts, "side": side, "quantity": qty,
            "price": price, "commission": fee, "client_order_id": cid}


def _funding(ts, rate, price, charge):
    return {"event": "funding_settlement", "ts_ms": ts, "settlement_ts_ms": ts,
            "rate": rate, "price": price, "charge_usdt": charge}


FILLS = [
    _fill(1, NOW_MS - 30_000, "BUY", 0.02, 50000.0, 0.2, "o1"),
    _fill(2, NOW_MS - 20_000, "BUY", 0.02, 51000.0, 0.204, "o2"),
    {"event": "shadow_fill", "shadow": True, "ts_ms": NOW_MS - 20_000, "side": "BUY",
     "quantity": 9.0, "price": 1.0, "commission": 9.0},
    _fill(3, NOW_MS - 10_000, "SELL", 0.06, 52000.0, 0.624, "o3"),
]
EVENTS = [_funding(NOW_MS - 15_000, 0.00005, 50000.0, 0.1),
          _funding(NOW_MS - 5_000, 0.00005, 50000.0, -0.05)]


def test_round_trips_by_hand_with_a_flip_and_an_open_trade(tmp_path):
    svc, app, _ = _make_service(tmp_path)
    _write(svc, {"fills": FILLS, "events": EVENTS}, position_qty=-0.02, avg_entry_price=52000.0,
           last_price=51500.0, cash_usdt=10058.922, equity=10068.922, counters={"fill_events": 3})
    body = _get(app, "paper-trades")
    long, short = body["round_trips"]
    assert long == {
        "id": 1, "side": "long", "status": "closed", "opened_at": NOW_MS - 30_000,
        "closed_at": NOW_MS - 10_000, "entry_avg": 50500.0, "exit_avg": 52000.0,
        "max_size_btc": 0.04, "max_exposure_pct": pytest.approx(2040 / 10019.596 * 100),
        "additions": 1, "gross_usdt": pytest.approx(60.0), "fees_usdt": pytest.approx(0.82),
        "funding_usdt": pytest.approx(0.1), "net_usdt": pytest.approx(59.08),
        "net_pct_initial": pytest.approx(0.5908),
    }
    assert (short["side"], short["status"], short["closed_at"], short["exit_avg"],
            short["entry_avg"], short["additions"]) == ("short", "open", None, None, 52000.0, 0)
    assert (short["gross_usdt"], short["fees_usdt"], short["funding_usdt"], short["net_usdt"]) == (
        pytest.approx(10.0), pytest.approx(0.208), pytest.approx(-0.05), pytest.approx(9.842))
    assert long["net_usdt"] + short["net_usdt"] == pytest.approx(10068.922 - 10000.0)


def test_round_trips_skip_a_record_the_state_never_saved_and_refuse_a_mismatch(tmp_path):
    svc, app, _ = _make_service(tmp_path)
    orphan = _fill(2, NOW_MS - 25_000, "BUY", 0.5, 1.0, 0.0, "lost")  # redone as seq 2
    ahead = _fill(4, NOW_MS - 1000, "BUY", 0.5, 1.0, 0.0, "lost2")
    _write(svc, {"fills": [FILLS[0], orphan, FILLS[1], FILLS[3], ahead]}, position_qty=-0.02,
           avg_entry_price=52000.0, last_price=51500.0, counters={"fill_events": 3})
    assert len(_get(app, "paper-trades")["round_trips"]) == 2
    _write(svc, {}, position_qty=0.7, counters={"fill_events": 3})
    body = _get(app, "paper-trades")
    assert (body["round_trips"], body["round_trips_reason"]) == (None, "records_do_not_match_position")


def test_round_trips_of_a_real_session_add_up_to_equity(tmp_path):
    from backend_nautilus.hourly_flow.paper import load_paper_trades

    session, port, cfg, acc = make_session(tmp_path)
    now = NOW_MS
    session.start(now)
    session.on_tick(50000.0, now, now)
    for i, (target, price) in enumerate([(0.5, 50000.0), (0.8, 51000.0), (-0.4, 49000.0), (-0.1, 48000.0)]):
        at = now + i * 4 * HOUR
        session.on_tick(price, at, at)
        session.process_decision(valid_check(
            tmp_path / "live", at + 720_000, decision_ts=_iso(at), generated_at=_iso(at + 720_000),
            target_exposure=target, append_history=True), at)
        order = port.limit_orders[-1]
        for part in (0.001, round(order["quantity"] - 0.001, 3)):
            session.on_order_filled({"client_order_id": order["client_order_id"], "side": order["side"],
                                     "quantity": part, "price": price, "commission": part * price * 0.0002,
                                     "ts_ms": at + 1000}, at + 1000)
    trades = load_paper_trades(cfg.state_root, "A", now)["round_trips"]
    assert [t["status"] for t in trades] == ["closed", "open"]
    assert sum(t["net_usdt"] for t in trades) == pytest.approx(session.state["equity"] - 10000.0)


# ── model line ───────────────────────────────────────────────────────────

T1 = NOW_MS - 3 * HOUR  # 10:00


def _decision(ts, target, price, event="consumed", reason=None, status="applied"):
    return {"event": event, "ts_ms": ts + 720_000, "decision_ts_ms": ts, "reason": reason,
            "target_exposure": target, "price": price, "publication_price": price,
            "decision_status": status}


def _model_case(svc, decisions, **state_values):
    history = svc.model_history_file
    history.parent.mkdir(parents=True, exist_ok=True)
    history.write_text("".join(json.dumps({"hour_ts": _iso(NOW_MS - h * HOUR), "price_close": p}) + "\n"
                               for h, p in ((3, 50000.0), (2, 51000.0), (1, 53000.0))), encoding="utf-8")
    source = history.parent / "scorer"
    source.mkdir(exist_ok=True)
    (source / "history.jsonl").write_text("".join(json.dumps({
        "decision_ts": _iso(d["decision_ts_ms"]), "generated_at": _iso(d["ts_ms"]),
        "decision_status": d["decision_status"], "target_exposure": d["target_exposure"],
    }) + "\n" for d in decisions), encoding="utf-8")
    values = {"last_price": 51000.0, "equity": 10100.0, "cash_usdt": 10100.0,
              "decision_source": str(source), **state_values}
    return _write(svc, {"decisions": decisions,
                        "events": [_funding(NOW_MS - HOUR - 60_000, 0.0001, 52000.0, 0.0)]}, **values)


DECISIONS = [
    _decision(T1 - 4 * HOUR, 0.9, 1.0, "missed", "published_while_off"),  # before the first consumed
    _decision(T1 - 720_000, 0.5, 50000.0),                                    # fills at 10:00
    _decision(NOW_MS - 2 * HOUR - 420_000, -0.5, 52000.0, "missed", "not_seen"),  # 11:05
    _decision(NOW_MS - HOUR, 1.0, 52000.0, "missed", "status_not_applied", "held_no_data"),
]


def test_model_line_and_difference_by_hand(tmp_path):
    svc, app, _ = _make_service(tmp_path)
    _model_case(svc, DECISIONS)
    body = _get(app, "paper-equity")
    assert body["model_status"] == "ok"
    # buy 0.1@50000 (fee 2.5); 11:05 flip to -0.098@52000 (fee 5.148); short receives 0.5096
    cash = 10192.8616
    points = {p["ts"]: p["result_pct"] for p in body["model_points"]}
    assert points[NOW_MS - 3 * HOUR] == pytest.approx(-0.025)
    assert points[NOW_MS - 2 * HOUR] == pytest.approx((10000 - 2.5 + 100 - 10000) / 100)
    assert points[NOW_MS - HOUR] == pytest.approx((cash - 98.0 - 10000) / 100)
    assert points[NOW_MS] == pytest.approx((cash + 98.0 - 10000) / 100)
    status = TestClient(app).get("/api/hourly-flow/paper-status").json()["accounts"]["A"]
    assert status["s10_difference_pct"] == pytest.approx((10100.0 - (cash + 98.0)) / 100)
    assert status["s10_computed_at_ms"] == NOW_MS


@pytest.mark.parametrize("decisions,reason", [
    ([], "no_consumed_decision"),
    ([_decision(T1, 0.5, 1.0, "missed")], "no_consumed_decision"),
])
def test_model_line_says_why_it_cannot_be_built(tmp_path, decisions, reason):
    svc, app, _ = _make_service(tmp_path)
    _model_case(svc, decisions)
    body = _get(app, "paper-equity")
    assert (body["model_status"], body["model_points"]) == (reason, [])
    status = TestClient(app).get("/api/hourly-flow/paper-status").json()["accounts"]["A"]
    assert (status["s10_difference_pct"], status["s10_computed_at_ms"]) == (None, None)


def test_model_line_equals_the_shadow_when_nothing_is_missed(tmp_path):
    from backend_nautilus.hourly_flow.paper import load_paper_status

    session, port, cfg, acc = make_session(tmp_path)
    session.start(NOW_MS)
    for i, (target, price) in enumerate([(0.5, 50000.0), (-0.3, 52000.0)]):
        at = NOW_MS + i * 4 * HOUR
        session.on_tick(price, at, at)
        session.process_decision(valid_check(
            tmp_path / "live", at + 720_000, decision_ts=_iso(at), generated_at=_iso(at + 720_000),
            target_exposure=target, append_history=True), at)
    later = NOW_MS + 5 * HOUR
    session.on_tick(51000.0, later, later)
    out = load_paper_status(cfg.state_root, later)["accounts"]["A"]
    shadow_pct = (session.state["shadow"]["cash_usdt"]
                  + session.state["shadow"]["position_qty"]
                  * (51000.0 - session.state["shadow"]["avg_entry_price"]) - 10000.0) / 100
    assert out["result_pct"] - out["s10_difference_pct"] == pytest.approx(shadow_pct)


def test_missed_decisions_record_the_price_when_first_seen(tmp_path):
    from backend_nautilus.model_bot.decisions import read_decision_source

    session, port, cfg, acc = make_session(tmp_path)
    session.start(NOW_MS)  # the first ever start; then stopped
    session.start(NOW_MS + 2 * HOUR)
    valid_check(tmp_path / "live", NOW_MS, decision_ts=_iso(NOW_MS), generated_at=_iso(NOW_MS + 720_000))
    loaded = read_decision_source(tmp_path / "live")
    assert session.consume_source(loaded, NOW_MS + 2 * HOUR + 1000) == "waiting"
    session.on_tick(48000.0, NOW_MS + 2 * HOUR + 2000, NOW_MS + 2 * HOUR + 2000)
    assert session.consume_source(loaded, NOW_MS + 2 * HOUR + 3000) == "missed"
    record = json.loads(session.store.paths.decisions_path.read_text().splitlines()[-1])
    assert (record["price"], record["decision_status"], record["target_exposure"]) == (48000.0, "applied", 0.25)
