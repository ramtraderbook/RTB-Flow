"""Pure primitives for the V9 unseen-BTC study (spot 2017-2019, exams 2018-2019).

No LightGBM or scikit-learn imports: importable from the Nautilus test venv.
Reuses (without modifying) the V5/V6/V7/V8 modules in ../{stress,drought,improve,response}.
Formulas match scripts/research/btc_multi_signal/unseen/DECISIONS.md.
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import warnings
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve().parent
for _p in (
    str(_HERE),
    str(_HERE.parent / "stress"),
    str(_HERE.parent / "drought"),
    str(_HERE.parent / "improve"),
    str(_HERE.parent / "response"),
):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import improve_core as ic  # noqa: E402
import evaluate as ev  # noqa: E402
import drought_core as dc  # noqa: E402

AN = 2190.0
COST = 6.5
HORIZONS = (8, 24, 72)
TIER = np.array([1e4, 1e5, 1e6])  # USD notional thresholds, reference builder
F2_COLUMNS = tuple(ic.F2_COLUMNS)
SEED = 20261225
M2_DRAWS = 5000
M2_MIN_DECISIONS = 180  # 30 days on the 4 h grid
F2_DRAWS = 200
F2_MIN_DAYS = 30


class OrderViolation(RuntimeError):
    """Exam 2 requested before a complete, timestamped exam1.json exists."""


class IncompleteShiftsError(RuntimeError):
    """p-value requested before all declared fakes complete."""


class EarlyPValueError(RuntimeError):
    """Attempt to log a p-value before all fakes finish."""


# ------------------------------------------------------------------ CSV parsing
def agg_column_names(market: str = "spot") -> list[str]:
    if market == "spot":
        return [
            "id", "price", "qty", "first_trade_id", "last_trade_id",
            "ts", "maker", "best_match",
        ]
    if market == "perp":
        return ["id", "price", "qty", "first_trade_id", "last_trade_id",
                "ts", "maker"]
    raise ValueError(f"unknown market: {market}")


def parse_agg_csv_bytes(data: bytes, market: str = "spot") -> pd.DataFrame:
    """Parse small aggTrades CSV bytes with the positional spot/perp schema.

    Spot has the extra is_best_match column; it is parsed and ignored. Returns
    columns id, price, qty, ts, maker (bool, is_buyer_maker).
    """
    names = agg_column_names(market)
    text = data.decode("utf-8-sig")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return pd.DataFrame(columns=["id", "price", "qty", "ts", "maker"])
    first = lines[0].lstrip()
    has_header = not first[:1].isdigit()
    data_lines = lines[1:] if has_header else lines
    if data_lines:
        ncol = len(data_lines[0].split(","))
        if ncol != len(names):
            raise ValueError(
                f"{market} aggTrade CSV has {ncol} columns, expected {len(names)}")
    df = pd.read_csv(
        io.StringIO("\n".join(lines)),
        header=None,
        names=names,
        skiprows=1 if has_header else 0,
        dtype={"maker": str, "best_match": str} if market == "spot"
        else {"maker": str},
    )
    maker = df["maker"].astype(str).str.lower().str.strip() == "true"
    out = pd.DataFrame({
        "id": df["id"].astype("int64"),
        "price": df["price"].astype("float64"),
        "qty": df["qty"].astype("float64"),
        "ts": df["ts"].astype("int64"),
        "maker": maker.astype(bool),
    })
    return out


# ------------------------------------------------------ minute/bucket/size aggregation
def size_tier_columns() -> list[str]:
    cols = [f"q_{'sell' if k % 2 else 'buy'}_t{k // 2}" for k in range(8)]
    cols += [f"n_{'sell' if k % 2 else 'buy'}_t{k // 2}" for k in range(8)]
    return cols


def aggregate_minute_bucket(ts, price, qty, maker) -> pd.DataFrame:
    """Aggregate trades to 1-minute $10 buckets: buy/sell qty and count."""
    ts = np.asarray(ts, dtype=np.int64)
    price = np.asarray(price, dtype=np.float64)
    qty = np.asarray(qty, dtype=np.float64)
    sell = np.asarray(maker, dtype=bool)
    if len(ts) == 0:
        return pd.DataFrame({
            "minute_ms": pd.Series(dtype="int64"),
            "bucket": pd.Series(dtype="int32"),
            "buy": pd.Series(dtype="float64"),
            "sell": pd.Series(dtype="float64"),
            "n": pd.Series(dtype="int32"),
        })
    mn = ts // 60000
    bk = np.floor(price / 10.0 + 1e-9).astype(np.int64)
    k = mn * 100000 + bk
    u, iv = np.unique(k, return_inverse=True)
    buy = np.bincount(iv, weights=np.where(sell, 0.0, qty))
    sl = np.bincount(iv, weights=np.where(sell, qty, 0.0))
    ct = np.bincount(iv).astype(np.int32)
    out = pd.DataFrame({
        "minute_ms": (u // 100000) * 60000,
        "bucket": ((u % 100000) * 10).astype(np.int32),
        "buy": buy.astype(np.float64),
        "sell": sl.astype(np.float64),
        "n": ct,
    })
    return out.sort_values(["minute_ms", "bucket"]).reset_index(drop=True)


def aggregate_size_tiers(ts, price, qty, maker) -> pd.DataFrame:
    """Aggregate trades by minute and USD-size tier (buy/sell qty and count)."""
    ts = np.asarray(ts, dtype=np.int64)
    price = np.asarray(price, dtype=np.float64)
    qty = np.asarray(qty, dtype=np.float64)
    sell = np.asarray(maker, dtype=bool)
    cols = size_tier_columns()
    if len(ts) == 0:
        d = {"minute_ms": pd.Series(dtype="int64")}
        for c in cols:
            d[c] = pd.Series(dtype="float64" if c.startswith("q_") else "int64")
        return pd.DataFrame(d)
    mn = ts // 60000
    tr = np.searchsorted(TIER, price * qty, "right")
    k = mn * 8 + tr * 2 + sell
    u, iv = np.unique(k, return_inverse=True)
    qv = np.bincount(iv, weights=qty)
    nv = np.bincount(iv).astype(np.int64)
    minutes = np.unique(mn)
    out = pd.DataFrame({"minute_ms": minutes * 60000})
    minute_of = (u // 8).astype(np.int64)
    c_of = (u % 8).astype(np.int64)
    for c in range(8):
        qcol = f"q_{'sell' if c % 2 else 'buy'}_t{c // 2}"
        ncol = f"n_{'sell' if c % 2 else 'buy'}_t{c // 2}"
        qmap = dict(zip(minute_of[c_of == c].tolist(), qv[c_of == c].tolist()))
        nmap = dict(zip(minute_of[c_of == c].tolist(), nv[c_of == c].tolist()))
        out[qcol] = [float(qmap.get(m, 0.0)) for m in minutes]
        out[ncol] = [int(nmap.get(m, 0)) for m in minutes]
    out = out[["minute_ms"] + cols]
    return out.sort_values("minute_ms").reset_index(drop=True)


# ------------------------------------------------------------------ hourly builder
def value_area(v: pd.Series):
    """Frozen data.py value area: (VAL, VAH, VPOC)."""
    if v is None or len(v) == 0:
        return [np.nan, np.nan, np.nan]
    i = v.index.min()
    n = (v.index.max() - i) // 10 + 1
    a = np.zeros(n, dtype=float)
    np.add.at(a, (v.index.to_numpy() - i) // 10, v.to_numpy(dtype=float))
    p = int(a.argmax())
    x = y = p
    s = a[p]
    g = 0.7 * a.sum()
    while s < g:
        u = a[y + 1] if y + 1 < len(a) else -1.0
        d = a[x - 1] if x > 0 else -1.0
        if u >= d:
            y += 1
            s += u
        if d >= u:
            x -= 1
            s += d
    return [float(i + x * 10), float(i + y * 10 + 10), float(i + p * 10 + 5)]


def _clean_date(x):
    return pd.Timestamp(x).date()


def build_hourly(dates, day_records, F_hours=None, M_hours=None):
    """Build hourly arrays from daily klines and footprint frames, exactly like data.py.

    dates: sequence of datetime.date (or strings) for consecutive UTC days.
    day_records: mapping date -> (klines_df, fp_df, sz_df) or an iterable yielding
      (date, klines_df, fp_df, sz_df) in the same date order. Missing frames may be None.
    Returns dict with keys pc,hi,lo,T,ext,lev,wk,F,M,o5.
    """
    dates = [pd.Timestamp(d).date() for d in dates]
    nd = len(dates)
    if nd == 0:
        raise ValueError("dates must be non-empty")
    t0 = int(pd.Timestamp(dates[0]).value // 1_000_000)
    N = nd * 1440
    n_hours = nd * 24
    o, h, l, c = (np.full(N, np.nan, dtype=np.float64) for _ in range(4))
    T = np.zeros((n_hours, 8), dtype=np.float64)
    ext = np.zeros((n_hours, 4), dtype=np.float64)
    lev = np.full((nd, 5), np.nan, dtype=np.float64)
    wk = np.full((nd, 3), np.nan, dtype=np.float64)
    prof = []

    mapping = isinstance(day_records, dict)
    if mapping:
        rec_map = {_clean_date(k): v for k, v in day_records.items()}
        rec_iter = None
    else:
        rec_map = None
        rec_iter = iter(day_records)

    q_cols = [f"q_{s}_t{z}" for s in ("buy", "sell") for z in range(4)]
    for i, d in enumerate(dates):
        if mapping:
            rec = rec_map.get(d, (None, None, None))
        else:
            try:
                got = next(rec_iter)
            except StopIteration:
                got = None
            if got is None:
                rec = (None, None, None)
            else:
                rd, klines, fp, sz = got
                if _clean_date(rd) != d:
                    raise ValueError(f"day record order mismatch: {rd} != {d}")
                rec = (klines, fp, sz)
        klines, fp, sz = rec
        if klines is not None and len(klines) > 0:
            tc = "open_time" if "open_time" in klines.columns else klines.columns[0]
            ot = klines[tc]
            if not np.issubdtype(ot.dtype, np.integer):
                ot = pd.to_datetime(ot, utc=True).astype("datetime64[ms]").astype("int64")
            k = ((ot.astype("int64").to_numpy() - t0) // 60000)
            valid = (k >= 0) & (k < N)
            for arr, col in ((o, "open"), (h, "high"), (l, "low"), (c, "close")):
                kv = k[valid]
                arr[kv] = klines[col].astype(float).to_numpy()[valid]
        if sz is not None and len(sz) > 0:
            k = ((sz["minute_ms"].astype("int64").to_numpy() - t0) // 3600000)
            valid = (k >= 0) & (k < n_hours)
            kv = k[valid]
            for j, q in enumerate(q_cols):
                T[:, j] += np.bincount(
                    kv, weights=sz[q].astype(float).to_numpy()[valid],
                    minlength=n_hours)
        v = None
        if fp is not None and len(fp) > 0:
            v = fp.groupby("bucket")[["buy", "sell"]].sum().sum(axis=1)
            va = value_area(v)
            lev[i] = va + [float(v.index.min()), float(v.index.max() + 10)]
            prof.append(v)
            if d.weekday() == 6 and i >= 6:
                allv = pd.concat(prof[-7:]).groupby(level=0).sum()
                wk[i] = value_area(allv)
            prof = prof[-7:]
            hr = ((fp["minute_ms"].astype("int64").to_numpy() - t0) // 3600000)
            g = fp.groupby(hr).bucket
            lo = g.transform("min")
            hi = g.transform("max")
            w = (hi - lo) * 0.2
            A = fp.bucket <= lo + w
            B = fp.bucket >= hi - w
            for j, (m, q) in enumerate((
                (A, "buy"), (A, "sell"), (B, "buy"), (B, "sell")
            )):
                mm = m.to_numpy()
                ext[:, j] += np.bincount(
                    hr[mm], weights=fp[q].to_numpy(dtype=float)[mm],
                    minlength=n_hours)
        else:
            prof.append(pd.Series(dtype=float))
            prof = prof[-7:]
    C = pd.Series(c).ffill().to_numpy()
    oo = pd.Series(o).bfill().ffill().to_numpy()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        pc = C[59::60]
        hi = np.nanmax(h.reshape(-1, 60), axis=1)
        lo = np.nanmin(l.reshape(-1, 60), axis=1)
    o5 = oo[5::60]
    F = np.zeros(n_hours, dtype=np.float64) if F_hours is None \
        else np.asarray(F_hours, dtype=np.float64)
    M = np.full((n_hours, 3), np.nan, dtype=np.float64) if M_hours is None \
        else np.asarray(M_hours, dtype=np.float64)
    wk_ff = pd.DataFrame(wk).ffill().to_numpy()
    return {
        "pc": pc, "hi": hi, "lo": lo, "T": T, "ext": ext,
        "lev": lev, "wk": wk_ff, "F": F, "M": M, "o5": o5,
    }


# ------------------------------------------------------------------ features/targets
def _zscore(x, W=1440, min_periods=1000):
    m = x.rolling(W, min_periods=min_periods).mean()
    d = x.rolling(W, min_periods=min_periods).std()
    with np.errstate(divide="ignore", invalid="ignore"):
        return ((x - m) / d).clip(-4, 4)


def build_flow_features(t, pc, hi, lo, T, ext, lev, wk):
    """The frozen 88-column flow feature set A, on this series' own inputs."""
    t = pd.DatetimeIndex(t)
    n = len(t)
    s = lambda a: pd.Series(a, index=t)
    with np.errstate(divide="ignore", invalid="ignore"):
        lp = np.log(s(pc))
        r1 = lp.diff()
        vol = r1.rolling(720, min_periods=600).std()
    W = 1440
    Z = _zscore
    B = [s(T[:, j]) for j in range(4)]
    K = [s(T[:, 4 + j]) for j in range(4)]
    e = [s(ext[:, j]) for j in range(4)]
    hi_s, lo_s = s(hi), s(lo)

    def rat(a, b, w):
        aa, bb = a.rolling(w).sum(), b.rolling(w).sum()
        return (aa - bb) / (aa + bb + 1e-9)

    tb, ts = sum(B), sum(K)
    v = tb + ts
    F = {}
    for w in (1, 4, 12, 24, 72, 168):
        F[f"ret{w}"] = Z(lp.diff(w))
        F[f"d_all{w}"] = Z(rat(tb, ts, w))
        L = rat(B[2] + B[3], K[2] + K[3], w)
        S = rat(B[0], K[0], w)
        F[f"d_big{w}"] = Z(L)
        F[f"d_1m{w}"] = Z(rat(B[3], K[3], w))
        F[f"d_small{w}"] = Z(S)
        F[f"d_big_small{w}"] = Z(L - S)
        x, y = F[f"d_all{w}"], F[f"ret{w}"]
        b = (x.rolling(W).cov(y) / x.rolling(W).var()).shift(1)
        F[f"absorb{w}"] = y - b * x
        F[f"agg_lo{w}"] = Z(rat(e[0], e[1], w))
        F[f"agg_hi{w}"] = Z(rat(e[2], e[3], w))
        V = v.rolling(w).sum()
        F[f"vol{w}"] = Z(np.log(V + 1))
        F[f"share_big{w}"] = Z(
            (B[2] + B[3] + K[2] + K[3]).rolling(w).sum() / (V + 1e-9))
        if w > 1:
            H = hi_s.rolling(w).max()
            Lw = lo_s.rolling(w).min()
            F[f"pos{w}"] = ((np.exp(lp) - Lw) / (H - Lw) - 0.5) * 2
            F[f"rv{w}"] = Z(np.log(r1.rolling(w).std() + 1e-6))
    day = np.arange(n) // 24
    pd_ = np.maximum(day - 1, 0)
    sc = np.exp(lp) * vol * 24 ** 0.5
    for j, k in enumerate(("dVAL", "dVAH", "dVPOC", "dLOW", "dHIGH")):
        F["x_" + k] = ((np.exp(lp) - s(lev[pd_, j])) / sc).clip(-6, 6)
    for j, k in enumerate(("wVAL", "wVAH", "wVPOC")):
        F["x_" + k] = ((np.exp(lp) - s(wk[pd_, j])) / sc).clip(-8, 8)
    hh = t.hour
    dw = t.dayofweek
    for k, a in (
        ("hs", np.sin(hh / 24 * 2 * np.pi)),
        ("hc", np.cos(hh / 24 * 2 * np.pi)),
        ("ds", np.sin(dw / 7 * 2 * np.pi)),
        ("dc", np.cos(dw / 7 * 2 * np.pi)),
    ):
        F[k] = s(a)
    return pd.DataFrame(F).astype("float32")


def build_targets(o5, vol, horizons=HORIZONS):
    """Forward open-to-open targets, volatility scaled and clipped; no cross-end."""
    o5 = o5 if isinstance(o5, pd.Series) else pd.Series(o5)
    if isinstance(vol, pd.Series):
        v = vol.reindex(o5.index) if not vol.index.equals(o5.index) else vol
    else:
        v = pd.Series(np.asarray(vol, dtype=float), index=o5.index)
    ent = o5.shift(-1)
    out = {}
    for h in horizons:
        with np.errstate(divide="ignore", invalid="ignore"):
            y = np.log(ent.shift(-h) / ent) / (v * np.sqrt(h))
        out[h] = y.clip(-5, 5)
    return out


def build_f2_features(t, pc, T, base):
    """F2 exactly as V7, computed from this series' own pc, T and base columns."""
    t = pd.DatetimeIndex(t)
    return ic.build_f2(t, pc, np.asarray(T, dtype=float), base)


def ok_mask_for(ret168, y, index=None):
    """Frozen training-validity mask: finite y, index > 2200, finite ret168."""
    yv = y.to_numpy() if isinstance(y, pd.Series) else np.asarray(y)
    n = len(yv)
    r = np.asarray(ret168, dtype=float)
    idx = np.arange(n) if index is None else np.asarray(index)
    return np.isfinite(yv) & (idx > 2200) & np.isfinite(r)


# ------------------------------------------------------------------ period shifts
def sample_period_shifts(n_days_train, n_days_exam, n_draws=F2_DRAWS,
                         min_days=F2_MIN_DAYS, seed=SEED):
    """Separate deterministic day shifts for the training and exam periods."""
    lo_t = int(min_days)
    hi_t = int(n_days_train) - int(min_days)
    lo_e = int(min_days)
    hi_e = int(n_days_exam) - int(min_days)
    if hi_t < lo_t or hi_e < lo_e:
        raise ValueError("period too short for the declared minimum shift")
    rng = np.random.default_rng(int(seed))
    k_train = rng.integers(lo_t, hi_t + 1, size=int(n_draws))
    k_exam = rng.integers(lo_e, hi_e + 1, size=int(n_draws))
    return k_train.astype(int), k_exam.astype(int)


def roll_f2_within_periods(df, train_mask, exam_mask, train_days, exam_days):
    """Roll F2 columns circularly by 24*k days separately inside each mask block."""
    train_mask = np.asarray(train_mask, dtype=bool)
    exam_mask = np.asarray(exam_mask, dtype=bool)
    if np.any(train_mask & exam_mask):
        raise ValueError("training and exam shift segments must be disjoint")
    out = df.copy()
    for mask, k in ((train_mask, train_days), (exam_mask, exam_days)):
        idx = np.flatnonzero(mask)
        if idx.size == 0:
            continue
        rows = int(k) * 24
        if rows < 0 or rows >= idx.size:
            raise ValueError(f"shift {k} days outside segment of {idx.size} rows")
        vals = df.iloc[idx].to_numpy(copy=True)
        vals = np.roll(vals, rows, axis=0)
        out.iloc[idx] = vals
    return out


# ------------------------------------------------------------------ gates/verdicts
def gate_m1(annual, sharpe):
    return bool(np.isfinite(annual) and np.isfinite(sharpe)
                and float(annual) > 0.0 and float(sharpe) >= 0.5)


def gate_m2(p):
    return bool(np.isfinite(p) and float(p) <= 0.10)


def gate_m3(corr2018, corr2019):
    return bool(np.isfinite(corr2018) and np.isfinite(corr2019)
                and float(corr2018) > 0.0 and float(corr2019) > 0.0)


def verdict_exam1(passed_count):
    n = int(passed_count)
    if n >= 3:
        return "GENERALIZES"
    if n == 2:
        return "PARTLY"
    return "FAILS"


def gate_f1(sharpe_f2, sharpe_base):
    return bool(np.isfinite(sharpe_f2) and np.isfinite(sharpe_base)
                and float(sharpe_f2) > float(sharpe_base))


def gate_f2(p):
    return bool(np.isfinite(p) and float(p) <= 0.05)


def gate_f3(dd_f2, dd_base):
    return bool(np.isfinite(dd_f2) and np.isfinite(dd_base)
                and float(dd_f2) <= float(dd_base))


def gate_f4(gain):
    return bool(np.isfinite(gain) and float(gain) > 0.0)


def verdict_exam2(f1, f2, f3, f4):
    g = [bool(f1), bool(f2), bool(f3), bool(f4)]
    if all(g):
        return "CONFIRMED"
    if g[0] and g[1]:
        return "MIXED"
    return "NOT CONFIRMED"


# ------------------------------------------------------ p-value/no early log
def p_value_complete(observed, fakes, expected):
    arr = np.asarray(fakes, dtype=float).ravel()
    if arr.size != int(expected):
        raise IncompleteShiftsError(
            f"p-value requires exactly {int(expected)} fakes, got {arr.size}")
    obs = float(observed)
    if not np.isfinite(obs) or not np.all(np.isfinite(arr)):
        raise ValueError("p-value inputs must be finite")
    return float((1.0 + float(np.sum(arr >= obs))) / (arr.size + 1.0))


def _is_p_key(key):
    k = str(key).lower()
    return (k in ("p", "pval", "p_value", "p_value_one_sided")
            or k.startswith("p_") or k.endswith("_p")
            or k.endswith("_p_value") or k.startswith("pvalue"))


def assert_no_early_p_value(completed, expected, payload):
    if int(completed) < int(expected):
        if isinstance(payload, dict):
            bad = [k for k in payload if _is_p_key(k)]
            if bad:
                raise EarlyPValueError(
                    "refusing to log p-value key(s) before all fakes complete: "
                    f"{bad}")


def circular_shift_p_value(position, R, fu, n_draws=M2_DRAWS,
                           min_decision_shift=M2_MIN_DECISIONS,
                           cost_bps=COST, seed=SEED):
    """M2: 5,000 circular shifts of the position, one-sided p."""
    p = np.asarray(position, dtype=float)
    R = np.asarray(R, dtype=float)
    fu = np.asarray(fu, dtype=float)
    n = len(p)
    discarded = 0
    lo, hi = int(min_decision_shift), n - int(min_decision_shift)
    if hi < lo:
        raise ValueError("window too short for declared minimum shift")
    obs = float(ev.pnl_series(p, R, fu, cost_bps=cost_bps).mean())
    rng = np.random.default_rng(int(seed))
    shifts = rng.integers(lo, hi + 1, size=int(n_draws))
    null = np.empty(int(n_draws), dtype=float)
    for j, k in enumerate(shifts):
        null[j] = ev.pnl_series(np.roll(p, int(k)), R, fu,
                                cost_bps=cost_bps).mean()
    pval = p_value_complete(obs, null, n_draws)
    return {
        "p_value": pval, "observed_mean": obs,
        "null_mean": float(np.mean(null)), "null_std": float(np.std(null)),
        "n_draws": int(n_draws), "min_decision_shift": int(min_decision_shift),
        "shift_seed": int(seed),
    }


# ------------------------------------------------------------------ order/IO
def _utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def atomic_write_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp",
                               dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, indent=2, default=float)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def atomic_write_parquet(df, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        df.to_parquet(tmp)
        os.replace(tmp, path)
    except Exception:
        try:
            if tmp.exists():
                os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def load_valid_predictions(path, n, expected_cols):
    path = Path(path)
    if not path.exists():
        return None
    try:
        q = pd.read_parquet(path)
    except Exception:
        return None
    if len(q) != int(n):
        return None
    if any(c not in q.columns for c in expected_cols):
        return None
    return q


EXAM1_REQUIRED = ("complete", "timestamp", "M1", "M2", "M3", "verdict")


def write_exam1_complete(path, payload, timestamp=None):
    out = dict(payload)
    out["complete"] = True
    out["timestamp"] = timestamp if timestamp is not None else _utc_now()
    atomic_write_json(path, out)
    return out


def load_exam1_complete(path):
    path = Path(path)
    if not path.exists():
        raise OrderViolation(f"exam1 result missing: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise OrderViolation(f"unreadable exam1 result {path}: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("complete") is not True:
        raise OrderViolation("exam1 result is not complete")
    if not isinstance(payload.get("timestamp"), str) or not payload["timestamp"].strip():
        raise OrderViolation("exam1 result lacks timestamp")
    missing = [k for k in EXAM1_REQUIRED if k not in payload]
    if missing:
        raise OrderViolation(f"exam1 result missing fields: {missing}")
    return payload


def run_exam2_after_exam1(exam1_path, compute_fn, *args, **kwargs):
    load_exam1_complete(exam1_path)
    return compute_fn(*args, **kwargs)
