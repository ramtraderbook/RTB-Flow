"""Read-only model paper status/trades views for the hourly-flow loopback API."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path
from typing import Any

from .config import (
    DEFAULT_PAPER_BOT_ID,
    DEFAULT_PAPER_DISPLAY_NAME,
    PAPER_ACCOUNTS,
    PAPER_EQUITY_MAX_BYTES,
    PAPER_EQUITY_MAX_POINTS,
    PAPER_STATE_STALE_AFTER_MS,
)
from .paper_records import (
    HOUR_MS,
    Unbuildable,
    model_line,
    published,
    read_records,
    round_trips,
)
from .store import read_jsonl_bounded

S10_MIN_DECISIONS = 25
S10_MIN_FILLED = 10
S10_MIN_HELD_MS = 48 * HOUR_MS
S10_MIN_FILL_RATIO = 0.95
S10_MAX_DIFFERENCE_PCT = 0.5
S10_SOURCE_LATE_MS = 60 * 60_000
S10_FAIL_MIN_POSTED = 5
S10_FAIL_FILL_RATIO = 0.5
S10_FAIL_NO_FILL_MS = 72 * HOUR_MS
# A decision this recent may not have been read yet.
S10_READ_GRACE_MS = 120_000
MAX_PAPER_STATE_BYTES = 1_000_000
MAX_PAPER_TRADES_LINES = 1000
MAX_PAPER_TRADES_BYTES = 2_000_000


def _number(value: Any) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _account_payload(
    paper_root: str | Path,
    bot_id: str,
    account: str,
    now_ms: int,
    *,
    stale_after_ms: int = PAPER_STATE_STALE_AFTER_MS,
) -> dict[str, Any]:
    base = {
        "account_id": account,
        "status": "not_available",
        "simulated": True,
        "approved_for_trading": False,
        "stale": False,
        "reason": None,
        "display_name": None,
        "last_heartbeat_ts": None,
        "initial_capital": None,
        "leverage": None,
        "day_start_equity": None,
        "day_result_usdt": None,
        "day_result_pct": None,
        "peak_equity": None,
        "s10_difference_pct": None,
        "s10_computed_at_ms": None,
        "s10": None,
        "closing": None,
        "equity": None,
        "cash_usdt": None,
        "position_qty": None,
        "avg_entry_price": None,
        "last_price": None,
        "target_exposure": None,
        "expected_position_qty": None,
        "data_safety": None,
        "engine": None,
        "open_order": None,
        "open_orders": [],
        "result_pct": None,
        "drawdown_pct": None,
        "day_loss_pct": None,
        "limits": None,
        "limits_config": None,
        "counters": None,
        "shadow": None,
        "pause_reason": None,
        "end_reason": None,
        "minimum_order_floor": False,
        "minimum_floor": None,
        "config_mismatch": None,
    }
    path = Path(paper_root) / bot_id / account / "state.json"
    try:
        st = path.stat()
    except FileNotFoundError:
        base["reason"] = "state_file_absent"
        return base
    except OSError:
        base["status"] = "error"
        base["reason"] = "state_file_unreadable"
        return base
    if st.st_size > MAX_PAPER_STATE_BYTES:
        base["status"] = "error"
        base["reason"] = "state_file_too_large"
        return base
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        base["status"] = "error"
        base["reason"] = "state_file_unreadable"
        return base
    except (json.JSONDecodeError, ValueError):
        base["status"] = "error"
        base["reason"] = "state_file_corrupt"
        return base
    if not isinstance(data, dict):
        base["status"] = "error"
        base["reason"] = "state_file_corrupt"
        return base
    heartbeat = _number(data.get("last_heartbeat_ts"))
    heartbeat_ms = int(heartbeat) if heartbeat is not None else None
    stale = heartbeat_ms is None or (int(now_ms) - heartbeat_ms) > int(stale_after_ms)
    raw_status = data.get("status")
    status = raw_status if isinstance(raw_status, str) and raw_status else "unknown"
    if stale and status not in ("ended", "paused", "stopped"):
        status = "stale"
    mismatch = data.get("config_mismatch")
    if mismatch and status not in ("ended", "stale"):
        status = "paused"
    floor = data.get("minimum_floor") if isinstance(data.get("minimum_floor"), dict) else {}
    open_order = data.get("open_order")
    equity = _number(data.get("equity"))
    initial = _number(data.get("initial_capital"))
    result_pct = None
    if equity is not None and initial not in (None, 0):
        result_pct = (float(equity) / float(initial) - 1.0) * 100.0
    limits = data.get("limits") if isinstance(data.get("limits"), dict) else None
    shadow = data.get("shadow") if isinstance(data.get("shadow"), dict) else None
    counters = data.get("counters") if isinstance(data.get("counters"), dict) else None
    day_start = _number(data.get("day_start_equity"))
    today = datetime.fromtimestamp(int(now_ms) / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
    # Before the first price, or after a day with no update, today is unknown.
    if data.get("day_date") != today or not data.get("last_price"):
        day_start = None
    day_usdt = day_pct = None
    if equity is not None and day_start:
        day_usdt = float(equity) - float(day_start)
        day_pct = day_usdt / float(day_start) * 100.0
    if limits is not None:
        if limits.get("last_evaluated_ts") is None or day_start is None:
            limits = {**limits, "day_loss_pct": None, "drawdown_pct": None}
        config = data.get("limits_config") if isinstance(data.get("limits_config"), dict) else {}
        limits = {
            **limits,
            "pause_day_loss_pct": _number(config.get("day_loss_pause_pct")),
            "warn_drawdown_pct": _number(config.get("drawdown_warn_pct")),
            "pause_drawdown_pct": _number(config.get("drawdown_pause_pct")),
            "end_drawdown_pct": _number(config.get("drawdown_end_pct")),
        }
    base.update(
        {
            "initial_capital": initial,
            "leverage": _number(data.get("leverage")),
            "day_start_equity": day_start,
            "day_result_usdt": day_usdt,
            "day_result_pct": day_pct,
            "peak_equity": _number(data.get("peak_equity")),
            "status": status,
            "stale": bool(stale),
            "reason": "heartbeat_stale" if stale else None,
            "display_name": data.get("display_name"),
            "last_heartbeat_ts": heartbeat_ms,
            "equity": _number(data.get("equity")),
            "cash_usdt": _number(data.get("cash_usdt")),
            "position_qty": _number(data.get("position_qty")),
            "avg_entry_price": _number(data.get("avg_entry_price")) or None,
            "last_price": _number(data.get("last_price")) or None,
            "target_exposure": _number(data.get("target_exposure")),
            "expected_position_qty": _number(data.get("expected_position_qty")),
            "data_safety": data.get("data_safety"),
            "engine": data.get("engine"),
            "open_order": open_order if isinstance(open_order, dict) else None,
            "open_orders": [open_order] if isinstance(open_order, dict) else [],
            "result_pct": result_pct,
            "drawdown_pct": _number(limits.get("drawdown_pct")) if limits else None,
            "day_loss_pct": _number(limits.get("day_loss_pct")) if limits else None,
            "limits": limits,
            "limits_config": data.get("limits_config"),
            "counters": counters,
            "shadow": shadow,
            "closing": data.get("closing") if isinstance(data.get("closing"), dict) else None,
            "pause_reason": "config_mismatch" if mismatch else data.get("pause_reason"),
            "end_reason": data.get("end_reason"),
            "minimum_order_floor": bool(data.get("minimum_order_floor")),
            "minimum_floor": floor.get("last"),
            "config_mismatch": mismatch,
            "simulated": True,
            "approved_for_trading": False,
        }
    )
    mark = _number(data.get("last_price"))
    if result_pct is not None and mark:
        try:
            points, _ = model_line(path.parent, data, [(int(now_ms), float(mark))])
            _, model_pct = points[-1]
            base["s10_difference_pct"] = result_pct - model_pct
            base["s10_computed_at_ms"] = int(now_ms)
        except (Unbuildable, IndexError, KeyError, TypeError, ValueError):
            pass
    base["s10"] = _s10(path.parent, data, account, base["s10_difference_pct"], int(now_ms))
    return base


def _s10(root: Path, state: dict, account: str, difference: float | None, now_ms: int) -> dict:
    """The success verdict: all checks together, and only with enough evidence."""
    out = {"decisions_ok": None, "fills_ok": None, "difference_ok": None,
           "decisions_source_late": None, "verdict": "not_yet", "reasons": []}
    reasons = out["reasons"]
    enough = True
    failures: list[str] = []
    try:
        rows = [r for r in published(root, state)
                if r["consumed"] is not None or now_ms - r["published"] > S10_READ_GRACE_MS]
        late = [r for r in rows if r["published"] - r["decision_ts"] > S10_SOURCE_LATE_MS]
        out["decisions_source_late"] = len(late)
        if late:
            reasons.append(f"decisions_source_late:{len(late)}")
        wrong = [r for r in rows if r not in late and (
                 r["consumed"] is None or abs(r["consumed"] - r["target"]) > 1e-9)]
        if rows:
            out["decisions_ok"] = not wrong
        if wrong:
            reasons.append(f"decisions_not_matching:{len(wrong)}")
        if len(rows) < S10_MIN_DECISIONS:
            enough = False
            reasons.append(f"decisions:{len(rows)}/{S10_MIN_DECISIONS}")
        held = sum((t["closed_at"] or now_ms) - t["opened_at"] for t in round_trips(root, state))
        if held < S10_MIN_HELD_MS:
            enough = False
            reasons.append(f"hours_with_position:{int(held // HOUR_MS)}/{S10_MIN_HELD_MS // HOUR_MS}")
        counters = state.get("counters") or {}
        filled = int(counters.get("orders_filled", 0))
        ended = filled + int(counters.get("orders_merged", 0))
        if ended:
            out["fills_ok"] = filled / ended >= S10_MIN_FILL_RATIO - 1e-12
        if out["fills_ok"] is False:
            reasons.append(f"orders_filled:{filled}/{ended}")
        if (len(rows) >= S10_MIN_DECISIONS and ended and filled / ended < S10_FAIL_FILL_RATIO
                and int(counters.get("orders_posted", 0)) >= S10_FAIL_MIN_POSTED):
            failures.append(f"fill_rate_below_half:{filled}/{ended}")
        since = state.get("unfilled_since_ms")
        if since is not None and now_ms - int(since) >= S10_FAIL_NO_FILL_MS:
            failures.append("no_fill_for_72h")
        if filled < S10_MIN_FILLED:
            enough = False
            reasons.append(f"filled_orders:{filled}/{S10_MIN_FILLED}")
    except Unbuildable as exc:
        reasons.append(str(exc))
        return out
    except (OSError, KeyError, TypeError, ValueError):
        reasons.append("records_unreadable")
        return out
    checks = [out["decisions_ok"], out["fills_ok"]]
    if account == "A":  # S10 sets the difference limit on the 10,000 account
        if difference is None:
            enough = False
            reasons.append("difference_unavailable")
        else:
            out["difference_ok"] = abs(difference) <= S10_MAX_DIFFERENCE_PCT
            if not out["difference_ok"]:
                reasons.append(f"difference_pct:{difference:.3f}")
        checks.append(out["difference_ok"])
    else:
        reasons.append("difference_judged_on_account_A")
    reasons.extend(failures)
    if failures:
        out["verdict"] = "fail"
    elif enough and None not in checks:
        out["verdict"] = "pass" if all(checks) else "fail"
    return out


def load_paper_status(
    paper_root: str | Path,
    now_ms: int,
    *,
    bot_id: str = DEFAULT_PAPER_BOT_ID,
    stale_after_ms: int = PAPER_STATE_STALE_AFTER_MS,
) -> dict[str, Any]:
    accounts = {
        account: _account_payload(
            paper_root, bot_id, account, int(now_ms), stale_after_ms=stale_after_ms
        )
        for account in PAPER_ACCOUNTS
    }
    display_name = DEFAULT_PAPER_DISPLAY_NAME if bot_id == DEFAULT_PAPER_BOT_ID else bot_id
    for payload in accounts.values():
        if payload.get("display_name"):
            display_name = str(payload.get("display_name"))
            break
    return {
        "status": "ok" if any(a.get("status") != "not_available" for a in accounts.values()) else "not_available",
        "simulated": True,
        "approved_for_trading": False,
        "bot_id": bot_id,
        "display_name": display_name,
        "accounts": accounts,
        "generated_at_ms": int(now_ms),
    }


def load_paper_trades(
    paper_root: str | Path,
    account: str,
    now_ms: int,
    *,
    bot_id: str = DEFAULT_PAPER_BOT_ID,
    stale_after_ms: int = PAPER_STATE_STALE_AFTER_MS,
) -> dict[str, Any]:
    if account not in PAPER_ACCOUNTS:
        raise ValueError(f"unknown account: {account!r}")
    state_payload = _account_payload(
        paper_root, bot_id, account, int(now_ms), stale_after_ms=stale_after_ms
    )
    root = Path(paper_root) / bot_id / account
    fills, fills_truncated, fills_exists = read_jsonl_bounded(
        root / "fills.jsonl",
        max_bytes=MAX_PAPER_TRADES_BYTES,
        max_lines=MAX_PAPER_TRADES_LINES,
    )
    orders, orders_truncated, _ = read_jsonl_bounded(
        root / "orders.jsonl",
        max_bytes=MAX_PAPER_TRADES_BYTES,
        max_lines=MAX_PAPER_TRADES_LINES,
    )
    decisions, decisions_truncated, _ = read_jsonl_bounded(
        root / "decisions.jsonl",
        max_bytes=512_000,
        max_lines=200,
    )
    raw_status = state_payload["status"]
    reason = state_payload.get("reason")
    if raw_status in ("not_available", "error"):
        status = raw_status
    elif state_payload.get("stale"):
        status = "stale"
    else:
        status = "ok"
    trips, trips_reason = None, reason
    if status not in ("not_available", "error"):
        try:
            state = json.loads((root / "state.json").read_text(encoding="utf-8"))
            trips, trips_reason = round_trips(root, state), None
        except Unbuildable as exc:
            trips_reason = str(exc)
        except (OSError, KeyError, TypeError, ValueError, ZeroDivisionError):
            trips_reason = "records_unreadable"
    if status in ("not_available", "error"):
        return {
            "status": status,
            "reason": reason,
            "account": account,
            "bot_id": bot_id,
            "display_name": state_payload.get("display_name") or (
                DEFAULT_PAPER_DISPLAY_NAME if bot_id == DEFAULT_PAPER_BOT_ID else bot_id
            ),
            "simulated": True,
            "approved_for_trading": False,
            "stale": bool(state_payload.get("stale")),
            "round_trips": None,
            "round_trips_reason": trips_reason,
            "fills": [],
            "orders": [],
            "decisions": [],
            "truncated": bool(fills_truncated or orders_truncated),
            "limits": MAX_PAPER_TRADES_LINES,
            "state": state_payload,
        }
    return {
        "status": status,
        "reason": reason,
        "account": account,
        "bot_id": bot_id,
        "display_name": state_payload.get("display_name") or (
            DEFAULT_PAPER_DISPLAY_NAME if bot_id == DEFAULT_PAPER_BOT_ID else bot_id
        ),
        "simulated": True,
        "approved_for_trading": False,
        "stale": bool(state_payload.get("stale")),
        "round_trips": trips,
        "round_trips_reason": trips_reason,
        "fills": fills,
        "orders": orders,
        "decisions": decisions,
        "fills_file_exists": fills_exists,
        "truncated": bool(fills_truncated or orders_truncated or decisions_truncated),
        "limits": MAX_PAPER_TRADES_LINES,
        "state": state_payload,
    }


def _equity_points(path: Path, since_ms: int) -> tuple[list[tuple[int, float]], bool]:
    truncated = path.stat().st_size > PAPER_EQUITY_MAX_BYTES
    points: dict[int, float] = {}
    with open(path, "rb") as handle:
        if truncated:
            handle.seek(-PAPER_EQUITY_MAX_BYTES, 2)
            handle.readline()
        for line in handle:
            try:
                row = json.loads(line)
                ts, equity = _number(row["ts_ms"]), _number(row["equity"])
            except (ValueError, TypeError, KeyError):
                continue
            if ts is not None and equity is not None and ts >= since_ms:
                points[int(ts)] = float(equity)
    return sorted(points.items()), truncated


def _downsample(points: list[tuple[int, float]]) -> list[tuple[int, float]]:
    """Minimum and last value of each time bucket, so drawdowns stay visible."""
    first, span = points[0][0], points[-1][0] - points[0][0] + 1
    count = PAPER_EQUITY_MAX_POINTS // 2
    buckets: dict[int, list] = {}
    for point in points:
        kept = buckets.setdefault((point[0] - first) * count // span, [point, point])
        if point[1] < kept[0][1]:
            kept[0] = point
        kept[1] = point
    return sorted({p for kept in buckets.values() for p in kept})


def _hour_marks(root: Path, history_path: Path | None, now_ms: int) -> list[tuple[int, float]]:
    """Price at every hour: the scorer's hourly close, else the bot's own minute price."""
    marks: dict[int, float] = {}
    for row in read_records(root / "equity.jsonl"):
        ts, price = _number(row.get("ts_ms")), _number(row.get("price"))
        if ts is None or not price:
            continue
        hour = (int(ts) // HOUR_MS + 1) * HOUR_MS
        if hour - ts <= 5 * 60_000:
            marks[hour] = float(price)
    for row in read_records(history_path) if history_path is not None else []:
        price = _number(row.get("price_close"))
        try:
            hour = int(datetime.fromisoformat(str(row["hour_ts"]).replace("Z", "+00:00")).timestamp() * 1000)
        except (KeyError, ValueError):
            continue
        if price:
            marks[hour] = float(price)
    return sorted((hour, price) for hour, price in marks.items() if hour < now_ms)


def _model_series(root: Path, history_path: Path | None, now_ms: int,
                  since_ms: int) -> tuple[str, list, list]:
    try:
        state = json.loads((root / "state.json").read_text(encoding="utf-8"))
        marks = _hour_marks(root, history_path, now_ms)
        if _number(state.get("last_price")):
            marks.append((int(now_ms), float(state["last_price"])))
        points, flags = model_line(root, state, marks)
        points = [p for p in points if p[0] >= since_ms]
    except FileNotFoundError:
        return "state_file_absent", [], []
    except Unbuildable as exc:
        return str(exc), [], []
    except (OSError, KeyError, TypeError, ValueError):
        return "records_unreadable", [], []
    if len(points) > PAPER_EQUITY_MAX_POINTS:
        points = _downsample(points)
    return ("ok" if points else "no_points_in_window"), points, flags[-50:]


def load_paper_equity(
    paper_root: str | Path,
    account: str,
    now_ms: int,
    *,
    hours: int = 720,
    bot_id: str = DEFAULT_PAPER_BOT_ID,
    history_path: str | Path | None = None,
) -> dict[str, Any]:
    if account not in PAPER_ACCOUNTS:
        raise ValueError(f"unknown account: {account!r}")
    out = {
        "status": "not_available",
        "reason": "equity_file_absent",
        "account": account,
        "bot_id": bot_id,
        "simulated": True,
        "approved_for_trading": False,
        "points": [],
        "downsampled": False,
        "truncated": False,
    }
    path = Path(paper_root) / bot_id / account / "equity.jsonl"
    since_ms = int(now_ms) - int(hours) * 3_600_000
    model_status, model, flags = _model_series(
        path.parent, None if history_path is None else Path(history_path), int(now_ms), since_ms)
    out["model_status"] = model_status
    out["model_flags"] = flags
    out["model_points"] = [{"ts": ts, "result_pct": pct} for ts, pct in model]
    try:
        points, out["truncated"] = _equity_points(path, since_ms)
    except FileNotFoundError:
        return out
    except OSError:
        return {**out, "status": "error", "reason": "equity_file_unreadable"}
    if not points:
        return {**out, "reason": "no_points_in_window"}
    if len(points) > PAPER_EQUITY_MAX_POINTS:
        points, out["downsampled"] = _downsample(points), True
    out.update(status="ok", reason=None,
               points=[{"ts": ts, "equity": equity} for ts, equity in points])
    return out
