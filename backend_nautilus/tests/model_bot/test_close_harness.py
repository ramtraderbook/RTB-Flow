"""300 random account lives: closes, gaps, thin trades and kills; ledger exact."""
from __future__ import annotations

import random

import pytest

from backend_nautilus.tests.model_bot.venue import NOW, Venue, fill, iso
from backend_nautilus.tests.model_bot.conftest import make_config, valid_check

TRIALS = 300


class Killed(RuntimeError):
    pass


class Life:
    def __init__(self, root, seed):
        from backend_nautilus.model_bot.state import PaperStateStore

        self.rng = random.Random(seed)
        self.root = root
        name = "AB"[seed % 2]
        self.cfg = make_config(root)
        self.acc = self.cfg.accounts[name]
        self.store = PaperStateStore(self.cfg.account_paths(name))
        self.now, self.price = NOW, 50000.0
        self.decisions = 0
        self.closes_done = self.kills = self.kills_closing = 0
        self.boot()

    def boot(self):
        from backend_nautilus.model_bot.session import PaperSession

        self.venue = Venue()
        self.session = PaperSession(self.cfg, self.acc, self.store, self.venue,
                                    now_fn=lambda: self.now, funding_provider=lambda ts: 0.0)
        self.session.price_provider = lambda ms: self.price
        self.filled: dict = {}
        self.session.start(self.now)
        self.deliver()

    def deliver(self):
        """Hand back fills and cancel acks, sometimes only part of them for now."""
        while self.venue.queue:
            kind, item = self.venue.queue.pop(0)
            if kind == "cancel":
                self.session.on_order_canceled(item, self.now)
            else:
                fill(self.session, item, self.now,
                     price=self.price if item["price"] is None else item["price"])

    def match_resting(self, size):
        cancelled = set(self.venue.cancels)
        for order in list(self.venue.limit_orders):
            cid = order["client_order_id"]
            through = (self.price <= order["price"] * 0.99995 if order["side"] == "BUY"
                       else self.price >= order["price"] * 1.00005)
            left = round(order["quantity"] - self.filled.get(cid, 0.0), 3)
            # A cancel on its way can still lose to a fill.
            if left > 0 and through and (cid not in cancelled or self.rng.random() < 0.3):
                quantity = min(left, size)
                self.filled[cid] = self.filled.get(cid, 0.0) + quantity
                fill(self.session, order, self.now, quantity=quantity, rate=0.0002)

    def trade(self, size=None):
        r = self.rng
        self.now += r.choice([200, 1000, 3000, 12_000 if r.random() < 0.2 else 500])
        move = r.gauss(0, 0.001)
        if r.random() < 0.03:
            move = r.choice([-1, 1]) * r.uniform(0.02, 0.12)  # gap
        self.price = round(self.price * (1 + move), 1)
        size = size if size is not None else round(r.choice([0.001, 0.002, 0.004, 0.05, 1.0]), 3)
        self.match_resting(size)
        self.session.on_tick(self.price, self.now, self.now, size)

    def decide(self):
        self.decisions += 1
        at = NOW + self.decisions * 4 * 3_600_000
        self.now = max(self.now, at + 720_000)
        self.session.on_tick(self.price, self.now, self.now, 0.001)
        self.session.process_decision(valid_check(
            self.root / "live", self.now, decision_ts=iso(at), generated_at=iso(at + 720_000),
            target_exposure=round(self.rng.uniform(-1, 1), 3), append_history=True), self.now)

    def step(self):
        roll = self.rng.random()
        if roll < 0.12:
            self.decide()
        elif roll < 0.16:
            self.session.process_command("flatten", self.now)
        elif roll < 0.19:
            self.session.process_command(self.rng.choice(["pause", "resume"]), self.now)
        elif roll < 0.24:
            self.now += self.rng.choice([2000, 11_000])  # a gap with no trades
            self.session.maintain(self.now)
        else:
            self.trade()
        if self.rng.random() < 0.8:
            self.deliver()

    def guarded(self, action, kill_chance):
        """Run one action, maybe dying at one of its writes, then restart."""
        was = self.session.state["status"]
        if self.rng.random() < kill_chance:
            left = [self.rng.randint(1, 3)]

            def hook(label):
                left[0] -= 1
                if left[0] == 0:
                    raise Killed(label)

            self.session._crash_hook = hook
        try:
            action()
        except Killed:
            self.kills += 1
            self.now += self.rng.choice([1000, 120_000])
            self.boot()
            self.kills_closing += self.session.state["status"] == "closing"
            return
        finally:
            self.session._crash_hook = None
        state = self.session.state
        if was == "closing" and state["status"] != "closing":
            assert state["position_qty"] == 0.0, state["status"]
            self.closes_done += 1

    def check_ledger(self):
        from backend_nautilus.model_bot.state import read_records

        state = self.session.state
        saved = state["counters"]["fill_events"]
        rows = {r["seq"]: r for r in read_records(self.store.paths.fills_path)
                if r.get("event") == "fill" and r["seq"] <= saved}
        assert sorted(rows) == list(range(1, saved + 1))
        flow = sum((1 if r["side"] == "SELL" else -1) * r["quantity"] * r["price"] for r in rows.values())
        fees = sum(r["commission"] for r in rows.values())
        held = sum((1 if r["side"] == "BUY" else -1) * r["quantity"] for r in rows.values())
        assert state["position_qty"] == pytest.approx(held, abs=1e-9)
        equity = state["cash_usdt"] + held * (state["last_price"] - state["avg_entry_price"])
        assert equity == pytest.approx(self.acc.initial_capital + flow - fees
                                       + held * state["last_price"], abs=1e-6)


def test_random_lives_always_close_to_zero_with_an_exact_ledger(tmp_path, monkeypatch):
    from backend_nautilus.model_bot import state as state_module

    monkeypatch.setattr(state_module.os, "fsync", lambda fd: None)
    totals = dict(closes=0, kills=0, kills_closing=0, taker=0)
    for seed in range(TRIALS):
        life = Life(tmp_path / str(seed), seed)
        life.guarded(life.decide, 0.0)
        for _ in range(45):
            life.guarded(life.step, 0.08)
            life.guarded(life.deliver, 0.05)
        # Ask for a close and keep the market thin until it is done.
        life.deliver()
        life.session.process_command("flatten", life.now)
        for _ in range(40):
            if life.session.state["status"] != "closing":
                break
            life.guarded(lambda: life.trade(size=0.001), 0.15)
            life.guarded(life.deliver, 0.1)
        state = life.session.state
        assert state["status"] != "closing", seed
        if state["status"] in ("running", "paused", "ended"):
            life.deliver()
            assert state["status"] == "ended" or life.session.state["position_qty"] == 0.0, seed
        assert life.session.state["position_qty"] == 0.0, seed
        life.check_ledger()
        totals["closes"] += life.closes_done
        totals["kills"] += life.kills
        totals["kills_closing"] += life.kills_closing
        totals["taker"] += life.session.state["counters"]["taker_closes"]
    print(totals)
    assert totals["kills_closing"] > 50 and totals["closes"] > TRIALS
