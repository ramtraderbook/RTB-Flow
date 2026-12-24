"""Binance public 5m positioning series stored in the indicator's state folder (S5)."""
from __future__ import annotations

from pathlib import Path
import json
import os
import uuid

import pyarrow as pa
import pyarrow.parquet as pq

from .config import DAY_MS, HOUR_MS, POSITIONING_BASE_URL, POSITIONING_ENDPOINTS

POSITIONING_MAX_BACKFILL_DAYS = 30
POSITIONING_BACKFILL_MARGIN_MS = 2 * HOUR_MS
POSITIONING_INTERVAL_MS = 300_000

_ENDPOINT_SCHEMA: dict[str, list[tuple[str, pa.DataType]]] = {
    "openInterestHist": [
        ("exchange_ts_ms", pa.int64()),
        ("sum_open_interest", pa.float64()),
        ("sum_open_interest_value", pa.float64()),
    ],
    "topLongShortPositionRatio": [
        ("exchange_ts_ms", pa.int64()),
        ("long_account", pa.float64()),
        ("short_account", pa.float64()),
        ("long_short_ratio", pa.float64()),
    ],
    "globalLongShortAccountRatio": [
        ("exchange_ts_ms", pa.int64()),
        ("long_account", pa.float64()),
        ("short_account", pa.float64()),
        ("long_short_ratio", pa.float64()),
    ],
}


def _dir(state_root: str | Path) -> Path:
    d = Path(state_root) / "positioning"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _path(state_root: str | Path, endpoint: str) -> Path:
    return _dir(state_root) / f"{endpoint}.parquet"


def _parse_row(endpoint: str, row: dict) -> dict | None:
    try:
        ts = int(row["timestamp"])
    except Exception:
        return None
    try:
        if endpoint == "openInterestHist":
            return {
                "exchange_ts_ms": ts,
                "sum_open_interest": float(row["sumOpenInterest"]),
                "sum_open_interest_value": float(row["sumOpenInterestValue"]),
            }
        return {
            "exchange_ts_ms": ts,
            "long_account": float(row["longAccount"]),
            "short_account": float(row["shortAccount"]),
            "long_short_ratio": float(row["longShortRatio"]),
        }
    except Exception:
        return None


def _read_rows(state_root: str | Path, endpoint: str) -> list[dict]:
    path = _path(state_root, endpoint)
    if not path.is_file():
        return []
    try:
        table = pq.read_table(path)
        rows = table.to_pylist()
    except Exception:
        return []
    out = []
    for r in rows:
        if r.get("exchange_ts_ms") is None:
            continue
        out.append(r)
    return out


def _write_rows(state_root: str | Path, endpoint: str, rows: list[dict]) -> Path:
    fields = _ENDPOINT_SCHEMA[endpoint]
    rows = sorted(rows, key=lambda r: int(r["exchange_ts_ms"]))
    arrays = []
    for name, typ in fields:
        if pa.types.is_integer(typ):
            arrays.append(pa.array([int(r[name]) if r.get(name) is not None else None for r in rows], type=typ))
        else:
            arrays.append(pa.array([float(r[name]) if r.get(name) is not None else None for r in rows], type=typ))
    table = pa.Table.from_arrays(arrays, schema=pa.schema(fields))
    path = _path(state_root, endpoint)
    tmp = path.parent / f".{endpoint}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    import io
    sink = pa.BufferOutputStream()
    pq.write_table(table, sink, compression="snappy")
    data = sink.getvalue().to_pybytes()
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return path


def load_positioning(state_root: str | Path) -> dict[str, dict[int, dict]]:
    out: dict[str, dict[int, dict]] = {}
    for endpoint in POSITIONING_ENDPOINTS:
        rows = _read_rows(state_root, endpoint)
        out[endpoint] = {int(r["exchange_ts_ms"]): r for r in rows if r.get("exchange_ts_ms") is not None}
    return out


def _oldest_accepted_start_ms(now_ms: int) -> int:
    return int(now_ms) - POSITIONING_MAX_BACKFILL_DAYS * DAY_MS + POSITIONING_BACKFILL_MARGIN_MS


def _backfill_start_ms(now_ms: int, days: int) -> int:
    return max(int(now_ms) - max(0, int(days)) * DAY_MS, _oldest_accepted_start_ms(now_ms))


def _shorter_backfill_days(days: int) -> int:
    days = max(1, int(days))
    if days > 29:
        return 29
    if days > 1:
        return max(1, days // 2)
    return 1


class PositioningRestError(RuntimeError):
    def __init__(self, endpoint: str, status_code: int, detail: str = ""):
        self.endpoint = endpoint
        self.status_code = int(status_code)
        self.detail = detail
        suffix = f" {detail}" if detail else ""
        super().__init__(f"REST {endpoint} HTTP {status_code}{suffix}")


def _fetch_endpoint(client, endpoint: str, start_ms: int, now_ms: int) -> list[dict]:
    url = POSITIONING_BASE_URL + endpoint
    out: list[dict] = []
    cursor = max(0, int(start_ms))
    pages = 0
    while True:
        pages += 1
        if pages > 200:
            raise RuntimeError("positioning pagination limit exceeded")
        params = {
            "symbol": "BTCUSDT",
            "period": "5m",
            "limit": 500,
            "startTime": cursor,
            "endTime": min(int(now_ms), cursor + 499 * POSITIONING_INTERVAL_MS),
        }
        resp = client.get(url, params=params)
        status = getattr(resp, "status_code", 200)
        if status != 200:
            detail = ""
            try:
                body = resp.json()
                if isinstance(body, dict):
                    code = body.get("code")
                    msg = body.get("msg")
                    detail = f"{code}: {msg}" if code is not None else str(msg or "")
                else:
                    detail = str(body)[:200]
            except Exception:
                pass
            raise PositioningRestError(endpoint, status, detail)
        data = resp.json()
        if not isinstance(data, list):
            raise RuntimeError(f"REST {endpoint} returned non-list payload")
        rows = []
        max_ts = -1
        for item in data:
            parsed = _parse_row(endpoint, item) if isinstance(item, dict) else None
            if parsed is None:
                continue
            rows.append(parsed)
            if parsed["exchange_ts_ms"] > max_ts:
                max_ts = parsed["exchange_ts_ms"]
        out.extend(rows)
        if max_ts < 0:
            break
        if max_ts >= int(now_ms) or params["endTime"] >= int(now_ms):
            break
        next_cursor = max_ts + 1
        if next_cursor <= cursor:
            break
        cursor = next_cursor
    return out


def sync_positioning(state_root: str | Path, *, client=None, now_ms: int,
                     backfill_days: int = 30) -> dict:
    """Fetch all three 5m series; backfill on first start, incremental after.

    REST failures are isolated per endpoint: existing stored data is preserved
    and the returned status records the failure.
    """
    created = False
    if client is None:
        import httpx
        client = httpx.Client(timeout=20)
        created = True
    endpoint_status: dict[str, dict] = {}
    errors: list[str] = []
    try:
        for endpoint in POSITIONING_ENDPOINTS:
            retry_info: dict | None = None
            try:
                existing = _read_rows(state_root, endpoint)
                max_existing = max((int(r["exchange_ts_ms"]) for r in existing), default=None)
                window_days: int | None = None
                if max_existing is None:
                    window_days = max(0, int(backfill_days))
                    start_ms = _backfill_start_ms(now_ms, window_days)
                    mode = "backfill"
                else:
                    start_ms = max(max_existing + 1, _oldest_accepted_start_ms(now_ms))
                    mode = "incremental"
                try:
                    fetched = _fetch_endpoint(client, endpoint, start_ms, int(now_ms))
                except PositioningRestError as exc:
                    if exc.status_code != 400:
                        raise
                    if mode == "backfill":
                        retry_days = _shorter_backfill_days(int(window_days or 0))
                        retry_start = _backfill_start_ms(now_ms, retry_days)
                        retry_info = {
                            "initial_error": str(exc),
                            "retry_start_ms": int(retry_start),
                            "retry_days": int(retry_days),
                        }
                    else:
                        retry_start = max(int(max_existing) + 1,
                                          int(now_ms) - POSITIONING_MAX_BACKFILL_DAYS * DAY_MS
                                          + POSITIONING_BACKFILL_MARGIN_MS)
                        retry_info = {
                            "initial_error": str(exc),
                            "retry_start_ms": int(retry_start),
                        }
                    try:
                        fetched = _fetch_endpoint(client, endpoint, retry_start, int(now_ms))
                    except Exception as retry_exc:
                        retry_info["retry_error"] = f"{type(retry_exc).__name__}: {retry_exc}"
                        raise RuntimeError(
                            f"{exc}; retry from {retry_start} failed: "
                            f"{type(retry_exc).__name__}: {retry_exc}"
                        ) from retry_exc
                merged = {int(r["exchange_ts_ms"]): r for r in existing}
                for r in fetched:
                    merged[int(r["exchange_ts_ms"])] = r
                if fetched or not existing:
                    _write_rows(state_root, endpoint, list(merged.values()))
                entry = {
                    "status": "ok", "mode": mode, "rows": len(merged),
                    "new_rows": len(fetched),
                    "max_exchange_ts": max(merged) if merged else None,
                }
                if retry_info is not None:
                    entry.update({"retried": True, **retry_info})
                endpoint_status[endpoint] = entry
            except Exception as exc:  # REST failure is isolated
                msg = f"{endpoint}: {type(exc).__name__}: {exc}"
                errors.append(msg)
                entry = {"status": "error", "error": msg}
                if retry_info is not None:
                    entry.update({"retried": True, **retry_info})
                endpoint_status[endpoint] = entry
    finally:
        if created:
            try:
                client.close()
            except Exception:
                pass
    status = "ok" if not errors else "error"
    return {"status": status, "endpoints": endpoint_status, "errors": errors,
            "updated_at_ms": int(now_ms)}
