"""V11 data preparation: bookDepth download/convert, rebuild proof, flow bins.

All zips are parsed in memory after SHA-256 verification against the Binance
.CHECKSUM file; no zip is written to disk. Daily output is compact parquet written
atomically. At most `max_workers` downloads run concurrently (<=4).
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import domdyn_core as dc  # noqa: E402

RESEARCH = Path("D:/RTB-Flow/results/multi_signal")
DATA = Path("D:/RTB-Flow/results/research_data/btcusdt")
BOOK_DIR = DATA / "bookdepth_30s"
FP_DIR = DATA / "footprint_1m"
OUT = RESEARCH / "domdyn" / "v11"
URL = ("https://data.binance.vision/data/futures/um/daily/bookDepth/BTCUSDT/"
       "BTCUSDT-bookDepth-")
START = date(2023, 1, 1)
END = date(2026, 12, 18)
PCT_VALUES = [-5, -4, -3, -2, -1, 1, 2, 3, 4, 5]
COL_FOR_PCT = {
    -5: "b5", -4: "b4", -3: "b3", -2: "b2", -1: "b1",
    1: "a1", 2: "a2", 3: "a3", 4: "a4", 5: "a5",
}


def _utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_parquet(df, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{id(df)}.tmp")
    df.to_parquet(tmp, index=False)
    os.replace(tmp, path)
    return path


def _daily_path(d):
    return BOOK_DIR / f"{d.isoformat()}.parquet"


def _valid_daily(path, d):
    if not path.exists() or path.stat().st_size == 0:
        return False
    try:
        x = pd.read_parquet(path, columns=["ts"])
    except Exception:
        return False
    if len(x) == 0:
        return False
    day_start = int(pd.Timestamp(d, tz="UTC").value // 1_000_000)
    day_end = day_start + 86_400_000
    ts = x["ts"].astype("int64").to_numpy()
    return bool(ts.min() >= day_start and ts.max() < day_end)


def fetch_one_day(client, d, retries=5):
    name = f"{d.isoformat()}.zip"
    url = URL + name
    last_exc = None
    for attempt in range(retries):
        try:
            r = client.get(url, timeout=90.0)
            if r.status_code == 404:
                return {"date": d.isoformat(), "status": "missing_404",
                        "checksum_ok": False, "rows": 0}
            r.raise_for_status()
            content = r.content
            cs = client.get(url + ".CHECKSUM", timeout=90.0)
            cs.raise_for_status()
            expected = cs.text.split()[0].strip().lower()
            got = hashlib.sha256(content).hexdigest().lower()
            if got != expected:
                raise AssertionError(
                    f"checksum mismatch {d}: {got} != {expected}")
            z = zipfile.ZipFile(io.BytesIO(content))
            csv_name = z.namelist()[0]
            raw = z.read(csv_name)
            x = pd.read_csv(io.BytesIO(raw))
            x["timestamp"] = (
                pd.to_datetime(x["timestamp"], utc=True)
                .astype("datetime64[ms, UTC]").astype("int64")
            )
            x["p"] = x["percentage"].round(2)
            w = x[x["p"].abs() >= 1].pivot_table(
                index="timestamp", columns="p", values="depth",
                aggfunc="last")
            # Reorder/rename exactly like dom.py.
            cols = []
            for p in PCT_VALUES:
                if p in w.columns:
                    cols.append(p)
            w = w.reindex(columns=PCT_VALUES)
            w.columns = [COL_FOR_PCT[p] for p in PCT_VALUES]
            w = w.reset_index()
            w.columns = ["ts"] + [COL_FOR_PCT[p] for p in PCT_VALUES]
            w = w[["ts"] + dc.DEPTH_COLUMNS]
            path = _daily_path(d)
            _atomic_parquet(w, path)
            return {"date": d.isoformat(), "status": "ok",
                    "checksum_ok": True, "rows": int(len(w)),
                    "sha256_zip": got,
                    "bytes_zip": int(len(content)),
                    "csv_name": csv_name}
        except Exception as exc:  # retry transient network/parse errors
            last_exc = exc
            time.sleep(min(30, 2 * (attempt + 1)))
    raise RuntimeError(f"download failed for {d}: {last_exc!r}")


def download_bookdepth(start=START, end=END, max_workers=4,
                       manifest_path=None):
    if max_workers < 1 or max_workers > 4:
        raise ValueError("max_workers must be 1..4")
    BOOK_DIR.mkdir(parents=True, exist_ok=True)
    days = [start + timedelta(days=i)
            for i in range((end - start).days + 1)]
    manifest = {
        "created_utc": _utc(),
        "start": start.isoformat(), "end": end.isoformat(),
        "max_workers": int(max_workers),
        "zips_retained": False,
        "days_expected": len(days),
        "days": {},
    }
    if manifest_path and Path(manifest_path).exists():
        try:
            old = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
            if isinstance(old, dict) and old.get("days"):
                manifest["days"] = old["days"]
        except Exception:
            pass
    todo = []
    skipped = 0
    for d in days:
        p = _daily_path(d)
        if _valid_daily(p, d):
            skipped += 1
            if d.isoformat() not in manifest["days"]:
                manifest["days"][d.isoformat()] = {
                    "date": d.isoformat(), "status": "ok_existing"}
        else:
            todo.append(d)
    print(f"{_utc()} download start: {len(days)} days, {skipped} existing, "
          f"{len(todo)} to fetch, max_workers={max_workers}", flush=True)
    done = 0
    t0 = time.time()
    if todo:
        limits = httpx.Limits(max_connections=max_workers + 2,
                              max_keepalive_connections=max_workers)
        with httpx.Client(timeout=90.0, limits=limits,
                          headers={"User-Agent": "rtb-v11-domdyn/1.0"}) as client:
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futs = {pool.submit(fetch_one_day, client, d): d for d in todo}
                for fut in as_completed(futs):
                    d = futs[fut]
                    try:
                        rec = fut.result()
                    except Exception as exc:
                        rec = {"date": d.isoformat(), "status": "error",
                               "error": repr(exc)}
                    manifest["days"][d.isoformat()] = rec
                    done += 1
                    if rec.get("status") != "ok":
                        print(f"{_utc()} {rec}", flush=True)
                    if done % 50 == 0 or done == len(todo):
                        print(f"{_utc()} downloaded {done}/{len(todo)} "
                              f"elapsed={time.time()-t0:.1f}s", flush=True)
        for d in days:
            if d.isoformat() not in manifest["days"]:
                manifest["days"][d.isoformat()] = {
                    "date": d.isoformat(), "status": "ok_existing"}
    ok_days = [k for k, v in manifest["days"].items()
               if v.get("status", "").startswith("ok")]
    missing = sorted(k for k, v in manifest["days"].items()
                     if v.get("status") == "missing_404")
    errors = sorted(k for k, v in manifest["days"].items()
                    if v.get("status") == "error")
    manifest.update({
        "finished_utc": _utc(),
        "days_ok": len(ok_days),
        "missing_404": missing,
        "errors": errors,
        "all_checksum_ok": bool(all(
            v.get("checksum_ok", True) for v in manifest["days"].values()
            if v.get("status", "").startswith("ok"))),
        "elapsed_seconds": float(time.time() - t0),
    })
    if manifest_path:
        Path(manifest_path).parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(str(manifest_path) + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        os.replace(tmp, manifest_path)
    print(f"{_utc()} download done: ok={len(ok_days)} missing404={len(missing)} "
          f"errors={len(errors)} elapsed={time.time()-t0:.1f}s", flush=True)
    return manifest


def prove_rebuild(n_random=8, seed=20261225, include=(date(2025, 4, 20),),
                  do_full=True):
    """Compare dom_hourly rebuilt from daily parquets on random days (+ full)."""
    existing = pd.read_parquet(RESEARCH / "dom_hourly.parquet")
    days_all = [START + timedelta(days=i)
                for i in range((END - START).days + 1)]
    rng = np.random.default_rng(int(seed))
    picks = list(include)
    while len(picks) < int(n_random):
        d = days_all[int(rng.integers(0, len(days_all)))]
        if d not in picks:
            picks.append(d)
    picks = sorted(picks)
    details = []
    max_all = 0.0
    ok_all = True
    for d in picks:
        p = _daily_path(d)
        df = pd.read_parquet(p)
        H = dc.dom_daily_to_hourly([df])
        hour_start = int((pd.Timestamp(d, tz="UTC").value // 1_000_000
                          - dc.T0_MS) // dc.HOUR_MS)
        idx = np.arange(hour_start, hour_start + 24)
        common = [h for h in idx if h in existing.index and h in H.index]
        missing_in_rebuild = [h for h in idx if h in existing.index
                              and h not in H.index]
        missing_in_baseline = [h for h in idx if h in H.index
                               and h not in existing.index]
        if not common:
            details.append({"date": d.isoformat(), "common_hours": 0,
                            "pass": False})
            ok_all = False
            continue
        a = existing.loc[common, dc.DEPTH_COLUMNS].to_numpy(dtype=float)
        b = H.loc[common, dc.DEPTH_COLUMNS].to_numpy(dtype=float)
        nan_mismatch = int(np.sum(np.isnan(a) != np.isnan(b)))
        fin = np.isfinite(a) & np.isfinite(b)
        md = float(np.max(np.abs(a[fin] - b[fin]))) if fin.any() else 0.0
        n_match = bool(np.array_equal(
            existing.loc[common, "n"].to_numpy(dtype=int),
            H.loc[common, "n"].to_numpy(dtype=int)))
        pass_day = bool(nan_mismatch == 0 and md <= 1e-12 and n_match
                        and not missing_in_rebuild
                        and not missing_in_baseline)
        max_all = max(max_all, md)
        ok_all = ok_all and pass_day
        details.append({
            "date": d.isoformat(), "common_hours": len(common),
            "missing_in_rebuild": missing_in_rebuild,
            "missing_in_baseline": missing_in_baseline,
            "nan_mismatch": nan_mismatch, "max_abs_diff": md,
            "n_match": n_match, "rows_daily": int(len(df)),
            "pass": pass_day,
        })
    out = {
        "created_utc": _utc(),
        "baseline": str(RESEARCH / "dom_hourly.parquet"),
        "daily_dir": str(BOOK_DIR),
        "random_seed": int(seed),
        "random_days": details,
        "random_max_abs_diff": float(max_all),
        "random_pass": bool(ok_all),
    }
    if do_full:
        frames = [pd.read_parquet(_daily_path(d)) for d in days_all
                  if _daily_path(d).exists()]
        Hfull = dc.dom_daily_to_hourly(frames)
        common = existing.index.intersection(Hfull.index)
        idx_match = bool(np.array_equal(existing.index.to_numpy(),
                                        Hfull.index.to_numpy()))
        a = existing.loc[common, dc.DEPTH_COLUMNS].to_numpy(dtype=float)
        b = Hfull.loc[common, dc.DEPTH_COLUMNS].to_numpy(dtype=float)
        nan_mismatch = int(np.sum(np.isnan(a) != np.isnan(b)))
        fin = np.isfinite(a) & np.isfinite(b)
        md = float(np.max(np.abs(a[fin] - b[fin]))) if fin.any() else 0.0
        n_match = bool(np.array_equal(
            existing.loc[common, "n"].to_numpy(dtype=int),
            Hfull.loc[common, "n"].to_numpy(dtype=int)))
        full_pass = bool(idx_match and nan_mismatch == 0 and md <= 1e-12
                         and n_match)
        out["full_rebuild"] = {
            "days_loaded": len(frames),
            "baseline_hours": int(len(existing)),
            "rebuilt_hours": int(len(Hfull)),
            "index_equal": idx_match,
            "missing_in_rebuilt": sorted(
                int(x) for x in set(existing.index) - set(Hfull.index))[:20],
            "extra_in_rebuilt": sorted(
                int(x) for x in set(Hfull.index) - set(existing.index))[:20],
            "nan_mismatch": nan_mismatch,
            "max_abs_diff": md,
            "n_match": n_match,
            "pass": full_pass,
        }
        out["pass"] = bool(ok_all and full_pass)
    else:
        out["pass"] = bool(ok_all)
    return out


def load_bookdepth_arrays(start=START, end=END):
    """Load ts, b1, a1 from the compact daily parquets (sorted/dedup upstream)."""
    days = [start + timedelta(days=i)
            for i in range((end - start).days + 1)]
    ts_parts, b_parts, a_parts = [], [], []
    missing = []
    rows = []
    for d in days:
        p = _daily_path(d)
        if not p.exists():
            missing.append(d.isoformat())
            continue
        x = pd.read_parquet(p, columns=["ts", "b1", "a1"])
        ts_parts.append(x["ts"].to_numpy(dtype=np.int64))
        b_parts.append(x["b1"].to_numpy(dtype=float))
        a_parts.append(x["a1"].to_numpy(dtype=float))
        rows.append(len(x))
    if not ts_parts:
        raise RuntimeError("no bookdepth daily parquet found")
    ts = np.concatenate(ts_parts)
    b1 = np.concatenate(b_parts)
    a1 = np.concatenate(a_parts)
    order = np.argsort(ts, kind="mergesort")
    ts, b1, a1 = ts[order], b1[order], a1[order]
    keep = np.r_[True, ts[1:] != ts[:-1]] if len(ts) > 1 else np.ones(1, bool)
    return {
        "ts": ts[keep], "b1": b1[keep], "a1": a1[keep],
        "days": len(rows), "missing_days": missing,
        "raw_rows": int(sum(rows)),
        "duplicates_dropped": int((~keep).sum()),
    }


def load_footprint_5m_net(start=START, end=END, n_hours=61056,
                          cache_path=None):
    """Net taker buy-sell (all size tiers) per 5-minute bin on the hourly axis."""
    if cache_path and Path(cache_path).exists():
        try:
            z = np.load(cache_path, allow_pickle=False)
            arr = z["net"]
            if len(arr) == n_hours * dc.BINS_PER_HOUR:
                return arr, json.loads(str(z["meta"]))
        except Exception:
            pass
    days = [start + timedelta(days=i)
            for i in range((end - start).days + 1)]
    n_bins = n_hours * dc.BINS_PER_HOUR
    net = np.full(n_bins, np.nan, dtype=float)
    missing_files = []
    missing_minutes = 0
    incomplete_bins = 0
    qcols_b = [f"q_buy_t{j}" for j in range(4)]
    qcols_s = [f"q_sell_t{j}" for j in range(4)]
    t0 = time.time()
    for nd, d in enumerate(days):
        p = FP_DIR / f"{d.isoformat()}.sz.parquet"
        if not p.exists():
            missing_files.append(d.isoformat())
            continue
        x = pd.read_parquet(p, columns=["minute_ms"] + qcols_b + qcols_s)
        mm = x["minute_ms"].to_numpy(dtype=np.int64)
        day_start = int(pd.Timestamp(d, tz="UTC").value // 1_000_000)
        local = (mm - day_start) // dc.BIN_MS
        in_day = (local >= 0) & (local < 288)
        if not in_day.all():
            missing_minutes += int((~in_day).sum())
        loc = local[in_day]
        b = x[qcols_b].to_numpy(dtype=float)[in_day].sum(axis=1)
        s = x[qcols_s].to_numpy(dtype=float)[in_day].sum(axis=1)
        nm = b - s
        sums = np.bincount(loc, weights=nm, minlength=288)
        cnts = np.bincount(loc, minlength=288)
        off = ((day_start - dc.T0_MS) // dc.BIN_MS)
        okb = cnts == 5
        incomplete_bins += int((~okb).sum())
        idx = off + np.flatnonzero(okb)
        good = (idx >= 0) & (idx < n_bins)
        net[idx[good]] = sums[okb][good]
    meta = {
        "start": start.isoformat(), "end": end.isoformat(),
        "days_expected": len(days), "missing_files": missing_files,
        "missing_minutes_outside_day": int(missing_minutes),
        "incomplete_bins": int(incomplete_bins),
        "finite_bins": int(np.isfinite(net).sum()),
        "elapsed_seconds": float(time.time() - t0),
    }
    if cache_path:
        path = Path(cache_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp.npz")
        np.savez(tmp, net=net, meta=json.dumps(meta))
        os.replace(tmp, path)
    return net, meta


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "download"
    OUT.mkdir(parents=True, exist_ok=True)
    if cmd == "download":
        m = download_bookdepth(manifest_path=OUT / "bookdepth_manifest.json")
    elif cmd == "prove":
        res = prove_rebuild()
        tmp = OUT / "data_proof.json"
        p = Path(str(tmp) + f".{os.getpid()}.tmp")
        p.write_text(json.dumps(res, indent=2), encoding="utf-8")
        os.replace(p, tmp)
        print(json.dumps(res, indent=2), flush=True)
        if not res.get("pass"):
            raise SystemExit(2)
    elif cmd == "flow":
        net, meta = load_footprint_5m_net(
            cache_path=OUT / "derived" / "footprint_5m_net.npz")
        print(json.dumps(meta, indent=2), flush=True)
    else:
        raise SystemExit(f"unknown command {cmd}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
