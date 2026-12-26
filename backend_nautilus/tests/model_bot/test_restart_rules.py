"""Restart, stop, resume and decision-timing rules found on review."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from backend_nautilus.tests.model_bot.conftest import (
    FakePort,
    make_session,
    valid_check,
    write_decision_source,
)


def _ms(text: str) -> int:
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000)


NOW = _ms("2026-12-26T12:00:00Z")


def _fill(session, order, price=50000.0, qty=None, ts=NOW + 20):
    qty = order["quantity"] if qty is None else qty
    session.on_order_filled(
        {"client_order_id": order["client_order_id"], "side": order["side"],
         "quantity": qty, "price": price, "commission": qty * price * 0.0002, "ts_ms": ts},
        ts,
    )


def _open_long(tmp_path, target=0.25):
    session, port, cfg, acc = make_session(tmp_path)
    session.start(NOW)
    session.on_tick(50000.0, NOW, NOW)
    session.process_decision(valid_check(tmp_path / "live", NOW + 720_000, target_exposure=target), NOW)
    _fill(session, port.limit_orders[0])
    return session, port, cfg, acc


def _restart(session, cfg, acc, now):
    from backend_nautilus.model_bot.session import PaperSession

    port = FakePort()
    fresh = PaperSession(cfg, acc, session.store, port, funding_provider=lambda ts: 0.0)
    fresh.start(now)
    for order in [o for o in port.market_orders if "model-paper:restore" in o["tags"]]:
        _fill(fresh, order, price=fresh.state["last_price"], ts=now)
    return fresh, port


def _consume(session, tmp_path, now, **kwargs):
    from backend_nautilus.model_bot.decisions import read_decision_source

    write_decision_source(tmp_path / "live", append_history=True, **kwargs)
    return session.consume_source(read_decision_source(tmp_path / "live"), now)


def test_stop_never_clears_an_ended_or_paused_account(tmp_path):
    for status in ("ended", "paused"):
        session, port, cfg, acc = _open_long(tmp_path / status)
        session.state["status"] = status
        session.process_command("stop", NOW + 100)
        fresh, _ = _restart(session, cfg, acc, NOW + 5000)
        assert fresh.state["status"] == status


def test_stop_then_start_runs_again_and_keeps_position(tmp_path):
    session, port, cfg, acc = _open_long(tmp_path)
    session.on_tick(51000.0, NOW + 2000, NOW + 2000)
    session.process_command("stop", NOW + 2100)
    fresh, port2 = _restart(session, cfg, acc, NOW + 5000)
    assert fresh.state["status"] == "running"
    assert fresh.state["position_qty"] == pytest.approx(0.05)
    assert fresh.state["avg_entry_price"] == pytest.approx(50000.0)
    assert fresh.state["cash_usdt"] == pytest.approx(10000.0 - 0.5)
    assert port2.limit_orders == []


def test_loss_flatten_survives_a_crash_before_its_fill(tmp_path):
    session, port, cfg, acc = _open_long(tmp_path, target=0.8)
    session.on_tick(42000.0, NOW + 2000, NOW + 2000)
    assert session.state["status"] == "closing"
    fresh, port2 = _restart(session, cfg, acc, NOW + 5000)
    fresh.on_tick(42000.0, NOW + 6000, NOW + 6000)
    _fill(fresh, port2.market_orders[-1], price=42000.0, ts=NOW + 6000)
    flats = [o for o in port2.market_orders if "model-paper:restore" not in o["tags"]]
    assert [(o["side"], o["quantity"]) for o in flats] == [("SELL", pytest.approx(0.16))]
    assert fresh.state["status"] == "paused"


def test_resume_after_drawdown_pause_stays_running_and_end_still_applies(tmp_path):
    session, port, cfg, acc = _open_long(tmp_path, target=1.0)
    session.on_tick(42000.0, NOW + 2000, NOW + 2000)
    session.on_tick(42000.0, NOW + 2050, NOW + 2050)
    _fill(session, port.market_orders[0], price=42000.0, ts=NOW + 2100)
    session.process_command("resume", NOW + 3000)
    session.on_tick(42000.0, NOW + 4000, NOW + 4000)
    assert session.state["status"] == "running"
    session.state["cash_usdt"] = 7900.0
    session.on_tick(42000.0, NOW + 6000, NOW + 6000)
    assert session.state["status"] == "ended"


def test_pause_and_flatten_never_cancel_a_pending_market_close(tmp_path):
    session, port, cfg, acc = _open_long(tmp_path)
    session.process_command("flatten", NOW + 100)
    session.on_tick(50000.0, NOW + 150, NOW + 150)
    cid = port.market_orders[0]["client_order_id"]
    session.process_command("flatten", NOW + 200)
    session.process_command("pause", NOW + 300)
    session.process_command("stop", NOW + 400)
    assert cid not in port.cancels
    assert len(port.market_orders) == 1


def test_decision_published_while_off_is_missed_and_the_next_one_is_taken(tmp_path):
    session, port, cfg, acc = make_session(tmp_path)
    session.start(NOW)  # the first ever start; then stopped
    session.start(NOW + 90 * 60_000)
    session.on_tick(50000.0, NOW + 90 * 60_000, NOW + 90 * 60_000)
    out = _consume(session, tmp_path, NOW + 91 * 60_000, decision_ts="2026-12-26T12:00:00Z",
                   generated_at="2026-12-26T12:12:00Z", target_exposure=0.25)
    assert out == "missed"
    assert port.limit_orders == []
    later = _ms("2026-12-26T16:12:00Z")
    session.on_tick(50000.0, later, later)
    out = _consume(session, tmp_path, later, decision_ts="2026-12-26T16:00:00Z",
                   generated_at="2026-12-26T16:12:00Z", target_exposure=0.25,
                   previous_exposure=0.25)
    assert out == "matched"
    assert len(port.limit_orders) == 1


def test_decisions_never_seen_are_counted_as_missed(tmp_path):
    session, port, cfg, acc = make_session(tmp_path)
    session.start(NOW)
    session.on_tick(50000.0, NOW, NOW)
    _consume(session, tmp_path, NOW + 720_000, decision_ts="2026-12-26T12:00:00Z",
             generated_at="2026-12-26T12:12:00Z", target_exposure=0.25)
    for hour in ("16", "20"):
        write_decision_source(tmp_path / "live", append_history=True,
                              decision_ts=f"2026-12-26T{hour}:00:00Z",
                              generated_at=f"2026-12-26T{hour}:12:00Z", target_exposure=0.25,
                              previous_exposure=0.25)
    later = _ms("2026-12-27T00:12:00Z")
    session.on_tick(50000.0, later, later)
    _consume(session, tmp_path, later, decision_ts="2026-12-27T00:00:00Z",
             generated_at="2026-12-27T00:12:00Z", target_exposure=0.25, previous_exposure=0.25)
    counters = session.state["counters"]
    assert (counters["decisions_received"], counters["decisions_matched"],
            counters["decisions_missed"]) == (4, 2, 2)


def test_score_written_before_history_waits_instead_of_missing(tmp_path):
    from backend_nautilus.model_bot.decisions import read_decision_source

    session, port, cfg, acc = make_session(tmp_path)
    session.start(NOW)
    session.on_tick(50000.0, NOW + 720_000, NOW + 720_000)
    write_decision_source(tmp_path / "live", history=False)
    assert session.consume_source(read_decision_source(tmp_path / "live"), NOW + 720_000) == "waiting"
    assert session.state["counters"]["decisions_missed"] == 0
    assert _consume(session, tmp_path, NOW + 722_000) == "matched"
    assert len(port.limit_orders) == 1


def test_decision_waits_for_the_first_trade_after_start(tmp_path):
    session, port, cfg, acc = make_session(tmp_path)
    session.start(NOW + 719_000)
    assert _consume(session, tmp_path, NOW + 720_000) == "waiting"
    session.on_tick(50000.0, NOW + 721_000, NOW + 721_000)
    assert _consume(session, tmp_path, NOW + 722_000) == "matched"
    assert len(port.limit_orders) == 1


def test_publication_age_uses_the_first_publication_in_history(tmp_path):
    from backend_nautilus.model_bot.decisions import read_decision_source, validate_decision

    write_decision_source(tmp_path, generated_at="2026-12-26T12:12:00Z")
    score = (tmp_path / "score.json").read_text(encoding="utf-8")
    (tmp_path / "score.json").write_text(
        score.replace("2026-12-26T12:12:00Z", "2026-12-26T13:12:00Z"), encoding="utf-8")
    check = validate_decision(read_decision_source(tmp_path), _ms("2026-12-26T13:13:00Z"))
    assert check["usable"] is True
    assert check["generated_at_ms"] == _ms("2026-12-26T12:12:00Z")


def test_unusable_or_absent_decision_cancels_a_resting_increase(tmp_path):
    for name, now, kwargs in (
        ("unusable", _ms("2026-12-26T16:12:00Z"),
         {"decision_ts": "2026-12-26T16:00:00Z", "generated_at": "2026-12-26T16:12:00Z",
          "decision_status": "held_no_data"}),
        ("absent", _ms("2026-12-26T17:01:00Z"), None),
    ):
        session, port, cfg, acc = make_session(tmp_path / name)
        session.start(NOW)
        session.on_tick(50000.0, NOW + 720_000, NOW + 720_000)
        _consume(session, tmp_path / name, NOW + 720_000)
        cid = port.limit_orders[0]["client_order_id"]
        if kwargs:
            _consume(session, tmp_path / name, now, **kwargs)
        else:
            session.check_decision_age(now)
            assert session.state["data_safety"]["decision_status"] == "stale"
        assert port.cancels == [cid]


def test_shadow_moves_only_when_the_target_changes(tmp_path):
    session, port, cfg, acc = _open_long(tmp_path)
    before = session.state["shadow"]["position_qty"]
    session.on_tick(60000.0, NOW + 4 * 3_600_000, NOW + 4 * 3_600_000)
    session.process_decision(valid_check(
        tmp_path / "live", NOW + 4 * 3_600_000 + 720_000, decision_ts="2026-12-26T16:00:00Z",
        generated_at="2026-12-26T16:12:00Z", target_exposure=0.25, previous_exposure=0.25,
        append_history=True), NOW + 4 * 3_600_000)
    assert session.state["shadow"]["position_qty"] == pytest.approx(before)
    assert session.state["expected_position_qty"] == pytest.approx(0.05)


def test_tick_persistence_is_throttled(tmp_path):
    session, port, cfg, acc = make_session(tmp_path)
    session.start(NOW)
    labels = []
    session._crash_hook = labels.append
    for i in range(50):
        session.on_tick(50000.0, NOW + i * 10, NOW + i * 10)
    assert labels.count("tick") == 1


def test_account_lock_refuses_a_second_writer(tmp_path):
    from backend_nautilus.model_bot.state import FileLock

    first, second = FileLock(tmp_path / "a.lock"), FileLock(tmp_path / "a.lock")
    assert first.acquire() is True
    assert second.acquire() is False
    first.release()
    assert second.acquire() is True
    second.release()


@pytest.mark.parametrize("extra", [
    ["--dry-run", "--decision-source", "D:/somewhere"],
    ["--dry-run", "--state-root", "D:/RTB-Flow/results/multi_signal/paper"],
])
def test_synthetic_run_never_writes_a_given_source_or_production_state(extra, monkeypatch):
    import scripts.run_model_paper as runner

    def reached(*args, **kwargs):
        raise AssertionError("guard must refuse before any file or node")

    monkeypatch.setattr(runner, "PaperStateStore", reached)
    monkeypatch.setattr(runner, "_synthetic_writer", reached)
    assert runner.main(["--account", "A", "--synthetic-decisions", *extra]) == 2


def test_runner_removes_exchange_credentials_from_its_environment(monkeypatch):
    import os
    import scripts.run_model_paper as runner

    name = "BINANCE_" + "API_KEY"
    monkeypatch.setenv(name, "x")
    monkeypatch.setenv("BINANCE_FUTURES_TESTNET_" + "API_SECRET", "y")
    runner.drop_exchange_environment()
    assert [k for k in os.environ if k.startswith("BINANCE_")] == []
