"""Read-only reduced view of the BTC multi-signal live score file (display only)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path
from typing import Any

from .config import MODEL_SCORE_STALE_AFTER_MS

_VALID_LABELS = ("compra fuerte", "venta fuerte", "neutral")


def _number(value: Any) -> int | float | None:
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
    return int(dt.timestamp() * 1000)


def empty_model_score(status: str) -> dict:
    """Reduced payload with every field present and null/empty defaults."""
    return {
        "status": status,
        "generated_at": None,
        "hour_ts": None,
        "score_percentile": None,
        "label": None,
        "decision_ts": None,
        "decision_score_percentile": None,
        "target_exposure": None,
        "previous_exposure": None,
        "rules": None,
        "next_decision_ts": None,
        "contributions_ridge": None,
        "data_quality": {"not_available_reasons": []},
        "approved_for_trading": False,
    }


def _reduce_content(data: dict, now_ms: int) -> dict:
    out = empty_model_score("error")
    out["generated_at"] = _text(data.get("generated_at"))
    out["hour_ts"] = _text(data.get("hour_ts"))
    out["decision_ts"] = _text(data.get("decision_ts"))
    out["decision_score_percentile"] = _number(data.get("decision_score_percentile"))
    out["target_exposure"] = _number(data.get("target_exposure"))
    out["previous_exposure"] = _number(data.get("previous_exposure"))
    out["next_decision_ts"] = _text(data.get("next_decision_ts"))
    approved = data.get("approved_for_trading")
    out["approved_for_trading"] = approved if isinstance(approved, bool) else False

    rules = data.get("rules")
    if isinstance(rules, dict):
        out["rules"] = {str(k): _number(v) for k, v in rules.items()}

    contributions = data.get("contributions_ridge")
    if isinstance(contributions, dict):
        out["contributions_ridge"] = {
            str(k): _number(v) for k, v in contributions.items()
        }

    quality = data.get("data_quality")
    reasons: list[str] = []
    if isinstance(quality, dict):
        raw_reasons = quality.get("not_available_reasons")
        if isinstance(raw_reasons, list):
            reasons = [r for r in raw_reasons if isinstance(r, str)]
    out["data_quality"] = {"not_available_reasons": reasons}

    score = _number(data.get("score_percentile"))
    raw_label = data.get("label")
    label = raw_label.strip().lower() if isinstance(raw_label, str) else None
    if label not in _VALID_LABELS:
        label = None
    out["score_percentile"] = score
    out["label"] = label

    score_status = data.get("score_status")
    if score_status == "not_available":
        out["status"] = "not_available"
        out["score_percentile"] = None
        out["label"] = None
        return out
    hour_ms = _parse_ts_ms(data.get("hour_ts"))
    if hour_ms is None:
        out["status"] = "error"
        out["score_percentile"] = None
        out["label"] = None
        return out
    if int(now_ms) - hour_ms > MODEL_SCORE_STALE_AFTER_MS:
        out["status"] = "stale"
        out["score_percentile"] = None
        out["label"] = None
        return out
    if score_status == "ok" and score is not None:
        out["status"] = "ok"
        return out
    if score_status == "ok":
        out["status"] = "not_available"
        out["score_percentile"] = None
        out["label"] = None
        return out
    if score_status is None and score is not None and label is not None:
        out["status"] = "ok"
        return out
    if score_status in (None, "not_available"):
        out["status"] = "not_available"
        out["score_percentile"] = None
        out["label"] = None
        return out
    out["status"] = "error"
    out["score_percentile"] = None
    out["label"] = None
    return out


def load_model_score(path: str | Path, now_ms: int) -> dict:
    """Read the score file once; missing/broken files never raise."""
    score_path = Path(path)
    try:
        raw = score_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return empty_model_score("missing")
    except (OSError, UnicodeError):
        return empty_model_score("error")
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return empty_model_score("error")
    if not isinstance(data, dict):
        return empty_model_score("error")
    return _reduce_content(data, int(now_ms))
