"""Pure sizing, order planning, loss limits, ledger, funding and safety rules."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import math
from typing import Any

from .config import AccountConfig, SIZE_INCREMENT, PRICE_INCREMENT, MIN_NOTIONAL_USDT, PENETRATION_BPS

SIZE_EPS = 1e-9
EPS = 1e-12


def utc_ms(text: str) -> int:
    if len(text) == 10:
        dt = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    else:
        raw = text.strip()
        if raw.endswith(("Z", "z")):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
    return int(round(dt.timestamp() * 1000.0))


def iso_ms(ms: int) -> str:
    return datetime.fromtimestamp(int(ms) / 1000.0, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def utc_date(ms: int) -> str:
    return datetime.fromtimestamp(int(ms) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")


def floor_to_increment(value: float, increment: float = SIZE_INCREMENT) -> float:
    value = float(value)
    increment = float(increment)
    if not math.isfinite(value) or value <= 0.0 or increment <= 0.0:
        return 0.0
    steps = math.floor(value / increment + 1e-9)
    return round(steps * increment, 9)


def round_price(price: float, increment: float = PRICE_INCREMENT) -> float:
    if increment <= 0:
        return float(price)
    dec_inc = Decimal(str(increment))
    quant = Decimal(str(price)).quantize(dec_inc, rounding=ROUND_HALF_UP)
    return float(quant)


def target_signed_quantity(
    target_exposure: float,
    leverage: float,
    equity: float,
    price: float,
    size_increment: float = SIZE_INCREMENT,
    floor_notional: float = 0.0,
) -> float:
    """Signed target size. ``floor_notional`` > 0 takes a non-zero target that is
    worth less than it up to the smallest step that is, within equity x leverage."""
    if price <= 0.0 or not math.isfinite(price):
        raise ValueError("price must be positive")
    if equity < 0.0 or not math.isfinite(equity):
        raise ValueError("equity must be finite and non-negative")
    raw = float(target_exposure) * float(leverage) * float(equity) / float(price)
    # Nearest step, halves up, as in the study.
    steps = math.floor(abs(raw) / float(size_increment) + 0.5 + 1e-9)
    magnitude = round(steps * float(size_increment), 9)
    if (floor_notional > 0.0 and abs(float(target_exposure)) > EPS
            and magnitude * price < floor_notional - 1e-9):
        least = round(math.ceil(floor_notional / price / size_increment - 1e-9) * size_increment, 9)
        if least * price <= float(equity) * float(leverage) + 1e-9:
            magnitude = least
    if magnitude <= 0.0:
        return 0.0
    return magnitude if raw > 0.0 else -magnitude


def worsen(price: float, side: str, bps: float, tick: float = PRICE_INCREMENT) -> float:
    """A taker price ``bps`` worse than a traded price, rounded against the taker."""
    buying = str(side).upper() == "BUY"
    moved = float(price) * (1.0 + (bps if buying else -bps) * 1e-4) / float(tick)
    steps = math.ceil(moved - 1e-6) if buying else math.floor(moved + 1e-6)
    return float(Decimal(steps) * Decimal(str(tick)))


def merge_delta(current_qty: float, target_qty: float) -> float:
    """Delta for a new target after merging any unfilled prior change."""
    return round(float(target_qty) - float(current_qty), 9)


def is_reduction(current_qty: float, desired_qty: float) -> bool:
    cur = float(current_qty)
    des = float(desired_qty)
    if abs(des) >= abs(cur) - SIZE_EPS:
        return False
    if abs(des) <= SIZE_EPS:
        return True
    return cur * des > 0.0


def safety_allows_change(current_qty: float, desired_qty: float, *, data_safe: bool) -> bool:
    if data_safe:
        return True
    if abs(float(desired_qty) - float(current_qty)) <= SIZE_EPS:
        return True
    return is_reduction(current_qty, desired_qty)


@dataclass(frozen=True)
class ChangePlan:
    delta_qty: float
    quantity: float
    side: str | None
    skip_reason: str | None
    opens_or_increases: bool
    notional: float


def plan_delta(
    current_qty: float,
    desired_qty: float,
    price: float,
    *,
    size_increment: float = SIZE_INCREMENT,
    min_notional: float = MIN_NOTIONAL_USDT,
) -> ChangePlan:
    current = float(current_qty)
    desired = float(desired_qty)
    raw_delta = desired - current
    steps = round(raw_delta / float(size_increment)) if size_increment > 0 else 0
    delta = round(steps * float(size_increment), 9)
    if abs(delta) <= SIZE_EPS:
        return ChangePlan(0.0, 0.0, None, "zero_delta", False, 0.0)
    cur_zero = abs(current) <= SIZE_EPS
    des_zero = abs(desired) <= SIZE_EPS
    opens_or_increases = bool(
        not des_zero
        and (cur_zero or current * desired <= 0.0 or abs(desired) > abs(current))
    )
    quantity = abs(delta)
    notional = quantity * float(price)
    if opens_or_increases and min_notional > 0.0 and notional + 1e-9 < float(min_notional):
        return ChangePlan(0.0, 0.0, None, "min_notional", True, notional)
    side = "BUY" if delta > 0.0 else "SELL"
    return ChangePlan(delta, quantity, side, None, opens_or_increases, notional)


def equity_from_ledger(ledger: dict[str, Any], price: float | None = None) -> float:
    cash = float(ledger.get("cash_usdt", 0.0))
    qty = float(ledger.get("position_qty", 0.0))
    avg = float(ledger.get("avg_entry_price", 0.0))
    mark = float(price if price is not None else avg)
    if abs(qty) <= SIZE_EPS:
        return cash
    return cash + qty * (mark - avg)


def apply_fill_ledger(
    ledger: dict[str, Any],
    side: str,
    quantity: float,
    price: float,
    commission: float,
) -> dict[str, Any]:
    """Update cash/position/avg/realized for a linear USDT perpetual fill."""
    out = {
        "cash_usdt": float(ledger.get("cash_usdt", 0.0)),
        "position_qty": float(ledger.get("position_qty", 0.0)),
        "avg_entry_price": float(ledger.get("avg_entry_price", 0.0)),
        "realized_pnl": float(ledger.get("realized_pnl", 0.0)),
    }
    qty = abs(float(quantity))
    signed = qty if str(side).upper() == "BUY" else -qty
    price = float(price)
    fee = float(commission)
    old_qty = out["position_qty"]
    old_avg = out["avg_entry_price"]
    if abs(old_qty) <= SIZE_EPS:
        out["position_qty"] = round(signed, 9)
        out["avg_entry_price"] = price
        out["cash_usdt"] -= fee
        return out
    same_sign = old_qty * signed > 0.0
    if same_sign:
        new_qty = round(old_qty + signed, 9)
        out["avg_entry_price"] = (
            abs(old_qty) * old_avg + qty * price
        ) / abs(new_qty)
        out["position_qty"] = new_qty
        out["cash_usdt"] -= fee
        return out
    closed = min(abs(old_qty), qty)
    direction = 1.0 if old_qty > 0.0 else -1.0
    realized = closed * (price - old_avg) * direction
    out["realized_pnl"] += realized - fee
    new_qty = round(old_qty + signed, 9)
    if abs(new_qty) <= SIZE_EPS:
        new_qty = 0.0
        new_avg = 0.0
    elif old_qty * new_qty > 0.0:
        new_avg = old_avg  # partial reduction keeps average entry
    else:
        new_avg = price  # flip: residual opens at fill price
    out["position_qty"] = new_qty
    out["avg_entry_price"] = new_avg
    out["cash_usdt"] += realized - fee
    return out


def evaluate_limits(
    account: AccountConfig,
    *,
    equity: float,
    day_start_equity: float,
    peak_equity: float,
) -> dict[str, Any]:
    eq = float(equity)
    day_start = float(day_start_equity)
    peak = float(peak_equity)
    day_loss = max(0.0, (day_start - eq) / day_start * 100.0) if day_start > 0 else 0.0
    drawdown = max(0.0, (peak - eq) / peak * 100.0) if peak > 0 else 0.0
    reasons: list[str] = []
    action = "none"
    if drawdown + 1e-12 >= account.drawdown_end_pct:
        action = "end"
        reasons.append("drawdown_end")
    elif (
        day_loss + 1e-12 >= account.day_loss_pause_pct
        or drawdown + 1e-12 >= account.drawdown_pause_pct
    ):
        action = "pause"
        if day_loss + 1e-12 >= account.day_loss_pause_pct:
            reasons.append("day_loss_pause")
        if drawdown + 1e-12 >= account.drawdown_pause_pct:
            reasons.append("drawdown_pause")
    elif drawdown + 1e-12 >= account.drawdown_warn_pct:
        action = "warn"
        reasons.append("drawdown_warn")
    return {
        "day_loss_pct": day_loss,
        "drawdown_pct": drawdown,
        "action": action,
        "reasons": reasons,
        "day_loss_pause_pct": account.day_loss_pause_pct,
        "drawdown_warn_pct": account.drawdown_warn_pct,
        "drawdown_pause_pct": account.drawdown_pause_pct,
        "drawdown_end_pct": account.drawdown_end_pct,
    }


def funding_charge_usdt(position_qty: float, price: float, rate: float) -> float:
    """Funding paid (positive) by longs and received (negative) by shorts."""
    return float(position_qty) * float(price) * float(rate)


def funding_settlements_ms(start_ms: int, end_ms: int, hours=(0, 8, 16)) -> list[int]:
    """UTC funding settlement timestamps in (start_ms, end_ms]."""
    start = int(start_ms)
    end = int(end_ms)
    if end <= start:
        return []
    hour_ms = 3_600_000
    day_ms = 86_400_000
    day0 = (start // day_ms) * day_ms
    out: list[int] = []
    for day_offset in range(0, ((end - day0) // day_ms) + 2):
        base = day0 + day_offset * day_ms
        for hour in hours:
            ts = base + int(hour) * hour_ms
            if start < ts <= end:
                out.append(ts)
    return sorted(set(out))


def due_funding_settlements(last_settlement_ms: int, now_ms: int, hours=(0, 8, 16)) -> list[int]:
    start = int(last_settlement_ms)
    end = int(now_ms)
    if start <= 0 and end > 0:
        # Uninitialised state: only settlements of the day containing `end`.
        day_ms = 86_400_000
        start = (end // day_ms) * day_ms - 1
    return funding_settlements_ms(start, end, hours)


def would_cross_post_only(
    side: str,
    price: float,
    best_bid: float | None,
    best_ask: float | None,
) -> bool:
    if str(side).upper() == "BUY":
        return best_ask is not None and float(best_ask) <= float(price) + 1e-12
    return best_bid is not None and float(best_bid) >= float(price) - 1e-12


def choose_limit_price(
    *,
    side: str,
    last_price: float,
    best_bid: float | None,
    best_ask: float | None,
    price_increment: float = PRICE_INCREMENT,
    max_reposts: int = 5,
) -> tuple[float, list[dict[str, Any]]]:
    """Return resting post-only price and rejection/repost events.

    The first attempt is at the current price. If it would cross the real
    top-of-book, it is rejected and re-posted immediately to the passive side.
    """
    inc = float(price_increment)
    price = round_price(float(last_price), inc)
    events: list[dict[str, Any]] = []
    for attempt in range(max(int(max_reposts), 1)):
        if not would_cross_post_only(side, price, best_bid, best_ask):
            break
        events.append({"event": "rejected_post_only", "price": price, "attempt": attempt})
        if str(side).upper() == "BUY":
            passive = best_bid if best_bid is not None else price - inc
            price = round_price(float(passive), inc)
            guard = 0
            while (
                would_cross_post_only(side, price, best_bid, best_ask)
                and guard < 100
            ):
                price = round_price(price - inc, inc)
                guard += 1
        else:
            passive = best_ask if best_ask is not None else price + inc
            price = round_price(float(passive), inc)
            guard = 0
            while (
                would_cross_post_only(side, price, best_bid, best_ask)
                and guard < 100
            ):
                price = round_price(price + inc, inc)
                guard += 1
        events.append({"event": "reposted", "price": price, "attempt": attempt + 1})
    return price, events


def through_price_reached(side: str, limit_price: float, trade_price: float,
                          penetration_bps: float = PENETRATION_BPS) -> bool:
    """Study fill rule: a touch does not fill; penetration bps must be reached."""
    limit = float(limit_price)
    trade = float(trade_price)
    bps = float(penetration_bps) * 1e-4
    tol = 1e-9 * max(1.0, abs(limit))
    if str(side).upper() == "BUY":
        return trade <= limit * (1.0 - bps) + tol
    return trade >= limit * (1.0 + bps) - tol
