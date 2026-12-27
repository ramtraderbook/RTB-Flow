"""T29/S20/S24 property: one ledger rule for real, aggregate and split fills.

Per own order and side, booked quantity is the greater of what real venue
trades prove and what the order itself proves; real trades replace invented
ones up to their own quantity and the rest is one invented residual; an
episode is complete only when every quantity is real, or no invented residual
remains and venue net and every own order's filled quantity agree. The rows of
the live intrabar session are the projection of the episodes.
"""
from __future__ import annotations

import inspect
import math
import random

import pytest

from backend_nautilus.live import episode_ledger as ledger_module
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

RATE = 0.0005
STEP_TOL = 1e-7
RESULT_TOL = 1e-5
def _cash(trade):
    qty = float(trade.get("qty") or 0.0)
    price = float(trade.get("price") or 0.0)
    fee = float(trade.get("commission_account", trade.get("commission")) or 0.0)
    return (-qty * price if trade.get("side") == "BUY" else qty * price) - fee


def _make_order(rng, side, order_id, cid, ts0, trade_counter, total_qty):
    n = rng.randint(1, 4)
    if rng.random() < 0.45:
        qty = total_qty / n
        qtys = [qty] * n
    else:
        fractions = [rng.uniform(0.2, 1.0) for _ in range(n)]
        total_fraction = math.fsum(fractions)
        qtys = [total_qty * f / total_fraction for f in fractions]
    if rng.random() < 0.4:
        px = round(rng.uniform(49000.0, 51000.0), 2)
        prices = [px] * n
    else:
        prices = [round(rng.uniform(49000.0, 51000.0), 2) for _ in range(n)]
    truth_qty = math.fsum(qtys)
    order_size = truth_qty + (
        round(rng.uniform(0.0, 0.1), 4) if rng.random() < 0.3 else 0.0
    )
    fills = []
    ts = ts0
    for q, p in zip(qtys, prices):
        ts += rng.randint(1, 5)
        trade_counter[0] += 1
        fills.append({
            "trade_id": str(trade_counter[0]),
            "order_id": order_id,
            "cid": cid,
            "side": side,
            "qty": q,
            "price": p,
            "commission": q * p * RATE,
            "commission_currency": "USDT",
            "ts": ts,
            "own": True,
            "synthetic": False,
            "order_qty": order_size,
        })
    return fills, truth_qty, order_size, ts


def _invented(rng, fills, order_id, cid, side, ts):
    if len(fills) <= 1 and rng.random() < 0.55:
        return []
    indices = list(range(len(fills)))
    rng.shuffle(indices)
    k = rng.randint(1, len(indices))
    subset = [fills[i] for i in indices[:k]]
    sub_qty = math.fsum(float(t["qty"]) for t in subset)
    sub_notional = math.fsum(float(t["qty"]) * float(t["price"]) for t in subset)
    if sub_qty <= 0.0:
        return []
    vwap = sub_notional / sub_qty
    order_size = float(fills[0].get("order_qty") or sub_qty)
    if rng.random() < 0.5:
        pieces = [(sub_qty, vwap)]
    else:
        cut = rng.randint(2, 3)
        fractions = [rng.uniform(0.2, 1.0) for _ in range(cut)]
        total = math.fsum(fractions)
        pieces = []
        left = sub_qty
        for idx, frac in enumerate(fractions):
            q = left if idx == cut - 1 else sub_qty * frac / total
            pieces.append((q, vwap))
            left -= q
    out = []
    for idx, (q, p) in enumerate(pieces):
        out.append({
            "trade_id": f"gen-{order_id}-{idx}-{rng.randint(0, 10**9)}",
            "order_id": order_id,
            "cid": cid,
            "side": side,
            "qty": q,
            "price": p,
            "commission": 0.0,
            "commission_currency": None,
            "ts": ts,
            "own": True,
            "synthetic": True,
            "order_qty": order_size,
        })
    return out


def _scenario(seed):
    rng = random.Random(seed)
    counter = [seed * 1000 + 10]
    episodes = []
    truth_qty = {}
    order_size = {}
    proof = {}
    own_fills = []
    events = []
    expected_result = 0.0
    episode_by_id = {}
    episode_results = {}
    two_episodes = rng.random() < 0.4
    count = 2 if two_episodes else 1
    ts = 1_000_000 + rng.randint(0, 100_000)
    for ep_idx in range(count):
        direction = rng.choice(("LONG", "SHORT"))
        entry_side = "BUY" if direction == "LONG" else "SELL"
        exit_side = "SELL" if entry_side == "BUY" else "BUY"
        episode_qty = rng.choice([0.02, 0.05, 0.1, 0.15, 0.2, 0.3])
        for leg_idx, side in enumerate((entry_side, exit_side)):
            order_id = str(seed * 10 + ep_idx * 2 + leg_idx + 1)
            cid = f"EO-{seed}-{ep_idx}-{leg_idx}"
            fills, qty, size, last_ts = _make_order(
                rng, side, order_id, cid, ts, counter, episode_qty,
            )
            ts = last_ts + rng.randint(1, 20)
            truth_qty[(order_id, side)] = qty
            order_size[(order_id, side)] = size
            proof[order_id] = qty
            proof[cid] = qty
            own_fills.extend(fills)
            for t in fills:
                cash = _cash(t)
                expected_result += cash
                episode_results[ep_idx] = episode_results.get(ep_idx, 0.0) + cash
                episode_by_id[str(t["trade_id"])] = ep_idx
                events.append([dict(t)])
            invented = _invented(rng, fills, order_id, cid, side, last_ts)
            for t in invented:
                if rng.random() < 0.25:
                    continue  # a lost lookup/invented report
                events.append([dict(t)])
        ts += rng.randint(50, 200)
        if ep_idx + 1 < count and rng.random() < 0.7:
            # A foreign roundtrip between the two episodes, kept as one arrival
            # pair so it never leaves the hand position half known.
            web_qty = round(rng.uniform(0.01, 0.1), 4) or 0.01
            web_px = round(rng.uniform(49000.0, 51000.0), 2)
            counter[0] += 2
            f1 = {
                "trade_id": str(counter[0] - 1), "order_id": f"web-{seed}",
                "cid": f"web-{seed}", "side": "BUY", "qty": web_qty,
                "price": web_px, "commission": web_qty * web_px * RATE,
                "commission_currency": "USDT", "ts": ts, "own": False,
                "synthetic": False,
            }
            f2 = dict(
                f1, trade_id=str(counter[0]), side="SELL",
                price=round(web_px + rng.uniform(-50.0, 50.0), 2),
            )
            f2["commission"] = f2["qty"] * f2["price"] * RATE
            events.append([f1, f2])
            ts += rng.randint(50, 200)
    # Repeated report deliveries keep the same trade id.
    for _ in range(rng.randint(0, 2)):
        if events:
            chosen = rng.choice(events)
            events.append([dict(r) for r in chosen])
    rng.shuffle(events)
    return {
        "events": events,
        "truth_qty": truth_qty,
        "order_size": order_size,
        "proof": proof,
        "expected_result": expected_result,
        "own_ids": {str(t["trade_id"]) for t in own_fills},
        "episode_by_id": episode_by_id,
        "episode_results": episode_results,
    }


def _deterministic_scenario(kind):
    """Case A and the round-15 equal slices, with every real trade known."""
    ts = 2_000_000
    own_fills = []
    events = []
    truth_qty = {}
    order_size = {}
    proof = {}
    episode_by_id = {}
    episode_results = {}
    expected_result = 0.0
    counter = 0
    specs = [
        ("LONG", "1001", "EO-1", "BUY", "1002", "XO-1", "SELL"),
    ]
    for ep_idx, (_dir, oid_in, cid_in, side_in, oid_out, cid_out, side_out) in enumerate(specs):
        for leg_idx, (oid, cid, side) in enumerate(
            ((oid_in, cid_in, side_in), (oid_out, cid_out, side_out)),
        ):
            fills = []
            for fill_idx in range(2):
                ts += 10
                counter += 1
                t = {
                    "trade_id": str(counter), "order_id": oid, "cid": cid,
                    "side": side, "qty": 0.05, "price": 50000.0,
                    "commission": 0.05 * 50000.0 * RATE,
                    "commission_currency": "USDT", "ts": ts,
                    "own": True, "synthetic": False, "order_qty": 0.1,
                }
                fills.append(t)
            truth_qty[(oid, side)] = 0.1
            order_size[(oid, side)] = 0.1
            proof[oid] = 0.1
            proof[cid] = 0.1
            for t in fills:
                own_fills.append(t)
                cash = _cash(t)
                expected_result += cash
                episode_results[ep_idx] = episode_results.get(ep_idx, 0.0) + cash
                episode_by_id[str(t["trade_id"])] = ep_idx
            if kind == "equal_slices":
                invented = [{
                    "trade_id": f"lookup-{oid}", "order_id": oid, "cid": cid,
                    "side": side, "qty": 0.05, "price": 50000.0,
                    "commission": 0.0, "commission_currency": None,
                    "ts": fills[-1]["ts"], "own": True, "synthetic": True,
                    "order_qty": 0.1,
                }]
            else:
                invented = [{
                    "trade_id": f"aggregate-{oid}", "order_id": oid, "cid": cid,
                    "side": side, "qty": 0.1, "price": 50000.0,
                    "commission": 0.0, "commission_currency": None,
                    "ts": fills[-1]["ts"], "own": True, "synthetic": True,
                    "order_qty": 0.1,
                }]
            # Early reports: invented + first real slice of each leg; the
            # second real slice arrives afterwards.
            events.append([dict(invented[0])])
            events.append([dict(fills[0])])
            events.append([dict(fills[1])])
    # Put invented + first real of both legs before the missing second slice.
    ordered_events = [events[0], events[3], events[1], events[4], events[2], events[5]]
    return {
        "events": ordered_events,
        "truth_qty": truth_qty,
        "order_size": order_size,
        "proof": proof,
        "expected_result": expected_result,
        "own_ids": {str(t["trade_id"]) for t in own_fills},
        "episode_by_id": episode_by_id,
        "episode_results": episode_results,
    }


def _check_sequence(module, supports, data, label, seed):
    arrived = []
    rows = []
    counter = 0
    arrived_real = set()
    started_episodes = set()
    seen_event = 0
    for event in data["events"]:
        seen_event += 1
        arrived.extend(event)
        for record in event:
            tid = str(record.get("trade_id"))
            if tid in data["own_ids"]:
                arrived_real.add(tid)
                started_episodes.add(data["episode_by_id"][tid])
        kwargs = {
            "venue_net": 0.0,
            "fee_rate": RATE,
        }
        if supports:
            kwargs["order_filled_qty"] = data["proof"]
        own_in = [r for r in arrived if r.get("own")]
        foreign_in = [r for r in arrived if not r.get("own")]
        result = module.build_ledger(own_in, foreign_in, **kwargs)
        booked = {}
        for trade in result.get("trades") or []:
            if not trade.get("own"):
                continue
            key = (
                str(trade.get("order_id") or trade.get("cid") or ""),
                str(trade.get("side") or ""),
            )
            booked[key] = booked.get(key, 0.0) + float(trade.get("qty") or 0.0)
        for key, qty in booked.items():
            truth = data["truth_qty"].get(key)
            if truth is None:
                continue
            assert -STEP_TOL <= qty <= truth + STEP_TOL, (
                f"quantity above truth seed={label}/{seed} step={seen_event} "
                f"key={key} qty={qty} truth={truth}"
            )
            size = data["order_size"].get(key, truth)
            assert qty <= size + STEP_TOL, (
                f"quantity above order seed={label}/{seed} step={seen_event} "
                f"key={key} qty={qty} size={size}"
            )
        missing = data["own_ids"] - arrived_real
        missing_started = {
            tid for tid in missing
            if data["episode_by_id"][tid] in started_episodes
        }
        if missing_started and result.get("incomplete_reason") is None:
            started_truth = math.fsum(
                data["episode_results"][ep] for ep in started_episodes
            )
            assert result.get("result_total", 0.0) == pytest.approx(
                started_truth, rel=0, abs=RESULT_TOL,
            ), (
                f"complete with another result seed={label}/{seed} "
                f"step={seen_event} missing={len(missing_started)} "
                f"result={result.get('result_total')} truth={started_truth}"
            )
        if not missing:
            assert result.get("incomplete_reason") is None, (
                f"complete expected seed={label}/{seed} step={seen_event} "
                f"reason={result.get('incomplete_reason')}"
            )
            for key, truth in data["truth_qty"].items():
                assert booked.get(key, 0.0) == pytest.approx(
                    truth, rel=0, abs=STEP_TOL,
                ), (
                    f"final quantity seed={label}/{seed} step={seen_event} "
                    f"key={key} booked={booked.get(key)} truth={truth}"
                )
            assert result.get("result_total", 0.0) == pytest.approx(
                data["expected_result"], rel=0, abs=RESULT_TOL,
            ), (
                f"final result seed={label}/{seed} step={seen_event} "
                f"result={result.get('result_total')} "
                f"truth={data['expected_result']}"
            )
        rows, counter, _ = YAMLSignalStrategy._project_episode_rows(
            result.get("episodes") or [], rows, next_id=counter,
        )
        rows_sum = math.fsum(
            float(row.get("realized_pnl") or 0.0) for row in rows
        )
        assert rows_sum == pytest.approx(
            result.get("result_total", 0.0), rel=0, abs=RESULT_TOL,
        ), (
            f"row projection seed={label}/{seed} step={seen_event} "
            f"rows={rows_sum} ledger={result.get('result_total')}"
        )


def _run_property(module=ledger_module, sequences=20_000, seed_base=29_000_000):
    print(
        f"PROPERTY seeds {seed_base}..{seed_base + sequences - 1} "
        f"n={sequences} plus deterministic equal_slices and case_a"
    )
    supports = "order_filled_qty" in inspect.signature(
        module.build_ledger,
    ).parameters
    _check_sequence(
        module, supports, _deterministic_scenario("equal_slices"),
        "equal_slices", seed_base,
    )
    _check_sequence(
        module, supports, _deterministic_scenario("case_a"),
        "case_a", seed_base,
    )
    for offset in range(sequences):
        seed = seed_base + offset
        _check_sequence(module, supports, _scenario(seed), seed, seed)


def test_ledger_rule_property_20000_sequences():
    _run_property(sequences=20_000, seed_base=29_000_000)
