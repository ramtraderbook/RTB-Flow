"""Round trips and the model line, rebuilt from one paper account's records."""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from backend_nautilus.model_bot.config import MIN_NOTIONAL_USDT, SIZE_INCREMENT, TAKER_FEE_RATE
from backend_nautilus.model_bot.decisions import load_history_records, parse_iso_ms
from backend_nautilus.model_bot.rules import (
    apply_fill_ledger,
    equity_from_ledger,
    plan_delta,
    target_signed_quantity,
)

MAX_RECORD_BYTES = 48_000_000
HOUR_MS = 3_600_000
_QTY_EPS = 1e-9


class Unbuildable(Exception):
    """The reason something cannot be rebuilt from the records."""


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def read_records(path: Path) -> list[dict]:
    """Every parseable object in an append-only file; corrupt lines are skipped."""
    try:
        if path.stat().st_size > MAX_RECORD_BYTES:
            raise Unbuildable("records_too_large")
        raw = path.read_bytes()
    except FileNotFoundError:
        return []
    except OSError:
        raise Unbuildable("records_unreadable") from None
    out = []
    seen: set = set()
    for line in raw.split(b"\n"):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and (row.get("id") is None or row["id"] not in seen):
            seen.add(row.get("id"))
            out.append(row)
    return out


def _funding(root: Path) -> list[dict]:
    rows = {}
    for row in read_records(root / "events.jsonl"):
        if row.get("event") == "funding_settlement" and _finite(row.get("settlement_ts_ms")) is not None:
            rows[row["settlement_ts_ms"]] = row
    return list(rows.values())


def _fills(root: Path, saved: int) -> list[dict]:
    by_seq: dict[Any, dict] = {}
    for index, row in enumerate(read_records(root / "fills.jsonl")):
        if row.get("event") != "fill" or row.get("shadow"):
            continue
        seq = row.get("seq")
        if seq is not None and seq > saved:
            continue  # logged, but the state was never saved with it
        by_seq[seq if seq is not None else f"line{index}"] = row
    return list(by_seq.values())


def round_trips(root: Path, state: dict) -> list[dict]:
    """One trade per same-side position; a flip closes one and opens the next."""
    initial = float(state["initial_capital"])
    saved = int(state.get("counters", {}).get("fill_events", 0))
    events = [(row["ts_ms"], 0, row) for row in _fills(root, saved)]
    events += [(row["settlement_ts_ms"], 1, row) for row in _funding(root)]
    events.sort(key=lambda item: (item[0], item[1]))
    position = average = cash = 0.0
    cash = initial
    trades: list[dict] = []
    open_trade: dict | None = None
    for ts, kind, row in events:
        if kind == 1:
            charge = _finite(row.get("charge_usdt")) or 0.0
            cash -= charge
            target = open_trade or (trades[-1] if trades else None)
            if target is not None:
                target["funding_usdt"] += charge
            continue
        price, left = float(row["price"]), float(row["quantity"])
        fee_per_unit = (_finite(row.get("commission")) or 0.0) / left
        sign = 1.0 if str(row["side"]).upper() == "BUY" else -1.0
        while left > _QTY_EPS:
            if open_trade is None:
                open_trade = {
                    "side": "long" if sign > 0 else "short", "opened_at": ts, "closed_at": None,
                    "in_qty": 0.0, "in_value": 0.0, "out_qty": 0.0, "out_value": 0.0,
                    "max_size_btc": 0.0, "max_exposure_pct": 0.0, "orders": set(),
                    "gross_usdt": 0.0, "fees_usdt": 0.0, "funding_usdt": 0.0,
                }
            closing = position * sign < 0
            quantity = min(left, abs(position)) if closing else left
            fee = fee_per_unit * quantity
            open_trade["fees_usdt"] += fee
            cash -= fee
            if closing:
                realized = quantity * (price - average) * (1.0 if position > 0 else -1.0)
                cash += realized
                open_trade["gross_usdt"] += realized
                open_trade["out_qty"] += quantity
                open_trade["out_value"] += quantity * price
            else:
                average = (abs(position) * average + quantity * price) / (abs(position) + quantity)
                open_trade["in_qty"] += quantity
                open_trade["in_value"] += quantity * price
                open_trade["orders"].add(row.get("client_order_id"))
            position = round(position + sign * quantity, 9)
            left = round(left - quantity, 9)
            open_trade["max_size_btc"] = max(open_trade["max_size_btc"], abs(position))
            equity = cash + position * (price - average)
            if equity > 0:
                open_trade["max_exposure_pct"] = max(
                    open_trade["max_exposure_pct"], abs(position) * price / equity * 100.0)
            if abs(position) <= _QTY_EPS:
                position = average = 0.0
                open_trade["closed_at"] = ts
                trades.append(open_trade)
                open_trade = None
    if abs(position - float(state.get("position_qty", 0.0))) > SIZE_INCREMENT / 2:
        raise Unbuildable("records_do_not_match_position")
    if open_trade is not None:
        mark = _finite(state.get("last_price"))
        if not mark:
            raise Unbuildable("price_unknown")
        open_trade["gross_usdt"] += position * (mark - average)
        trades.append(open_trade)
    out = []
    for number, trade in enumerate(trades, 1):
        net = trade["gross_usdt"] - trade["fees_usdt"] - trade["funding_usdt"]
        closed = trade["closed_at"] is not None
        out.append({
            "id": number, "side": trade["side"], "status": "closed" if closed else "open",
            "opened_at": trade["opened_at"], "closed_at": trade["closed_at"],
            "entry_avg": trade["in_value"] / trade["in_qty"],
            "exit_avg": trade["out_value"] / trade["out_qty"] if closed else None,
            "max_size_btc": trade["max_size_btc"], "max_exposure_pct": trade["max_exposure_pct"],
            "additions": max(0, len(trade["orders"]) - 1), "gross_usdt": trade["gross_usdt"],
            "fees_usdt": trade["fees_usdt"], "funding_usdt": trade["funding_usdt"],
            "net_usdt": net, "net_pct_initial": net / initial * 100.0,
        })
    return out


def published(root: Path, state: dict) -> list[dict]:
    """Every decision the account could act on since its first ever start.

    Records without a first start begin at the first consumed decision.

    One row per decision: publication time, target, the account's own record of
    it (``consumed`` target or None) and the price at publication if known.
    """
    consumed: dict[int, float] = {}
    prices: dict[int, float] = {}
    for row in read_records(root / "decisions.jsonl"):
        ts = _finite(row.get("decision_ts_ms"))
        if ts is None:
            continue
        if row.get("event") == "consumed":
            consumed[int(ts)] = float(row["target_exposure"])
        price = _finite(row.get("publication_price"))
        if price:
            prices[int(ts)] = price
    first_start = _finite(state.get("first_start_ts"))
    if not consumed and first_start is None:
        raise Unbuildable("no_consumed_decision")
    source = state.get("decision_source")
    history = load_history_records(Path(source) / "history.jsonl") if source else []
    if not history:
        raise Unbuildable("history_unavailable")
    out: dict[int, dict] = {}
    for row in history:
        ts = parse_iso_ms(row.get("decision_ts"))
        at = parse_iso_ms(row.get("generated_at"))
        target = _finite(row.get("target_exposure"))
        if ts is None or at is None or target is None:
            continue
        before_the_test = consumed.get(ts) is None and (
            at < first_start if first_start is not None else ts < min(consumed))
        if (before_the_test or ts in out
                or row.get("decision_status") not in (None, "applied")
                or row.get("source") not in (None, "", "live")):
            continue
        out[ts] = {"decision_ts": ts, "published": at, "target": target,
                   "consumed": consumed.get(ts), "price": prices.get(ts)}
    if not out and not consumed:
        raise Unbuildable("no_consumed_decision")
    return [out[ts] for ts in sorted(out)]


def model_line(root: Path, state: dict,
               mark_times: list[tuple[int, float]]) -> tuple[list[tuple[int, float]], list[str]]:
    """((ts, result %), flags) of a taker that follows every published decision.

    It trades at each publication at the price of that moment. Without that price
    it takes the first one known afterwards and says so.
    """
    initial, leverage = float(state["initial_capital"]), float(state["leverage"])
    floor = MIN_NOTIONAL_USDT if state.get("minimum_order_floor") else 0.0
    rows = published(root, state)
    known = sorted([(r["published"], r["price"]) for r in rows if r["price"]] + list(mark_times))
    decisions, flags = [], []
    for row in rows:
        if not row["price"]:
            later = next((price for ts, price in known if ts >= row["published"]), None)
            if later is None:
                flags.append(f"price_pending:{row['decision_ts']}")
                continue
            flags.append(f"price_approximated:{row['decision_ts']}")
            row = {**row, "price": later}
        decisions.append(row)
    if not decisions:
        raise Unbuildable("price_unknown")
    start = decisions[0]["published"]
    events = [(row["published"], 0, row) for row in decisions]
    events += [(row["settlement_ts_ms"], 1, row) for row in _funding(root)
               if row["settlement_ts_ms"] >= start]
    events += [(ts, 2, price) for ts, price in mark_times if ts >= start]
    events.sort(key=lambda item: (item[0], item[1]))
    ledger = {"cash_usdt": initial, "position_qty": 0.0, "avg_entry_price": 0.0, "realized_pnl": 0.0}
    target = None
    points = []
    for ts, kind, row in events:
        if kind == 2:
            points.append((ts, (equity_from_ledger(ledger, row) / initial - 1.0) * 100.0))
        elif kind == 1:
            price, rate = _finite(row.get("price")), _finite(row.get("rate"))
            if price and rate is not None:
                ledger["cash_usdt"] -= ledger["position_qty"] * price * rate
        else:
            wanted, price = row["target"], row["price"]
            if target is not None and abs(wanted - target) <= 1e-12:
                continue
            target = wanted
            equity = max(0.0, equity_from_ledger(ledger, price))
            plan = plan_delta(
                ledger["position_qty"],
                target_signed_quantity(wanted, leverage, equity, price, SIZE_INCREMENT, floor),
                price, size_increment=SIZE_INCREMENT, min_notional=MIN_NOTIONAL_USDT)
            if plan.skip_reason is None:
                ledger = apply_fill_ledger(ledger, plan.side, plan.quantity, price,
                                           plan.quantity * price * TAKER_FEE_RATE)
    return points, flags
