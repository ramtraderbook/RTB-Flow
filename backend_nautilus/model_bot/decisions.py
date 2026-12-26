"""Everything specific to btc_multi_signal_v1 live decisions (read-only source).

The frozen scorer writes score.json and history.jsonl. This module only reads
and validates those files; it never writes to the source directory and never
consumes recalculated records.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
from typing import Any

MAX_SCORE_BYTES = 512_000
MAX_HISTORY_BYTES = 4_000_000
MAX_HISTORY_LINES = 20_000
DECISION_PERIOD_MS = 4 * 3_600_000
HISTORY_WAIT_MS = 60_000


def parse_iso_ms(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if math.isfinite(value):
            return int(value)
        return None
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
    else:
        dt = dt.astimezone(timezone.utc)
    return int(round(dt.timestamp() * 1000.0))


def iso_ms(ms: int) -> str:
    return datetime.fromtimestamp(int(ms) / 1000.0, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if math.isfinite(val) else None


def load_history_records(path: str | Path, *, max_bytes: int = MAX_HISTORY_BYTES,
                         max_lines: int = MAX_HISTORY_LINES) -> list[dict[str, Any]]:
    p = Path(path)
    try:
        size = p.stat().st_size
        if size > max_bytes:
            with open(p, "rb") as fh:
                fh.seek(max(0, size - max_bytes))
                text = fh.read(max_bytes).decode("utf-8", errors="replace")
            nl = text.find("\n")
            if nl >= 0:
                text = text[nl + 1:]
        else:
            text = p.read_text(encoding="utf-8")
    except (FileNotFoundError, OSError, UnicodeError):
        return []
    lines = text.splitlines()
    if len(lines) > max_lines:
        lines = lines[-max_lines:]
    records: list[dict[str, Any]] = []
    for line in lines:
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(obj, dict) and parse_iso_ms(obj.get("decision_ts")) is not None:
            records.append(obj)
    records.sort(key=lambda r: parse_iso_ms(r.get("decision_ts")) or 0)
    return records


def read_decision_source(source: str | Path) -> dict[str, Any]:
    src = Path(source)
    score_path = src if src.is_file() else src / "score.json"
    history_path = src.parent / "history.jsonl" if src.is_file() else src / "history.jsonl"
    result: dict[str, Any] = {
        "status": "ok",
        "reason": None,
        "score": None,
        "history": [],
    }
    if not score_path.is_file():
        result["status"] = "missing"
        result["reason"] = "missing_score"
        result["history"] = load_history_records(history_path)
        return result
    try:
        size = score_path.stat().st_size
        if size > MAX_SCORE_BYTES:
            result["status"] = "error"
            result["reason"] = "score_too_large"
            result["history"] = load_history_records(history_path)
            return result
        raw = score_path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, UnicodeError):
        result["status"] = "error"
        result["reason"] = "unreadable_score"
        result["history"] = load_history_records(history_path)
        return result
    except (json.JSONDecodeError, ValueError):
        result["status"] = "error"
        result["reason"] = "invalid_json"
        result["history"] = load_history_records(history_path)
        return result
    if not isinstance(data, dict):
        result["status"] = "error"
        result["reason"] = "invalid_json"
        result["history"] = load_history_records(history_path)
        return result
    result["score"] = data
    result["history"] = load_history_records(history_path)
    return result


def validate_decision(
    loaded: dict[str, Any],
    now_ms: int,
    *,
    max_age_ms: int = 3_600_000,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "usable": False,
        "reason": None,
        "decision_ts_ms": None,
        "decision_ts": None,
        "generated_at_ms": None,
        "execution_ts_ms": None,
        "decision_status": None,
        "target_exposure": None,
        "previous_exposure": None,
        "age_ms": None,
    }
    if not isinstance(loaded, dict):
        out["reason"] = "missing_score"
        return out
    if loaded.get("status") in ("missing", "error") and loaded.get("score") is None:
        out["reason"] = str(loaded.get("reason") or loaded.get("status"))
        return out
    score = loaded.get("score")
    if not isinstance(score, dict):
        out["reason"] = "missing_score"
        return out
    d_ms = parse_iso_ms(score.get("decision_ts"))
    out["decision_ts_ms"] = d_ms
    out["decision_ts"] = iso_ms(d_ms) if d_ms is not None else None
    if d_ms is None:
        out["reason"] = "missing_decision_ts"
        return out
    g_ms = parse_iso_ms(score.get("generated_at"))
    out["generated_at_ms"] = g_ms
    if g_ms is None:
        out["reason"] = "missing_generated_at"
        return out
    out["execution_ts_ms"] = parse_iso_ms(score.get("execution_ts"))
    out["decision_status"] = score.get("decision_status")
    target = _number(score.get("target_exposure"))
    prev = _number(score.get("previous_exposure"))
    out["target_exposure"] = target
    out["previous_exposure"] = prev
    if int(d_ms) > int(now_ms):
        out["reason"] = "future_decision"
        return out
    if score.get("decision_status") != "applied":
        out["reason"] = "status_not_applied"
        return out
    if target is None or abs(target) > 1.0 + 1e-9:
        out["reason"] = "invalid_target"
        return out
    if prev is None or abs(prev) > 1.0 + 1e-9:
        out["reason"] = "invalid_target"
        return out

    history = loaded.get("history") or []
    matches = [
        r for r in history
        if isinstance(r, dict) and parse_iso_ms(r.get("decision_ts")) == d_ms
    ]
    if not matches:
        out["reason"] = "history_missing"
        return out
    for rec in matches:
        source = rec.get("source")
        if isinstance(source, str) and source.strip().lower() not in ("live", ""):
            out["reason"] = "recalculated_record"
            return out
        if rec.get("recalculated") is True:
            out["reason"] = "recalculated_record"
            return out
    # History may contain one record per decision_ts; conflicting targets mean inconsistent.
    hist = matches[-1]
    hist_target = _number(hist.get("target_exposure"))
    if hist_target is None or abs(hist_target - target) > 1e-9:
        out["reason"] = "history_inconsistent"
        return out
    hist_prev = _number(hist.get("previous_exposure"))
    if hist_prev is not None and abs(hist_prev - prev) > 1e-9:
        out["reason"] = "history_inconsistent"
        return out
    if hist.get("decision_status") is not None and hist.get("decision_status") != "applied":
        out["reason"] = "history_inconsistent"
        return out
    hist_exec = parse_iso_ms(hist.get("execution_ts"))
    if (
        hist_exec is not None
        and out["execution_ts_ms"] is not None
        and int(hist_exec) != int(out["execution_ts_ms"])
    ):
        out["reason"] = "history_inconsistent"
        return out
    # The hourly scorer rewrites score.json; the first history line is the publication.
    first_ms = parse_iso_ms(matches[0].get("generated_at"))
    if first_ms is not None:
        out["generated_at_ms"] = g_ms = first_ms
    age = int(g_ms) - int(d_ms)
    out["age_ms"] = age
    if age < 0 or age > int(max_age_ms):
        out["reason"] = "stale_publication"
        return out
    out["usable"] = True
    out["reason"] = None
    return out


def decisions_between(
    records: list[dict[str, Any]],
    after_ms: int,
    before_ms: int,
) -> list[dict[str, Any]]:
    out = []
    for rec in records:
        ts = parse_iso_ms(rec.get("decision_ts"))
        if ts is not None and int(after_ms) <= ts <= int(before_ms):
            out.append(rec)
    out.sort(key=lambda r: parse_iso_ms(r.get("decision_ts")) or 0)
    return out


def write_decision_pair(
    source_dir: str | Path,
    *,
    decision_ts_ms: int,
    generated_at_ms: int,
    target_exposure: float,
    previous_exposure: float,
    execution_ts_ms: int | None = None,
    decision_status: str = "applied",
    model_month: str | None = None,
) -> dict[str, Any]:
    """Atomically write a synthetic decision pair into a chosen source directory."""
    src = Path(source_dir)
    src.mkdir(parents=True, exist_ok=True)
    decision_ts = iso_ms(decision_ts_ms)
    generated_at = iso_ms(generated_at_ms)
    execution_ts = iso_ms(
        execution_ts_ms if execution_ts_ms is not None else int(decision_ts_ms) + 5 * 60_000
    )
    month = model_month or iso_ms(decision_ts_ms)[:7]
    prev_day_hour = iso_ms(decision_ts_ms)
    score = {
        "approved_for_trading": False,
        "warning": "research candidate, display only; not approved for paper or real money",
        "generated_at": generated_at,
        "model_month": month,
        "model_train_end": "2026-11-27T23:00:00",
        "hour_ts": iso_ms(int(decision_ts_ms) + 3_600_000),
        "score_status": "ok",
        "score_percentile": 55.0,
        "label": "neutral",
        "decision_ts": decision_ts,
        "execution_ts": execution_ts,
        "decision_score_percentile": 55.0,
        "decision_status": decision_status,
        "target_exposure": round(float(target_exposure), 6),
        "previous_exposure": round(float(previous_exposure), 6),
        "rules": {"long": 1, "short": 1, "flat": 10},
        "next_decision_ts": iso_ms(int(decision_ts_ms) + 4 * 3_600_000),
        "contributions_ridge": {
            "order_flow": 0.0, "order_book": 0.0, "positioning": 0.0,
            "price_volatility": 0.0, "levels": 0.0,
        },
        "data_quality": {"not_available_reasons": [], "notes": ["synthetic dry run"]},
    }
    row = {
        "decision_ts": decision_ts,
        "execution_ts": execution_ts,
        "generated_at": generated_at,
        "decision_score_percentile": 55.0,
        "decision_status": decision_status,
        "target_exposure": round(float(target_exposure), 6),
        "previous_exposure": round(float(previous_exposure), 6),
        "rules": {"long": 1, "short": 1, "flat": 10},
        "model_month": month,
        "approved_for_trading": False,
    }
    score_tmp = src / f".score.{os.getpid()}.tmp"
    score_tmp.write_text(json.dumps(score, indent=2) + "\n", encoding="utf-8")
    os.replace(score_tmp, src / "score.json")
    hist_path = src / "history.jsonl"
    existing: list[dict[str, Any]] = []
    if hist_path.is_file():
        for line in hist_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if isinstance(obj, dict) and obj.get("decision_ts") != decision_ts:
                existing.append(obj)
    existing.append(row)
    hist_tmp = src / f".history.{os.getpid()}.tmp"
    hist_tmp.write_text(
        "\n".join(json.dumps(item) for item in existing) + "\n", encoding="utf-8"
    )
    os.replace(hist_tmp, hist_path)
    return score
