"""Read-only view of the exported BTC multi-signal results file (display only).

The results file is produced by ``scripts/research/btc_multi_signal/live/export_results.py``
from the research report. Nothing here trades: ``approved_for_trading`` is always false
and the endpoint never raises.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

MAX_RESULTS_BYTES = 8_000_000
DEFAULT_WARNING = "research candidate, display only; not approved for paper or real money"


def empty_model_results(status: str, reason: str | None = None) -> dict:
    return {
        "status": status,
        "approved_for_trading": False,
        "warning": DEFAULT_WARNING,
        "generated_at": None,
        "source": None,
        "schema_version": None,
        "backtesting": None,
        "full_replay": None,
        "reason": reason,
    }


def _json_object(value: Any) -> dict | None:
    if isinstance(value, dict):
        return value
    return None


def load_model_results(path: str | Path, now_ms: int | None = None, *,
                       max_bytes: int = MAX_RESULTS_BYTES) -> dict:
    """Read the results JSON once; absent/corrupt/oversized files never raise."""
    del now_ms  # reserved for future freshness handling; result is a static report
    results_path = Path(path)
    try:
        st = results_path.stat()
    except FileNotFoundError:
        return empty_model_results("not_available", "results_file_absent")
    except OSError:
        return empty_model_results("error", "results_file_unreadable")
    if not results_path.is_file():
        return empty_model_results("error", "results_file_unreadable")
    if st.st_size > int(max_bytes):
        return empty_model_results("error", "results_file_too_large")
    try:
        raw = results_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return empty_model_results("error", "results_file_unreadable")
    if not raw.strip():
        return empty_model_results("error", "results_file_corrupt")
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return empty_model_results("error", "results_file_corrupt")
    if not isinstance(data, dict):
        return empty_model_results("error", "results_file_corrupt")

    out = empty_model_results("ok")
    generated_at = data.get("generated_at")
    out["generated_at"] = generated_at if isinstance(generated_at, str) else None
    source = data.get("source")
    out["source"] = source if isinstance(source, str) else None
    warning = data.get("warning")
    out["warning"] = warning if isinstance(warning, str) and warning else DEFAULT_WARNING
    schema_version = data.get("schema_version")
    if isinstance(schema_version, int) and not isinstance(schema_version, bool):
        out["schema_version"] = schema_version
    elif isinstance(schema_version, float) and math.isfinite(schema_version):
        out["schema_version"] = int(schema_version)
    out["approved_for_trading"] = False  # forced regardless of file content
    out["backtesting"] = _json_object(data.get("backtesting"))
    out["full_replay"] = _json_object(data.get("full_replay"))
    extra_warning = data.get("full_replay_warning")
    if isinstance(extra_warning, str) and extra_warning:
        out["full_replay_warning"] = extra_warning
    return out
