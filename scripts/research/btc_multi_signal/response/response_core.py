"""Pure causal primitives for the V8 flow-response post-hoc study.

No LightGBM or scikit-learn imports: importable from the Nautilus test venv.
Formulas match scripts/research/btc_multi_signal/response/DECISIONS.md.
Reuses (without modifying) improve_core and the V5 stress evaluate module.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
import sys

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve().parent
_IMPROVE_DIR = _HERE.parent / "improve"
_STRESS_DIR = _HERE.parent / "stress"
_DROUGHT_DIR = _HERE.parent / "drought"
for _p in (str(_IMPROVE_DIR), str(_STRESS_DIR), str(_DROUGHT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import improve_core as ic  # noqa: E402
import evaluate as ev  # noqa: E402

AN = 2190.0
R1_N_SHIFTS = 100
R1_MIN_DAYS = 30
R1_SEED = 20261225
R1_P_THRESHOLD = 0.033
R2_MIN_COUNT = 6
R2_N_VARIANTS = 8

AGREE_BASE_COLS = ("d_all24", "d_all72", "d_all168",
                   "d_big24", "d_big72", "absorb72")
SLOPE_BASE_COLS = ("d_all24", "d_all72", "d_all168")
AGREE_COLUMNS = ["F2_agree"] + [f"F2_agree_x_{c}" for c in AGREE_BASE_COLS]
DEFAULT_SLOPE_COLUMNS = ["F2_slope168", "F2_slope720"] + [
    f"F2_slope168_x_{c}" for c in SLOPE_BASE_COLS]


# ------------------------------------------------------------------ errors
class IncompleteShiftsError(RuntimeError):
    """R1 p-value requested before all 100 shift results exist."""


class EarlyPValueError(RuntimeError):
    """Attempt to log a p-value before all 100 shifts are complete."""


# --------------------------------------------------------------- F2 variants
def f2_variant_columns(slope_windows=(168, 720), include_agree=True,
                       include_slopes=True):
    cols = []
    if include_slopes:
        cols += [f"F2_slope{w}" for w in slope_windows]
    if include_agree:
        cols += ["F2_agree"]
        cols += [f"F2_agree_x_{c}" for c in AGREE_BASE_COLS]
    if include_slopes:
        first_w = slope_windows[0]
        cols += [f"F2_slope{first_w}_x_{c}" for c in SLOPE_BASE_COLS]
    return cols


def build_f2_variant(t, pc, T, base, W=1440, min_periods=1000,
                     slope_windows=(168, 720), agree_horizon=24,
                     agree_window=720, include_agree=True,
                     include_slopes=True):
    """F2 columns with the requested AGREE/slope windows and/or subset.

    Default arguments reproduce improve_core.build_f2 exactly. Null handling,
    Z (trailing 1440 h, min_periods 1000, clip +/-4), completion alignment and
    products follow the frozen V7 definitions.
    """
    t = pd.DatetimeIndex(t)
    n = len(t)
    T = np.asarray(T, dtype=float)
    assert T.shape == (n, 8)
    pc = pd.Series(np.asarray(pc, dtype=float), index=t)
    s = lambda a: pd.Series(a, index=t)
    tb = s(T[:, :4].sum(axis=1))
    ts = s(T[:, 4:].sum(axis=1))
    r1 = np.log(pc).diff(1)
    delta1 = ic._perp_raw_ratio(tb, ts, 1)
    b = base.reindex(t) if not base.index.equals(t) else base

    out = {}
    slopes_z = {}
    if include_slopes:
        for w in slope_windows:
            cov = r1.rolling(w, min_periods=w).cov(delta1)
            var = delta1.rolling(w, min_periods=w).var()
            with np.errstate(divide="ignore", invalid="ignore"):
                slope = cov / var
            slope = slope.where(var > 0, np.nan)
            z = ic.zscore(slope, W=W, min_periods=min_periods)
            slopes_z[w] = z
            out[f"F2_slope{w}"] = z
    if include_agree:
        delta = ic._perp_raw_ratio(tb, ts, agree_horizon)
        fwd = pc.shift(-int(agree_horizon)) / pc - 1.0
        x_al = delta.shift(int(agree_horizon))
        y_al = fwd.shift(int(agree_horizon))
        agree = x_al.rolling(
            int(agree_window), min_periods=int(agree_window)).corr(y_al)
        out["F2_agree"] = agree
        for c in AGREE_BASE_COLS:
            out[f"F2_agree_x_{c}"] = agree * b[c].astype(float)
    if include_slopes:
        first_w = slope_windows[0]
        for c in SLOPE_BASE_COLS:
            out[f"F2_slope{first_w}_x_{c}"] = (
                slopes_z[first_w] * b[c].astype(float))
    cols = f2_variant_columns(slope_windows, include_agree, include_slopes)
    return pd.DataFrame(out, index=t)[cols]


def r2_variants():
    """The 8 R2 nearby variants, each changing only its named block."""
    return [
        {"id": "agree_window_15d",
         "description": "AGREE trailing correlation window 360 h (15 d)",
         "kwargs": {"agree_window": 360}},
        {"id": "agree_window_60d",
         "description": "AGREE trailing correlation window 1440 h (60 d)",
         "kwargs": {"agree_window": 1440}},
        {"id": "agree_horizon_12h",
         "description": "AGREE delta window and following return both 12 h",
         "kwargs": {"agree_horizon": 12}},
        {"id": "agree_horizon_48h",
         "description": "AGREE delta window and following return both 48 h",
         "kwargs": {"agree_horizon": 48}},
        {"id": "slope_windows_72_336",
         "description": "response slope windows (72, 336) h",
         "kwargs": {"slope_windows": (72, 336)}},
        {"id": "slope_windows_336_1440",
         "description": "response slope windows (336, 1440) h",
         "kwargs": {"slope_windows": (336, 1440)}},
        {"id": "agree_only",
         "description": "only F2_agree and its six AGREE products (7 cols)",
         "kwargs": {"include_slopes": False}},
        {"id": "slopes_only",
         "description": "only both slopes and the three slope products (5 cols)",
         "kwargs": {"include_agree": False}},
    ]


def delay_features(df, hours):
    """Delay all feature columns forward by `hours` rows, no wrap."""
    h = int(hours)
    if h < 0:
        raise ValueError("delay hours must be non-negative")
    return df.shift(h)


# ------------------------------------------------------------ R1 shifts
def sample_shifts(n_days, n_draws=R1_N_SHIFTS, min_days=R1_MIN_DAYS,
                  seed=R1_SEED):
    """Draw integer day shifts uniformly in [min_days, n_days - min_days]."""
    low = int(min_days)
    high = int(n_days) - int(min_days)
    if high < low:
        raise ValueError("window too short for the declared minimum shift")
    rng = np.random.default_rng(int(seed))
    return [int(x) for x in
            rng.integers(low, high + 1, size=int(n_draws))]


def roll_f2_columns(df, shift_days):
    """Circularly roll every column together by 24 * shift_days rows."""
    rows = int(shift_days) * 24
    data = {c: np.roll(df[c].to_numpy(copy=True), rows)
            for c in df.columns}
    return pd.DataFrame(data, index=df.index, columns=df.columns)


# ------------------------------------------------------ p-values and gates
def empirical_p(observed, null):
    """One-sided p = (1 + #{null >= observed}) / (len(null) + 1)."""
    obs = float(observed)
    arr = np.asarray(null, dtype=float).ravel()
    if arr.size == 0:
        raise ValueError("null must be non-empty")
    if not np.isfinite(obs) or not np.all(np.isfinite(arr)):
        raise ValueError("p-value inputs must be finite")
    return float((1.0 + float(np.sum(arr >= obs))) / (arr.size + 1.0))


def r1_p_value(observed, fake_stats, expected=R1_N_SHIFTS):
    arr = np.asarray(fake_stats, dtype=float).ravel()
    if arr.size != int(expected):
        raise ValueError(
            f"R1 requires exactly {expected} fake statistics, got {arr.size}")
    return empirical_p(observed, arr)


def gate_r1(p_value):
    return bool(float(p_value) <= R1_P_THRESHOLD)


def positive_mean_sharpe_gain(gain):
    return bool(float(gain) > 0.0)


def loses_less_than_base(candidate_annual, base_annual):
    return bool(float(candidate_annual) > float(base_annual))


def gate_r2_counts(n_positive, n_lose_less):
    return bool(int(n_positive) >= R2_MIN_COUNT
                and int(n_lose_less) >= R2_MIN_COUNT)


def gate_r3(cand_after_A, base_after_A, cand_after_B, base_after_B):
    return bool(float(cand_after_A) > float(base_after_A)
                and float(cand_after_B) > float(base_after_B))


def gate_r4(mean_sharpe_gain_1h):
    return bool(float(mean_sharpe_gain_1h) > 0.0)


def gate_r5(dd_A_cand, dd_A_base, dd_B_cand, dd_B_base,
            eqvol_A_cand, eqvol_A_base, eqvol_B_cand, eqvol_B_base):
    return bool(
        float(dd_A_cand) < float(dd_A_base)
        and float(dd_B_cand) < float(dd_B_base)
        and float(eqvol_A_cand) < float(eqvol_A_base)
        and float(eqvol_B_cand) < float(eqvol_B_base)
    )


def verdict_v8(gates):
    if gates is None:
        return "LUCK CANNOT BE EXCLUDED"
    g = {k: bool(gates.get(k, False)) for k in ("R1", "R2", "R3", "R4", "R5")}
    if all(g.values()):
        return "V2 CANDIDATE"
    if g["R1"] and sum(g[k] for k in ("R2", "R3", "R4", "R5")) >= 2:
        return "WEAK"
    return "LUCK CANNOT BE EXCLUDED"


# ----------------------------------------------------- R3 / R5 primitives
def annual_after_best_episodes(pnl, position, n_best=5):
    x = ev.remove_episodes(pnl, position, n_best=int(n_best), n_worst=0)
    return float(ev.stats(x)[0])


def equal_vol_drawdowns(x_cand, x_base):
    """Return (candidate DD at base volatility, base DD)."""
    xc = np.asarray(x_cand, dtype=float)
    xb = np.asarray(x_base, dtype=float)
    dd_c = float(ev.stats(xc)[2])
    dd_b = float(ev.stats(xb)[2])
    sd_c = float(np.std(xc))
    sd_b = float(np.std(xb))
    if not (np.isfinite(sd_c) and np.isfinite(sd_b)
            and np.isfinite(dd_c) and np.isfinite(dd_b)
            and sd_c > 0.0 and sd_b > 0.0):
        return float("nan"), dd_b
    return float(dd_c * sd_b / sd_c), dd_b


# -------------------------------------------------------- resume / atomic I/O
def _utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def atomic_write_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.",
                               suffix=".tmp", dir=str(path.parent))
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


def load_json_if_complete(path, required_keys=()):
    path = Path(path)
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("complete") is not True:
        return None
    for key in required_keys:
        if key not in payload:
            return None
    return payload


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


SHIFT_REQUIRED_KEYS = (
    "index", "shift_days", "shift_rows", "seed",
    "A", "B", "mean_sharpe_gain", "elapsed_seconds", "complete",
)


class ShiftStore:
    """One JSON file per shift result; partial/invalid files are ignored."""

    def __init__(self, directory):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)

    def result_path(self, index):
        return self.dir / f"shift_{int(index):03d}.json"

    def load(self, index):
        payload = load_json_if_complete(self.result_path(index),
                                        SHIFT_REQUIRED_KEYS)
        if payload is None:
            return None
        if int(payload.get("index", -1)) != int(index):
            return None
        return payload

    def save(self, index, payload):
        out = dict(payload)
        out["index"] = int(index)
        out["complete"] = True
        if "saved_utc" not in out:
            out["saved_utc"] = _utc_now()
        atomic_write_json(self.result_path(index), out)
        return out

    def completed_indices(self, expected=R1_N_SHIFTS):
        return [j for j in range(int(expected)) if self.load(j) is not None]


def run_with_resume(store, index, compute_fn):
    """Return (cached, payload); compute and save only if no valid result."""
    cached = store.load(index)
    if cached is not None:
        return True, cached
    payload = compute_fn(index)
    saved = store.save(index, payload)
    return False, saved


# ----------------------------------------------------- no early p-value guard
class ShiftTracker:
    """Collects the 100 shift results and refuses p-values before completion."""

    def __init__(self, expected=R1_N_SHIFTS):
        self.expected = int(expected)
        self.results = {}

    @property
    def complete(self):
        return set(self.results.keys()) == set(range(self.expected))

    def add(self, index, result):
        j = int(index)
        if j < 0 or j >= self.expected:
            raise ValueError(f"shift index out of range: {j}")
        if not isinstance(result, dict) or "mean_sharpe_gain" not in result:
            raise ValueError("shift result lacks mean_sharpe_gain")
        v = float(result["mean_sharpe_gain"])
        if not np.isfinite(v):
            raise ValueError("mean_sharpe_gain must be finite")
        self.results[j] = dict(result)
        return self

    def stats(self):
        if not self.complete:
            missing = sorted(set(range(self.expected)) - set(self.results))
            raise IncompleteShiftsError(
                f"{len(self.results)}/{self.expected} shifts complete; "
                f"missing {missing[:5]}")
        return [float(self.results[j]["mean_sharpe_gain"])
                for j in range(self.expected)]

    def r1_p_value(self, real_stat):
        stats = self.stats()
        if self.expected == R1_N_SHIFTS:
            return r1_p_value(real_stat, stats)
        return empirical_p(real_stat, stats)


def _is_p_key(key):
    k = str(key).lower()
    return (k in ("p", "pval", "p_value", "p_value_one_sided")
            or k.startswith("p_")
            or k.endswith("_p")
            or k.endswith("_p_value")
            or k.startswith("pvalue"))


def assert_no_early_p_value(tracker, payload):
    """Raise if a p-value-like field is logged before all shifts complete."""
    if tracker.complete:
        return
    if isinstance(payload, dict):
        bad = [k for k in payload if _is_p_key(k)]
        if bad:
            raise EarlyPValueError(
                "refusing to log p-value key(s) before all 100 shifts "
                f"complete: {bad}")
