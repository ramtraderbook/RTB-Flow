"""Pure primitives for the V12 trade-management study (rules R1-R6, selection, gates).

Imports the frozen evaluation/pipeline code from ../stress and the order/selection
helpers from ../drought unmodified. No model, LightGBM or scikit-learn imports, so
this module also runs in the Nautilus test venv (numpy + pandas only).
"""

from pathlib import Path
import sys

import numpy as np
import pandas as pd

_STRESS_DIR = Path(__file__).resolve().parent.parent / "stress"
if str(_STRESS_DIR) not in sys.path:
    sys.path.insert(0, str(_STRESS_DIR))
_DROUGHT_DIR = Path(__file__).resolve().parent.parent / "drought"
if str(_DROUGHT_DIR) not in sys.path:
    sys.path.insert(0, str(_DROUGHT_DIR))

import evaluate as ev  # noqa: E402
import pipeline as pl  # noqa: E402
import drought_core as dc  # noqa: E402

RULES = ("R1", "R2", "R3", "R4", "R5", "R6")
ReproductionError = dc.ReproductionError
OrderViolation = dc.OrderViolation

_DEFAULTS = {
    "R1": {"stop_d": 1.0},
    "R2": {"stop_d": 2.0},
    "R3": {"grow_d": 2.0},
    "R4": {"arm_d": 3.0, "giveback": 0.5},
    "R5": {"prove_d": 1.0},
    "R6": {"stop_d": 1.0, "grow_d": 2.0},
}

GROW_MULT = 1.5
LOW_MULT = 0.5
HIGH_MULT = 1.5


# ------------------------------------------------------------------ primitives
def daily_vol(pc, window=720):
    """30-day hourly log-return volatility times sqrt(24) (daily units)."""
    lp = pd.Series(np.log(np.asarray(pc, dtype=float)))
    return (lp.diff().rolling(window).std() * np.sqrt(24.0)).to_numpy()


def trade_episodes(position):
    """Maximal runs of same-sign frozen position (zero is its own sign)."""
    p = np.asarray(position, dtype=float)
    s = np.sign(np.round(p, 10))
    change = np.r_[0, np.flatnonzero(np.diff(s) != 0) + 1, len(s)]
    out = []
    for j in range(len(change) - 1):
        a, b = int(change[j]), int(change[j + 1])
        if s[a] != 0.0:
            out.append((a, b, int(s[a])))
    return out


def scaled_params(rule, factor=1.0):
    if rule not in _DEFAULTS:
        raise ValueError(f"unknown rule: {rule}")
    return {k: float(v) * float(factor) for k, v in _DEFAULTS[rule].items()}


def _exit_triggered(rule, params, move, best, d):
    if rule in ("R1", "R6"):
        return bool(move <= -params["stop_d"] * d)
    if rule == "R2":
        return bool(move <= -params["stop_d"] * d)
    if rule == "R4":
        if best >= params["arm_d"] * d:
            return bool(move <= (1.0 - params["giveback"]) * best)
        return False
    return False


def _multiplier(rule, params, best, d):
    if rule in ("R3", "R6"):
        return GROW_MULT if best >= params["grow_d"] * d else 1.0
    if rule == "R5":
        return HIGH_MULT if best >= params["prove_d"] * d else LOW_MULT
    return 1.0


# ------------------------------------------------------------- rule simulation
def apply_rule(q, closes, entry_fills, d_at, rule, factor=1.0, params=None):
    """Apply one management rule on the decision grid.

    q: frozen signed position at each decision.
    closes: price at each decision (pc[idx[i]]) used for move/best.
    entry_fills: fill price of each decision (o5[idx[i]+1]); trade entry = its own.
    d_at: daily volatility at each decision; trade d = d_at[episode start].
    """
    q = np.asarray(q, dtype=float)
    closes = np.asarray(closes, dtype=float)
    entry_fills = np.asarray(entry_fills, dtype=float)
    d_at = np.asarray(d_at, dtype=float)
    n = len(q)
    if not (len(closes) == len(entry_fills) == len(d_at) == n):
        raise ValueError("rule inputs must have equal length")
    if params is None:
        params = scaled_params(rule, factor)
    m = np.zeros(n, dtype=float)
    trades = []
    for a, b, side in trade_episodes(q):
        entry_fill = float(entry_fills[a])
        d = float(d_at[a])
        best = -np.inf
        stopped = False
        exited_at = None
        for i in range(a, b):
            if i == a:
                mult = LOW_MULT if rule == "R5" else 1.0
            elif stopped:
                m[i] = 0.0
                continue
            else:
                move = side * (closes[i] / entry_fill - 1.0)
                if move > best:
                    best = move
                if _exit_triggered(rule, params, move, best, d):
                    stopped = True
                    exited_at = i
                    m[i] = 0.0
                    continue
                mult = _multiplier(rule, params, best, d)
            m[i] = side * min(1.0, abs(q[i]) * mult)
        trades.append({
            "a": int(a), "b": int(b), "side": int(side),
            "entry_fill": entry_fill, "d": d,
            "exited_at": exited_at,
            "best": None if not np.isfinite(best) else float(best),
        })
    return m, trades


def managed_position(q, idx, pc, o5, dvol, rule, factor=1.0, params=None):
    """Apply a rule on hourly arrays; returns (m, trades)."""
    idx = np.asarray(idx, dtype=int)
    pc = np.asarray(pc, dtype=float)
    o5 = np.asarray(o5, dtype=float)
    dvol = np.asarray(dvol, dtype=float)
    if len(idx) and idx.max() + 1 >= len(o5):
        raise ValueError("decision index too close to end of o5")
    closes = pc[idx]
    entry_fills = o5[idx + 1]
    d_at = dvol[idx]
    return apply_rule(q=np.asarray(q, dtype=float), closes=closes,
                      entry_fills=entry_fills, d_at=d_at, rule=rule,
                      factor=factor, params=params)


def pnl_series(position, R, fu, cost_bps=6.5):
    return ev.pnl_series(position, R, fu, cost_bps=cost_bps)


# --------------------------------------------------------------------- metrics
def trade_records(q, m, R, fu, t_dec, cost_bps=6.5):
    """Per-trade net PnL (%) with the big.py/metrics.py episode accounting."""
    q = np.asarray(q, dtype=float)
    m = np.asarray(m, dtype=float)
    R = np.asarray(R, dtype=float)
    fu = np.asarray(fu, dtype=float)
    g = (m * R - m * fu) / 100.0
    t_dec = pd.DatetimeIndex(pd.to_datetime(t_dec))
    out = []
    for a, b, side in trade_episodes(q):
        p = m[a:b]
        cost = cost_bps * (abs(p[0]) + float(np.abs(np.diff(p)).sum())
                           + abs(p[-1])) / 100.0
        pnl = float(g[a:b].sum() - cost)
        out.append({
            "a": int(a), "b": int(b), "side": int(side),
            "n_dec": int(b - a),
            "open": pd.Timestamp(t_dec[a]),
            "end": pd.Timestamp(t_dec[b]) if b < len(t_dec) else None,
            "pnl": pnl,
        })
    return out


def trade_stats(records):
    pv = np.array([float(r["pnl"]) for r in records], dtype=float)
    n = int(len(pv))
    if n == 0:
        return {"trades": 0, "win_rate": 0.0, "profit_factor": None}
    win = pv > 0.0
    wins = float(pv[win].sum())
    losses = float(-pv[~win].sum())
    return {
        "trades": n,
        "win_rate": float(win.mean() * 100.0),
        "profit_factor": (wins / losses) if losses > 0.0 else None,
    }


def stagnation_days(x, t_dec):
    """Longest run of consecutive UTC days with cumulative PnL below its peak."""
    s = pd.Series(np.asarray(x, dtype=float),
                  index=pd.DatetimeIndex(pd.to_datetime(t_dec)))
    daily = s.resample("1D").sum()
    cu = daily.cumsum().to_numpy(dtype=float)
    peak = np.maximum.accumulate(np.r_[0.0, cu])[1:]
    under = cu < peak - 1e-9
    mx = c = 0
    for u in under:
        c = c + 1 if bool(u) else 0
        if c > mx:
            mx = c
    return int(mx)


def summary_metrics(m, q, R, fu, t_dec, cost_bps=6.5):
    m = np.asarray(m, dtype=float)
    q = np.asarray(q, dtype=float)
    x = ev.pnl_series(m, R, fu, cost_bps=cost_bps)
    annual, sharpe, dd = ev.stats(x)
    recs = trade_records(q, m, R, fu, t_dec, cost_bps=cost_bps)
    st = trade_stats(recs)
    out = {
        "annual": float(annual),
        "sharpe": float(sharpe),
        "drawdown": float(dd),
        "annual_over_dd": (float(annual) / float(dd)) if dd > 0.0 else float("nan"),
        "stagnation_days": stagnation_days(x, t_dec),
        "trades": int(st["trades"]),
        "win_rate": float(st["win_rate"]),
        "profit_factor": st["profit_factor"],
        "total": float(x.sum()),
        "turnover_per_year": float(np.abs(np.diff(m, prepend=0.0)).sum()
                                   / max(len(m), 1) * ev.AN),
    }
    return out


# -------------------------------------------------------------- selection/gates
def select_rule(insample):
    """Eligibility on all in-sample periods and highest mean Sharpe gain."""
    periods = list(insample.keys())
    present = [r for r in RULES
               if all(r in insample[p]["rules"] for p in periods)]
    eligible = {}
    gains = {}
    for r in present:
        ok = True
        gs = []
        for p in periods:
            m = insample[p]["rules"][r]
            base = insample[p]["frozen"]
            ratio_rule = float(m["annual"]) / float(m["drawdown"])
            ratio_base = float(base["annual"]) / float(base["drawdown"])
            ok_period = (float(m["sharpe"]) >= float(base["sharpe"])
                         and ratio_rule > ratio_base)
            ok = ok and bool(ok_period)
            gs.append(float(m["sharpe"]) - float(base["sharpe"]))
        eligible[r] = bool(ok)
        gains[r] = float(np.mean(gs)) if gs else float("nan")
    chosen = None
    for r in RULES:
        if r not in eligible or not eligible[r]:
            continue
        if chosen is None or gains[r] > gains[chosen] + 1e-12:
            chosen = r
    return {"chosen": chosen, "eligible": eligible, "mean_sharpe_gain": gains}


def gate_g1(rule_m, frozen_m):
    return bool(float(rule_m["sharpe"]) > float(frozen_m["sharpe"])
                and float(rule_m["annual"]) >= 0.95 * float(frozen_m["annual"]))


def gate_g2(rule_m, frozen_m):
    return bool(float(rule_m["drawdown"]) <= 0.90 * float(frozen_m["drawdown"]))


def gate_g3(rule_net, frozen_net):
    return bool(float(rule_net) > float(frozen_net))


def gate_g4(p_value):
    p = float(p_value)
    if not np.isfinite(p):
        return False
    return bool(p <= 0.10)


def gate_g5(neighbour_pairs, frozen_sharpe, frozen_drawdown):
    good = sum(1 for sh, dd in neighbour_pairs
               if float(sh) > float(frozen_sharpe)
               and float(dd) < float(frozen_drawdown))
    return bool(good >= 3)


def verdict(chosen, gates):
    if chosen is None:
        return "NO IMPROVEMENT"
    if gates is None:
        return "NOT CONFIRMED"
    if all(bool(gates.get(k, False)) for k in ("G1", "G2", "G3", "G4", "G5")):
        return "IMPROVES"
    if all(bool(gates.get(k, False)) for k in ("G1", "G2", "G4")):
        return "PROMISING"
    return "NOT CONFIRMED"


# ----------------------------------------------------------- placebos/top-trades
def multiplier_series(q, m):
    """Size multiplier per decision: m/q where frozen q != 0, neutral 1.0 at q == 0."""
    q = np.asarray(q, dtype=float)
    m = np.asarray(m, dtype=float)
    f = np.ones(len(q), dtype=float)
    mask = q != 0.0
    f[mask] = m[mask] / q[mask]
    return f


def placebo_positions(q, f, shift_dec):
    q = np.asarray(q, dtype=float)
    fs = np.roll(np.asarray(f, dtype=float), int(shift_dec))
    return np.sign(q) * np.minimum(1.0, np.abs(q) * fs)


def placebo_sharpes(q, f, R, fu, shifts_days, cost_bps=6.5):
    out = []
    for k in shifts_days:
        mp = placebo_positions(q, f, 6 * int(k))
        x = ev.pnl_series(mp, R, fu, cost_bps=cost_bps)
        out.append(float(ev.stats(x)[1]))
    return np.array(out, dtype=float)


def top_trades(records, n=10):
    return sorted(records, key=lambda r: (-float(r["pnl"]), int(r["a"])))[:int(n)]


# --------------------------------------------------- reproduction / order guard
def check_reproduction_metrics(observed, expected, expected_trades=None, tol=0.02):
    dc.check_reproduction(observed, expected, tol=tol)
    if expected_trades is not None:
        if "trades" not in observed:
            raise dc.ReproductionError("missing metric trades")
        if int(observed["trades"]) != int(expected_trades):
            raise dc.ReproductionError(
                f"trades: observed {observed['trades']} vs expected {expected_trades}")
    return True


def load_selection_for_oos(selection_path):
    return dc.load_selection_checked(selection_path)


def run_ordered(selection_path, reproduce_fn, insample_fn, oos_fn, timestamp=None):
    """Reproduction -> IN SAMPLE -> timestamped selection file -> OUT OF SAMPLE."""
    reproduction = reproduce_fn()
    insample = insample_fn()
    sel = select_rule(insample)
    written = dc.write_selection(selection_path, sel, timestamp=timestamp)
    payload = load_selection_for_oos(selection_path)
    oos = oos_fn(payload)
    return {"reproduction": reproduction, "insample": insample,
            "selection": payload, "written": written, "oos": oos}
