"""S13: account B at 500 USDT x2 with the minimum-order floor; account A unchanged."""
from __future__ import annotations

import json
import threading
import time

import pytest

from backend_nautilus.model_bot import state as state_module
from backend_nautilus.model_bot.config import default_bot_config
from backend_nautilus.model_bot.rules import evaluate_limits, target_signed_quantity
from backend_nautilus.tests.model_bot.conftest import make_config, make_session, valid_check
from backend_nautilus.tests.model_bot.venue import HOUR, NOW
from scripts import model_paper_supervisor as sup

H4 = 4 * HOUR


def test_defaults_of_both_accounts():
    accounts = default_bot_config().accounts
    a, b = accounts["A"], accounts["B"]
    assert (a.initial_capital, a.leverage, a.minimum_order_floor) == (10_000.0, 1, False)
    assert (a.day_loss_pause_pct, a.drawdown_warn_pct, a.drawdown_pause_pct, a.drawdown_end_pct) == (8, 10, 15, 20)
    assert (b.initial_capital, b.leverage, b.minimum_order_floor) == (500.0, 2, True)
    assert (b.day_loss_pause_pct, b.drawdown_warn_pct, b.drawdown_pause_pct, b.drawdown_end_pct) == (16, 20, 30, 40)


def _size(exposure, price, equity=500.0, leverage=2):
    return target_signed_quantity(exposure, leverage, equity, price, floor_notional=50.0)


@pytest.mark.parametrize("votes,low,high", [
    (1, 0.002, 0.002), (2, 0.003, 0.003), (3, 0.005, 0.005), (4, 0.007, 0.007),
    (5, 0.008, 0.008), (6, 0.010, 0.010), (7, 0.012, 0.012), (8, 0.014, 0.013),
    (9, 0.015, 0.015), (10, 0.017, 0.017), (11, 0.019, 0.018), (12, 0.020, 0.020),
])
def test_sizing_table_votes(votes, low, high):
    assert _size(votes / 12, 49_350.0) == pytest.approx(low)
    assert _size(votes / 12, 50_100.0) == pytest.approx(high)
    assert _size(-votes / 12, 49_350.0) == pytest.approx(-low)


@pytest.mark.parametrize("exposure,price,equity,expected", [
    (0.001, 49_350.0, 500.0, 0.002),   # rounds to zero
    (0.05, 49_350.0, 500.0, 0.002),    # rounds to 0.001 = 49.35 USDT
    (0.05, 50_100.0, 500.0, 0.001),    # 0.001 = 50.10 USDT
    (0.05, 50_000.0, 500.0, 0.001),    # exactly 50 USDT
    (-0.001, 49_350.0, 500.0, -0.002),
    (0.0, 49_350.0, 500.0, 0.0),
    (1 / 12, 49_350.0, 300.0, 0.002),  # equity lost: 0.001 would be under 50 USDT
    (0.5, 49_350.0, 40.0, 0.001),      # 80 USDT of room: never above equity x leverage
    (0.5, 49_350.0, 20.0, 0.0),        # no room for the minimum
    (0.5, 49_350.0, 0.0, 0.0),
])
def test_sizing_floor_cases(exposure, price, equity, expected):
    assert _size(exposure, price, equity) == pytest.approx(expected)


def test_without_the_floor_sizing_is_as_before():
    assert target_signed_quantity(0.05, 2, 500.0, 49_350.0) == pytest.approx(0.001)
    assert target_signed_quantity(0.001, 2, 500.0, 49_350.0) == 0.0


@pytest.mark.parametrize("equity,day_start,peak,action", [
    (420.0, 500.0, 500.0, "pause"), (420.01, 500.0, 500.0, "none"),     # day 16%
    (400.0, 400.0, 500.0, "warn"), (400.01, 400.01, 500.0, "none"),     # 20%
    (350.0, 350.0, 500.0, "pause"), (350.01, 350.01, 500.0, "warn"),    # 30%
    (300.0, 300.0, 500.0, "end"), (300.01, 300.01, 500.0, "pause"),     # 40%
])
def test_limit_boundaries_of_b(equity, day_start, peak, action):
    account = default_bot_config().accounts["B"]
    out = evaluate_limits(account, equity=equity, day_start_equity=day_start, peak_equity=peak)
    assert out["action"] == action


# ── session ──────────────────────────────────────────────────────────────


def _rows(path):
    return state_module.read_records(path)


def _start(tmp_path, account="B"):
    session, port, *_ = make_session(tmp_path, account)
    session.funding_provider = lambda ts: 0.0
    session.price_provider = lambda ms: None
    session.start(NOW)
    return session, port


def _tick(session, price, now):
    session.on_quote(price - 0.1, price + 0.1, now, now)
    session.on_tick(price, now, now, 1.0)


def _decide(session, tmp_path, now, target, price):
    _tick(session, price, now)
    check = valid_check(
        tmp_path / "live", now, target_exposure=target, append_history=True,
        decision_ts=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now / 1000 - 720)),
        generated_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now / 1000)))
    assert session.process_decision(check, now) == "matched"


def _fill(session, port, now):
    order = session.state["open_order"]
    session.on_order_filled({"client_order_id": order["client_order_id"], "side": order["side"],
                             "quantity": order["quantity"], "price": order["price"],
                             "commission": 0.0, "ts_ms": now}, now)


def test_floor_opens_flips_closes_and_is_recorded(tmp_path):
    session, port = _start(tmp_path)
    _decide(session, tmp_path, NOW, 0.01, 49_350.0)
    assert (port.limit_orders[-1]["side"], port.limit_orders[-1]["quantity"]) == ("BUY", 0.002)
    assert session.state["counters"]["minimum_floor_used"] == 1
    assert session.state["minimum_floor"]["last"]["quantity"] == pytest.approx(0.002)
    orders = _rows(session.store.paths.orders_path)
    used = [r for r in orders if r["event"] == "minimum_floor"]
    assert (used[0]["model_qty"], used[0]["desired_qty"]) == (0.0, 0.002)
    assert [r["minimum_floor"] for r in orders if r["event"] == "intent"] == [True]
    assert session.state["shadow"]["position_qty"] == pytest.approx(0.002)
    _fill(session, port, NOW)
    _decide(session, tmp_path, NOW + H4, -0.01, 49_350.0)  # flip
    assert (port.limit_orders[-1]["side"], port.limit_orders[-1]["quantity"]) == ("SELL", 0.004)
    _fill(session, port, NOW + H4)
    assert session.state["position_qty"] == pytest.approx(-0.002)
    _decide(session, tmp_path, NOW + 2 * H4, 0.0, 49_350.0)
    assert (port.limit_orders[-1]["side"], port.limit_orders[-1]["quantity"]) == ("BUY", 0.002)
    _fill(session, port, NOW + 2 * H4)
    assert session.state["position_qty"] == 0.0
    assert session.state["counters"]["minimum_floor_used"] == 2


def test_floor_applies_when_reducing_and_small_increases_are_skipped(tmp_path):
    session, port = _start(tmp_path)
    _decide(session, tmp_path, NOW, 0.5, 49_350.0)
    _fill(session, port, NOW)
    assert session.state["position_qty"] == pytest.approx(0.010)
    _decide(session, tmp_path, NOW + H4, 0.01, 49_350.0)
    assert (port.limit_orders[-1]["side"], port.limit_orders[-1]["quantity"]) == ("SELL", 0.008)
    _fill(session, port, NOW + H4)
    assert session.state["position_qty"] == pytest.approx(0.002)
    _decide(session, tmp_path, NOW + 2 * H4, 0.15, 49_350.0)  # 0.003: +0.001 = 49.35 USDT
    assert len(port.limit_orders) == 2
    assert session.state["counters"]["changes_skipped_minimum"] == 1


def test_same_target_is_never_resized_when_the_price_crosses_50000(tmp_path):
    session, port = _start(tmp_path)
    _decide(session, tmp_path, NOW, 0.05, 49_350.0)
    _fill(session, port, NOW)
    for n, price in enumerate((50_100.0, 49_350.0, 50_100.0), 1):
        _decide(session, tmp_path, NOW + n * H4, 0.05, price)
    assert len(port.limit_orders) == 1
    assert session.state["position_qty"] == pytest.approx(0.002)
    assert session.state["shadow"]["position_qty"] == pytest.approx(0.002)
    assert session.state["counters"]["minimum_floor_used"] == 1


def test_account_a_state_and_logs_carry_nothing_new(tmp_path):
    session, port = _start(tmp_path, "A")
    _decide(session, tmp_path, NOW, 0.001, 49_350.0)
    assert port.limit_orders == []
    assert not {"minimum_order_floor", "minimum_floor"} & set(session.state)
    assert "minimum_floor_used" not in session.state["counters"]


def test_floor_counter_survives_a_restart(tmp_path):
    session, port = _start(tmp_path)
    _decide(session, tmp_path, NOW, 0.01, 49_350.0)
    again, *_ = make_session(tmp_path, "B")
    again.start(NOW + 1000)
    assert again.state["counters"]["minimum_floor_used"] == 1
    assert again.state["minimum_order_floor"] is True


# ── saved state from another configuration ───────────────────────────────


def _old_b(tmp_path):
    cfg = make_config(tmp_path, accounts={"B": {"initial_capital": 250.0, "leverage": 3}})
    store = state_module.PaperStateStore(cfg.account_paths("B"))
    store.save(state_module.new_state(cfg, cfg.accounts["B"], NOW))
    return store


def test_old_b_state_is_not_reinterpreted(tmp_path):
    store = _old_b(tmp_path)
    before = store.paths.state_path.read_bytes()
    session, port, *_ = make_session(tmp_path, "B")
    with pytest.raises(state_module.ConfigMismatch, match="250 USDT at 3x.*500 USDT at 2x"):
        session.start(NOW)
    assert store.paths.state_path.read_bytes() == before and port.limit_orders == []


def test_worker_holds_a_mismatched_account_and_says_why(tmp_path):
    from scripts import run_model_paper

    store = _old_b(tmp_path)
    saved = json.loads(store.paths.state_path.read_text())
    stop = store.paths.control_dir / "stop.request"
    threading.Timer(2.0, lambda: stop.write_text("{}")).start()
    code = run_model_paper.main(["--account", "B", "--state-root", str(tmp_path / "paper"),
                                 "--decision-source", str(tmp_path / "live")])
    held = json.loads(store.paths.state_path.read_text())
    assert code == 0 and not stop.exists()
    assert "250 USDT at 3x" in held.pop("config_mismatch")
    assert held.pop("last_heartbeat_ts") > saved.pop("last_heartbeat_ts")
    assert held == saved


# ── reset-account ────────────────────────────────────────────────────────


BOT = "btc_multi_signal_v1"


def _saved(tmp_path, account, **over):
    cfg = make_config(tmp_path)
    store = state_module.PaperStateStore(cfg.account_paths(account))
    state = state_module.new_state(cfg, cfg.accounts[account], NOW)
    state.update(over)
    store.save(state)
    return store


def _reset(tmp_path, *extra, account="B"):
    return sup.main(["reset-account", "--account", account,
                     "--state-root", str(tmp_path / "paper"), *extra])


def _archives(tmp_path):
    return sorted((tmp_path / "paper" / BOT).glob("B_archive_*"))


def test_reset_needs_confirm_and_archives_without_deleting(tmp_path, capsys):
    store = _saved(tmp_path, "B")
    other = _saved(tmp_path, "A")
    a_before = other.paths.state_path.read_bytes()
    original = store.paths.state_path.read_bytes()
    assert _reset(tmp_path) == 2 and store.paths.state_path.is_file()
    assert _reset(tmp_path, account="A") == 2
    assert _reset(tmp_path, "--confirm") == 0
    (archive,) = _archives(tmp_path)
    assert (archive / "state.json").read_bytes() == original
    assert not store.paths.root.exists()
    assert other.paths.state_path.read_bytes() == a_before
    assert "start" in capsys.readouterr().out


def test_reset_refuses_an_open_position_nobody_can_close(tmp_path, capsys):
    store = _saved(tmp_path, "B", position_qty=0.002)
    assert _reset(tmp_path, "--confirm") == 1
    assert store.paths.state_path.is_file() and not _archives(tmp_path)
    assert "position" in capsys.readouterr().err


class _Worker(threading.Thread):
    """Holds the account lock and obeys control files, like the real worker."""

    def __init__(self, store, closes=True):
        super().__init__(daemon=True)
        self.store, self.closes, self.seen = store, closes, []
        self.lock = state_module.FileLock(store.paths.root / "worker.lock")
        assert self.lock.acquire()
        self.done = threading.Event()

    def run(self):
        while not self.done.wait(0.05):
            for name in ("pause", "flatten", "stop"):
                path = self.store.paths.control_dir / f"{name}.request"
                if not path.is_file():
                    continue
                path.unlink()
                self.seen.append(name)
                state = json.loads(self.store.paths.state_path.read_text())
                if name == "pause":
                    state["status"] = "paused"
                if name == "flatten" and self.closes:
                    state["position_qty"] = 0.0
                self.store.save(state)
                if name == "stop":
                    self.lock.release()
                    return


def test_reset_closes_stops_and_moves_a_running_account(tmp_path):
    store = _saved(tmp_path, "B", position_qty=0.002)
    worker = _Worker(store)
    worker.start()
    assert _reset(tmp_path, "--confirm") == 0
    assert worker.seen == ["pause", "flatten", "stop"]
    (archive,) = _archives(tmp_path)
    assert json.loads((archive / "state.json").read_text())["position_qty"] == 0.0


def test_reset_moves_nothing_if_the_position_does_not_close(tmp_path, monkeypatch):
    monkeypatch.setattr(sup, "RESET_CLOSE_TIMEOUT_S", 1.0)
    store = _saved(tmp_path, "B", position_qty=0.002)
    worker = _Worker(store, closes=False)
    worker.start()
    try:
        assert _reset(tmp_path, "--confirm") == 1
        assert "stop" not in worker.seen and not _archives(tmp_path)
    finally:
        worker.done.set()
        worker.join()
        worker.lock.release()


# ── page API ─────────────────────────────────────────────────────────────


def test_api_reports_floor_and_mismatch_and_the_model_line_uses_the_floor(tmp_path):
    from backend_nautilus.hourly_flow.paper import load_paper_status
    from backend_nautilus.hourly_flow.paper_records import model_line

    session, port = _start(tmp_path)
    _decide(session, tmp_path, NOW, 0.01, 49_350.0)
    session.state["decision_source"] = str(tmp_path / "live")
    session.store.save(session.state)
    out = load_paper_status(tmp_path / "paper", NOW)["accounts"]["B"]
    assert out["minimum_order_floor"] is True and out["minimum_floor"]["quantity"] == 0.002
    assert out["counters"]["minimum_floor_used"] == 1
    points, _ = model_line(session.store.paths.root, session.state, [(NOW + HOUR, 59_350.0)])
    assert points[-1][1] == pytest.approx((0.002 * 10_000 - 0.002 * 49_350 * 0.0005) / 500 * 100)
    state = session.store.load()
    state["config_mismatch"] = "saved 250 USDT at 3x"
    session.store.save(state)
    out = load_paper_status(tmp_path / "paper", NOW)["accounts"]["B"]
    assert (out["status"], out["pause_reason"]) == ("paused", "config_mismatch")
