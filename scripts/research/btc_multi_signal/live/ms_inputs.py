"""Extend the reference hourly arrays (data.py, dom.py) past the stored research files.

Read-only on recorded data, research files and the hourly-flow state. The only writes are
the download cache under the own state folder. A missing input stays NaN.
"""
from __future__ import annotations

import ast
import hashlib
import io
import json
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from ms_core import REFERENCE

T0 = 1_577_836_800_000  # 2020-01-01 00:00 UTC, index 0 of the hourly arrays
HOUR, DAY = 3_600_000, 86_400_000
VISION = "https://data.binance.vision/data/futures/um/daily/"
FAPI = "https://fapi.binance.com/fapi/v1/"
BANDS = (1, 2, 3, 5)
DOM_COLUMNS = [f"{s}{p}" for s in "ba" for p in (5, 4, 3, 2, 1)]
TRADE_COLUMNS = ["agg_trade_id", "timestamp", "price", "quantity", "is_buyer_maker"]
EXT_FIELDS = ["low20_buy", "low20_sell", "high20_buy", "high20_sell"]


def day_name(ms: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ms // 1000))


def _reference_va():
    source = (REFERENCE / "data.py").read_text(encoding="utf-8")
    node = next(n for n in ast.parse(source).body
                if isinstance(n, ast.FunctionDef) and n.name == "va")
    ns: dict = {"np": np}
    exec(compile(ast.Module([node], []), "data.py", "exec"), ns)
    return ns["va"]


value_area = _reference_va()


def day_levels(profile: pd.Series) -> np.ndarray:
    return np.array([*value_area(profile), profile.index.min(), profile.index.max() + 10], float)


def week_levels(day: pd.Timestamp, profiles: dict, previous: np.ndarray) -> np.ndarray:
    """data.py weekly value area: computed on Sundays, carried forward otherwise."""
    if day.weekday() != 6:
        return previous
    week = [profiles.get(day - pd.Timedelta(days=k)) for k in range(6, -1, -1)]
    if any(p is None for p in week):
        return np.full(3, np.nan)
    return np.array(value_area(pd.concat(week).groupby(level=0).sum()), float)


def aggregate_trades(frame: pd.DataFrame, day_start: int) -> dict:
    """Hourly size tiers, range extremes and the day price-by-volume from aggTrades."""
    a = frame.drop_duplicates("agg_trade_id").sort_values("agg_trade_id")
    a = a[(a.timestamp >= day_start) & (a.timestamp < day_start + DAY)]
    T, ext = np.full((24, 8), np.nan), np.full((24, 4), np.nan)
    ok = np.zeros(24, bool)
    if a.empty:
        return {"T": T, "ext": ext, "ok": ok, "profile": pd.Series(dtype=float)}
    price, quantity = a.price.to_numpy(float), a.quantity.to_numpy(float)
    ids, ts = a.agg_trade_id.to_numpy(np.int64), a.timestamp.to_numpy(np.int64)
    maker = a.is_buyer_maker.to_numpy(bool)
    hour = ((ts - day_start) // HOUR).astype(int)
    tier = np.searchsorted([1e4, 1e5, 1e6], price * quantity, side="right")
    sums = np.bincount(hour * 8 + maker * 4 + tier, quantity, minlength=192).reshape(24, 8)
    bucket = (np.floor(price / 10.0 + 1e-9) * 10).astype(np.int64)
    levels = pd.DataFrame({"h": hour, "b": bucket, "buy": np.where(maker, 0.0, quantity),
                           "sell": np.where(maker, quantity, 0.0)}).groupby(["h", "b"]).sum()
    last_ts = ts.max()
    for h in np.unique(hour):
        rows = np.flatnonzero(hour == h)
        first, last = rows[0], rows[-1]
        contiguous = ids[last] - ids[first] + 1 == len(rows)
        if first and ids[first] != ids[first - 1] + 1:
            contiguous = False
        end = day_start + (h + 1) * HOUR
        # the hour is over only if a later trade exists (or the file reaches midnight)
        complete = last_ts >= end or (h == 23 and last_ts >= end - 60_000)
        if not (contiguous and complete):
            continue
        ok[h] = True
        T[h] = sums[h]
        part = levels.loc[h]
        b = part.index.to_numpy()
        lo, hi = b.min(), b.max()
        w = (hi - lo) * .2
        low, high = b <= lo + w, b >= hi - w
        ext[h] = [part.buy[low].sum(), part.sell[low].sum(),
                  part.buy[high].sum(), part.sell[high].sum()]
    profile = levels.groupby(level="b").sum().sum(axis=1)
    return {"T": T, "ext": ext, "ok": ok, "profile": profile}


def dom_day(raw: pd.DataFrame, day_start: int) -> tuple[pd.DataFrame, dict]:
    """dom.py hourly means of one bookDepth day, plus frozen/inconsistent hour flags."""
    x = raw.copy()
    x["ts"] = pd.to_datetime(x.timestamp, utc=True).astype("datetime64[ms, UTC]").astype("int64")
    x["p"] = x.percentage.round(2)
    w = x[x.p.abs() >= 1].pivot_table(index="ts", columns="p", values="depth", aggfunc="last")
    w.columns = [f'{"b" if k < 0 else "a"}{int(abs(k))}' for k in w.columns]
    w = w.sort_index()
    w = w[~((w <= 0).any(axis=1) | w.isna().any(axis=1))]
    w = w.reindex(columns=DOM_COLUMNS).dropna()
    hour = ((w.index.to_numpy() - day_start) // HOUR).astype(int)
    keep = (hour >= 0) & (hour < 24)
    w, hour = w[keep], hour[keep]
    out = w.groupby(hour).mean().reindex(range(24))
    out["n"] = w.groupby(hour).size().reindex(range(24))
    flags: dict[int, str] = {}
    for h, part in w.groupby(hour):
        values = part.to_numpy()
        repeated = (values[1:] == values[:-1]).all(axis=1).mean() if len(values) > 1 else 0
        monotone = all((np.diff(part[[f"{s}{p}" for p in (1, 2, 3, 4, 5)]].to_numpy(), axis=1)
                        >= 0).all() for s in "ba")
        if repeated > 0.5:
            flags[int(h)] = "frozen"
        elif not monotone:
            flags[int(h)] = "inconsistent"
        elif len(values) < 60:
            flags[int(h)] = "sparse"
    return out, flags


def positioning_at(metrics: pd.DataFrame, H: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """data.py rule: last sample at or before H-10min, missing if older than 1 h."""
    ts = metrics.ts.to_numpy(np.int64)
    values = metrics[["oi", "top", "glob"]].where(lambda v: v > 0).to_numpy(float)
    j = np.searchsorted(ts, H - 600_000, "right") - 1
    at = np.maximum(j, 0)
    M = values[at].copy()
    stale = (j < 0) | (H - ts[at] > HOUR)
    M[stale] = np.nan
    return M, np.where(j >= 0, ts[at], -1)


def funding_hours(rows: list, start_ms: int, hours: int) -> np.ndarray:
    """Funding in bps at the settlement hour; an absent expected settlement is NaN."""
    F = np.where((start_ms + np.arange(hours) * HOUR) % (8 * HOUR) == 0, np.nan, 0.0)
    for ts, rate in rows:
        k = round((ts - T0) / (8 * HOUR)) * 8 * HOUR + T0 - start_ms
        if 0 <= k < hours * HOUR:
            F[k // HOUR] = float(rate) * 1e4
    return F


@dataclass
class Sources:
    results: Path = Path("D:/RTB-Flow/results/multi_signal")
    research: Path = Path("D:/RTB-Flow/results/research_data/btcusdt")
    data_root: Path = Path("D:/RTB-Flow")
    hourly_flow: Path = Path("D:/RTB-Flow/results/hourly_flow/live")
    state: Path = Path("D:/RTB-Flow/results/multi_signal/live")
    mode: str = "archive"  # "live": only what the running services record (parity study)
    rebuilt_rows: dict = field(default_factory=dict)  # parity: hour ms -> hourly-flow row
    notes: list = field(default_factory=list)
    _client: object = None

    def get(self, url: str, params: dict | None = None):
        """GET with retries; None for 404 or an unreachable endpoint (recorded)."""
        import httpx

        if self._client is None:
            self._client = httpx.Client(timeout=30)
        error = None
        for attempt in range(3):
            try:
                reply = self._client.get(url, params=params)
                if reply.status_code == 404:
                    return None
                reply.raise_for_status()
                return reply
            except httpx.HTTPError as exc:
                error = exc
                time.sleep(attempt + 1)
        self.notes.append(f"download failed: {url.rsplit('/', 1)[-1]}: {type(error).__name__}")
        return None


def vision_csv(src: Sources, kind: str, day: str) -> pd.DataFrame | None:
    """Checksum-verified Binance Vision daily file, cached in the own state folder."""
    name = f"BTCUSDT-{kind}-{day}.zip"
    path = src.state / "cache" / "vision" / kind / name
    if not path.is_file():
        url = f"{VISION}{kind}/BTCUSDT/{name}"
        reply = src.get(url)
        check = reply and src.get(url + ".CHECKSUM")
        if not check:
            return None
        if hashlib.sha256(reply.content).hexdigest() != check.text.split()[0]:
            src.notes.append(f"checksum mismatch: {name}")
            return None
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_bytes(reply.content)
        temporary.replace(path)
    with zipfile.ZipFile(io.BytesIO(path.read_bytes())) as archive:
        return pd.read_csv(io.BytesIO(archive.read(archive.namelist()[0])))


def hourly_flow_rows(src: Sources, start: int, end: int) -> dict[int, dict]:
    rows: dict[int, dict] = {}
    for day in range(start - start % DAY, end, DAY):
        path = src.hourly_flow / "hours" / f"{day_name(day)}.parquet"
        if path.is_file():
            for row in pd.read_parquet(path).to_dict("records"):
                if row["closed"] and start <= row["ts"] < end:
                    rows[int(row["ts"])] = row
    return rows


def _tape(src: Sources, day: str) -> pd.DataFrame | None:
    frames = []
    for path in sorted((src.data_root / "data/btcusdt/aggTrades_tape" / day).glob("seg-*.parquet")):
        try:
            frames.append(pd.read_parquet(path, columns=TRADE_COLUMNS))
        except (OSError, ValueError):  # segment being rotated: the id-gap check sees it
            src.notes.append(f"unreadable tape segment {path.name}")
    return pd.concat(frames, ignore_index=True) if frames else None


def _daily_trades(src: Sources, day: str, finished: bool):
    local = src.data_root / "data/btcusdt/aggTrades" / f"{day}.parquet"

    def from_local():
        return pd.read_parquet(local, columns=TRADE_COLUMNS) if local.is_file() else None

    def from_vision():
        frame = vision_csv(src, "aggTrades", day) if finished else None
        return None if frame is None else frame.rename(columns={"transact_time": "timestamp"})

    order = [("local_aggTrades", from_local), ("vision_aggTrades", from_vision),
             ("tape", lambda: _tape(src, day))]
    if src.mode == "live" or not finished:
        order = [order[2], order[0]]
    for source, loader in order:
        frame = loader()
        if frame is not None and len(frame):
            yield source, frame


def day_trades(src: Sources, day_start: int, finished: bool) -> dict:
    """Best trade source of a day, hour by hour; finished complete days are cached."""
    day = day_name(day_start)
    cache = src.state / "cache" / f"trades-{src.mode}" / f"{day}.npz"
    if finished and cache.is_file():
        with np.load(cache) as z:
            return {"T": z["T"], "ext": z["ext"], "ok": z["ok"], "source": z["source"],
                    "profile": pd.Series(z["volume"], index=z["bucket"])}
    out = {"T": np.full((24, 8), np.nan), "ext": np.full((24, 4), np.nan),
           "ok": np.zeros(24, bool), "source": np.full(24, "none", dtype="<U20"),
           "profile": pd.Series(dtype=float)}
    best = -1
    for source, frame in _daily_trades(src, day, finished):
        got = aggregate_trades(frame, day_start)
        fill = got["ok"] & ~out["ok"]
        out["T"][fill], out["ext"][fill] = got["T"][fill], got["ext"][fill]
        out["source"][fill] = source
        out["ok"] |= fill
        if got["ok"].sum() > best:
            best, out["profile"] = got["ok"].sum(), got["profile"]
        if out["ok"].all():
            break
    if finished and out["ok"].all():
        cache.parent.mkdir(parents=True, exist_ok=True)
        temporary = cache.with_name(cache.stem + ".tmp.npz")
        np.savez(temporary, T=out["T"], ext=out["ext"], ok=out["ok"], source=out["source"],
                 bucket=out["profile"].index.to_numpy(np.int64), volume=out["profile"].to_numpy())
        temporary.replace(cache)
    return out


def day_klines(src: Sources, day_start: int, now_ms: int) -> tuple[np.ndarray, str]:
    """(1440, 4) open/high/low/close, NaN where a closed minute is not available."""
    day = day_name(day_start)
    out = np.full((1440, 4), np.nan)

    def place(frame) -> None:
        k = ((frame.open_time.astype("int64") - day_start) // 60_000).to_numpy()
        keep = (k >= 0) & (k < 1440)
        out[k[keep]] = frame[["open", "high", "low", "close"]].astype(float).to_numpy()[keep]

    wanted = min(1440, max(0, (now_ms - day_start) // 60_000))
    cache = src.state / "cache" / "klines" / f"{day}.parquet"
    for source, path in (("local_klines", src.research / "klines_1m" / f"{day}.parquet"),
                         ("local_klines", src.data_root / "data/btcusdt/klines_1m" / f"{day}.parquet"),
                         ("rest_cache", cache)):
        if path.is_file():
            frame = pd.read_parquet(path)
            if "open_time" not in frame:
                frame = frame.rename(columns={frame.columns[0]: "open_time"})
            place(frame)
            if np.isfinite(out[:wanted]).all():
                return out, source
    rows, cursor = [], day_start
    while cursor < day_start + wanted * 60_000:
        reply = src.get(FAPI + "klines", {"symbol": "BTCUSDT", "interval": "1m", "limit": 1500,
                                          "startTime": cursor,
                                          "endTime": day_start + wanted * 60_000 - 1})
        batch = reply.json() if reply is not None else []
        if not batch:
            break
        rows += batch
        cursor = batch[-1][0] + 60_000
    if rows:
        frame = pd.DataFrame([r[:5] for r in rows],
                             columns=["open_time", "open", "high", "low", "close"]).astype(float)
        place(frame)
        if wanted == 1440 and len(rows) == 1440:
            cache.parent.mkdir(parents=True, exist_ok=True)
            frame.to_parquet(cache.with_suffix(".tmp"))
            cache.with_suffix(".tmp").replace(cache)
    return out, "rest_klines"


def funding_rows(src: Sources, now_ms: int) -> list:
    payload = json.loads((src.research.parent / "btcusdt" / "funding_rates_2020_2026.json")
                         .read_text(encoding="utf-8"))
    rows = [(int(ts), float(rate)) for ts, rate in payload["rows"]]
    cursor = rows[-1][0] + 1
    while cursor < now_ms:
        reply = src.get(FAPI + "fundingRate",
                        {"symbol": "BTCUSDT", "startTime": cursor, "limit": 1000})
        batch = reply.json() if reply is not None else []
        if not batch:
            break
        rows += [(int(r["fundingTime"]), float(r["fundingRate"])) for r in batch]
        cursor = int(batch[-1]["fundingTime"]) + 1
    return rows


def positioning_series(src: Sources, cut_ms: int) -> pd.DataFrame:
    """Research 5m metrics, continued by the hourly-flow positioning files."""
    research = pd.read_parquet(src.research / "futures_metrics_5m.parquet", columns=[
        "ts", "sum_open_interest", "sum_toptrader_long_short_ratio", "count_long_short_ratio"])
    research.columns = ["ts", "oi", "top", "glob"]
    if src.mode == "live":
        research = research[research.ts < cut_ms]
    service = None
    for name, column, short in (("openInterestHist", "sum_open_interest", "oi"),
                                ("topLongShortPositionRatio", "long_short_ratio", "top"),
                                ("globalLongShortAccountRatio", "long_short_ratio", "glob")):
        path = src.hourly_flow / "positioning" / f"{name}.parquet"
        if path.is_file():
            part = pd.read_parquet(path, columns=["exchange_ts_ms", column])
            part.columns = ["ts", short]
        else:
            part = pd.DataFrame({"ts": pd.Series(dtype="int64"), short: pd.Series(dtype=float)})
        service = part if service is None else service.merge(part, on="ts", how="outer")
    service = service[service.ts > (research.ts.max() if len(research) else 0)]
    return pd.concat([research, service], ignore_index=True).sort_values("ts")


def load_base(src: Sources) -> tuple[dict, pd.DataFrame]:
    with np.load(src.results / "hourly.npz") as handle:
        z = {k: handle[k] for k in handle.files}
    return z, pd.read_parquet(src.results / "dom_hourly.parquet")


def assemble(src: Sources, end: int, now_ms: int, *, cut: int | None = None):
    """Hourly arrays for indices [0, end): stored research before `cut`, rebuilt after it."""
    base, base_dom = load_base(src)
    cut = min(len(base["pc"]) if cut is None else cut, end)
    if cut < end and cut % 24:
        raise ValueError("the rebuild cut must be a UTC midnight")
    days, known = -(-end // 24), -(-cut // 24)
    size = end - cut
    z = {k: base[k][:cut].copy() for k in ("pc", "hi", "lo", "T", "ext", "F", "M", "o5")}
    lev = np.full((days, 5), np.nan)
    wk = np.full((days, 3), np.nan)
    lev[:known], wk[:known] = base["lev"][:known], base["wk"][:known]
    dom = base_dom.reindex(range(end)).astype(float)
    dom.iloc[cut:] = np.nan
    q = {name: np.ones(end, bool) for name in ("trades_ok", "klines_ok")}
    q.update(trades_source=np.full(end, "research", dtype="<U20"),
             depth_source=np.full(end, "research", dtype="<U20"),
             depth_status=np.full(end, "research", dtype="<U20"), flags={},
             positioning_ts=np.full(end, -1, dtype=np.int64))
    if size > 0:
        _extend(src, z, lev, wk, dom, q, cut, end, now_ms)
    z.update(lev=lev, wk=wk)
    q["depth_ok"] = (dom[[f"{s}{p}" for s in "ba" for p in BANDS]] > 0).all(axis=1).to_numpy()
    q["depth_source"][~q["depth_ok"]] = "none"
    return z, dom, q


def _extend(src, z, lev, wk, dom, q, cut: int, end: int, now_ms: int) -> None:
    size, days = end - cut, len(lev)
    start_ms, end_ms = T0 + cut * HOUR, T0 + end * HOUR
    add = {k: np.full((size, *z[k].shape[1:]), np.nan) for k in ("pc", "hi", "lo", "T", "ext", "o5")}
    state_rows = hourly_flow_rows(src, start_ms, end_ms)
    flow = {**src.rebuilt_rows, **state_rows}

    profiles: dict = {}
    for d in range(max(0, cut // 24 - 6), cut // 24):  # research days a later week needs
        day = pd.Timestamp("2020-01-01") + pd.Timedelta(days=d)
        path = src.research / "footprint_1m" / f"{day.date()}.fp.parquet"
        if path.is_file():
            profiles[day] = pd.read_parquet(path).groupby("bucket")[["buy", "sell"]].sum().sum(axis=1)

    for d in range(cut // 24, days):
        day_start = T0 + d * DAY
        day = pd.Timestamp("2020-01-01") + pd.Timedelta(days=d)
        first = d * 24 - cut
        hours = min(24, end - d * 24)
        here = slice(first, first + hours)
        finished = day_start + DAY <= end_ms

        trades = day_trades(src, day_start, finished)
        add["T"][here], add["ext"][here] = trades["T"][:hours], trades["ext"][:hours]
        ok = trades["ok"][:hours].copy()
        source = trades["source"][:hours].copy()
        for h in range(hours):
            row = flow.get(day_start + h * HOUR)
            # hourly-flow state: preferred while the day is open, fallback afterwards
            if row and row["trades_complete"] and (not ok[h] or not finished or src.mode == "live"):
                add["T"][first + h] = [row[f"{s}_t{t}"] for s in ("buy", "sell") for t in range(4)]
                add["ext"][first + h] = [row[f] for f in EXT_FIELDS]
                ok[h] = True
                source[h] = "hourly_flow" if day_start + h * HOUR in state_rows else "l2_rebuilt"
        q["trades_ok"][cut + first:cut + first + hours] = ok
        q["trades_source"][cut + first:cut + first + hours] = source

        if finished and trades["ok"].all() and len(trades["profile"]):
            profiles[day] = trades["profile"]
            lev[d] = day_levels(trades["profile"])
        wk[d] = week_levels(day, profiles, wk[d - 1])

        k, _ = day_klines(src, day_start, min(now_ms, end_ms))
        k = k[:hours * 60].reshape(hours, 60, 4)
        complete = np.isfinite(k).all(axis=(1, 2))
        q["klines_ok"][cut + first:cut + first + hours] = complete
        for h in np.flatnonzero(np.isfinite(k[:, :, 3]).any(axis=1)):
            add["hi"][first + h] = np.nanmax(k[h, :, 1])
            add["lo"][first + h] = np.nanmin(k[h, :, 2])
        minutes = pd.DataFrame(k.reshape(-1, 4))
        add["pc"][here] = minutes[3].ffill().to_numpy()[59::60]
        add["o5"][here] = minutes[0].bfill().ffill().to_numpy()[5::60]
        _depth_day(src, dom, q, flow, state_rows, day_start, d * 24, hours, finished)

    for k in add:
        z[k] = np.concatenate([z[k], add[k]])
    z["pc"] = pd.Series(z["pc"]).ffill().to_numpy()
    z["o5"] = pd.Series(z["o5"]).ffill().to_numpy()
    z["F"] = np.concatenate([z["F"], funding_hours(funding_rows(src, now_ms), start_ms, size)])
    H = T0 + np.arange(cut + 1, end + 1) * HOUR
    M, used = positioning_at(positioning_series(src, start_ms), H)
    z["M"] = np.concatenate([z["M"], M])
    q["positioning_ts"][cut:] = used


def _depth_day(src, dom, q, flow, state_rows, day_start, offset, hours, finished) -> None:
    archive = None
    if finished and src.mode == "archive":
        raw = vision_csv(src, "bookDepth", day_name(day_start))
        if raw is not None:
            archive = dom_day(raw, day_start)
    columns = list(dom.columns)
    for h in range(hours):
        i, ts = offset + h, day_start + h * HOUR
        q["depth_source"][i], q["depth_status"][i] = "none", "missing"
        if archive is not None and np.isfinite(archive[0].at[h, "b1"]):
            dom.iloc[i] = archive[0].loc[h].reindex(columns).to_numpy(float)
            q["depth_source"][i] = "vision_bookDepth"
            q["depth_status"][i] = archive[1].get(h, "ok")
            if h in archive[1]:
                q["flags"][i] = archive[1][h]
            continue
        row, source = flow.get(ts), "hourly_flow" if ts in state_rows else "l2_rebuilt"
        if not row:
            continue
        q["depth_status"][i] = row["depth_status"]
        values = {f"{s}{p}": row[f"depth_{p}_{side}"]
                  for s, side in (("b", "bid"), ("a", "ask")) for p in BANDS}
        if not all(v is not None and np.isfinite(v) and v > 0 for v in values.values()):
            continue
        dom.iloc[i] = [values.get(c, np.nan) for c in columns]
        q["depth_source"][i] = source
        if row["depth_status"] != "ok":
            q["flags"][i] = row["depth_status"]
