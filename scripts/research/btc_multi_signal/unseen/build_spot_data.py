"""Step 0: build spot footprint 2017-08-17..2019-12-31, hourly_spot.npz and proofs.

Run with the research venv. Downloads sequential, checksum verified, raw zips kept
only in the output scratch dir and deleted after each monthly/daily use.
"""

from __future__ import annotations

import ctypes
import hashlib
import io
import json
import os
import sys
import time
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.csv as pcsv

HERE = Path(__file__).resolve().parent
for _p in (str(HERE), str(HERE.parent / "stress")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import unseen_core as uc  # noqa: E402

RESEARCH = Path("D:/RTB-Flow/results/multi_signal")
DATA = Path("D:/RTB-Flow/results/research_data/btcusdt")
OUT = RESEARCH / "unseen" / "v9"
SPOT_FP = DATA / "spot_footprint_1m"
HOURLY_SPOT = OUT / "hourly_spot.npz"
TMP = OUT / "tmp_download"
LOG = OUT / "data_build.log"
FRESH = DATA / "footprint_1m"
KLINES = DATA / "klines_1m"
KLINES_FALLBACK = Path("D:/RTB-Flow/data/btcusdt/klines_1m")
SPOT_KL = DATA / "spot_klines_1m"
B_SPOT = "https://data.binance.vision/data/spot/monthly/aggTrades/BTCUSDT/"
B_PERP = "https://data.binance.vision/data/futures/um/"


def utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(*a):
    line = f"{utc()} " + " ".join(str(x) for x in a)
    print(line, flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def set_low_priority():
    info = {"platform": sys.platform}
    try:
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.SetPriorityClass.restype = wintypes.BOOL
        k32.GetPriorityClass.argtypes = [wintypes.HANDLE]
        k32.GetPriorityClass.restype = wintypes.DWORD
        ok = k32.SetPriorityClass(k32.GetCurrentProcess(), 0x4000)
        cls = int(k32.GetPriorityClass(k32.GetCurrentProcess()))
        info.update({"api": "windows", "set": bool(ok), "class_hex": hex(cls),
                     "below_normal_verified": bool(ok and cls == 0x4000)})
    except Exception as exc:  # pragma: no cover
        info["error"] = repr(exc)
        info["below_normal_verified"] = False
    log("priority:", json.dumps(info))
    if not info.get("below_normal_verified"):
        raise RuntimeError(f"below-normal priority not verified: {info}")
    return info


def fetch_file(url: str, dest: Path, client: httpx.Client):
    """Download url -> dest, verify .CHECKSUM sha256; retries sequential."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    last = None
    for attempt in range(6):
        try:
            k = client.get(url + ".CHECKSUM")
            if k.status_code == 404:
                return False
            k.raise_for_status()
            expected = k.text.split()[0].strip().lower()
            h = hashlib.sha256()
            with client.stream("GET", url) as r, open(dest, "wb") as w:
                r.raise_for_status()
                for chunk in r.iter_bytes(1 << 20):
                    w.write(chunk)
                    h.update(chunk)
            got = h.hexdigest().lower()
            if got != expected:
                raise RuntimeError(f"checksum mismatch {url}: {got} != {expected}")
            return True
        except Exception as exc:
            last = exc
            log(f"retry {url[-40:]} attempt={attempt+1} err={repr(exc)[:120]}")
            time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"download failed {url}: {last}")


def aggregate_zip_to_frames(zip_path: Path, market: str = "spot"):
    """Stream a monthly/daily aggTrades zip into reference fp/sz DataFrames."""
    names = uc.agg_column_names(market)
    z = zipfile.ZipFile(zip_path)
    csv_name = [n for n in z.namelist() if n.endswith(".csv")][0]
    with z.open(csv_name) as fh:
        head = fh.readline()
    has_header = not head.lstrip()[:1].isdigit()
    F = {}
    S = {}
    n_trades = 0
    gaps = 0
    last_id = None
    read_opts = pcsv.ReadOptions(
        column_names=names,
        skip_rows=1 if has_header else 0,
        block_size=64 << 20,
        use_threads=True,
    )
    conv_opts = pcsv.ConvertOptions(
        column_types={
            "id": pa.int64(), "price": pa.float64(), "qty": pa.float64(),
            "ts": pa.int64(), "maker": pa.string(), "best_match": pa.string(),
        },
        include_columns=["id", "price", "qty", "ts", "maker"],
    )
    with z.open(csv_name) as fh:
        rd = pcsv.open_csv(fh, read_options=read_opts, convert_options=conv_opts)
        for b in rd:
            i = b["id"].to_numpy(zero_copy_only=False).astype(np.int64)
            p = b["price"].to_numpy(zero_copy_only=False).astype(np.float64)
            q = b["qty"].to_numpy(zero_copy_only=False).astype(np.float64)
            t = b["ts"].to_numpy(zero_copy_only=False).astype(np.int64)
            m = b["maker"].to_numpy(zero_copy_only=False).astype("U5")
            sell = np.char.lower(m) == "true"
            n_trades += len(i)
            if len(i) > 1:
                gaps += int((np.diff(i) != 1).sum())
            if last_id is not None and len(i) and i[0] != last_id + 1:
                gaps += 1
            if len(i):
                last_id = int(i[-1])
            mn = t // 60000
            bk = np.floor(p / 10.0 + 1e-9).astype(np.int64)
            key = mn * 100000 + bk
            u, iv = np.unique(key, return_inverse=True)
            by = np.bincount(iv, weights=np.where(sell, 0.0, q))
            sl = np.bincount(iv, weights=np.where(sell, q, 0.0))
            ct = np.bincount(iv)
            for a, x, y, w in zip(u.tolist(), by.tolist(), sl.tolist(), ct.tolist()):
                v = F.get(a)
                if v is None:
                    F[a] = [x, y, w]
                else:
                    v[0] += x; v[1] += y; v[2] += w
            tr = np.searchsorted(uc.TIER, p * q, "right")
            key2 = mn * 8 + tr * 2 + sell
            u, iv = np.unique(key2, return_inverse=True)
            vq = np.bincount(iv, weights=q)
            vn = np.bincount(iv)
            for a, x, y in zip(u.tolist(), vq.tolist(), vn.tolist()):
                s = S.get(a)
                if s is None:
                    S[a] = [x, y]
                else:
                    s[0] += x; s[1] += y
    a = np.fromiter(F, dtype=np.int64, count=len(F))
    V = np.array(list(F.values()), dtype=np.float64)
    fp = pd.DataFrame({
        "minute_ms": (a // 100000) * 60000,
        "bucket": ((a % 100000) * 10).astype(np.int32),
        "buy": V[:, 0],
        "sell": V[:, 1],
        "n": V[:, 2].astype(np.int32),
    }).sort_values(["minute_ms", "bucket"]).reset_index(drop=True)
    a2 = np.fromiter(S, dtype=np.int64, count=len(S))
    V2 = np.array(list(S.values()), dtype=np.float64)
    minute_idx = (a2 // 8) * 60000
    c = (a2 % 8).astype(np.int64)
    g = pd.DataFrame({"minute_ms": minute_idx, "c": c,
                      "q": V2[:, 0], "n": V2[:, 1]})
    all_cols = pd.MultiIndex.from_product([["q", "n"], range(8)])
    w = g.pivot(index="minute_ms", columns="c", values=["q", "n"])
    w = w.reindex(columns=all_cols, fill_value=0.0).fillna(0.0)
    w.columns = [f"{x}_{'sell' if k % 2 else 'buy'}_t{k // 2}"
                 for x, k in w.columns]
    sz = w.reset_index().sort_values("minute_ms").reset_index(drop=True)
    sz = sz[["minute_ms"] + uc.size_tier_columns()]
    # reference pivot writes n_* as float64 as well
    for col in uc.size_tier_columns():
        if col.startswith("n_"):
            sz[col] = sz[col].astype("float64")
    return fp, sz, {"n_trades": int(n_trades), "id_gaps": int(gaps),
                    "has_header": bool(has_header)}


def write_frames_by_day(fp: pd.DataFrame, sz: pd.DataFrame, out_dir: Path):
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for df, suffix in ((fp, "fp"), (sz, "sz")):
        if len(df) == 0:
            continue
        day = (df["minute_ms"].to_numpy() // 86400000)
        for dnum in np.unique(day):
            sub = df[day == dnum]
            dstr = pd.Timestamp(int(dnum) * 86400000, unit="ms").strftime("%Y-%m-%d")
            path = out_dir / f"{dstr}.{suffix}.parquet"
            tmp = out_dir / f".{dstr}.{suffix}.{os.getpid()}.tmp"
            sub.reset_index(drop=True).to_parquet(tmp, index=False)
            os.replace(tmp, path)
            written.append(dstr)
    return sorted(set(written))


def squad_days(y, m):
    d0 = date(y, m, 1)
    d1 = (date(y + 1, 1, 1) if m == 12 else date(y, m + 1, 1)) - timedelta(days=1)
    return [d0 + timedelta(i) for i in range((d1 - d0).days + 1)]


def expected_spot_days():
    d0, d1 = date(2017, 8, 17), date(2019, 12, 31)
    return [d0 + timedelta(i) for i in range((d1 - d0).days + 1)]


def build_spot_inputs():
    OUT.mkdir(parents=True, exist_ok=True)
    TMP.mkdir(parents=True, exist_ok=True)
    SPOT_FP.mkdir(parents=True, exist_ok=True)
    client = httpx.Client(timeout=180, follow_redirects=True)
    months = [f"{y}-{m:02d}" for y in range(2017, 2020) for m in range(1, 13)]
    months = [m for m in months if "2017-08" <= m <= "2019-12"]
    for tag in months:
        y, m = int(tag[:4]), int(tag[5:])
        days = [d for d in squad_days(y, m)
                if date(2017, 8, 17) <= d <= date(2019, 12, 31)]
        if all((SPOT_FP / f"{d}.fp.parquet").exists()
               and (SPOT_FP / f"{d}.sz.parquet").exists() for d in days):
            log(f"spot month {tag}: cached ({len(days)} days)")
            continue
        url = B_SPOT + f"BTCUSDT-aggTrades-{tag}.zip"
        zpath = TMP / f"spot-{tag}.zip"
        t0 = time.time()
        ok = fetch_file(url, zpath, client)
        if not ok:
            log(f"spot month {tag}: 404")
            continue
        td = time.time() - t0
        fp, sz, st = aggregate_zip_to_frames(zpath, market="spot")
        written = write_frames_by_day(fp, sz, SPOT_FP)
        os.remove(zpath)
        missing_days = [str(d) for d in days if str(d) not in set(written)]
        log(f"spot month {tag}: trades={st['n_trades']} gaps={st['id_gaps']} "
            f"rows_fp={len(fp)} rows_sz={len(sz)} days={len(written)} "
            f"missing_days={missing_days} dl={td:.0f}s total={time.time()-t0:.0f}s")
    return client


def build_hourly_spot():
    dates = expected_spot_days()
    log(f"hourly_spot: building {len(dates)} days {dates[0]}..{dates[-1]}")

    def recs():
        for d in dates:
            kp = SPOT_KL / f"{d}.parquet"
            klines = pd.read_parquet(kp) if kp.exists() else None
            fpp = SPOT_FP / f"{d}.fp.parquet"
            szp = SPOT_FP / f"{d}.sz.parquet"
            fp = pd.read_parquet(fpp) if fpp.exists() else None
            sz = pd.read_parquet(szp) if szp.exists() else None
            yield d, klines, fp, sz

    out = uc.build_hourly(dates, recs())
    HOURLY_SPOT.parent.mkdir(parents=True, exist_ok=True)
    tmp = HOURLY_SPOT.with_name(f".{HOURLY_SPOT.name}.{os.getpid()}.tmp.npz")
    np.savez(tmp, **out)
    os.replace(tmp, HOURLY_SPOT)
    log(f"hourly_spot saved: n={len(out['pc'])} nan_pc={int(np.isnan(out['pc']).sum())} "
        f"nan_o5={int(np.isnan(out['o5']).sum())} "
        f"nan_hi={int(np.isnan(out['hi']).sum())} "
        f"nan_lo={int(np.isnan(out['lo']).sum())}")
    return out, dates


def proof_a_perpetual_builder(client):
    day = "2024-01-02"
    existing_fp = pd.read_parquet(FRESH / f"{day}.fp.parquet")
    existing_sz = pd.read_parquet(FRESH / f"{day}.sz.parquet")
    url = B_PERP + f"daily/aggTrades/BTCUSDT/BTCUSDT-aggTrades-{day}.zip"
    zpath = TMP / f"perp-{day}.zip"
    t0 = time.time()
    if not fetch_file(url, zpath, client):
        raise RuntimeError(f"perpetual proof day missing at {url}")
    fp, sz, st = aggregate_zip_to_frames(zpath, market="perp")
    os.remove(zpath)
    res = {"day": day, "download_and_build_s": time.time() - t0,
           "stats": st}
    # exact frames equality on values/columns/dtypes
    for nm, mine, ref in (("fp", fp, existing_fp), ("sz", sz, existing_sz)):
        same_cols = list(mine.columns) == list(ref.columns)
        same_len = len(mine) == len(ref)
        max_diff = None
        exact = False
        if same_cols and same_len:
            diff = {}
            for c in mine.columns:
                if mine[c].dtype.kind in "iu" and ref[c].dtype.kind in "iu":
                    d = np.abs(mine[c].to_numpy(np.int64) - ref[c].to_numpy(np.int64))
                else:
                    d = np.abs(mine[c].to_numpy(float) - ref[c].to_numpy(float))
                diff[c] = float(np.nanmax(d)) if len(d) else 0.0
            max_diff = max(diff.values()) if diff else 0.0
            exact = bool(max_diff == 0.0)
        res[nm] = {"columns_equal": bool(same_cols), "rows_equal": bool(same_len),
                   "rows_mine": int(len(mine)), "rows_ref": int(len(ref)),
                   "max_abs_diff": max_diff, "exact_equal": exact,
                   "equal_1e-9": bool(same_cols and same_len and
                                       max_diff is not None and max_diff <= 1e-9),
                   "dtypes_equal": list(map(str, mine.dtypes)) ==
                   list(map(str, ref.dtypes))}
    log("proof_a_perpetual_builder:", json.dumps(res, default=float))
    return res


def proof_b_spot_volumes():
    days = expected_spot_days()
    rng = np.random.default_rng(uc.SEED)
    idx = sorted(rng.choice(len(days), size=30, replace=False).tolist())
    sample = [days[i] for i in idx]
    rows = []
    for d in sample:
        fp = pd.read_parquet(SPOT_FP / f"{d}.fp.parquet",
                             columns=["minute_ms", "buy", "sell"])
        ours = fp.groupby("minute_ms")[["buy", "sell"]].sum()
        ours["vol"] = ours["buy"] + ours["sell"]
        kl = pd.read_parquet(SPOT_KL / f"{d}.parquet")
        ot = kl["open_time"].astype("int64").to_numpy()
        minute = (ot // 60000) * 60000
        loc = pd.DataFrame({
            "minute": minute,
            "vol": kl["volume"].to_numpy(dtype=float),
            "buy": kl["taker_buy_volume"].to_numpy(dtype=float),
        }).groupby("minute")[["vol", "buy"]].sum()
        merged = ours.join(loc, how="outer", suffixes=("_o", "_l")).fillna(0.0)
        vol_diff = (merged["vol_o"] - merged["vol_l"]).abs()
        buy_diff = (merged["buy_o"] - merged["buy_l"]).abs()
        vol_scale = max(float(merged["vol_l"].sum()), 1.0)
        buy_scale = max(float(merged["buy_l"].sum()), 1.0)
        row = {
            "day": str(d),
            "minutes_ours": int(len(ours)),
            "minutes_local": int(len(loc)),
            "local_minutes_without_footprint": int(len(loc.index.difference(ours.index))),
            "local_zero_volume_minutes": int((loc["vol"] == 0).sum()),
            "total_vol_rel": float(abs(merged["vol_o"].sum() -
                                       merged["vol_l"].sum()) / vol_scale),
            "total_buy_rel": float(abs(merged["buy_o"].sum() -
                                       merged["buy_l"].sum()) / buy_scale),
            "max_minute_vol_abs": float(vol_diff.max()) if len(vol_diff) else 0.0,
            "max_minute_buy_abs": float(buy_diff.max()) if len(buy_diff) else 0.0,
            "all_minutes_equal_1e-6": bool(
                len(merged) > 0 and
                (vol_diff.fillna(1e9) <= 1e-6).all() and
                (buy_diff.fillna(1e9) <= 1e-6).all()),
            "all_minutes_equal_1e-9": bool(
                len(merged) > 0 and
                (vol_diff.fillna(1e9) <= 1e-9).all() and
                (buy_diff.fillna(1e9) <= 1e-9).all()),
        }
        rows.append(row)
    out = {
        "seed": uc.SEED, "n_days": len(rows), "days": rows,
        "n_pass_1e-6": int(sum(r["all_minutes_equal_1e-6"] for r in rows)),
        "n_pass_1e-9": int(sum(r["all_minutes_equal_1e-9"] for r in rows)),
        "max_total_vol_rel": float(max(r["total_vol_rel"] for r in rows)),
        "max_total_buy_rel": float(max(r["total_buy_rel"] for r in rows)),
        "max_minute_vol_abs": float(max(r["max_minute_vol_abs"] for r in rows)),
        "max_minute_buy_abs": float(max(r["max_minute_buy_abs"] for r in rows)),
    }
    log("proof_b_spot_volumes:", json.dumps(
        {k: v for k, v in out.items() if k != "days"}, default=float))
    return out


def proof_c_hourly_builder(stretch_days=14):
    z = np.load(RESEARCH / "hourly.npz")
    d0 = date(2020, 1, 1)
    dates = [d0 + timedelta(i) for i in range(stretch_days)]

    def recs():
        for d in dates:
            kp = next((p for p in (KLINES / f"{d}.parquet",
                                   KLINES_FALLBACK / f"{d}.parquet") if p.exists()), None)
            klines = pd.read_parquet(kp) if kp else None
            fp = pd.read_parquet(FRESH / f"{d}.fp.parquet")
            sz = pd.read_parquet(FRESH / f"{d}.sz.parquet")
            yield d, klines, fp, sz

    built = uc.build_hourly(dates, recs())
    h = stretch_days * 24
    keys = ("pc", "hi", "lo", "o5")
    out = {"days": [str(dates[0]), str(dates[-1])], "hours": h}
    ok_all = True
    for k in keys:
        a = np.asarray(built[k], dtype=float)
        b = np.asarray(z[k][:h], dtype=float)
        same = np.array_equal(np.isnan(a), np.isnan(b))
        dmax = float(np.nanmax(np.abs(a - b))) if np.isfinite(a - b).any() else 0.0
        ok = bool(same and dmax <= 1e-9)
        ok_all &= ok
        out[k] = {"nan_mask_equal": bool(same), "max_abs_diff": dmax, "ok": ok}
    for k in ("T", "ext"):
        a = np.asarray(built[k], dtype=float)
        b = np.asarray(z[k][:h], dtype=float)
        dmax = float(np.nanmax(np.abs(a - b))) if (a - b).size else 0.0
        ok = bool(dmax <= 1e-9 and np.array_equal(np.isnan(a), np.isnan(b)))
        ok_all &= ok
        out[k] = {"max_abs_diff": dmax, "ok": ok}
    nd = stretch_days
    for k in ("lev", "wk"):
        a = np.asarray(built[k], dtype=float)
        b = np.asarray(z[k][:nd], dtype=float)
        same = np.array_equal(np.isnan(a), np.isnan(b))
        dmax = float(np.nanmax(np.abs(a - b))) if np.isfinite(a - b).any() else 0.0
        ok = bool(same and dmax <= 1e-9)
        ok_all &= ok
        out[k] = {"nan_mask_equal": bool(same), "max_abs_diff": dmax, "ok": ok}
    out["ok"] = bool(ok_all)
    log("proof_c_hourly_builder:", json.dumps(out, default=float))
    return out


def list_outages():
    dates = expected_spot_days()
    start_min = int(pd.Timestamp(dates[0]).value // 1_000_000) // 60000
    end_min = int(pd.Timestamp(dates[-1]).value // 1_000_000) // 60000 + 1440
    nmin = end_min - start_min
    present_kl = np.zeros(nmin, dtype=bool)
    present_fp = np.zeros(nmin, dtype=bool)
    for d in dates:
        kl = pd.read_parquet(SPOT_KL / f"{d}.parquet", columns=["open_time"])
        m = (kl["open_time"].to_numpy(dtype=np.int64) // 60000) - start_min
        m = m[(m >= 0) & (m < nmin)]
        present_kl[m] = True
        fp = pd.read_parquet(SPOT_FP / f"{d}.fp.parquet", columns=["minute_ms"])
        m2 = (fp["minute_ms"].to_numpy(dtype=np.int64) // 60000) - start_min
        m2 = m2[(m2 >= 0) & (m2 < nmin)]
        present_fp[m2] = True
    first = int(np.flatnonzero(present_kl)[0])
    last = int(np.flatnonzero(present_kl)[-1])

    def runs(mask):
        out = []
        i = 0
        n = len(mask)
        while i < n:
            if mask[i]:
                j = i
                while j < n and mask[j]:
                    j += 1
                out.append((i, j))
                i = j
            else:
                i += 1
        return out

    def describe(mask, base_min):
        res = []
        for a, b in runs(mask):
            length = b - a
            if length > 60:
                s = pd.Timestamp((base_min + a) * 60000, unit="ms")
                e = pd.Timestamp((base_min + b) * 60000, unit="ms")
                res.append({
                    "start_utc": str(s), "end_utc_exclusive": str(e),
                    "missing_minutes": int(length),
                })
        return res

    missing_kl = ~present_kl
    missing_fp = ~present_fp
    missing_kl[:first] = False
    missing_fp[:first] = False
    outages_kl = describe(missing_kl, start_min)
    outages_fp = describe(missing_fp, start_min)
    # calibrate first known minute after listing (spot starts 2017-08-17 04:00)
    first_t = pd.Timestamp((start_min + first) * 60000, unit="ms")
    last_t = pd.Timestamp((start_min + last) * 60000, unit="ms")
    # include short gaps summary (>1 min and <=60 min)
    short_kl = [b - a for a, b in runs(missing_kl) if 1 < b - a <= 60]
    short_fp = [b - a for a, b in runs(missing_fp) if 1 < b - a <= 60]
    # footprint minutes with no kline or vice versa
    fp_not_kl = int((present_fp & ~present_kl).sum())
    kl_not_fp = int((present_kl & ~present_fp).sum())
    pre = int(first)  # missing minutes before first exchange minute from grid start
    out = {
        "grid_start_utc": str(pd.Timestamp(start_min * 60000, unit="ms")),
        "first_exchange_minute_utc": str(first_t),
        "last_exchange_minute_utc": str(last_t),
        "grid_minutes": int(nmin),
        "present_klines_minutes": int(present_kl.sum()),
        "present_footprint_minutes": int(present_fp.sum()),
        "pre_listing_missing_minutes": pre,
        "outages_over_1h_klines": outages_kl,
        "outages_over_1h_footprint": outages_fp,
        "short_gaps_2_60min_klines": {
            "count": len(short_kl),
            "max_minutes": max(short_kl) if short_kl else 0,
            "total_missing_minutes": int(sum(short_kl)),
        },
        "short_gaps_2_60min_footprint": {
            "count": len(short_fp),
            "max_minutes": max(short_fp) if short_fp else 0,
            "total_missing_minutes": int(sum(short_fp)),
        },
        "footprint_minutes_not_in_klines": fp_not_kl,
        "kline_minutes_not_in_footprint": kl_not_fp,
    }
    log("outages:", json.dumps({
        "first": out["first_exchange_minute_utc"],
        "last": out["last_exchange_minute_utc"],
        "outages_over_1h_klines": outages_kl,
        "outages_over_1h_footprint": outages_fp,
        "short_kl": out["short_gaps_2_60min_klines"],
        "fp_not_kl": fp_not_kl, "kl_not_fp": kl_not_fp,
    }, default=float))
    return out


def main():
    step = sys.argv[1] if len(sys.argv) > 1 else "all"
    OUT.mkdir(parents=True, exist_ok=True)
    set_low_priority()
    if step in ("all", "spot"):
        client = build_spot_inputs()
        client.close()
    if step in ("all", "hourly"):
        build_hourly_spot()
    if step in ("all", "proofs"):
        client = httpx.Client(timeout=180, follow_redirects=True)
        pa_res = proof_a_perpetual_builder(client)
        client.close()
        pb_res = proof_b_spot_volumes()
        pc_res = proof_c_hourly_builder()
        out_res = list_outages()
        proof = {"generated_utc": utc(), "proof_a": pa_res, "proof_b": pb_res,
                 "proof_c": pc_res, "outages": out_res}
        uc.atomic_write_json(OUT / "data_proofs.json", proof)
        log("data_proofs.json written")
    log("DATA BUILD DONE")


if __name__ == "__main__":
    main()
