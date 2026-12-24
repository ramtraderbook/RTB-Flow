"""Binance public 5m positioning series stored in the indicator's state folder (S5)."""
from __future__ import annotations

from pathlib import Path
import json
import os
import uuid

import pyarrow as pa
import pyarrow.parquet as pq

from .config import DAY_MS, POSITIONING_BASE_URL, POSITIONING_ENDPOINTS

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
            "endTime": int(now_ms),
        }
        resp = client.get(url, params=params)
        status = getattr(resp, "status_code", 200)
        if status != 200:
            raise RuntimeError(f"REST {endpoint} HTTP {status}")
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
        if len(data) < 500 or max_ts < 0 or max_ts >= now_ms:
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
            try:
                existing = _read_rows(state_root, endpoint)
                max_existing = max((int(r["exchange_ts_ms"]) for r in existing), default=None)
                if max_existing is None:
                    start_ms = int(now_ms) - int(backfill_days) * DAY_MS
                    mode = "backfill"
                else:
                    start_ms = max_existing + 1
                    mode = "incremental"
                fetched = _fetch_endpoint(client, endpoint, start_ms, int(now_ms))
                merged = {int(r["exchange_ts_ms"]): r for r in existing}
                for r in fetched:
                    merged[int(r["exchange_ts_ms"])] = r
                if fetched or not existing:
                    _write_rows(state_root, endpoint, list(merged.values()))
                endpoint_status[endpoint] = {
                    "status": "ok", "mode": mode, "rows": len(merged),
                    "new_rows": len(fetched),
                    "max_exchange_ts": max(merged) if merged else None,
                }
            except Exception as exc:  # REST failure is isolated
                msg = f"{endpoint}: {type(exc).__name__}: {exc}"
                errors.append(msg)
                endpoint_status[endpoint] = {"status": "error", "error": msg}
    finally:
        if created:
            try:
                client.close()
            except Exception:
                pass
    status = "ok" if not errors else "error"
    return {"status": status, "endpoints": endpoint_status, "errors": errors,
            "updated_at_ms": int(now_ms)}
