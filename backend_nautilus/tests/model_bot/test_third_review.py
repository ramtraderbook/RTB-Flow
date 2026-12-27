import pytest
from backend_nautilus.model_bot import session as mod
from backend_nautilus.tests.model_bot.conftest import make_session, write_decision_source
from backend_nautilus.tests.model_bot.node import run_node
from backend_nautilus.tests.model_bot.venue import (
    NOW, Venue, decide, deliver, fill, iso, open_position,
)

P = NOW + 720_000


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(mod, "default_price_provider", lambda _: None)
    monkeypatch.setattr(mod, "default_funding_provider", lambda _: 0.0)


@pytest.mark.parametrize("case", ["duplicate", "missing", "rollback"])
def test_native_boundary(tmp_path, case):  # S3/S5
    async def drive(r):
        if case == "rollback":
            write_decision_source(r.source, decision_ts=iso(NOW),
                                  generated_at=iso(P-181000), target_exposure=.4)
            await r.trade(P, 50000, 1)
            r.clock["ms"] = P-180000
            r.strategy.poll_now()
            assert r.state["open_order"] is None
            return
        await r.decide(NOW, .4)
        if case == "duplicate":
            await r.trade(P+1000, 49900, .001)
            await r.trade(P+1000, 49900, .001)
            assert r.state["position_qty"] == pytest.approx(.001)
        else:
            (r.source / "score.json").unlink()
            r.strategy.poll_now()
            assert r.state["data_safety"]["decision_status"] != "ok"
            await r.trade(P+1000, 49000, 1)
            assert r.state["position_qty"] == 0
    run_node(tmp_path, drive, start_ms=NOW)


def test_forward_step(tmp_path):  # S6
    s, v, *_ = open_position(tmp_path, target=.5)
    s.process_command("flatten", P+300000)
    s.on_tick(50010, P+5000, P+5000, size=1)
    deliver(s, v, P+5000)
    assert s.state["position_qty"] == 0


def test_late_mark(tmp_path):  # S6
    s, v, *_ = open_position(tmp_path, target=1)
    s.on_tick(38000, P+2000, P+100000, size=1)
    s.on_tick(50000, P+101000, P+101000, size=1)
    deliver(s, v, P+101000)
    assert s.state["status"] == "running" and not v.closes()


def test_midnight_step(tmp_path):  # S6
    s, *_ = open_position(tmp_path, target=1)
    t = NOW+12*3600000-120000
    for px, ex, host in [(48000, t, t), (48000, t+1000, t+180000),
                         (48000, t+2000, t+2000), (45000, t+3000, t+3000)]:
        s.on_tick(px, ex, host, size=1)
    assert s.state["pause_reason"] == "day_loss_pause"


def test_prolonged_log_failure(tmp_path):  # S8
    s, v, *_ = make_session(tmp_path, port=Venue())
    s.now_fn = lambda: P
    s.start(NOW)
    decide(s, tmp_path, NOW, .4)
    append = s.store.append

    def unavailable(*args):
        raise PermissionError("offline")

    s.store.append = unavailable
    fill(s, v.limit_orders[0], P+1000, rate=.0002)
    s.flush_logs(P+2000)
    assert s.state["pause_reason"] == "log_write_failed"
    for minute in range(1, 1002):
        s.log_equity(P+60000*minute)
    s.store.append = append
    s.flush_logs(P+60000*1002)
    assert s.state["status"] == "running"
