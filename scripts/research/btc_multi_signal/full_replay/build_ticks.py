"""Resumable Binance Vision monthly aggTrades -> sparse day parquet builder.

Only the ticks needed by the existing sparse replay loader are kept, plus a
configurable set of full proof days. One monthly zip is downloaded and removed
at a time, checksum verified, with disk guards (<=15 GB used, >=100 GB free on
D:) and atomic per-month progress/per-day output.
"""
from __future__ import annotations

import http.client
import json
import os
import shutil
import sys
import time
import urllib.request
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

PROJECT_ROOT = Path(__file__).resolve().parents[4]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

BASE_URL = "https://data.binance.vision/data/futures/um/monthly/aggTrades/BTCUSDT"
DAY_MS = 86_400_000
MAX_DISK_BYTES = 15_000_000_000
MIN_FREE_BYTES = 100_000_000_000
PROGRESS_SCHEMA = "btc_multi_signal_full_replay_ticks_progress_v1"
PARQUET_COLUMNS = ["timestamp", "price", "quantity", "is_buyer_maker"]


# ------------------------------------------------------------------ selection


def select_sparse_indices(
    timestamps_ms: np.ndarray,
    quantities: np.ndarray,
    event_times_ms: Iterable[int],
    *,
    volume_budget: float,
    include_last: bool = True,
) -> list[int]:
    """Exact copy of the replay sparse loader window selection (no Nautilus import)."""
    ts = np.asarray(timestamps_ms, dtype=np.int64)
    qty = np.asarray(quantities, dtype=np.float64)
    if len(ts) == 0:
        return []
    selected: set[int] = set()
    for required in sorted(set(int(x) for x in event_times_ms)):
        start = int(np.searchsorted(ts, required, side="left"))
        if start >= len(ts):
            continue
        selected.add(start)
        cum = 0.0
        j = start
        while j < len(ts) and cum < volume_budget:
            selected.add(j)
            cum += float(qty[j])
            j += 1
    if include_last:
        selected.add(len(ts) - 1)
    return sorted(selected)


def volume_budget_for_day(
    min_price: float, *, notional: float = 100_000.0, max_delta: float = 1.0
) -> float:
    return max(5.0, 4.0 * float(notional) * float(max_delta) / max(float(min_price), 1.0))


# -------------------------------------------------------------------- resume


def load_progress(path: str | Path) -> dict[str, Any]:
    path = Path(path)
    if not path.exists():
        return {"schema": PROGRESS_SCHEMA, "done": {}}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"schema": PROGRESS_SCHEMA, "done": {}}
    if not isinstance(payload, dict) or payload.get("schema") != PROGRESS_SCHEMA:
        return {"schema": PROGRESS_SCHEMA, "done": {}}
    done = payload.get("done")
    if not isinstance(done, dict):
        return {"schema": PROGRESS_SCHEMA, "done": {}}
    return {"schema": PROGRESS_SCHEMA, "done": done}


def mark_month_done(path: str | Path, month: str, info: dict[str, Any]) -> dict[str, Any]:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    progress = load_progress(path)
    progress["done"][str(month)] = info
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(progress, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(tmp, path)
    return progress


def pending_months(months: Iterable[str], progress: dict[str, Any]) -> list[str]:
    done = progress.get("done") or {}
    return [str(m) for m in months if str(m) not in done]


def month_list(start_month: str, end_month: str) -> list[str]:
    y, m = (int(x) for x in start_month.split("-"))
    ey, em = (int(x) for x in end_month.split("-"))
    out: list[str] = []
    while (y, m) <= (ey, em):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m == 13:
            m = 1
            y += 1
    return out


def days_in_window(start_date: str, end_date: str) -> list[str]:
    d = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    out: list[str] = []
    while d <= end:
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def sha256_file(path: str | Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def dir_size_bytes(path: str | Path) -> int:
    root = Path(path)
    if not root.exists():
        return 0
    total = 0
    for p in root.rglob("*"):
        try:
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            pass
    return total


def check_disk_guard(root: str | Path, *, extra_bytes: int = 0, target: str = "D:/") -> dict:
    usage = shutil.disk_usage(target)
    used_local = dir_size_bytes(root)
    if usage.free - int(extra_bytes) < MIN_FREE_BYTES:
        raise RuntimeError(
            f"disk guard STOP: free {usage.free} - extra {extra_bytes} "
            f"< {MIN_FREE_BYTES} bytes on {target}"
        )
    if used_local + int(extra_bytes) > MAX_DISK_BYTES:
        raise RuntimeError(
            f"disk guard STOP: local {used_local} + extra {extra_bytes} "
            f"> {MAX_DISK_BYTES} bytes under {root}"
        )
    return {
        "free_bytes": int(usage.free),
        "local_bytes": int(used_local),
        "extra_bytes": int(extra_bytes),
    }


# --------------------------------------------------------------- zip / month


def month_urls(month: str) -> tuple[str, str]:
    name = f"BTCUSDT-aggTrades-{month}.zip"
    return f"{BASE_URL}/{name}", f"{BASE_URL}/{name}.CHECKSUM"


def daily_urls(day_text: str) -> tuple[str, str]:
    name = f"BTCUSDT-aggTrades-{day_text}.zip"
    base = BASE_URL.replace("/monthly/", "/daily/")
    return f"{base}/{name}", f"{base}/{name}.CHECKSUM"


def fetch_text(url: str, *, timeout: int = 90) -> str:
    req = urllib.request.Request(
        url, headers={"User-Agent": "rtb-multi-signal-full-replay/1.0"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8")


def parse_checksum(text: str) -> tuple[str, str]:
    line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    parts = line.split()
    if len(parts) < 2:
        raise ValueError(f"invalid CHECKSUM content: {text!r}")
    return parts[0].lower(), parts[-1]


def head_content_length(url: str, *, timeout: int = 90) -> int:
    req = urllib.request.Request(
        url,
        method="HEAD",
        headers={"User-Agent": "rtb-multi-signal-full-replay/1.0"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        length = resp.headers.get("Content-Length")
    return int(length) if length else 0


def download_file(url: str, dest: str | Path, *, chunk_size: int = 4 * 1024 * 1024) -> None:
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(
        url, headers={"User-Agent": "rtb-multi-signal-full-replay/1.0"}
    )
    with urllib.request.urlopen(req, timeout=180) as resp, dest.open("wb") as fh:
        while True:
            buf = resp.read(chunk_size)
            if not buf:
                break
            fh.write(buf)


def iter_agg_csv_chunks(zip_path: str | Path, *, chunksize: int = 500_000):
    """Stream a Binance Vision aggTrades monthly zip as pandas chunks."""
    zip_path = Path(zip_path)
    with zipfile.ZipFile(zip_path) as zf:
        members = [n for n in zf.namelist() if n.lower().endswith(".csv")]
        if not members:
            raise RuntimeError(f"no CSV inside {zip_path}")
        member = members[0]
        with zf.open(member) as raw:
            first_line = raw.readline().decode("utf-8", errors="replace").strip()
        first_fields = [x.strip() for x in first_line.split(",")]
        is_header = bool(first_fields) and not first_fields[0].lstrip("-").isdigit()
        ncols = len(first_fields)
        all_names = [
            "agg_trade_id",
            "price",
            "quantity",
            "first_trade_id",
            "last_trade_id",
            "timestamp",
            "is_buyer_maker",
            "is_best_match",
        ]
        if ncols < 7:
            raise RuntimeError(f"unexpected aggTrades CSV columns {ncols} in {zip_path}")
        names = all_names[:ncols]
        with zf.open(member) as raw:
            reader = pd.read_csv(
                raw,
                header=None,
                names=names,
                usecols=[1, 2, 5, 6],
                skiprows=1 if is_header else 0,
                chunksize=chunksize,
                dtype={"timestamp": "int64", "price": "float64", "quantity": "float64"},
                true_values=["true"],
                false_values=["false"],
                engine="c",
            )
            for chunk in reader:
                chunk = chunk[PARQUET_COLUMNS]
                if chunk["is_buyer_maker"].dtype != bool:
                    chunk["is_buyer_maker"] = (
                        chunk["is_buyer_maker"].astype(str).str.lower() == "true"
                    )
                yield chunk


def day_idx_to_str(day_idx: int) -> str:
    return datetime.fromtimestamp(int(day_idx) * 86400, tz=timezone.utc).strftime("%Y-%m-%d")


def day_str_to_idx(day_text: str) -> int:
    return int(datetime.strptime(day_text, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() // 86400)


def _normalize_day_frame(df: pd.DataFrame) -> pd.DataFrame:
    out = df[PARQUET_COLUMNS].copy()
    out["timestamp"] = out["timestamp"].astype(np.int64)
    out["price"] = out["price"].astype(np.float64)
    out["quantity"] = out["quantity"].astype(np.float64)
    out["is_buyer_maker"] = out["is_buyer_maker"].astype(bool)
    if len(out) > 1 and not bool(np.all(out["timestamp"].to_numpy()[:-1] <= out["timestamp"].to_numpy()[1:])):
        out = out.sort_values("timestamp", kind="mergesort").reset_index(drop=True)
    return out.reset_index(drop=True)


def _write_parquet_atomic(df: pd.DataFrame, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    df.to_parquet(tmp, index=False)
    os.replace(tmp, target)


def write_day_file(
    df: pd.DataFrame,
    *,
    day_text: str,
    events_ms: list[int],
    is_proof_day: bool,
    out_dir: Path,
    notional: float = 100_000.0,
    max_delta: float = 1.0,
) -> dict[str, Any]:
    day = _normalize_day_frame(df)
    target = out_dir / f"{day_text}.parquet"
    if len(day) == 0:
        empty = pd.DataFrame(
            {
                "timestamp": np.array([], dtype=np.int64),
                "price": np.array([], dtype=np.float64),
                "quantity": np.array([], dtype=np.float64),
                "is_buyer_maker": np.array([], dtype=bool),
            }
        )
        _write_parquet_atomic(empty, target)
        return {"day": day_text, "rows_in": 0, "rows_out": 0, "proof": is_proof_day}
    if is_proof_day:
        _write_parquet_atomic(day, target)
        return {
            "day": day_text,
            "rows_in": int(len(day)),
            "rows_out": int(len(day)),
            "proof": True,
        }
    ts = day["timestamp"].to_numpy(dtype=np.int64)
    qty = day["quantity"].to_numpy(dtype=np.float64)
    min_price = float(day["price"].min())
    budget = volume_budget_for_day(min_price, notional=notional, max_delta=max_delta)
    indices = select_sparse_indices(
        ts, qty, events_ms, volume_budget=budget, include_last=True
    )
    selected = day.iloc[indices].reset_index(drop=True)
    _write_parquet_atomic(selected, target)
    return {
        "day": day_text,
        "rows_in": int(len(day)),
        "rows_out": int(len(selected)),
        "proof": False,
    }


def process_month_zip(
    zip_path: str | Path,
    *,
    needed_days: Iterable[str],
    events_by_day: dict[str, list[int]],
    proof_days: Iterable[str],
    out_dir: str | Path,
    notional: float = 100_000.0,
    max_delta: float = 1.0,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    needed = set(str(d) for d in needed_days)
    if not needed:
        return {"days": 0, "rows_in": 0, "rows_out": 0}
    proof = set(str(d) for d in proof_days)
    first_idx = min(day_str_to_idx(d) for d in needed)
    last_idx = max(day_str_to_idx(d) for d in needed)

    parts: list[pd.DataFrame] = []
    current_idx: int | None = None
    last_ts: int | None = None
    stats_days: list[dict[str, Any]] = []
    written: set[str] = set()

    def flush(day_idx: int) -> None:
        nonlocal parts
        day_text = day_idx_to_str(day_idx)
        if day_text in needed:
            frame = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
            info = write_day_file(
                frame,
                day_text=day_text,
                events_ms=events_by_day.get(day_text, []),
                is_proof_day=day_text in proof,
                out_dir=out_dir,
                notional=notional,
                max_delta=max_delta,
            )
            stats_days.append(info)
            written.add(day_text)
            if log:
                log(
                    f"day {day_text} rows {info['rows_in']} -> {info['rows_out']} "
                    f"proof={info['proof']}"
                )
        parts = []

    for chunk in iter_agg_csv_chunks(zip_path):
        if len(chunk) == 0:
            continue
        ts = chunk["timestamp"].to_numpy(dtype=np.int64)
        if last_ts is not None and int(ts[0]) < last_ts:
            raise RuntimeError("aggTrades CSV is not sorted by timestamp")
        if len(ts) > 1 and not bool(np.all(ts[:-1] <= ts[1:])):
            raise RuntimeError("aggTrades chunk is not sorted by timestamp")
        last_ts = int(ts[-1])
        if int(ts.min()) >= (last_idx + 1) * DAY_MS:
            break
        if int(ts.max()) < first_idx * DAY_MS:
            continue
        day_arr = ts // DAY_MS
        changes = np.flatnonzero(day_arr[1:] != day_arr[:-1]) + 1
        starts = np.r_[0, changes]
        ends = np.r_[changes, len(day_arr)]
        for a, b in zip(starts, ends):
            d = int(day_arr[a])
            if d < first_idx:
                continue
            if d > last_idx:
                break
            if current_idx is None:
                current_idx = d
            if d != current_idx:
                flush(current_idx)
                current_idx = d
            parts.append(chunk.iloc[int(a):int(b)])
    if current_idx is not None:
        flush(current_idx)

    missing = sorted(needed - written)
    return {
        "days": len(stats_days),
        "rows_in": int(sum(x["rows_in"] for x in stats_days)),
        "rows_out": int(sum(x["rows_out"] for x in stats_days)),
        "proof_days": sorted(proof & needed),
        "missing_days": missing,
    }


def fetch_and_verify_checksum(month: str) -> tuple[str, str, str]:
    zip_url, sum_url = month_urls(month)
    expected_sha, expected_name = parse_checksum(fetch_text(sum_url))
    return zip_url, expected_sha, expected_name


def process_downloaded_month(
    month: str,
    *,
    needed_days: list[str],
    events_by_day: dict[str, list[int]],
    proof_days: set[str],
    out_dir: Path,
    state_path: Path,
    downloads_dir: Path,
    guard_root: Path,
    notional: float = 100_000.0,
    max_delta: float = 1.0,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    progress = load_progress(state_path)
    zip_path = downloads_dir / f"BTCUSDT-aggTrades-{month}.zip"
    if month in (progress.get("done") or {}):
        if zip_path.exists():
            zip_path.unlink()
            if log:
                log(f"month {month} already done; removed stale zip")
        return {"month": month, "status": "skipped_done"}

    zip_url, expected_sha, expected_name = fetch_and_verify_checksum(month)
    expected_size = head_content_length(zip_url)
    guard = check_disk_guard(guard_root, extra_bytes=expected_size + 50_000_000)
    if log:
        log(f"month {month} disk guard {guard}")

    downloads_dir.mkdir(parents=True, exist_ok=True)
    use_existing = zip_path.exists() and sha256_file(zip_path) == expected_sha
    if not use_existing:
        part = zip_path.with_name(zip_path.name + ".part")
        t0 = time.time()
        download_file(zip_url, part)
        actual = sha256_file(part)
        if actual != expected_sha:
            part.unlink()
            raise RuntimeError(
                f"checksum mismatch for {month}: {actual} != {expected_sha}"
            )
        os.replace(part, zip_path)
        if log:
            log(
                f"month {month} downloaded {zip_path.stat().st_size} bytes "
                f"sha256={actual} in {time.time()-t0:.1f}s"
            )
    else:
        if log:
            log(f"month {month} reusing existing verified zip")
    # Re-check checksum on the file actually used (covers reuse path too).
    if sha256_file(zip_path) != expected_sha:
        raise RuntimeError(f"checksum mismatch on existing zip for {month}")

    t0 = time.time()
    info = process_month_zip(
        zip_path,
        needed_days=needed_days,
        events_by_day=events_by_day,
        proof_days=proof_days,
        out_dir=out_dir,
        notional=notional,
        max_delta=max_delta,
        log=log,
    )
    missing_days = list(info.get("missing_days") or [])
    if missing_days:
        if log:
            log(f"month {month} monthly CSV missing days {missing_days}; daily fallback")
    fallback_records = []
    for day_text in missing_days:
        d_url, d_sum_url = daily_urls(day_text)
        d_sha, _ = parse_checksum(fetch_text(d_sum_url))
        d_size = head_content_length(d_url)
        check_disk_guard(guard_root, extra_bytes=d_size + 50_000_000)
        d_zip = downloads_dir / f"BTCUSDT-aggTrades-{day_text}.zip"
        if not (d_zip.exists() and sha256_file(d_zip) == d_sha):
            d_part = d_zip.with_name(d_zip.name + ".part")
            download_file(d_url, d_part)
            actual = sha256_file(d_part)
            if actual != d_sha:
                d_part.unlink()
                raise RuntimeError(f"daily checksum mismatch for {day_text}")
            os.replace(d_part, d_zip)
        if sha256_file(d_zip) != d_sha:
            raise RuntimeError(f"daily checksum mismatch on existing zip for {day_text}")
        day_info = process_month_zip(
            d_zip,
            needed_days=[day_text],
            events_by_day=events_by_day,
            proof_days=proof_days,
            out_dir=out_dir,
            notional=notional,
            max_delta=max_delta,
            log=log,
        )
        if day_info.get("missing_days"):
            raise RuntimeError(f"daily fallback missing {day_text}")
        fallback_records.append(
            {
                "day": day_text,
                "zip_sha256": d_sha,
                "zip_bytes": int(d_zip.stat().st_size),
                "rows_in": int(day_info["rows_in"]),
                "rows_out": int(day_info["rows_out"]),
            }
        )
        d_zip.unlink()
        info["rows_in"] = int(info["rows_in"]) + int(day_info["rows_in"])
        info["rows_out"] = int(info["rows_out"]) + int(day_info["rows_out"])
        info["days"] = int(info["days"]) + int(day_info["days"])
    result = {
        "month": month,
        "status": "processed",
        "zip_sha256": expected_sha,
        "zip_bytes": int(zip_path.stat().st_size),
        "seconds": round(time.time() - t0, 3),
        **info,
        "daily_fallbacks": fallback_records,
    }
    mark_month_done(state_path, month, result)
    zip_path.unlink()
    if log:
        log(
            f"month {month} done rows_in={result['rows_in']} "
            f"rows_out={result['rows_out']} seconds={result['seconds']} "
            f"daily_fallbacks={len(fallback_records)}"
        )
    return result


def process_local_days(
    *,
    local_agg_dir: Path,
    days: Iterable[str],
    events_by_day: dict[str, list[int]],
    proof_days: set[str],
    out_dir: Path,
    notional: float = 100_000.0,
    max_delta: float = 1.0,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    done = 0
    skipped = 0
    rows_in = 0
    rows_out = 0
    for day_text in sorted(days):
        target = out_dir / f"{day_text}.parquet"
        source = local_agg_dir / f"{day_text}.parquet"
        if not source.exists():
            raise FileNotFoundError(str(source))
        if target.exists():
            skipped += 1
            continue
        if day_text in proof_days:
            tmp = target.with_name(target.name + ".tmp")
            shutil.copyfile(source, tmp)
            os.replace(tmp, target)
            done += 1
            if log:
                log(f"local proof day {day_text} copied full")
            continue
        table = pq.read_table(source, columns=PARQUET_COLUMNS)
        df = table.to_pandas()
        info = write_day_file(
            df,
            day_text=day_text,
            events_ms=events_by_day.get(day_text, []),
            is_proof_day=False,
            out_dir=out_dir,
            notional=notional,
            max_delta=max_delta,
        )
        rows_in += info["rows_in"]
        rows_out += info["rows_out"]
        done += 1
        if log:
            log(f"local day {day_text} rows {info['rows_in']} -> {info['rows_out']}")
    return {
        "days_processed": done,
        "days_skipped_existing": skipped,
        "rows_in": rows_in,
        "rows_out": rows_out,
    }
