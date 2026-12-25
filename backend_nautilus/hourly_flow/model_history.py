"""Read-only hourly model history and virtual trade derivation (display only).

Nothing here trades: ``approved_for_trading`` is always false and every derived
trade is explicitly marked ``virtual``.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path
from typing import Any

from .config import HOUR_MS, MODEL_HISTORY_MAX_HOURS, MODEL_SCORE_STALE_AFTER_MS

MAX_HISTORY_BYTES = 8_000_000
MAX_HISTORY_LINES = 5_000
MAX_POSITIONS_BYTES = 4_000_000
MAX_POSITIONS_LINES = 2_000
VIRTUAL_COST_BPS = 6.5
_VALID_SOURCES = ("live", "recalculated")
_INPUT_KEYS = (
    "large_trade_delta_btc", "small_trade_delta_btc", "delta_ratio_24h",
    "dom_imbalance_1pct", "dom_imbalance_2pct", "open_interest", "funding_bps",
    "top_trader_ratio", "global_ratio", "prior_day_vpoc",
    "prior_day_vpoc_distance_pct",
)


def _num(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _parse_ts_ms(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value) if math.isfinite(value) else None
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def _iso_ms(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _reject_constant(value: str):
    raise ValueError(f"non-finite JSON constant {value}")


def _read_jsonl(path: Path, max_bytes: int, max_lines: int):
    """Bounded JSONL read; returns (list_of_text_lines, truncated_flag)."""
    path = Path(path)
    size = path.stat().st_size
    truncated = False
    if size > max_bytes:
        truncated = True
        with open(path, "rb") as handle:
            handle.seek(max(0, size - max_bytes))
            raw = handle.read(max_bytes)
        text = raw.decode("utf-8", errors="replace")
        # discard a likely partial first line after seeking into the middle
        first_newline = text.find("\n")
        if first_newline >= 0:
            text = text[first_newline + 1:]
    else:
        text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    if len(lines) > max_lines:
        truncated = True
        lines = lines[-max_lines:]
    return lines, truncated


def _normalize_forecasts(value: Any) -> dict:
    out = {"8h": None, "24h": None, "72h": None}
    if isinstance(value, dict):
        for key in out:
            out[key] = _num(value.get(key))
    return out


def _normalize_contributions(value: Any) -> dict | None:
    if not isinstance(value, dict):
        return None
    return {str(k): _num(v) for k, v in value.items()}


def _normalize_rules(value: Any) -> dict | None:
    if not isinstance(value, dict):
        return None
    return {str(k): _num(v) for k, v in value.items()}


def _normalize_inputs(value: Any) -> dict:
    out = {}
    raw = value if isinstance(value, dict) else {}
    for key in _INPUT_KEYS:
        out[key] = _num(raw.get(key))
    return out


def normalize_history_record(data: Any) -> dict | None:
    if not isinstance(data, dict):
        return None
    hour_ms = _parse_ts_ms(data.get("hour_ts"))
    if hour_ms is None:
        return None
    source = data.get("source")
    if source not in _VALID_SOURCES:
        return None
    decision_ms = _parse_ts_ms(data.get("decision_ts"))
    score_status = data.get("score_status")
    if score_status not in ("ok", "not_available"):
        score_status = "not_available"
    reasons = data.get("reason")
    reason = [r for r in reasons if isinstance(r, str)] if isinstance(reasons, list) else []
    return {
        "approved_for_trading": False,
        "hour_ts": _iso_ms(hour_ms),
        "source": source,
        "generated_at": _text(data.get("generated_at")),
        "score_status": score_status,
        "reason": reason,
        "score_percentile": _num(data.get("score_percentile")),
        "label": _text(data.get("label")),
        "price_close": _num(data.get("price_close")),
        "price_high": _num(data.get("price_high")),
        "price_low": _num(data.get("price_low")),
        "forecasts": _normalize_forecasts(data.get("forecasts")),
        "contributions_ridge": _normalize_contributions(data.get("contributions_ridge")),
        "decision_ts": _iso_ms(decision_ms) if decision_ms is not None else None,
        "execution_ts": _iso_ms(_parse_ts_ms(data.get("execution_ts"))) if _parse_ts_ms(data.get("execution_ts")) is not None else None,
        "execution_price": _num(data.get("execution_price")),
        "decision_score_percentile": _num(data.get("decision_score_percentile")),
        "decision_status": _text(data.get("decision_status")),
        "target_exposure": _num(data.get("target_exposure")),
        "previous_exposure": _num(data.get("previous_exposure")),
        "rules": _normalize_rules(data.get("rules")),
        "decision_model_month": _text(data.get("decision_model_month")),
        "model_month": _text(data.get("model_month")),
        "inputs": _normalize_inputs(data.get("inputs")),
    }


def empty_model_history(status: str, reason: str | None, hours: int) -> dict:
    return {
        "status": status,
        "approved_for_trading": False,
        "warning": "research candidate, display only; not approved for paper or real money",
        "hours_requested": int(hours),
        "latest_hour_ts": None,
        "hours": [],
        "skipped_lines": 0,
        "truncated": False,
        "reason": reason,
    }


def _execution_prices_by_decision(path: str | Path) -> dict[int, float | int]:
    """Optional decision_ts -> execution_price map from the positions file."""
    try:
        lines, _ = _read_jsonl(Path(path), MAX_POSITIONS_BYTES, MAX_POSITIONS_LINES)
    except (OSError, UnicodeError):
        return {}
    out: dict[int, float | int] = {}
    for line in lines:
        if not line.strip():
            continue
        try:
            data = json.loads(line, parse_constant=_reject_constant)
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        decision_ms = _parse_ts_ms(data.get("decision_ts"))
        price = _num(data.get("execution_price"))
        if decision_ms is not None and price is not None:
            out[decision_ms] = price
    return out


def load_model_history(path: str | Path, now_ms: int, hours: int = 168, *,
                       max_bytes: int = MAX_HISTORY_BYTES,
                       max_lines: int = MAX_HISTORY_LINES,
                       positions_path: str | Path | None = None) -> dict:
    hours = int(hours)
    if not (1 <= hours <= MODEL_HISTORY_MAX_HOURS):
        raise ValueError(f"hours must be in 1..{MODEL_HISTORY_MAX_HOURS}")
    history_path = Path(path)
    try:
        lines, truncated = _read_jsonl(history_path, max_bytes, max_lines)
    except FileNotFoundError:
        return empty_model_history("not_available", "history_file_absent", hours)
    except (OSError, UnicodeError):
        return empty_model_history("error", "history_file_unreadable", hours)
    if not any(line.strip() for line in lines):
        return empty_model_history("not_available", "history_file_empty", hours)
    records_by_hour: dict[int, dict] = {}
    skipped = 0
    for line in lines:
        if not line.strip():
            continue
        try:
            data = json.loads(line, parse_constant=_reject_constant)
        except (json.JSONDecodeError, ValueError):
            skipped += 1
            continue
        record = normalize_history_record(data)
        if record is None:
            skipped += 1
            continue
        hour_ms = _parse_ts_ms(record["hour_ts"])
        records_by_hour[hour_ms] = record
    if not records_by_hour:
        out = empty_model_history("error", "no_valid_records", hours)
        out["skipped_lines"] = skipped
        out["truncated"] = truncated
        return out
    latest_ms = max(records_by_hour)
    start_ms = latest_ms - (hours - 1) * HOUR_MS
    selected = [records_by_hour[ms] for ms in sorted(records_by_hour)
                if start_ms <= ms <= latest_ms]
    if positions_path is not None:
        prices = _execution_prices_by_decision(positions_path)
        if prices:
            for rec in selected:
                dms = _parse_ts_ms(rec.get("decision_ts"))
                if dms is not None and dms in prices:
                    rec["execution_price"] = prices[dms]
    if int(now_ms) - latest_ms > MODEL_SCORE_STALE_AFTER_MS:
        status, reason = "stale", "latest_hour_stale"
    else:
        status, reason = "ok", None
    return {
        "status": status,
        "approved_for_trading": False,
        "warning": "research candidate, display only; not approved for paper or real money",
        "hours_requested": hours,
        "latest_hour_ts": _iso_ms(latest_ms),
        "hours": selected,
        "skipped_lines": skipped,
        "truncated": truncated,
        "reason": reason,
    }


def normalize_position_record(data: Any) -> dict | None:
    if not isinstance(data, dict):
        return None
    decision_ms = _parse_ts_ms(data.get("decision_ts"))
    if decision_ms is None:
        return None
    execution_ms = _parse_ts_ms(data.get("execution_ts"))
    before = _num(data.get("exposure_before"))
    after = _num(data.get("exposure_after"))
    if before is None or after is None:
        return None
    return {
        "approved_for_trading": False,
        "virtual": True,
        "decision_ts": _iso_ms(decision_ms),
        "execution_ts": _iso_ms(execution_ms) if execution_ms is not None else None,
        "execution_price": _num(data.get("execution_price")),
        "exposure_before": before,
        "exposure_after": after,
        "rules": _normalize_rules(data.get("rules")),
        "decision_score_percentile": _num(data.get("decision_score_percentile")),
        "decision_status": _text(data.get("decision_status")),
        "model_month": _text(data.get("model_month")),
        "funding_bps": _num(data.get("funding_bps")),
    }


def _round(value: float) -> float:
    return round(float(value), 6)


def _round_opt(value: float | None) -> float | None:
    return None if value is None else _round(value)


def _trade_output(trade: dict, *, status: str, known: bool,
                  reason: str | None) -> dict:
    gross = trade["_gross"]
    costs = trade["_costs"]
    funding = trade["_funding"]
    net = gross - costs - funding
    out = {
        "virtual": True,
        "side": trade["side"],
        "status": status,
        "entry_ts": trade["entry_ts"],
        "entry_price": _round_opt(trade["entry_price"]),
        "average_entry": _round_opt(trade["average_entry"]),
        "additions": trade["additions"],
        "exposure": _round(trade["_exposure"]),
        "close_ts": trade.get("_close_ts") if status == "closed" else None,
        "close_price": (_round_opt(trade.get("_close_price"))
                        if status == "closed" else None),
        "gross_percent": _round(gross) if known else None,
        "costs_percent": _round(costs),
        "funding_percent": _round(funding),
        "unrealized_percent_of_capital": (
            _round(net) if status == "open" and known else None),
        "result_percent_of_capital": (
            _round(net) if status == "closed" and known else None),
        "entry_pre_window": bool(trade.get("entry_pre_window", False)),
        "pending_execution_price": bool(trade.get("_pending_execution_price", False)),
        "entry_provisional": bool(trade.get("entry_provisional", False)),
        "average_entry_provisional": bool(
            trade.get("average_entry_provisional", False)),
        "funding_complete": bool(trade.get("_funding_complete", True)),
        "reason": None if known else reason,
    }
    return out


def _new_trade(side: str, exposure: float, entry_ts: str | None,
               entry_price: float | None, *, pre_window: bool = False) -> dict:
    provisional = entry_price is None
    return {
        "side": side,
        "entry_ts": entry_ts,
        "entry_price": entry_price,
        "average_entry": entry_price,
        "additions": [],
        "_exposure": exposure,
        "_gross": 0.0,
        "_costs": 0.0,
        "_funding": 0.0,
        "_funding_complete": True,
        "_pending_execution_price": provisional,
        "_close_pending": False,
        "_close_index": None,
        "_close_ts": None,
        "_close_price": None,
        "_known_price_record": entry_price is not None,
        "_priced_anchor": entry_price is not None,
        "entry_provisional": provisional,
        "average_entry_provisional": provisional,
        "entry_pre_window": pre_window,
    }


def _trade_known(trade: dict, status: str, anchor_indices: list[int],
                 current_price: float | None) -> tuple[bool, str | None]:
    """Whether the trade result is fully known under the pending-price rule."""
    if status == "open":
        if current_price is None:
            if trade.get("_priced_anchor") or trade.get("entry_pre_window"):
                return False, "no_current_price"
            return False, "no_price_available"
        return True, None
    # closed trade
    if not trade.get("_priced_anchor") and trade["entry_price"] is None \
            and not trade.get("entry_pre_window"):
        return False, "no_price_available"
    if trade.get("_close_pending"):
        endpoint = trade.get("_close_index")
        if endpoint is None or not any(idx > endpoint for idx in anchor_indices):
            return False, "no_price_after_pending_close"
    return True, None


def virtual_trades(positions: list[dict], current_price: float | None = None,
                   current_ts: str | None = None) -> dict:
    """Derive open/closed virtual trades from per-decision exposures.

    Consecutive same-sign non-zero exposure belongs to one trade. Costs are
    6.5 bps per unit of exposure traded (|delta exposure|); funding uses each
    decision record's ``funding_bps`` (bps paid by longs) and marks
    ``funding_complete: false`` when a holding interval lacks it. Returns are
    percent of capital. A missing execution price never drops an interval:
    the previous exposure keeps being valued from its last known price to the
    next known price (or the current price), with ``pending_execution_price``
    set and unpriced entries/additions flagged provisional. When no result can
    be known, the percent fields are ``null`` with a ``reason``. Nothing here
    places orders.
    """
    records = []
    for item in positions:
        rec = normalize_position_record(item)
        if rec is not None and rec["execution_ts"] is not None:
            records.append(rec)
    records.sort(key=lambda r: _parse_ts_ms(r["decision_ts"]))
    all_closed: list[dict] = []
    record_trade: list[dict | None] = [None] * len(records)
    record_exposure: list[float] = [0.0] * len(records)
    trade: dict | None = None

    for idx, rec in enumerate(records):
        before = float(rec["exposure_before"])
        after = float(rec["exposure_after"])
        if abs(before) < 1e-12:
            before = 0.0
        if abs(after) < 1e-12:
            after = 0.0
        price = rec["execution_price"]
        ts = rec["execution_ts"]

        if trade is None and before != 0.0:
            side = "long" if before > 0 else "short"
            trade = _new_trade(side, before, None, None, pre_window=True)
            if price is not None:
                trade["average_entry"] = price

        tracked = trade["_exposure"] if trade is not None else 0.0
        if trade is not None:
            if price is None:
                trade["_pending_execution_price"] = True
            else:
                trade["_known_price_record"] = True

        if trade is None:
            if after != 0.0:
                side = "long" if after > 0 else "short"
                trade = _new_trade(side, after, ts, price)
                trade["_costs"] += VIRTUAL_COST_BPS * abs(after) / 100.0
        elif after == 0.0:
            trade["_costs"] += VIRTUAL_COST_BPS * abs(tracked) / 100.0
            if price is None:
                trade["_pending_execution_price"] = True
                trade["_close_pending"] = True
                trade["_close_price"] = None
            else:
                trade["_known_price_record"] = True
                trade["_close_price"] = price
            trade["_close_index"] = idx
            trade["_close_ts"] = ts
            all_closed.append(trade)
            trade = None
        elif (after > 0) != (tracked > 0):
            trade["_costs"] += VIRTUAL_COST_BPS * abs(tracked) / 100.0
            if price is None:
                trade["_pending_execution_price"] = True
                trade["_close_pending"] = True
                trade["_close_price"] = None
            else:
                trade["_known_price_record"] = True
                trade["_close_price"] = price
            trade["_close_index"] = idx
            trade["_close_ts"] = ts
            all_closed.append(trade)
            side = "long" if after > 0 else "short"
            trade = _new_trade(side, after, ts, price)
            trade["_costs"] += VIRTUAL_COST_BPS * abs(after) / 100.0
        else:
            if abs(after) > abs(tracked) + 1e-12:
                added = abs(after) - abs(tracked)
                trade["_costs"] += VIRTUAL_COST_BPS * added / 100.0
                if price is None:
                    trade["average_entry"] = None
                    trade["average_entry_provisional"] = True
                elif not trade["average_entry_provisional"] \
                        and trade["average_entry"] is not None:
                    trade["average_entry"] = (
                        trade["average_entry"] * abs(tracked) + price * added
                    ) / abs(after)
                trade["additions"].append({
                    "ts": ts,
                    "price": _round_opt(price),
                    "exposure_before": _round(tracked),
                    "exposure_after": _round(after),
                    "added": _round(added),
                    "provisional": price is None,
                })
            elif abs(after) < abs(tracked) - 1e-12:
                reduced = abs(tracked) - abs(after)
                trade["_costs"] += VIRTUAL_COST_BPS * reduced / 100.0
            trade["_exposure"] = after

        if trade is not None and after != 0.0:
            raw_funding = rec.get("funding_bps")
            if raw_funding is None:
                trade["_funding_complete"] = False
            else:
                trade["_funding"] += after * float(raw_funding) / 100.0
        record_trade[idx] = trade
        record_exposure[idx] = after

    # Gross valuation only changes at known price anchors. Any missing-price
    # decision in between keeps the previous exposure valued to the next known
    # price (or the current price) instead of dropping the interval.
    anchors: list[tuple[int, float]] = []
    for i, rec in enumerate(records):
        p = rec["execution_price"]
        if p is not None and p != 0:
            anchors.append((i, float(p)))
    current_index = len(records)
    if current_price is not None and current_price != 0:
        anchors.append((current_index, float(current_price)))
    anchor_indices = [idx for idx, _ in anchors]
    for (ia, pa), (ib, pb) in zip(anchors, anchors[1:]):
        if ia >= len(records):
            continue
        tref = record_trade[ia]
        if tref is None:
            continue
        tref["_priced_anchor"] = True
        exp = record_exposure[ia]
        if exp != 0.0:
            tref["_gross"] += exp * (float(pb) / float(pa) - 1.0) * 100.0
    # Any known anchor where the trade was active counts as a priced anchor.
    for ia, _ in anchors:
        if ia < len(records):
            tref = record_trade[ia]
            if tref is not None:
                tref["_priced_anchor"] = True

    open_trades: list[dict] = []
    closed_out: list[dict] = []
    for raw in all_closed:
        known, reason = _trade_known(raw, "closed", anchor_indices, current_price)
        closed_out.append(_trade_output(raw, status="closed", known=known, reason=reason))
    if trade is not None:
        known, reason = _trade_known(trade, "open", anchor_indices, current_price)
        open_trades.append(_trade_output(trade, status="open", known=known, reason=reason))
    return {"open": open_trades, "closed": closed_out}


def empty_model_trades(status: str, reason: str | None) -> dict:
    return {
        "status": status,
        "approved_for_trading": False,
        "warning": "virtual simulated trades derived from display-only model decisions; nothing trades",
        "virtual": True,
        "current_price": None,
        "current_price_hour_ts": None,
        "latest_decision_ts": None,
        "open": [],
        "closed": [],
        "decisions": 0,
        "skipped_lines": 0,
        "truncated": False,
        "reason": reason,
    }


def load_model_trades(positions_path: str | Path, history_path: str | Path,
                      now_ms: int, *, max_bytes: int = MAX_POSITIONS_BYTES,
                      max_lines: int = MAX_POSITIONS_LINES,
                      history_max_bytes: int = MAX_HISTORY_BYTES,
                      history_max_lines: int = MAX_HISTORY_LINES) -> dict:
    path = Path(positions_path)
    try:
        lines, truncated = _read_jsonl(path, max_bytes, max_lines)
    except FileNotFoundError:
        return empty_model_trades("not_available", "positions_file_absent")
    except (OSError, UnicodeError):
        return empty_model_trades("error", "positions_file_unreadable")
    if not any(line.strip() for line in lines):
        return empty_model_trades("not_available", "positions_file_empty")
    records_by_ts: dict[int, dict] = {}
    skipped = 0
    for line in lines:
        if not line.strip():
            continue
        try:
            data = json.loads(line, parse_constant=_reject_constant)
        except (json.JSONDecodeError, ValueError):
            skipped += 1
            continue
        rec = normalize_position_record(data)
        if rec is None:
            skipped += 1
            continue
        records_by_ts[_parse_ts_ms(rec["decision_ts"])] = rec
    if not records_by_ts:
        out = empty_model_trades("error", "no_valid_records")
        out["skipped_lines"] = skipped
        out["truncated"] = truncated
        return out
    records = [records_by_ts[ms] for ms in sorted(records_by_ts)]

    latest_history = None
    try:
        hist = load_model_history(history_path, now_ms, hours=1,
                                  max_bytes=history_max_bytes, max_lines=history_max_lines)
        if hist["hours"]:
            latest_history = hist["hours"][-1]
    except Exception:
        latest_history = None
    current_price = None
    current_price_hour_ts = None
    reference_ms = _parse_ts_ms(records[-1]["decision_ts"])
    if latest_history is not None:
        current_price = _num(latest_history.get("price_close"))
        current_price_hour_ts = latest_history.get("hour_ts")
        hist_ms = _parse_ts_ms(current_price_hour_ts)
        if hist_ms is not None:
            reference_ms = hist_ms
    derived = virtual_trades(records, current_price=current_price,
                             current_ts=current_price_hour_ts)
    stale = int(now_ms) - int(reference_ms) > MODEL_SCORE_STALE_AFTER_MS
    return {
        "status": "stale" if stale else "ok",
        "approved_for_trading": False,
        "warning": "virtual simulated trades derived from display-only model decisions; nothing trades",
        "virtual": True,
        "current_price": current_price,
        "current_price_hour_ts": current_price_hour_ts,
        "latest_decision_ts": records[-1]["decision_ts"],
        "open": derived["open"],
        "closed": derived["closed"],
        "decisions": len(records),
        "skipped_lines": skipped,
        "truncated": truncated,
        "reason": "latest_hour_stale" if stale else None,
    }
