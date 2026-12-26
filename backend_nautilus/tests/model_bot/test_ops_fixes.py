"""M2, M3, M5, M8, B2."""
from __future__ import annotations

import json
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from backend_nautilus.tests.model_bot.test_paper_status_api import NOW_MS, _make_service
from backend_nautilus.tests.model_bot.venue import HOUR, iso
from scripts import model_paper_supervisor as sup

H4 = 4 * HOUR


def _account(app, name="A"):
    return TestClient(app).get("/api/hourly-flow/paper-status").json()["accounts"][name]


def _build(svc, tmp_path, *, count=30, missed=(), filled=12, held_hours=60, price=50000.0):
    """``count`` published decisions; the account consumed all but ``missed``."""
    from backend_nautilus.model_bot.config import PaperPaths, default_bot_config
    from backend_nautilus.model_bot.state import PaperStateStore, new_state

    cfg = default_bot_config()
    store = PaperStateStore(PaperPaths.from_config(cfg, "A", state_root=svc.paper_root))
    source = tmp_path / "source"
    source.mkdir(exist_ok=True)
    history = []
    for i in range(count):
        ts = NOW_MS - (count - i) * H4
        target = 0.5 if i else 0.2
        history.append({"decision_ts": iso(ts), "generated_at": iso(ts + 720_000),
                        "decision_status": "applied", "target_exposure": target})
        if i not in missed:
            store.append("decisions", {
                "event": "consumed", "ts_ms": ts + 721_000, "decision_ts_ms": ts,
                "target_exposure": target, "publication_price": price})
    (source / "history.jsonl").write_text("".join(json.dumps(r) + "\n" for r in history))
    opened = NOW_MS - held_hours * HOUR
    store.append("fills", {"event": "fill", "seq": 1, "ts_ms": opened, "side": "BUY",
                           "quantity": 0.1, "price": price, "commission": 1.0,
                           "client_order_id": "o1"})
    state = new_state(cfg, cfg.accounts["A"], NOW_MS)
    state.update(decision_source=str(source), position_qty=0.1, avg_entry_price=price,
                 last_price=price, cash_usdt=9999.0, equity=9999.0)
    state["counters"].update(fill_events=1, orders_filled=filled)
    store.save(state)
    return store


def test_verdict_passes_only_with_all_three_and_enough_evidence(tmp_path):
    svc, app, _ = _make_service(tmp_path)
    _build(svc, tmp_path)
    s10 = _account(app)["s10"]
    assert (s10["decisions_ok"], s10["fills_ok"], s10["difference_ok"], s10["verdict"]) == (
        True, True, True, "pass"), s10


@pytest.mark.parametrize("change", [{"count": 24}, {"filled": 9}, {"held_hours": 47}])
def test_verdict_is_not_yet_without_enough_evidence(tmp_path, change):
    svc, app, _ = _make_service(tmp_path)
    _build(svc, tmp_path, **change)
    s10 = _account(app)["s10"]
    assert s10["verdict"] == "not_yet" and s10["reasons"], s10


def test_a_missed_decision_fails_the_verdict_and_shows_in_the_difference(tmp_path):
    svc, app, _ = _make_service(tmp_path)
    store = _build(svc, tmp_path, missed=(29,))
    lines = (tmp_path / "source" / "history.jsonl").read_text().splitlines()
    last = json.loads(lines[-1])
    last["target_exposure"] = -1.0  # published while the account was off
    (tmp_path / "source" / "history.jsonl").write_text("\n".join(lines[:-1] + [json.dumps(last)]) + "\n")
    at = NOW_MS - H4 + 720_000
    store.append("decisions", {"event": "publication_price", "ts_ms": NOW_MS, "publication_price": 60000.0,
                               "decision_ts_ms": NOW_MS - H4})
    account = _account(app)
    assert account["s10"]["decisions_ok"] is False and account["s10"]["verdict"] == "fail"
    assert abs(account["s10_difference_pct"]) > 0.5, (at, account["s10_difference_pct"])


def test_a_decision_without_a_price_takes_the_next_known_one_and_says_so(tmp_path):
    svc, app, _ = _make_service(tmp_path)
    _build(svc, tmp_path, missed=(10,))
    body = TestClient(app).get("/api/hourly-flow/paper-equity", params={"account": "A"}).json()
    assert body["model_status"] == "ok" and body["model_points"]
    assert body["model_flags"] == [f"price_approximated:{NOW_MS - 20 * H4}"]


def test_the_bot_fetches_the_publication_price_of_a_decision_it_saw_late(tmp_path):
    from backend_nautilus.model_bot.decisions import read_decision_source
    from backend_nautilus.tests.model_bot.conftest import make_session, valid_check

    session, *_ = make_session(tmp_path)
    asked = []
    session.price_provider = lambda ms: asked.append(ms) or 47000.0
    session.start(NOW_MS)  # the first ever start; then stopped
    session.start(NOW_MS + 2 * HOUR)
    valid_check(tmp_path / "live", NOW_MS, decision_ts=iso(NOW_MS), generated_at=iso(NOW_MS + 720_000))
    session.on_tick(48000.0, NOW_MS + 2 * HOUR, NOW_MS + 2 * HOUR)
    session.consume_source(read_decision_source(tmp_path / "live"), NOW_MS + 2 * HOUR)
    session.process_price_requests(NOW_MS + 2 * HOUR + 1000)
    session.process_price_requests(NOW_MS + 2 * HOUR + 2000)
    assert asked == [NOW_MS + 720_000]
    rows = [json.loads(x) for x in session.store.paths.decisions_path.read_text().splitlines()]
    assert rows[-1]["event"] == "publication_price" and rows[-1]["publication_price"] == 47000.0


@pytest.mark.parametrize("path", ["paper-status", "paper-trades", "paper-equity"])
@pytest.mark.parametrize("bot_id", ["other", "../..", "btc_multi_signal_v1/../x"])
def test_only_configured_bot_ids(tmp_path, path, bot_id):
    _, app, _ = _make_service(tmp_path)
    reply = TestClient(app).get(f"/api/hourly-flow/{path}", params={"account": "A", "bot_id": bot_id})
    assert reply.status_code == 422


def test_commands_refuse_an_unknown_bot_id(tmp_path):
    with pytest.raises(SystemExit):
        sup.main(["status", "--bot-id", "../x", "--state-root", str(tmp_path)])


def test_start_fails_when_no_account_ever_sends_a_heartbeat(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sup, "_spawn_detached", lambda *a, **k: 999_999_999)
    monkeypatch.setattr(sup, "START_TIMEOUT_S", 1.0, raising=False)
    assert sup.main(["start", "--state-root", str(tmp_path)]) == 1
    assert "did not start" in capsys.readouterr().err


# ── kills (B2, M8) ───────────────────────────────────────────────────────

HOLD = ("import sys,time; from backend_nautilus.model_bot.state import FileLock; "
        "from pathlib import Path; lock = FileLock(Path(sys.argv[1])); assert lock.acquire(); "
        "print('ok', flush=True); time.sleep(60)")


def _bystander():
    return subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(60)"],
                            stdin=subprocess.DEVNULL)


def _record(tmp_path, pid, create_time):
    root = tmp_path / "btc_multi_signal_v1" / "A"
    root.mkdir(parents=True, exist_ok=True)
    (root / "worker.pid").write_text(json.dumps({"pid": pid, "create_time": create_time}))
    return root


def test_stop_never_kills_an_unrelated_process_from_a_saved_pid(tmp_path, capsys):
    import psutil

    other = _bystander()
    try:
        root = _record(tmp_path, other.pid, psutil.Process(other.pid).create_time())
        state = tmp_path / "btc_multi_signal_v1" / "_supervisor" / "supervisor_state.json"
        state.parent.mkdir(parents=True)
        state.write_text(json.dumps({"accounts": {"A": {"pid": other.pid}}}))
        assert sup.main(["stop", "--state-root", str(tmp_path)]) == 0
        assert other.poll() is None
        assert not (root / "worker.pid").exists()
        assert "stale" in capsys.readouterr().out
    finally:
        other.kill()
        other.wait(10)


def test_a_worker_is_only_ours_with_matching_command_time_and_lock(tmp_path):
    import psutil

    root = tmp_path / "btc_multi_signal_v1" / "A"
    root.mkdir(parents=True)
    args = [sys.executable, "-B", "-c", HOLD, str(root / "worker.lock"),
            "run_model_paper.py", "--account", "A", "--bot-id", "btc_multi_signal_v1",
            "--state-root", str(tmp_path)]
    worker = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
    try:
        assert worker.stdout.readline().strip() == "ok"
        real = psutil.Process(worker.pid).children() or [psutil.Process(worker.pid)]
        pid, born = real[-1].pid, real[-1].create_time()
        _record(tmp_path, pid, born + 100)
        kind, _ = sup._identify_worker(tmp_path, "btc_multi_signal_v1", "A")
        assert kind == "unverified"
        _record(tmp_path, pid, born)
        kind, process = sup._identify_worker(tmp_path, "btc_multi_signal_v1", "A")
        assert (kind, process.pid) == ("ours", pid)
        child = sup.AccountChild("A", tmp_path, "btc_multi_signal_v1", [], root / "worker.log")
        assert child._clear_orphan() is True
        worker.wait(10)
        assert not psutil.pid_exists(pid) or not psutil.Process(pid).is_running()
    finally:
        worker.kill()
        worker.wait(10)


def test_a_lock_held_by_an_unverified_process_is_reported_not_killed(tmp_path):
    from backend_nautilus.model_bot.state import FileLock

    root = tmp_path / "btc_multi_signal_v1" / "A"
    lock = FileLock(root / "worker.lock")
    assert lock.acquire()
    try:
        child = sup.AccountChild("A", tmp_path, "btc_multi_signal_v1", [], root / "worker.log")
        child.tick(1000.0, False)
        assert (child.proc, child.status) == (None, "blocked")
        assert child.last_exit_reason == "lock_held_by_unverified_process"
    finally:
        lock.release()
