"""Deterministic atomic storage for closed hourly rows (S6)."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import json
import math
import os
import time
import uuid

import pyarrow as pa
import pyarrow.parquet as pq

from .config import HOUR_MS, BANDS

_FLAT_FIELDS: list[tuple[str, pa.DataType]] = [
    ("ts", pa.int64()),
    ("closed", pa.bool_()),
    ("price_close", pa.float64()),
]
for _t in range(4):
    _FLAT_FIELDS.append((f"buy_t{_t}", pa.float64()))
    _FLAT_FIELDS.append((f"sell_t{_t}", pa.float64()))
_FLAT_FIELDS += [
    ("large_net", pa.float64()),
    ("small_net", pa.float64()),
    ("total_net", pa.float64()),
    ("low20_buy", pa.float64()),
    ("low20_sell", pa.float64()),
    ("high20_buy", pa.float64()),
    ("high20_sell", pa.float64()),
]
for _p in BANDS:
    _FLAT_FIELDS.append((f"depth_{_p}_bid", pa.float64()))
    _FLAT_FIELDS.append((f"depth_{_p}_ask", pa.float64()))
    _FLAT_FIELDS.append((f"depth_{_p}_imbalance", pa.float64()))
_FLAT_FIELDS += [
    ("trades_complete", pa.bool_()),
    ("depth_status", pa.string()),
    ("depth_as_of", pa.int64()),
    ("source", pa.string()),
    ("depth_source", pa.string()),
]
ROW_FIELDS = tuple(name for name, _ in _FLAT_FIELDS)
ROW_SCHEMA = pa.schema(_FLAT_FIELDS)


def missing_row(ts: int, *, closed: bool) -> dict:
    row = {name: None for name in ROW_FIELDS}
    row["ts"] = int(ts)
    row["closed"] = bool(closed)
    row["trades_complete"] = False
    row["depth_status"] = "missing"
    row["source"] = "none"
    row["depth_source"] = "none"
    return row


def _json_num(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int,)) and not isinstance(v, bool):
        return int(v)
    try:
        f = float(v)
    except Exception:
        return None
    if not math.isfinite(f):
        return None
    return f


def normalize_row(row: dict) -> dict:
    out = {}
    for name, typ in _FLAT_FIELDS:
        val = row.get(name)
        if pa.types.is_integer(typ):
            out[name] = None if val is None else int(val)
        elif pa.types.is_floating(typ):
            out[name] = _json_num(val)
        elif pa.types.is_boolean(typ):
            out[name] = None if val is None else bool(val)
        else:
            out[name] = None if val is None else str(val)
    return out


def row_to_api(row: dict) -> dict:
    row = normalize_row(row)
    depth = {}
    for p in BANDS:
        depth[str(p)] = {
            "bid": row.get(f"depth_{p}_bid"),
            "ask": row.get(f"depth_{p}_ask"),
            "imbalance": row.get(f"depth_{p}_imbalance"),
        }
    return {
        "ts": row["ts"],
        "closed": bool(row["closed"]) if row["closed"] is not None else False,
        "price_close": row.get("price_close"),
        "buy_t0": row.get("buy_t0"), "sell_t0": row.get("sell_t0"),
        "buy_t1": row.get("buy_t1"), "sell_t1": row.get("sell_t1"),
        "buy_t2": row.get("buy_t2"), "sell_t2": row.get("sell_t2"),
        "buy_t3": row.get("buy_t3"), "sell_t3": row.get("sell_t3"),
        "large_net": row.get("large_net"),
        "small_net": row.get("small_net"),
        "total_net": row.get("total_net"),
        "low20_buy": row.get("low20_buy"), "low20_sell": row.get("low20_sell"),
        "high20_buy": row.get("high20_buy"), "high20_sell": row.get("high20_sell"),
        "depth": depth,
        "trades_complete": bool(row["trades_complete"]) if row["trades_complete"] is not None else False,
        "depth_status": row.get("depth_status") or "missing",
        "depth_as_of": row.get("depth_as_of"),
        "source": row.get("source") or "none",
    }


def _table_from_rows(rows: list[dict]) -> pa.Table:
    rows = [normalize_row(r) for r in rows]
    arrays = [pa.array([r.get(name) for r in rows], type=typ) for name, typ in _FLAT_FIELDS]
    return pa.Table.from_arrays(arrays, schema=ROW_SCHEMA)


def _parquet_bytes(rows: list[dict]) -> bytes:
    import io
    sink = pa.BufferOutputStream()
    pq.write_table(_table_from_rows(rows), sink, compression="snappy")
    return sink.getvalue().to_pybytes()


def _write_bytes_durable(tmp: Path, data: bytes) -> None:
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        try:
            os.fsync(fh.fileno())
        except OSError:
            pass


def _replace_with_retry(tmp: Path, path: Path, attempts: int = 50) -> None:
    """Atomic replace; retries brief Windows sharing violations from concurrent readers."""
    last: OSError | None = None
    for _ in range(max(1, attempts)):
        try:
            os.replace(tmp, path)
            return
        except OSError as exc:
            last = exc
            transient = isinstance(exc, PermissionError) or getattr(exc, "winerror", None) in (5, 32, 33)
            if not transient:
                raise
            time.sleep(0.01)
    assert last is not None
    raise last


def read_jsonl_bounded(path: str | Path, *, max_bytes: int = 2_000_000,
                       max_lines: int = 1000) -> tuple[list[dict], bool, bool]:
    """Bounded tail read of a JSONL file. Returns (records, truncated, exists)."""
    p = Path(path)
    try:
        size = p.stat().st_size
    except FileNotFoundError:
        return [], False, False
    except OSError:
        return [], True, True
    truncated = False
    if size > max_bytes:
        truncated = True
        try:
            with open(p, "rb") as fh:
                fh.seek(max(0, size - max_bytes))
                raw = fh.read(max_bytes)
            text = raw.decode("utf-8", errors="replace")
            nl = text.find("\n")
            if nl >= 0:
                text = text[nl + 1:]
        except OSError:
            return [], True, True
    else:
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return [], True, True
    lines = text.splitlines()
    if len(lines) > max_lines:
        truncated = True
        lines = lines[-max_lines:]
    out: list[dict] = []
    for line in lines:
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out, truncated, True


class HourlyFlowStore:
    def __init__(self, state_root: str | Path):
        self.root = Path(state_root)
        self.hours_dir = self.root / "hours"
        self.hours_dir.mkdir(parents=True, exist_ok=True)

    def day_path(self, date_str: str) -> Path:
        return self.hours_dir / f"{date_str}.parquet"

    def read_day(self, date_str: str) -> list[dict]:
        path = self.day_path(date_str)
        table = None
        for attempt in range(5):
            if not path.is_file():
                return []
            try:
                table = pq.read_table(path)
                break
            except Exception:
                table = None
                time.sleep(0.005 * (attempt + 1))
        if table is None:
            return []
        rows = table.to_pylist()
        return [normalize_row(r) for r in rows]

    def stored_ts(self) -> set[int]:
        out: set[int] = set()
        if not self.hours_dir.is_dir():
            return out
        for path in sorted(self.hours_dir.glob("*.parquet")):
            try:
                table = pq.read_table(path, columns=["ts"])
                out.update(int(x) for x in table["ts"].to_pylist() if x is not None)
            except Exception:
                continue
        return out

    def append_closed_hours(self, rows: list[dict]) -> list[Path]:
        by_date: dict[str, list[dict]] = {}
        for row in rows:
            row = normalize_row(row)
            ts = int(row["ts"])
            date_str = datetime.fromtimestamp(ts / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
            by_date.setdefault(date_str, []).append(row)
        written: list[Path] = []
        for date_str, new_rows in sorted(by_date.items()):
            existing = {int(r["ts"]): r for r in self.read_day(date_str)}
            for r in new_rows:
                existing.setdefault(int(r["ts"]), r)
            merged = [existing[k] for k in sorted(existing)]
            data = _parquet_bytes(merged)
            path = self.day_path(date_str)
            if path.is_file():
                try:
                    if path.read_bytes() == data:
                        written.append(path)
                        continue
                except OSError:
                    pass
            tmp = self.hours_dir / f".{date_str}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
            try:
                _write_bytes_durable(tmp, data)
                _replace_with_retry(tmp, path)
            finally:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
            written.append(path)
        return written

    def write_cursor(self, payload: dict) -> None:
        path = self.root / "cursor.json"
        tmp = self.root / f".cursor.{os.getpid()}.{uuid.uuid4().hex}.tmp"
        data = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        try:
            _write_bytes_durable(tmp, data)
            _replace_with_retry(tmp, path)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass

    def read_cursor(self) -> dict:
        path = self.root / "cursor.json"
        if not path.is_file():
            return {}
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
