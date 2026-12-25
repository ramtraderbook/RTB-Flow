"""Pure, causal primitives for the V10 maker execution study.

No model, LightGBM or scikit-learn imports: importable from the Nautilus test
venv. Reuses the unmodified V5/V6 modules (`stress/evaluate.py`,
`drought/drought_core.py`) by import. Formulas and choices follow
scripts/research/btc_multi_signal/maker/DECISIONS.md.
"""

from __future__ import annotations

from pathlib import Path
import sys

import numpy as np

_HERE = Path(__file__).resolve().parent
_STRESS_DIR = _HERE.parent / "stress"
_DROUGHT_DIR = _HERE.parent / "drought"
for _p in (str(_STRESS_DIR), str(_DROUGHT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import evaluate as ev  # noqa: E402
import drought_core as _dc  # noqa: E402

# Order guard helpers reused unmodified from the V6 drought core.
OrderViolation = _dc.OrderViolation
ReproductionError = _dc.ReproductionError
write_selection = _dc.write_selection
load_selection_checked = _dc.load_selection_checked
compute_b_after_selection = _dc.compute_b_after_selection
check_reproduction = _dc.check_reproduction

POLICIES = ("P1", "P2", "P3", "P4")
POLICY_HORIZON_MIN = {"P1": 15, "P2": 60, "P3": 240, "P4": 60}

REF_COST_BPS = 6.5
MAKER_FEE_BPS = 2.0
TAKER_FEE_BPS = 5.0
TAKER_SLIP_BPS = 1.5
BASE_PENETRATION_BPS = 0.5
STRESS_PENETRATION_BPS = 2.0
MINUTE_DECISION_OFFSET = 5
PERIOD_MINUTES = 240


class MinuteBars:
    """Open/high/low arrays indexed by absolute minute (minute 0 = 2020-01-01 UTC)."""

    def __init__(self, opens, highs, lows, start_minute=0):
        self.open = np.asarray(opens, dtype=float)
        self.high = np.asarray(highs, dtype=float)
        self.low = np.asarray(lows, dtype=float)
        if not (len(self.open) == len(self.high) == len(self.low)):
            raise ValueError("open/high/low length mismatch")
        self.start = int(start_minute)

    def _pos(self, minute):
        return int(minute) - self.start

    def fill_bar(self, minute):
        i = self._pos(minute)
        if i < 0 or i >= len(self.high):
            return None
        high = self.high[i]
        low = self.low[i]
        if not (np.isfinite(high) and np.isfinite(low)):
            return None
        return float(high), float(low)

    def open_at(self, minute):
        i = self._pos(minute)
        if i < 0 or i >= len(self.open):
            return None
        value = self.open[i]
        if not np.isfinite(value):
            return None
        return float(value)


def cost_saving(delta, ref_price, fill_price, is_taker,
                maker_fee_bps=MAKER_FEE_BPS,
                taker_fee_bps=TAKER_FEE_BPS,
                taker_slip_bps=TAKER_SLIP_BPS):
    """Net cost and saving in bps for one change (signed buy/sell convention)."""
    delta = float(delta)
    if delta == 0.0:
        return 0.0, 0.0
    side = 1.0 if delta > 0.0 else -1.0
    ref_price = float(ref_price)
    fill_price = float(fill_price)
    if is_taker:
        fee = float(taker_fee_bps)
        slip = float(taker_slip_bps)
    else:
        fee = float(maker_fee_bps)
        slip = 0.0
    price_term = side * ((fill_price / ref_price - 1.0) * 1e4)
    net_cost = fee + slip + price_term
    saving = REF_COST_BPS - net_cost
    return float(net_cost), float(saving)


def _empty_order(delta, ref_price, decision_minute, policy, status="none"):
    return {
        "delta": float(delta),
        "side": 0.0 if delta == 0.0 else float(1.0 if delta > 0.0 else -1.0),
        "weight": float(abs(delta)),
        "ref_price": float(ref_price),
        "decision_minute": int(decision_minute),
        "posting_minute": int(decision_minute) + MINUTE_DECISION_OFFSET,
        "policy": str(policy),
        "status": str(status),
        "fill_type": None,
        "fill_price": None,
        "fill_minute": None,
        "deadline_minute": None,
        "net_cost_bps": None,
        "saving_bps": None,
        "fee_bps": None,
        "slip_bps": None,
        "explicit_cost_bps": 0.0,
        "held_start": None,
        "held_end": None,
        "target": None,
    }


def _deadline_open(bars, deadline, limit_minute, fallback):
    """First available minute open at/after deadline and before limit_minute."""
    m = int(deadline)
    stop = max(m, int(limit_minute))
    while m < stop:
        value = bars.open_at(m)
        if value is not None:
            return value, m
        m += 1
    return float(fallback), int(deadline)


def simulate_order(delta, ref_price, decision_minute, bars, policy,
                   penetration_bps=BASE_PENETRATION_BPS,
                   maker_fee_bps=MAKER_FEE_BPS,
                   taker_fee_bps=TAKER_FEE_BPS,
                   taker_slip_bps=TAKER_SLIP_BPS,
                   final_period=False,
                   period_end_minute=None):
    """Simulate one change order under policy P1/P2/P3/P4 (or TAKER proof)."""
    if policy not in ("P1", "P2", "P3", "P4", "TAKER"):
        raise ValueError(f"unknown policy {policy!r}")
    delta = float(delta)
    ref_price = float(ref_price)
    decision_minute = int(decision_minute)
    posting = decision_minute + MINUTE_DECISION_OFFSET
    if delta == 0.0:
        rec = _empty_order(0.0, ref_price, decision_minute, policy, "none")
        rec["deadline_minute"] = posting + POLICY_HORIZON_MIN.get(policy, 0)
        return rec

    side = 1.0 if delta > 0.0 else -1.0
    weight = abs(delta)

    if policy == "TAKER":
        # Proof policy: taker at the minute-5 open with 6.5 bps.
        rec = _empty_order(delta, ref_price, decision_minute, policy, "taker")
        rec.update(fill_type="taker", fill_price=ref_price,
                   fill_minute=posting, deadline_minute=posting,
                   fee_bps=float(taker_fee_bps),
                   slip_bps=float(taker_slip_bps))
        net, saving = cost_saving(delta, ref_price, ref_price, True,
                                  maker_fee_bps, taker_fee_bps, taker_slip_bps)
        rec["net_cost_bps"] = net
        rec["saving_bps"] = saving
        rec["explicit_cost_bps"] = (float(taker_fee_bps) + float(taker_slip_bps)) * weight
        return rec

    horizon = POLICY_HORIZON_MIN[policy]
    deadline = posting + horizon
    if period_end_minute is not None:
        deadline = min(deadline, int(period_end_minute))
    deadline = max(deadline, posting + 1)

    windows = []
    if policy == "P4":
        for k in range(4):
            s = posting + 15 * k
            e = min(posting + 15 * (k + 1), deadline)
            if s < e:
                windows.append((k, s, e))
    else:
        windows.append((0, posting, deadline))

    is_maker = False
    fill_price = None
    fill_minute = None
    for k, start, end in windows:
        if policy == "P4" and k > 0:
            limit = bars.open_at(start)
            if limit is None:
                continue  # missing re-post open: skip this window (declared)
        else:
            limit = ref_price
        for m in range(int(start), int(end)):
            bar = bars.fill_bar(m)
            if bar is None:
                continue
            high, low = bar
            if side > 0.0:
                # inclusive exact penetration boundary, exact float threshold
                if low <= limit * (1.0 - penetration_bps * 1e-4):
                    is_maker = True
                else:
                    continue
            else:
                if high >= limit * (1.0 + penetration_bps * 1e-4):
                    is_maker = True
                else:
                    continue
            fill_price = float(limit)
            fill_minute = int(m)
            break
        if is_maker:
            break

    if is_maker:
        rec = _empty_order(delta, ref_price, decision_minute, policy, "maker")
        rec.update(fill_type="maker", fill_price=fill_price,
                   fill_minute=fill_minute, deadline_minute=deadline,
                   fee_bps=float(maker_fee_bps), slip_bps=0.0)
        net, saving = cost_saving(delta, ref_price, fill_price, False,
                                  maker_fee_bps, taker_fee_bps, taker_slip_bps)
        rec["net_cost_bps"] = net
        rec["saving_bps"] = saving
        rec["explicit_cost_bps"] = float(maker_fee_bps) * weight
        return rec

    if policy == "P3" and not final_period:
        rec = _empty_order(delta, ref_price, decision_minute, policy, "carried")
        rec.update(deadline_minute=deadline)
        return rec

    # Unfilled at deadline: taker at the deadline-minute open (or fallback).
    end_limit = int(period_end_minute) if period_end_minute is not None else deadline + 1
    price, actual_minute = _deadline_open(bars, deadline, end_limit, ref_price)
    rec = _empty_order(delta, ref_price, decision_minute, policy, "taker")
    rec.update(fill_type="taker", fill_price=price,
               fill_minute=actual_minute, deadline_minute=deadline,
               fee_bps=float(taker_fee_bps), slip_bps=float(taker_slip_bps))
    net, saving = cost_saving(delta, ref_price, price, True,
                              maker_fee_bps, taker_fee_bps, taker_slip_bps)
    rec["net_cost_bps"] = net
    rec["saving_bps"] = saving
    rec["explicit_cost_bps"] = (float(taker_fee_bps) + float(taker_slip_bps)) * weight
    return rec


def _funding_sum(funding_minutes, cum, lo, hi):
    if len(funding_minutes) == 0 or int(hi) <= int(lo):
        return 0.0
    i0 = int(np.searchsorted(funding_minutes, int(lo), side="left"))
    i1 = int(np.searchsorted(funding_minutes, int(hi), side="left"))
    return float(cum[i1] - cum[i0])


def simulate_strategy(decision_minutes, period_end_minutes, ref_prices,
                      end_ref_prices, target_positions, bars,
                      funding_minutes=None, funding_rates=None,
                      policy="P1",
                      penetration_bps=BASE_PENETRATION_BPS,
                      maker_fee_bps=MAKER_FEE_BPS,
                      taker_fee_bps=TAKER_FEE_BPS,
                      taker_slip_bps=TAKER_SLIP_BPS):
    """Simulate a policy over decisions with actual fills/times and funding."""
    decisions = np.asarray(decision_minutes, dtype=np.int64)
    ends = np.asarray(period_end_minutes, dtype=np.int64)
    refs = np.asarray(ref_prices, dtype=float)
    end_refs = np.asarray(end_ref_prices, dtype=float)
    targets = np.asarray(target_positions, dtype=float)
    n = len(decisions)
    if not (len(ends) == len(refs) == len(end_refs) == len(targets) == n):
        raise ValueError("strategy input length mismatch")
    if funding_minutes is None:
        fmin = np.array([], dtype=np.int64)
        cum = np.array([0.0])
    else:
        fmin = np.asarray(funding_minutes, dtype=np.int64)
        rates = (np.zeros(len(fmin)) if funding_rates is None
                 else np.asarray(funding_rates, dtype=float))
        if len(rates) != len(fmin):
            raise ValueError("funding length mismatch")
        if len(fmin) > 1 and np.any(np.diff(fmin) < 0):
            order = np.argsort(fmin, kind="stable")
            fmin, rates = fmin[order], rates[order]
        cum = np.concatenate([[0.0], np.cumsum(rates)])

    pnl = np.empty(n, dtype=float)
    held_after = np.empty(n, dtype=float)
    orders = []
    held = 0.0

    for j in range(n):
        dec = int(decisions[j])
        post = dec + MINUTE_DECISION_OFFSET
        end = int(ends[j])
        r_cur = float(refs[j])
        r_next = float(end_refs[j])
        target = float(targets[j])
        delta = target - held

        if delta == 0.0:
            order = _empty_order(0.0, r_cur, dec, policy, "none")
            order["deadline_minute"] = post
        else:
            order = simulate_order(
                delta, r_cur, dec, bars, policy,
                penetration_bps=penetration_bps,
                maker_fee_bps=maker_fee_bps,
                taker_fee_bps=taker_fee_bps,
                taker_slip_bps=taker_slip_bps,
                final_period=(j == n - 1),
                period_end_minute=end,
            )
        order["index"] = j
        order["held_start"] = float(held)
        status = order["status"]

        if status in ("maker", "taker"):
            fill_price = float(order["fill_price"])
            fill_minute = int(order["fill_minute"])
            new_held = target
            price_pnl = (
                held * ((fill_price / r_cur - 1.0) * 1e4)
                + new_held * ((r_next / fill_price - 1.0) * 1e4)
            )
            cut = min(max(fill_minute, post), end)
            old_sum = _funding_sum(fmin, cum, post, cut)
            new_sum = _funding_sum(fmin, cum, cut, end)
            funding_charge = held * old_sum + new_held * new_sum
            trade_cost = float(order["explicit_cost_bps"])
        else:
            new_held = held
            price_pnl = held * ((r_next / r_cur - 1.0) * 1e4)
            funding_charge = held * _funding_sum(fmin, cum, post, end)
            trade_cost = 0.0

        order["held_end"] = float(new_held)
        order["target"] = target
        x = price_pnl - funding_charge - trade_cost
        pnl[j] = x
        held = new_held
        held_after[j] = held
        orders.append(order)

    summary = summarize_orders(orders)
    result = {
        "pnl": pnl,
        "orders": orders,
        "held_after": held_after,
        "policy": policy,
        "penetration_bps": float(penetration_bps),
        "maker_fee_bps": float(maker_fee_bps),
    }
    result.update(summary)
    return result


def _group_summary(orders):
    actual = [o for o in orders
              if o["status"] in ("maker", "taker") and o["weight"] > 0.0]
    weight = float(sum(o["weight"] for o in actual))
    saving = (float(sum(o["weight"] * o["saving_bps"] for o in actual)) / weight
              if weight > 0.0 else float("nan"))
    n = len(actual)
    n_maker = sum(1 for o in actual if o["status"] == "maker")
    return {
        "n_orders": int(n),
        "n_maker": int(n_maker),
        "n_taker": int(n - n_maker),
        "weight": weight,
        "weighted_saving": saving,
    }


def summarize_orders(orders):
    """Aggregates over actual orders; carried P3 changes are kept separate."""
    actual = [o for o in orders
              if o["status"] in ("maker", "taker") and o["weight"] > 0.0]
    carried = [o for o in orders
               if o["status"] == "carried" and o["weight"] > 0.0]
    total_w = float(sum(o["weight"] for o in actual))
    maker = [o for o in actual if o["status"] == "maker"]
    taker = [o for o in actual if o["status"] == "taker"]
    maker_w = float(sum(o["weight"] for o in maker))
    weighted_saving = (
        float(sum(o["weight"] * o["saving_bps"] for o in actual)) / total_w
        if total_w > 0.0 else float("nan")
    )

    def ws(group):
        w = float(sum(o["weight"] for o in group))
        if w <= 0.0:
            return float("nan"), w
        return float(sum(o["weight"] * o["saving_bps"] for o in group)) / w, w

    filled_saving, filled_w = ws(maker)
    unfilled_saving, unfilled_w = ws(taker)

    buckets = ((0.0, 0.10), (0.10, 0.25), (0.25, 0.50), (0.50, np.inf))
    by_size = {}
    for lo, hi in buckets:
        label = f"({lo:.2f},{hi:.2f}]" if np.isfinite(hi) else f">{lo:.2f}"
        group = [o for o in actual if lo < o["weight"] <= hi]
        if not group:
            by_size[label] = {"n_orders": 0, "weight": 0.0,
                              "weighted_saving": float("nan"),
                              "fill_rate": float("nan")}
            continue
        gs, gw = ws(group)
        nm = sum(1 for o in group if o["status"] == "maker")
        by_size[label] = {
            "n_orders": len(group), "weight": gw,
            "weighted_saving": gs,
            "fill_rate": float(nm) / float(len(group)),
        }

    entries, exits, flips = [], [], []
    for o in actual:
        h = float(o.get("held_start") or 0.0)
        d = float(o["delta"])
        if h == 0.0 or h * d > 0.0:
            entries.append(o)
        elif h * d < 0.0:
            exits.append(o)
        else:
            exits.append(o)
        if h * (h + d) < 0.0:
            flips.append(o)

    def side_summary(group):
        gs, gw = ws(group)
        nm = sum(1 for o in group if o["status"] == "maker")
        return {
            "n_orders": len(group), "weight": gw,
            "weighted_saving": gs,
            "fill_rate": (float(nm) / float(len(group))
                          if len(group) else float("nan")),
        }

    return {
        "n_orders": int(len(actual)),
        "n_maker": int(len(maker)),
        "n_taker": int(len(taker)),
        "total_weight": total_w,
        "maker_weight": maker_w,
        "taker_weight": float(total_w - maker_w),
        "fill_rate": (float(len(maker)) / float(len(actual))
                      if len(actual) else float("nan")),
        "fill_rate_weight": (maker_w / total_w
                             if total_w > 0.0 else float("nan")),
        "weighted_saving": weighted_saving,
        "carried_count": int(len(carried)),
        "carried_weight": float(sum(o["weight"] for o in carried)),
        "filled": {
            "n_orders": len(maker), "weight": filled_w,
            "weighted_saving": filled_saving,
        },
        "unfilled": {
            "n_orders": len(taker), "weight": unfilled_w,
            "weighted_saving": unfilled_saving,
        },
        "by_size": by_size,
        "entry_exit": {
            "entries": side_summary(entries),
            "exits": side_summary(exits),
            "flips": side_summary(flips),
        },
    }


# ------------------------------------------------------------------ selection/gates
def select_policy(metrics_by_policy, base_metrics, order=POLICIES):
    """Step 1 on A: saving > 0, annual >= base and Sharpe >= base; max saving."""
    base_annual = float(base_metrics["annual"])
    base_sharpe = float(base_metrics["sharpe"])
    eligible = {}
    for name in order:
        m = metrics_by_policy[name]
        eligible[name] = bool(
            float(m["weighted_saving"]) > 0.0
            and float(m["annual"]) >= base_annual
            and float(m["sharpe"]) >= base_sharpe
        )
    cands = [name for name in order if eligible.get(name, False)]
    if not cands:
        return {"chosen": None, "eligible": eligible,
                "rule": "none eligible -> NO IMPROVEMENT"}
    best = max(float(metrics_by_policy[n]["weighted_saving"]) for n in cands)
    tied = [n for n in cands
            if abs(float(metrics_by_policy[n]["weighted_saving"]) - best) <= 1e-12]
    chosen = next(n for n in order if n in tied)
    return {
        "chosen": chosen,
        "eligible": eligible,
        "highest_saving": best,
        "rule": "saving>0 and annual>=base and sharpe>=base; highest saving; ties P1..P4",
    }


def gate_e1(weighted_saving):
    return bool(float(weighted_saving) >= 1.0)


def gate_e2(p_value):
    return bool(float(p_value) <= 0.05)


def gate_e3(annual, sharpe, drawdown, base_metrics):
    return bool(
        float(annual) > float(base_metrics["annual"])
        and float(sharpe) > float(base_metrics["sharpe"])
        and float(drawdown) <= float(base_metrics["drawdown"]) + 1.0
    )


def gate_e4(yearly_savings):
    values = []
    for year in (2024, 2025, 2026):
        if year in yearly_savings:
            values.append(yearly_savings[year])
        elif str(year) in yearly_savings:
            values.append(yearly_savings[str(year)])
        else:
            return False
    return bool(all(float(v) > 0.0 for v in values))


def gate_e5(stress_saving):
    return bool(float(stress_saving) > 0.0)


def verdict(gates, chosen=True):
    if not chosen:
        return "NO IMPROVEMENT"
    if all(bool(gates.get(k, False))
           for k in ("E1", "E2", "E3", "E4", "E5")):
        return "IMPROVES"
    if (bool(gates.get("E1", False))
            and bool(gates.get("E3", False))
            and bool(gates.get("E5", False))):
        return "PROMISING"
    return "NOT CONFIRMED"


def bootstrap_month_p(order_months, weights, savings, all_months=None,
                      n_draws=10000, seed=20261225):
    """Month-block bootstrap one-sided p of weighted saving <= 0."""
    order_months = list(order_months)
    weights = np.asarray(weights, dtype=float)
    savings = np.asarray(savings, dtype=float)
    if all_months is None:
        all_months = sorted(set(order_months))
    else:
        all_months = list(all_months)
    if len(all_months) == 0:
        return float("nan")
    num = np.zeros(len(all_months), dtype=float)
    den = np.zeros(len(all_months), dtype=float)
    pos = {m: i for i, m in enumerate(all_months)}
    for m, w, s in zip(order_months, weights, savings):
        i = pos[m]
        den[i] += float(w)
        num[i] += float(w) * float(s)
    rng = np.random.default_rng(int(seed))
    idx = rng.integers(0, len(all_months), size=(int(n_draws), len(all_months)))
    boot_num = num[idx].sum(axis=1)
    boot_den = den[idx].sum(axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        boot = np.where(boot_den > 0.0, boot_num / boot_den, -np.inf)
    count = int(np.sum(boot <= 0.0))
    return float((1.0 + count) / (float(n_draws) + 1.0))
