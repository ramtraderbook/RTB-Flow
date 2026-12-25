"""Pure causal primitives for the V6 drought overlays.

Imports the clean V5 evaluation code from ../stress without modifying it. No model,
LightGBM or scikit-learn imports: this module runs in the Nautilus test venv too.
"""

from datetime import datetime, timezone, timedelta
from pathlib import Path
import json
import sys

import numpy as np
import pandas as pd

_STRESS_DIR = Path(__file__).resolve().parent.parent / "stress"
if str(_STRESS_DIR) not in sys.path:
    sys.path.insert(0, str(_STRESS_DIR))

import evaluate as ev  # noqa: E402
import gates as gt  # noqa: E402
import pipeline as pl  # noqa: E402


class ReproductionError(RuntimeError):
    """Base window reproduction outside the predeclared tolerance."""


class OrderViolation(RuntimeError):
    """Attempt to compute B overlays before a valid A selection file exists."""


def _norm_ts(x):
    return pd.Timestamp(x).normalize()


def _date_key_map(d):
    return {_norm_ts(k): bool(v) for k, v in d.items()}


# --------------------------------------------------------------------------- O1
def er_at(pc, row, lookback_days=10):
    """ER = |log(pc[row]/pc[row-lb])| / sum |hourly log returns| over lb hours."""
    pc = np.asarray(pc, dtype=float)
    lb = int(lookback_days) * 24
    if row < lb or row >= len(pc):
        return np.nan
    seg = pc[row - lb:row + 1]
    if len(seg) != lb + 1 or not np.all(np.isfinite(seg)) or np.any(seg <= 0):
        return np.nan
    lp = np.log(seg)
    num = abs(lp[-1] - lp[0])
    den = float(np.abs(np.diff(lp)).sum())
    if den <= 0.0:
        return np.nan
    return float(num / den)


def is_bottom_fraction(prev_values, current, cut=1.0 / 3.0, min_days=180):
    """True iff current has rank fraction < cut among previous finite values."""
    if not np.isfinite(current):
        return False
    arr = np.asarray(prev_values, dtype=float)
    if len(arr) < min_days or not np.all(np.isfinite(arr)):
        return False
    return bool(float(np.sum(arr < current)) / float(len(arr)) < float(cut))


def quiet_map(pc, t, dates, lookback_days=10, rank_days=180, cut=1.0 / 3.0):
    """Daily 00:00 UTC quiet flags for the requested UTC dates (warm-up -> False)."""
    pc = np.asarray(pc, dtype=float)
    t_idx = pd.DatetimeIndex(t)
    mid_rows = np.flatnonzero((t_idx.hour == 0) & (t_idx.minute == 0)
                              & (t_idx.second == 0))
    lb = int(lookback_days) * 24
    er_by_day = {}
    for row in mid_rows:
        if row < lb:
            continue
        day = pd.Timestamp(t_idx[row]).normalize().date()
        er_by_day[day] = er_at(pc, int(row), lookback_days=lookback_days)
    out = {}
    idx = pd.DatetimeIndex(pd.to_datetime(dates)).normalize()
    for d in idx:
        dkey = d.date()
        cur = er_by_day.get(dkey, np.nan)
        prev = [er_by_day.get(dkey - timedelta(days=k), np.nan)
                for k in range(1, int(rank_days) + 1)]
        if not np.isfinite(cur) or any(not np.isfinite(v) for v in prev):
            out[d] = False
        else:
            out[d] = is_bottom_fraction(prev, cur, cut=cut, min_days=rank_days)
    return out


def o1_multiplier(t_dec, quiet_by_day):
    """Per-decision multiplier 0.5 on quiet UTC dates, 1.0 otherwise."""
    q = _date_key_map(quiet_by_day)
    dates = pd.DatetimeIndex(pd.to_datetime(t_dec)).normalize()
    return np.array([0.5 if q.get(d, False) else 1.0 for d in dates], dtype=float)


# --------------------------------------------------------------------------- O2
def rule_position_o2(pc, av, entry, exit_, quiet_mask):
    """One frozen threshold rule with new entries blocked on quiet decisions."""
    pc = np.asarray(pc, dtype=float)
    av = np.asarray(av, dtype=float)
    quiet_mask = np.asarray(quiet_mask, dtype=bool)
    q = np.zeros(len(pc), dtype=float)
    c = 0.0
    for i, u in enumerate(pc):
        if np.isfinite(u):
            a = min(1.0, 0.2 / av[i])
            if u >= entry and c <= 0:
                if not quiet_mask[i]:
                    c = a
            elif u <= 1.0 - entry and c >= 0:
                if not quiet_mask[i]:
                    c = -a
            elif (c > 0 and u < exit_) or (c < 0 and u > 1.0 - exit_):
                c = 0.0
        q[i] = c
    return q


def twelve_rule_position_o2(pc, av, quiet_mask, entries=(0.8, 0.85, 0.9, 0.95),
                            exits=(0.4, 0.5, 0.6)):
    return np.mean([rule_position_o2(pc, av, e, x, quiet_mask)
                    for e in entries for x in exits], axis=0)


# --------------------------------------------------------------------------- O3
def overlay_o3(base_target, band=0.10):
    """Traded position changes only outside the band, on zero, or on sign flip."""
    target = np.asarray(base_target, dtype=float)
    q = 0.0
    out = np.empty(len(target), dtype=float)
    for i, p in enumerate(target):
        if (p == 0.0) or (q != 0.0 and p * q < 0.0) or (abs(p - q) > band):
            q = p
        out[i] = q
    return out


# --------------------------------------------------------------------------- O4
def _rank_average(a):
    a = np.asarray(a, dtype=float)
    order = np.argsort(a, kind="mergesort")
    sa = a[order]
    ranks = np.empty(len(a), dtype=float)
    i = 0
    n = len(a)
    while i < n:
        j = i + 1
        while j < n and sa[j] == sa[i]:
            j += 1
        ranks[order[i:j]] = 0.5 * (i + j - 1) + 1.0
        i = j
    return ranks


def spearman(x, y):
    """Spearman correlation = Pearson correlation of average-tie ranks."""
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    if len(x) != len(y) or len(x) < 2:
        return np.nan
    ok = np.isfinite(x) & np.isfinite(y)
    if int(ok.sum()) < 2:
        return np.nan
    rx = _rank_average(x[ok])
    ry = _rank_average(y[ok])
    if np.std(rx) == 0.0 or np.std(ry) == 0.0:
        return np.nan
    return float(np.corrcoef(rx, ry)[0, 1])


def o4_multiplier_from_corr(corr):
    if corr is None or not np.isfinite(corr):
        return 1.0
    return 0.5 if corr <= 0.0 else 1.0


def _to_ns(values):
    return pd.DatetimeIndex(pd.to_datetime(values)).to_numpy(
        dtype="datetime64[ns]").astype("int64")


def o4_correlation(decision_times, scores, t_all, o5, update_time,
                   lookback_days=90, ret_hours=24, min_obs=None):
    """Spearman over completed next-ret_hours returns in previous lookback_days."""
    dt = pd.DatetimeIndex(pd.to_datetime(decision_times))
    t_idx = pd.DatetimeIndex(pd.to_datetime(t_all))
    row_map = {ts: i for i, ts in enumerate(t_idx)}
    scores = np.asarray(scores, dtype=float)
    o5 = np.asarray(o5, dtype=float)
    U = pd.Timestamp(update_time)
    horizon = int(ret_hours)
    rows = np.array([row_map.get(ts, -1) for ts in dt], dtype=int)
    dt_ns = dt.to_numpy(dtype="datetime64[ns]")
    u_ns = np.datetime64(U.to_datetime64(), "ns")
    comp_ns = dt_ns + np.timedelta64(horizon, "h") + np.timedelta64(5, "m")
    lo_ns = u_ns - np.timedelta64(int(lookback_days), "D")
    mask = ((dt_ns >= lo_ns)
            & (comp_ns <= u_ns)
            & (rows >= 0)
            & (rows + 1 + horizon < len(o5)))
    min_obs = int(3 * int(lookback_days)) if min_obs is None else int(min_obs)
    if int(mask.sum()) < max(2, min_obs):
        return np.nan
    r = rows[mask]
    sc = scores[mask]
    ent = o5[r + 1]
    ex = o5[r + 1 + horizon]
    ret = ex / ent - 1.0
    ok = np.isfinite(sc) & np.isfinite(ret)
    if int(ok.sum()) < max(2, min_obs):
        return np.nan
    return spearman(sc[ok], ret[ok])


def o4_daily_multipliers(t_all, signal_all, o5, dates, lookback_days=90,
                         ret_hours=24, min_obs=None):
    """Daily 00:00 UTC O4 multipliers from completed execution-aligned returns."""
    t_idx = pd.DatetimeIndex(t_all)
    o5 = np.asarray(o5, dtype=float)
    signal_all = np.asarray(signal_all, dtype=float)
    k4 = np.flatnonzero(t_idx.hour % 4 == 0)
    dec_t = t_idx[k4]
    dec_ns = dec_t.to_numpy(dtype="datetime64[ns]").astype("int64")
    scores = signal_all[k4]
    horizon = int(ret_hours)
    end_rows = k4 + 1 + horizon
    fwd = np.full(len(k4), np.nan, dtype=float)
    ok_bounds = end_rows < len(o5)
    ent = np.full(len(k4), np.nan, dtype=float)
    ent[ok_bounds] = o5[k4[ok_bounds] + 1]
    ex = np.full(len(k4), np.nan, dtype=float)
    ex[ok_bounds] = o5[end_rows[ok_bounds]]
    with np.errstate(divide="ignore", invalid="ignore"):
        fwd[ok_bounds] = ex[ok_bounds] / ent[ok_bounds] - 1.0
    min_obs = int(3 * int(lookback_days)) if min_obs is None else int(min_obs)
    out = np.ones(len(dates), dtype=float)
    ds = pd.DatetimeIndex(pd.to_datetime(dates)).normalize()
    for j, d in enumerate(ds):
        U_ns = pd.Timestamp(d).to_datetime64().astype("datetime64[ns]").astype("int64")
        # completion <= U means decision_t <= U - ret_hours - 5 min
        hi = U_ns - (horizon * 3600 + 300) * 1_000_000_000
        lo = U_ns - int(lookback_days) * 86400 * 1_000_000_000
        a = int(np.searchsorted(dec_ns, lo, side="left"))
        b = int(np.searchsorted(dec_ns, hi, side="right"))
        if b - a < max(2, min_obs):
            out[j] = 1.0
            continue
        sc = scores[a:b]
        rr = fwd[a:b]
        ok = np.isfinite(sc) & np.isfinite(rr)
        if int(ok.sum()) < max(2, min_obs):
            out[j] = 1.0
            continue
        corr = spearman(sc[ok], rr[ok])
        out[j] = o4_multiplier_from_corr(corr)
    return out


def o4_multiplier(t_dec, dates, multipliers):
    """Map daily multiplier dates onto decision timestamps."""
    m = {_norm_ts(d): float(v) for d, v in zip(dates, multipliers)}
    ds = pd.DatetimeIndex(pd.to_datetime(t_dec)).normalize()
    return np.array([m.get(d, 1.0) for d in ds], dtype=float)


# --------------------------------------------------------------------------- O5
def o5_multiplier(base_pnl_bps, t_dec=None, threshold_pts=10.0):
    """Half position when completed base net result is > threshold pts below peak."""
    x = np.asarray(base_pnl_bps, dtype=float)
    n = len(x)
    out = np.ones(n, dtype=float)
    for j in range(n):
        n_completed = max(0, j - 1)  # periods i <= j-2 are completed at t[j]
        if n_completed == 0:
            continue
        cu = np.cumsum(x[:n_completed]) / 100.0
        peak = max(0.0, float(cu.max()))
        cur = float(cu[-1])
        if peak - cur > threshold_pts:
            out[j] = 0.5
    return out


# --------------------------------------------------------------------------- O6
def overlay_o6(base_pos, t_dec, quiet_by_day, band=0.10):
    target = o1_multiplier(t_dec, quiet_by_day) * np.asarray(base_pos, dtype=float)
    return overlay_o3(target, band=band)


# ----------------------------------------------------------------- metrics
def turnover_per_year(position):
    p = np.asarray(position, dtype=float)
    if len(p) == 0:
        return 0.0
    return float(np.abs(np.diff(p, prepend=0.0)).sum() / len(p) * ev.AN)


def evaluate_position(position, R, fu, cost_bps=6.5):
    p = np.asarray(position, dtype=float)
    x = ev.pnl_series(p, R, fu, cost_bps=cost_bps)
    annual, sharpe, dd = ev.stats(x)
    return dict(annual=float(annual), sharpe=float(sharpe), drawdown=float(dd),
                turnover=float(turnover_per_year(p)), pnl=x)


# ----------------------------------------------------------------- selection
OVERLAY_ORDER = ("O1", "O2", "O3", "O4", "O5", "O6")


def select_overlay(metrics, base_metrics):
    """Eligibility and highest-Sharpe selection on A (with deterministic ties)."""
    base_annual = float(base_metrics["annual"])
    base_sharpe = float(base_metrics["sharpe"])
    base_dd = float(base_metrics["drawdown"])
    eligible = {}
    for name, m in metrics.items():
        eligible[name] = bool(
            float(m["sharpe"]) >= base_sharpe
            and float(m["drawdown"]) <= 0.85 * base_dd
            and float(m["annual"]) >= 0.80 * base_annual
        )
    cands = [n for n in metrics if eligible[n]]
    if not cands:
        return {"chosen": None, "eligible": eligible}
    order_idx = {n: i for i, n in enumerate(OVERLAY_ORDER)}
    def key(n):
        m = metrics[n]
        return (-float(m["sharpe"]), float(m["drawdown"]),
                float(m.get("turnover", 0.0)), order_idx.get(n, 999))
    # Treat exact/near-exact Sharpe ties with the declared 1e-12 tolerance:
    # pick the best Sharpe group, then break by dd, turnover, fixed order.
    best_sharpe = max(float(metrics[n]["sharpe"]) for n in cands)
    tied = [n for n in cands if abs(float(metrics[n]["sharpe"]) - best_sharpe) <= 1e-12]
    chosen = sorted(tied, key=key)[0]
    return {"chosen": chosen, "eligible": eligible}


# ----------------------------------------------------------------- gates D1-D5
def gate_d1(subwindow_annual, threshold=-4.4):
    return bool(float(subwindow_annual) >= float(threshold))


def gate_d2(sharpe, base_sharpe, annual, base_annual):
    return bool(float(sharpe) > float(base_sharpe)
                and float(annual) >= 0.85 * float(base_annual))


def gate_d3(drawdown, base_drawdown):
    return bool(float(drawdown) <= 0.85 * float(base_drawdown))


def gate_d4(p_value):
    return bool(float(p_value) <= 0.10)


def gate_d5(neighbour_pairs, base_sharpe, base_drawdown):
    good = sum(1 for sh, dd in neighbour_pairs
               if float(sh) > float(base_sharpe) and float(dd) < float(base_drawdown))
    return bool(good >= 3)


def verdict_gates(gates):
    if gates is None:
        return "NO IMPROVEMENT"
    return "IMPROVES" if all(bool(v) for v in gates.values()) else "NOT CONFIRMED"


def p_value_one_sided(observed, null_sharpes):
    null = np.asarray(null_sharpes, dtype=float)
    null = null[np.isfinite(null)]
    return float((1.0 + float(np.sum(null >= observed))) / (len(null) + 1.0))


def circular_shifts(n_days, n_draws=2000, min_days=30, seed=20261224):
    low = int(min_days)
    high = int(n_days) - int(min_days)
    if high < low:
        raise ValueError("window too short for the declared minimum shift")
    rng = np.random.default_rng(seed)
    return rng.integers(low, high + 1, size=int(n_draws))


# --------------------------------------------------------- reproduction/order
def check_reproduction(observed, expected, tol=0.01):
    for k in ("annual", "sharpe", "drawdown"):
        if k not in observed:
            raise ReproductionError(f"missing metric {k}")
        diff = abs(float(observed[k]) - float(expected[k]))
        if not np.isfinite(diff) or diff > tol:
            raise ReproductionError(
                f"{k}: observed {observed[k]} vs expected {expected[k]} "
                f"(diff {diff} > tol {tol})")
    return True


def write_selection(path, selection, timestamp=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(selection)
    payload["timestamp"] = (timestamp if timestamp is not None else
                            datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    tmp = path.with_suffix(".tmp.json")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    tmp.replace(path)
    return payload


def load_selection_checked(path):
    path = Path(path)
    if not path.exists():
        raise OrderViolation(f"selection file missing: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise OrderViolation(f"unreadable selection file {path}: {exc}") from exc
    if not isinstance(payload, dict) or "chosen" not in payload:
        raise OrderViolation("selection file lacks chosen field")
    ts = payload.get("timestamp")
    if not isinstance(ts, str) or not ts.strip():
        raise OrderViolation("selection file lacks a timestamp")
    return payload


def compute_b_after_selection(selection_path, compute_fn, *args, **kwargs):
    payload = load_selection_checked(selection_path)
    return compute_fn(*args, **kwargs)
