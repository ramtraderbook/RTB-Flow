"""500 account lives against an adversarial market; invariants after every step.

The harness keeps its own truth (the exchange clock, what was delivered and
when), so no invariant relies on what the freshness module believes. The bot
runs on the runner's SteadyClock while the host wall clock steps both ways.
Every life ends with a liveness check: three minutes of good data.
"""
from __future__ import annotations

from decimal import Decimal
import json
import os
import random

import pytest

from backend_nautilus.model_bot import session as session_module
from backend_nautilus.model_bot.decisions import iso_ms, parse_iso_ms
from backend_nautilus.model_bot.freshness import SteadyClock
from backend_nautilus.model_bot import state as state_module
from backend_nautilus.tests.model_bot.conftest import make_config
from backend_nautilus.tests.model_bot.venue import NOW

LIVES = int(os.environ.get("MAREA_LIVES", "500"))
FIRST_SEED = int(os.environ.get("MAREA_SEED", "0"))
STEPS = 45
LATENCY_MS = 500   # the most a current trade takes to arrive
FOUR_H = 4 * 3_600_000
OWNER_PAUSES = ("manual_pause", "day_loss_pause", "drawdown_pause")


class Killed(BaseException):
    pass


class Life:
    """One account; also the venue, matching the way the sandbox client does."""

    def __init__(self, root, seed, totals):
        self.rng = random.Random(seed)
        self.seed, self.totals = seed, totals
        name = "AB"[seed % 2]
        self.cfg = make_config(root)
        self.acc = self.cfg.accounts[name]
        self.store = state_module.PaperStateStore(self.cfg.account_paths(name))
        self.real_append = self.store.append
        self.store.append = self.append
        self.locked_until = 0
        self.exchange = NOW                      # the true exchange clock
        self.skew = self.rng.choice([0, 0, 0, 2000, -2000, 3500, -3500])  # host - exchange
        self.price = 50000.0
        self.backlog: list = []                  # trades not delivered yet
        self.history: list = []                  # delivered ones, for out-of-order repeats
        self.trades = 0
        self.spent: dict = {}                    # exchange trade id -> volume filled
        self.history_rows: list = []             # the scorer's history.jsonl
        self.score = None                        # the scorer's score.json
        self.missing = None                      # "score" or "history"
        self.cids: set = set()
        self.boot()

    # ── the machine ──────────────────────────────────────────────────────

    def wall(self):
        return self.exchange + self.skew

    def host(self):
        return self.clock()

    def append(self, kind, row):
        if self.exchange < self.locked_until:
            self.totals["locked_writes"] += 1
            raise PermissionError("sharing violation")
        self.real_append(kind, row)

    def boot(self):
        self.resting: dict = {}   # cid -> order, until the cancel is acknowledged
        self.filled: dict = {}
        self.queue: list = []
        self.rejections: list = []   # post-only rejections that come back late
        self.seen: list = []      # (exchange ts, arrival) accepted since this start
        self.close_asked = None
        self.clock = SteadyClock(wall=lambda: self.wall() / 1000,
                                 mono=lambda: (self.exchange - NOW + 5000) / 1000)
        if self.skew:
            self.totals["wrong_clock_starts"] += 1
        self.session = session_module.PaperSession(
            self.cfg, self.acc, self.store, self, now_fn=self.host,
            funding_provider=lambda ts: 0.0)
        self.session.price_provider = lambda ms: None
        self.session.start(self.host())
        self.bad_read = False
        self.poll()  # as the strategy does before any trade of this run
        self.deliver()

    # ── truth ────────────────────────────────────────────────────────────

    def truly_fresh(self):
        """A current trade: seen within 60 s and stamped within 60 s."""
        if not self.seen:
            return False
        ts, arrival = self.seen[-1]
        return self.exchange - arrival <= 60_000 and self.exchange - ts <= 65_000

    def outage_since(self, posted_ex):
        """A hole of over 60 s in the delivered trades that ended after ``posted_ex``."""
        stamps = [ts for ts, _ in self.seen]
        return any(b - a > 60_000 and b > posted_ex + 6_000 for a, b in zip(stamps, stamps[1:]))

    def increases(self, side, quantity):
        held = self.session.state["position_qty"]
        after = held + (quantity if side == "BUY" else -quantity)
        return not (abs(after) < abs(held) - 1e-9 and (abs(after) < 1e-9 or after * held > 0))

    # ── execution port ───────────────────────────────────────────────────

    def submit_limit(self, *, client_order_id, side, quantity, price, tags=()):
        assert client_order_id not in self.cids, ("duplicate order", self.seed)
        self.cids.add(client_order_id)
        assert self.seen, ("posted before a trade of this run", self.seed)
        if self.increases(side, quantity):
            assert self.truly_fresh(), ("increase posted on stale data", self.seed)
            assert not self.bad_read, ("increase posted on an invalid decision", self.seed)
        self.totals["limits"] += 1
        self.resting[client_order_id] = {
            "client_order_id": client_order_id, "side": side, "quantity": quantity,
            "price": price, "posted_ex": self.exchange}
        if self.rng.random() < 0.05:
            self.rejections.append(client_order_id)

    def submit_market(self, *, client_order_id, side, quantity, tags=(), price=None):
        assert client_order_id not in self.cids or "model-paper:restore" in tags, self.seed
        self.cids.add(client_order_id)
        order = {"client_order_id": client_order_id, "side": side, "quantity": quantity,
                 "price": price}
        if "model-paper:restore" not in tags:
            assert self.truly_fresh(), ("close on stale data", self.seed)
            ts = self.seen[-1][0]
            assert ts > self.close_asked - LATENCY_MS, ("close on a trade from before", self.seed)
            assert price <= self.seen_price if side == "SELL" else price >= self.seen_price, \
                ("close better than its trade", self.seed, side, price, self.seen_price)
            assert not self.increases(side, quantity), ("close increased", self.seed)
            self.totals["closes"] += 1
        self.queue.append(("fill", order))

    def cancel(self, client_order_id):
        self.queue.append(("cancel", client_order_id))

    def adjust_cash(self, delta_usdt, ts_ms=None):
        pass

    def prepare_restore(self, price, quantity):
        pass

    def spend(self, tid, size, quantity):
        self.spent[tid] = self.spent.get(tid, 0.0) + quantity
        assert self.spent[tid] <= size + 1e-9, ("trade volume spent twice", self.seed)

    def fill(self, order, quantity, price, rate):
        self.session.on_order_filled({
            "client_order_id": order["client_order_id"], "side": order["side"],
            "quantity": quantity, "price": price, "commission": quantity * price * rate,
            "ts_ms": self.exchange}, self.host())

    def deliver(self):
        while self.queue:
            kind, item = self.queue.pop(0)
            if kind == "cancel":
                self.resting.pop(item, None)
                self.session.on_order_canceled(item, self.host())
            else:
                self.fill(item, item["quantity"], item["price"], 0.0005)

    def reject(self):
        if self.rejections:
            cid = self.rejections.pop(0)
            if self.resting.pop(cid, None):
                self.session.on_order_rejected(cid, "POST_ONLY would cross", self.host())

    def match(self, ts, price, size, tid):
        for cid, order in list(self.resting.items()):
            if cid in self.rejections:
                continue  # never reached the book
            if not self.session.gate.may_fill(cid, order["side"], order["price"], price, ts,
                                              self.host(), 0.5):
                continue
            left = round(order["quantity"] - self.filled.get(cid, 0.0), 3)
            if left <= 0:
                continue
            quantity = min(left, size)
            worse = order["price"] >= price if order["side"] == "BUY" else order["price"] <= price
            assert worse, ("limit fill better than its trade", self.seed)
            assert ts > order["posted_ex"] - LATENCY_MS, ("filled by an earlier trade", self.seed)
            if self.increases(order["side"], quantity):
                assert not self.bad_read, ("increase filled on an invalid decision", self.seed)
                assert self.truly_fresh(), ("increase filled on stale data", self.seed)
                assert not self.outage_since(order["posted_ex"]), \
                    ("increase filled after an outage", self.seed)
            self.filled[cid] = self.filled.get(cid, 0.0) + quantity
            self.spend(tid, size, quantity)
            self.totals["limit_fills"] += 1
            self.fill(order, quantity, order["price"], 0.0002)

    # ── the adversarial market ───────────────────────────────────────────

    def tick(self):
        r = self.rng
        self.exchange += r.choice([200, 1000, 3000, 9000, 25_000 if r.random() < 0.2 else 500])
        move = r.gauss(0, 0.001)
        if r.random() < 0.04:
            move = r.choice([-1, 1]) * r.uniform(0.02, 0.12)  # gap either way
        self.price = round(self.price * (1 + move), 1)
        self.trades += 1
        return (self.exchange, self.price,
                round(r.choice([0.001, 0.002, 0.004, 0.05, 1.0]), 3), f"t{self.trades}")

    def arrive(self, trade):
        ts, price, size, tid = trade
        arrival, now = self.exchange, self.host()
        last = self.seen[-1][0] if self.seen else self.session.state.get("last_trade_ts")
        if last is None or ts >= last:
            self.seen.append((ts, arrival))
            self.seen_price = price
        sandbox_first = self.rng.random() < 0.6
        if sandbox_first:
            self.venue_trade(trade, now)
        self.session.on_tick(price, ts, now, size, trade_id=tid)
        if not sandbox_first:
            self.venue_trade(trade, self.host())
        self.history = (self.history + [trade])[-20:]

    def venue_trade(self, trade, now):
        ts, price, size, tid = trade
        if self.session.gate.observe_trade(price, size, ts, now, trade_id=tid,
                                           consumer="venue").accepted:
            self.match(ts, price, size, tid)

    def trade(self):
        trade = self.tick()
        self.exchange += self.rng.randint(20, LATENCY_MS)  # network delay
        self.arrive(trade)

    def outage(self):
        """Silence; what traded meanwhile is lost, or arrives later in a burst."""
        r = self.rng
        length = r.choice([2_000, 30_000, 59_000, 61_000, 75_000, 300_000, 3_600_000, 7_200_000])
        made = []
        for _ in range(r.randint(1, 5)):
            self.exchange += length // 5
            self.price = round(self.price * (1 + r.gauss(0, 0.02)), 1)
            self.trades += 1
            made.append((self.exchange, self.price, 1.0, f"t{self.trades}"))
            if r.random() < 0.5:
                self.session.maintain(self.host())
            if r.random() < 0.3:
                self.reject()  # a rejection that comes back during the silence
        if r.random() < 0.5:
            self.backlog = made
        self.totals["outages"] += 1
        if r.random() < 0.3:  # the owner closes during the silence; old trades follow
            was = self.session.state["status"]
            if was != "closing":
                self.close_asked = self.exchange
            self.session.process_command("flatten", self.host())
            while self.backlog:
                self.deliver()
                self.late()

    def late(self):
        if self.backlog:
            self.arrive(self.backlog.pop(0))
            self.totals["buffered"] += 1
        elif self.history and self.rng.random() < 0.5:
            self.arrive(self.history[-1])  # the newest again, after a reconnection
            self.totals["repeated"] += 1
        elif self.history:
            self.arrive(self.rng.choice(self.history))  # out of order or repeated
            self.totals["out_of_order"] += 1

    def quote(self):
        age = self.rng.choice([100, 5_000, 20_000, 120_000])
        self.session.on_quote(self.price - 0.1, self.price + 0.1, self.exchange - age,
                              self.host())

    def decide(self):
        if self.rng.random() < 0.3:
            self.exchange += FOUR_H  # nothing arrives until this decision is read
        self.publish()
        self.poll()

    def publish(self):
        if self.score:  # every publication is a new decision, never the same stamp
            last = parse_iso_ms(self.score["decision_ts"])
            self.exchange = max(self.exchange, last + 720_000 + 1000)
        dms = self.exchange - 720_000
        row = {"decision_ts": iso_ms(dms // 1000 * 1000), "generated_at": iso_ms(self.exchange),
               "decision_status": "applied", "previous_exposure": 0.0,
               "target_exposure": round(self.rng.uniform(-1, 1), 3)}
        self.score, self.missing = dict(row), None
        self.history_rows = self.history_rows[-5:] + [row]

    def source(self):
        history = list(self.history_rows)
        if self.missing == "history":
            history = []
        if self.missing == "score" or self.score is None:
            return {"status": "missing", "reason": "missing_score", "score": None,
                    "history": history}
        score = dict(self.score)
        if self.missing in ("held", "null"):
            score["decision_status"] = "held_no_data" if self.missing == "held" else None
        elif self.missing in ("disagree", "changed"):
            score["target_exposure"] = round(-score["target_exposure"] or 0.5, 3)
            if self.missing == "changed":
                history = history[:-1] + [dict(score)]
        elif self.missing == "bad_target":
            score["target_exposure"] = "much"
        elif self.missing == "broken":
            return {"status": "error", "reason": "invalid_json", "score": None,
                    "history": history}
        return {"status": "ok", "score": score, "history": history}

    def poll(self):
        """What the strategy's timer does."""
        now = self.host()
        taken = self.session.state["last_consumed_decision_ts"]
        dms = parse_iso_ms(self.score["decision_ts"]) if self.score else None
        # With another decision than the one taken, a lost history or a consistent new
        # target is simply a decision not published yet, or a new one.
        self.bad_read = self.missing is not None and not (
            self.missing in ("history", "disagree", "changed") and dms != taken)
        if self.score and dms == taken and self.missing in (None, "changed"):
            # Judged against what the bot took: another target is bad, the same one is not.
            shown = self.source()["score"]["target_exposure"]
            self.bad_read = shown != self.session.state["target_exposure"]
        self.session.consume_source(self.source(), now)
        self.session.check_decision_age(now)
        self.session.maintain(now)
        self.session.log_equity(now)

    def lose_the_files(self):
        self.missing = self.rng.choice(["score", "history", "held", "null", "disagree",
                                        "changed", "bad_target", "broken", None, None])
        self.totals["missing_files"] += self.missing in ("score", "history")
        self.totals["invalid_returns"] += self.missing not in ("score", "history", None)
        self.poll()

    def long_log_failure(self):
        self.locked_until = float("inf")
        for _ in range(5):  # fills and orders queue first
            self.trade()
            self.deliver()
            self.poll()
        def queued():
            return {row["id"] for kind, row in self.session.state["log_backlog"]
                    if kind != "equity"}

        self.session._log("events", {"event": "marker"})  # something is always queued
        before = queued()
        for _ in range(self.rng.choice([30] * 9 + [1100])):  # then equity samples pile up
            self.session.log_equity(self.host())
            self.exchange += 61_000
            if self.rng.random() < 0.02:
                self.trade()
        assert before <= queued(), ("orders, fills or events evicted", self.seed)
        self.locked_until = self.exchange + self.rng.choice([1000, 600_000])
        self.totals["long_log_failures"] += 1

    def command(self):
        name = self.rng.choice(["flatten", "flatten", "pause", "resume", "stop", "start"])
        was = self.session.state["status"]
        if name == "flatten" and was != "closing":
            self.close_asked = self.exchange
        self.session.process_command(name, self.host())

    def step(self):
        roll = self.rng.random()
        if self.rng.random() < 0.05:
            self.lose_the_files()
        if self.rng.random() < 0.006:
            self.long_log_failure()
        if self.rng.random() < 0.3:
            self.poll()
        if roll < 0.12:
            self.decide()
        elif roll < 0.20:
            self.command()
        elif roll < 0.26:
            self.outage()
        elif roll < 0.31:
            self.late()
        elif roll < 0.34:
            self.reject()
        elif roll < 0.38:
            self.quote()
        elif roll < 0.45:
            self.exchange += self.rng.choice([2000, 11_000, 61_000])
            self.session.maintain(self.host())
        elif roll < 0.47:
            self.locked_until = self.exchange + self.rng.choice([100, 1000, 10_000])
        elif roll < 0.49:
            self.skew = self.rng.choice([0, 2000, -2000, 30_000, -30_000, 3_600_000,
                                         -3_600_000, 0])
            self.totals["clock_steps"] += 1
        else:
            self.trade()
        if self.rng.random() < 0.8:
            self.deliver()
        if self.rng.random() < 0.3:
            self.session.maintain(self.host())

    def guarded(self, action, kill_chance):
        """Run one action, maybe dying at one of its writes, then restart."""
        was = self.session.state["status"]
        if was == "closing" and self.close_asked is None:
            self.close_asked = self.exchange
        if self.rng.random() < kill_chance:
            left = [self.rng.randint(1, 4)]

            def hook(label):
                left[0] -= 1
                if left[0] == 0:
                    raise Killed(label)

            self.session._crash_hook = hook
        try:
            if was != "closing":
                self.note_loss_close()
            action()
        except Killed:
            self.totals["kills"] += 1
            self.exchange += self.rng.choice([1000, 120_000])
            if self.rng.random() < 0.2:  # power cut in the middle of a line
                with open(self.store.paths.orders_path, "ab") as fh:
                    fh.write(b'{"event": "ha')
                self.totals["torn_lines"] += 1
            closing = self.close_asked
            self.boot()
            self.close_asked = closing
            return
        finally:
            self.session._crash_hook = None
        state = self.session.state
        if was == "closing" and state["status"] != "closing":
            assert state["position_qty"] == 0.0, ("close left a position", self.seed)
        if state["status"] != "closing":
            self.close_asked = None
        self.check_ledger()

    def note_loss_close(self):
        """A loss limit can ask for a close inside any step: from now at the latest."""
        real = self.session._request_close

        def request(reason, then, now_ms):
            if self.session.state["status"] != "closing":
                self.close_asked = self.exchange - LATENCY_MS
            real(reason, then, now_ms)

        if not getattr(self.session, "_noted", False):
            self.session._request_close = request
            self.session._noted = True

    # ── books ────────────────────────────────────────────────────────────

    def rows(self, path):
        return state_module.read_records(path)

    def check_ledger(self):
        state = self.session.state
        saved = state["counters"]["fill_events"]
        rows = {r["seq"]: r for r in self.rows(self.store.paths.fills_path)
                if r.get("event") == "fill" and r["seq"] <= saved}
        rows.update({r["seq"]: r for kind, r in state["log_backlog"]
                     if kind == "fills" and r.get("event") == "fill"})
        assert sorted(rows) == list(range(1, saved + 1)), ("fills lost", self.seed)
        cash, held = Decimal(str(self.acc.initial_capital)), Decimal(0)
        for r in rows.values():
            qty, price = Decimal(str(r["quantity"])), Decimal(str(r["price"]))
            sign = 1 if r["side"] == "BUY" else -1
            cash -= sign * qty * price + Decimal(str(r["commission"]))
            held += sign * qty
        assert state["position_qty"] == pytest.approx(float(held), abs=1e-9), self.seed
        mark = Decimal(str(self.price))
        mine = Decimal(str(state["cash_usdt"])) + Decimal(str(state["position_qty"])) * (
            mark - Decimal(str(state["avg_entry_price"])))
        assert float(mine) == pytest.approx(float(cash + held * mark), abs=1e-5), self.seed

    def good_data(self, minutes=3):
        """Healthy market and logs; the host clock stays however wrong it is."""
        end = self.exchange + minutes * 60_000
        while self.exchange < end:
            self.exchange += 2000
            self.trade()
            self.deliver()
            while self.rejections:
                self.reject()
            self.deliver()
            self.poll()
            self.deliver()

    def finish(self):
        """Liveness: within 3 minutes of good data everything works again."""
        self.locked_until, self.backlog = 0, []
        if self.seed % 3 == 0:  # the files vanish and come back with the same decision
            self.missing = "score"
            self.poll()
            self.deliver()
        self.missing = None
        self.exchange += 120_000
        self.close_asked = self.close_asked or self.exchange
        new_decision = self.seed % 3 != 0 or self.score is None
        # Owed only if the lost file withdrew a change (not after an owner's flatten).
        was_gone = bool(self.session.state["decision_invalid"]
                        and self.session.state["interrupted_change"] is not None)
        if new_decision:
            self.publish()
        self.good_data()
        state = self.session.state
        closing = state["closing"] or {}
        if closing and self.host() - closing["requested_ms"] < 30_000:
            self.good_data(0.5)  # a limit crossed at the very end of the window
        last = state.get("last_processed_decision_ts")
        if self.score is not None and last is not None and self.exchange - last < 4 * 3_600_000:
            assert not state["decision_invalid"] or state["missed_reason"], \
                ("decision data never came back", self.seed)
        assert state["status"] != "closing", ("close never done", self.seed, state["closing"])
        assert state["status"] in ("running", "ended", "stopped") or (
            state["status"] == "paused" and state["pause_reason"] in OWNER_PAUSES), \
            ("stuck", self.seed, state["status"], state["pause_reason"])
        assert self.session.gate.fresh(self.host()), ("data still unsafe", self.seed)
        if state["status"] == "running" and (new_decision or was_gone) \
                and state["data_safety"]["decision_status"] == "ok":
            self.totals["live_running"] += 1
            assert state["last_target_handled_exposure"] == state["target_exposure"], \
                ("target not posted", self.seed, state["open_order"], state["retry_change"])
            order = state["open_order"]
            assert not order or order["client_order_id"] in self.resting, ("phantom", self.seed)
        elif state["status"] == "running" and new_decision:
            raise AssertionError(("decision not taken", self.seed, state["data_safety"]))
        self.session.process_command("flatten", self.host())
        self.close_asked = self.exchange
        self.good_data()
        state = self.session.state
        closing = state["closing"] or {}
        if closing and self.host() - closing["requested_ms"] < 30_000:
            self.good_data(0.5)  # a limit crossed at the very end of the window
        assert state["status"] != "closing", ("never closed", self.seed)
        self.session.flush_logs(self.host())
        assert state["log_backlog"] == [], self.seed
        self.check_ledger()
        paths = self.store.paths
        ids = []
        for path in (paths.events_path, paths.decisions_path, paths.orders_path,
                     paths.fills_path, paths.equity_path, paths.limits_path):
            if path.is_file():
                ids += [json.loads(line)["id"] for line in path.read_bytes().splitlines()]
        assert len(ids) == len(set(ids)), ("duplicate log id", self.seed)


def test_adversarial_market_never_breaks_an_invariant(tmp_path, monkeypatch):
    monkeypatch.setattr(state_module.os, "fsync", lambda fd: None)
    totals = dict.fromkeys(("limits", "limit_fills", "closes", "kills", "torn_lines", "outages",
                            "buffered", "out_of_order", "repeated", "locked_writes",
                            "long_log_failures", "missing_files", "invalid_returns",
                            "clock_steps",
                            "wrong_clock_starts", "live_running"), 0)
    for seed in range(FIRST_SEED, FIRST_SEED + LIVES):
        life = Life(tmp_path / str(seed), seed, totals)
        life.guarded(life.trade, 0.0)
        life.guarded(life.decide, 0.0)
        for _ in range(STEPS):
            life.guarded(life.step, 0.06)
            life.guarded(life.deliver, 0.04)
        life.finish()
    print(f"seeds {FIRST_SEED}..{FIRST_SEED + LIVES - 1}: {totals}")
    if LIVES >= 100:
        assert all(totals.values()), totals
        assert totals["limit_fills"] > LIVES and totals["closes"] > LIVES // 2, totals
