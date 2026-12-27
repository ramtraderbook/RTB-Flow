"""Late decisions after a short outage, hung workers, resume and flatten rules."""
from __future__ import annotations

import pytest

from backend_nautilus.tests.model_bot.conftest import (
    FakePort,
    make_session,
    valid_check,
    write_decision_source,
)
from backend_nautilus.tests.model_bot.test_restart_rules import (
    NOW,
    _consume,
    _fill,
    _ms,
    _open_long,
    _restart,
)
from scripts import model_paper_supervisor as sup

D2 = {"decision_ts": "2026-12-26T16:00:00Z", "generated_at": "2026-12-26T16:12:00Z",
      "target_exposure": 0.5, "previous_exposure": 0.25}
D2_MS = _ms("2026-12-26T16:00:00Z")


def _publish(tmp_path, **kwargs):
    write_decision_source(tmp_path / "live", append_history=True, **{**D2, **kwargs})


def _read(session, tmp_path, now):
    from backend_nautilus.model_bot.decisions import read_decision_source

    return session.consume_source(read_decision_source(tmp_path / "live"), now)


def _d2_orders(port):
    return [o for o in port.limit_orders if str(D2_MS) in o["client_order_id"]]


# ── decisions published while down ───────────────────────────────────────

@pytest.mark.parametrize("restart_at", ["2026-12-26T16:20:00Z", "2026-12-26T17:12:00Z"])
def test_decision_published_during_a_short_outage_is_taken_late(tmp_path, restart_at):
    session, port, cfg, acc = _open_long(tmp_path)
    _publish(tmp_path)
    now = _ms(restart_at)
    fresh, port2 = _restart(session, cfg, acc, now)
    fresh.on_tick(50000.0, now, now)
    assert _read(fresh, tmp_path, now + 1000) == "matched"
    counters = fresh.state["counters"]
    assert (counters["decisions_late"], counters["decisions_missed"],
            counters["decisions_matched"]) == (1, 0, 2)
    assert len(_d2_orders(port2)) == 1


def test_decision_published_more_than_60_minutes_before_start_is_missed(tmp_path):
    session, port, cfg, acc = _open_long(tmp_path)
    _publish(tmp_path)
    now = _ms("2026-12-26T17:13:00Z")
    fresh, port2 = _restart(session, cfg, acc, now)
    fresh.on_tick(50000.0, now, now)
    assert _read(fresh, tmp_path, now + 1000) == "missed"
    assert fresh.state["counters"]["decisions_late"] == 0
    assert port2.limit_orders == []


def test_late_decision_needs_history_to_agree(tmp_path):
    session, port, cfg, acc = _open_long(tmp_path)
    _publish(tmp_path, extra_history={"target_exposure": 0.9})
    now = _ms("2026-12-26T16:20:00Z")
    fresh, port2 = _restart(session, cfg, acc, now)
    fresh.on_tick(50000.0, now, now)
    assert _read(fresh, tmp_path, now + 1000) == "waiting"
    fresh.on_tick(50000.0, now + 62_000, now + 62_000)
    assert _read(fresh, tmp_path, now + 62_000) == "missed"
    assert port2.limit_orders == []


def test_decision_consumed_before_the_stop_is_not_taken_again(tmp_path):
    session, port, cfg, acc = _open_long(tmp_path)
    _publish(tmp_path)
    at = _ms("2026-12-26T16:12:30Z")
    session.on_tick(50000.0, at, at)
    assert _read(session, tmp_path, at) == "matched"
    session.process_command("stop", at + 100)
    fresh, port2 = _restart(session, cfg, acc, at + 60_000)
    fresh.on_tick(50000.0, at + 60_000, at + 60_000)
    assert _read(fresh, tmp_path, at + 61_000) == "already_processed"
    counters = fresh.state["counters"]
    assert (counters["decisions_received"], counters["decisions_late"]) == (2, 0)


@pytest.mark.parametrize("scenario", ["flat", "merge", "old_order_fills"])
def test_kill_between_consuming_and_posting_posts_exactly_once(tmp_path, scenario):
    class Crash(RuntimeError):
        pass

    at = _ms("2026-12-26T16:12:30Z")

    def prepare(root):
        session, port, cfg, acc = make_session(root)
        session.start(NOW)
        session.on_tick(50000.0, NOW, NOW)
        target = 0.0 if scenario == "flat" else 0.25
        session.process_decision(valid_check(root / "live", NOW + 720_000, target_exposure=target), NOW)
        _publish(root, previous_exposure=target)
        session.on_tick(50000.0, at, at)
        return session, port, cfg, acc

    def act(session, port, root):
        old = port.limit_orders[0] if port.limit_orders else None
        _read(session, root, at)
        if scenario == "merge":
            session.on_order_canceled(old["client_order_id"], at + 100)
        elif scenario == "old_order_fills":
            _fill(session, old, ts=at + 100)

    labels: list[str] = []
    session, port, cfg, acc = prepare(tmp_path / "count")
    session._crash_hook = labels.append
    act(session, port, tmp_path / "count")
    assert labels

    for step in range(1, len(labels) + 1):
        root = tmp_path / str(step)
        session, port, cfg, acc = prepare(root)
        seen = []

        def hook(label):
            seen.append(label)
            if len(seen) == step:
                raise Crash(label)

        session._crash_hook = hook
        with pytest.raises(Crash):
            act(session, port, root)
        fresh, port2 = _restart(session, cfg, acc, at + 30_000)
        fresh.on_tick(50000.0, at + 31_000, at + 31_000)
        _read(fresh, root, at + 32_000)
        for cid in list(port2.cancels):
            fresh.on_order_canceled(cid, at + 33_000)
        fresh.on_tick(50000.0, at + 35_000, at + 35_000)
        label = labels[step - 1]
        order = fresh.state["open_order"]
        assert order and order["decision_ts_ms"] == D2_MS, label
        assert len(_d2_orders(port2)) == 1, label
        counters = fresh.state["counters"]
        assert (counters["decisions_received"], counters["decisions_matched"],
                counters["decisions_missed"]) == (2, 2, 0), label


def test_kill_during_a_position_restore_does_not_leave_it_restoring(tmp_path):
    from backend_nautilus.model_bot.session import PaperSession

    session, port, cfg, acc = _open_long(tmp_path)
    first = PaperSession(cfg, acc, session.store, FakePort(), funding_provider=lambda ts: 0.0)
    first.start(NOW + 5000)  # killed before the restore fill
    fresh, _ = _restart(session, cfg, acc, NOW + 10_000)
    assert fresh.state["status"] == "running"


# ── resume, end and flatten ──────────────────────────────────────────────

def _at_equity(session, equity, ts):
    session.state["cash_usdt"] = equity
    session.on_tick(50000.0, ts, ts)


def test_resume_after_a_day_loss_pause_accepts_only_the_day_loss(tmp_path):
    session, port, cfg, acc = make_session(tmp_path)
    session.start(NOW)
    session.on_tick(50000.0, NOW, NOW)
    _at_equity(session, 9100.0, NOW + 2000)  # 9%: day loss only, below the 15% drawdown
    assert session.state["pause_reason"] == "day_loss_pause"
    session.process_command("resume", NOW + 3000)
    _at_equity(session, 9100.0, NOW + 4000)
    assert session.state["status"] == "running"
    _at_equity(session, 8400.0, NOW + 6000)  # 16% below peak is a new breach
    assert (session.state["status"], session.state["pause_reason"]) == ("paused", "drawdown_pause")
    session.process_command("resume", NOW + 7000)
    _at_equity(session, 8400.0, NOW + 8000)
    assert session.state["status"] == "running"
    _at_equity(session, 7900.0, NOW + 10_000)
    assert session.state["status"] == "ended"


def test_resume_the_next_day_does_not_waive_the_new_day(tmp_path):
    session, port, cfg, acc = make_session(tmp_path)
    session.start(NOW)
    session.on_tick(50000.0, NOW, NOW)
    _at_equity(session, 9100.0, NOW + 2000)
    tomorrow = _ms("2026-12-27T12:00:00Z")
    session.on_tick(50000.0, tomorrow, tomorrow)
    session.process_command("resume", tomorrow + 1000)
    _at_equity(session, 8360.0, tomorrow + 3000)  # 8.1% on the new day, 16.4% from peak
    assert session.state["status"] == "paused"
    assert "day_loss_pause" in session.state["pause_breaches"]


@pytest.mark.parametrize("pause_reason", ["manual_pause", "position_mismatch", "day_loss_pause"])
def test_end_limit_applies_to_a_paused_account(tmp_path, pause_reason):
    session, port, cfg, acc = make_session(tmp_path)
    session.start(NOW)
    session.on_tick(50000.0, NOW, NOW)
    session.state["status"] = "paused"
    session.state["pause_reason"] = pause_reason
    _at_equity(session, 7900.0, NOW + 2000)
    assert (session.state["status"], session.state["end_reason"]) == ("ended", "drawdown_end")


def test_flatten_on_a_running_account_reopens_at_the_next_decision(tmp_path):
    session, port, cfg, acc = _open_long(tmp_path)
    session.process_command("flatten", NOW + 100)
    session.on_tick(50000.0, NOW + 150, NOW + 150)
    _fill(session, {**port.market_orders[0]}, price=50000.0, ts=NOW + 200)
    assert session.state["position_qty"] == 0.0
    later = _ms("2026-12-26T16:12:00Z")
    session.on_tick(50000.0, later, later)
    _consume(session, tmp_path, later, decision_ts="2026-12-26T16:00:00Z",
             generated_at="2026-12-26T16:12:00Z", target_exposure=0.25, previous_exposure=0.25)
    assert port.limit_orders[-1]["side"] == "BUY"
    assert port.limit_orders[-1]["quantity"] == pytest.approx(0.05)


def test_flatten_command_says_the_account_reopens(tmp_path, capsys):
    assert sup.main(["flatten", "--account", "A", "--state-root", str(tmp_path)]) == 0
    assert "reopens at the next decision" in capsys.readouterr().out


@pytest.mark.parametrize("status", ["running", "paused", "ended"])
def test_poll_keeps_a_heartbeat_in_every_live_status(tmp_path, status):
    import json

    from backend_nautilus.model_bot.strategy import ModelPaperStrategy
    from backend_nautilus.tests.model_bot.conftest import make_config

    session, port, cfg, acc = make_session(tmp_path)
    strategy = ModelPaperStrategy(
        bot_config=cfg, account=acc, store=session.store, decision_source=tmp_path / "live",
        session=session, port=port,
    )
    session.start(NOW)
    session.state["status"] = status
    strategy._started = True
    strategy.poll_now(NOW + 500_000)
    saved = json.loads(session.store.paths.state_path.read_text(encoding="utf-8"))
    assert saved["last_heartbeat_ts"] == NOW + 500_000


# ── hung worker ──────────────────────────────────────────────────────────

class _Proc:
    pid = 4242

    def __init__(self, survives=0):
        self.returncode = None
        self.survives = survives  # kill attempts it ignores
        self.kills = 0

    def poll(self):
        return self.returncode

    def kill(self):
        self.kills += 1
        if self.kills > self.survives:
            self.returncode = 1

    terminate = kill

    def wait(self, timeout=None):
        if self.returncode is None:
            raise sup.subprocess.TimeoutExpired("worker", timeout)
        return self.returncode


def _child(tmp_path, monkeypatch, survives=()):
    spawned: list[_Proc] = []
    queue = list(survives)

    def popen(cmd, **kwargs):
        assert all(p.returncode is not None for p in spawned), "two processes for one account"
        spawned.append(_Proc(queue.pop(0) if queue else 0))
        return spawned[-1]

    monkeypatch.setattr(sup.subprocess, "Popen", popen)
    monkeypatch.setattr(sup, "_children", lambda pid: [])
    log = tmp_path / "bot" / "A" / "worker.log"
    return sup.AccountChild("A", tmp_path, "bot", [], log), spawned


def _beat(tmp_path, seconds):
    path = tmp_path / "bot" / "A" / "state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"last_heartbeat_ts": %d, "status": "paused"}' % int(seconds * 1000))


def test_fresh_heartbeat_is_not_restarted_and_a_stale_one_is(tmp_path, monkeypatch, caplog):
    child, spawned = _child(tmp_path, monkeypatch)
    child.tick(1000.0, False)
    for now in (1100.0, 1200.0, 1300.0):
        _beat(tmp_path, now)
        child.tick(now, False)
    child.tick(1419.0, False)
    assert spawned[0].kills == 0
    child.tick(1421.0, False)
    assert spawned[0].returncode == 1
    assert child.last_exit_reason.startswith("hung_no_heartbeat_12")
    assert "hung_no_heartbeat" in caplog.text
    assert child.status_dict()["last_exit_reason"] == child.last_exit_reason
    child.tick(child.restart_due, False)
    assert len(spawned) == 2


def test_never_started_worker_is_killed_after_grace_and_backoff_grows(tmp_path, monkeypatch):
    child, spawned = _child(tmp_path, monkeypatch)
    _beat(tmp_path, 500.0)  # left by an earlier process
    now, delays = 1000.0, []
    for _ in range(2):
        child.tick(now, False)
        child.tick(now + 179.0, False)
        assert spawned[-1].kills == 0
        child.tick(now + 181.0, False)
        delays.append(child.restart_due - (now + 181.0))
        now = child.restart_due
    assert delays == [5.0, 15.0]


def test_no_relaunch_until_the_hung_process_has_exited(tmp_path, monkeypatch):
    child, spawned = _child(tmp_path, monkeypatch, survives=(2,))
    child.tick(1000.0, False)
    for now in (1200.0, 1300.0):
        child.tick(now, False)
        assert (child.status, len(spawned)) == ("hung", 1)
    child.tick(1400.0, False)
    child.tick(child.restart_due, False)
    assert len(spawned) == 2
