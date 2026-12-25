"""Synthetic, pure numpy/pandas tests for the V10 maker execution study.

No real data, model imports or network access. Expected values are hand-computed
from scripts/research/btc_multi_signal/maker/DECISIONS.md.
"""

from pathlib import Path
import re
import sys

import numpy as np
import pytest

_ROOT = Path(__file__).resolve().parents[3]
_MAKER_DIR = _ROOT / "scripts" / "research" / "btc_multi_signal" / "maker"
if str(_MAKER_DIR) not in sys.path:
    sys.path.insert(0, str(_MAKER_DIR))

import maker_core as mc  # noqa: E402


def _bars(length, entries):
    """Minute arrays start at minute 0; entries maps minute -> (open, high, low)."""
    o = np.full(length, np.nan, dtype=float)
    h = np.full(length, np.nan, dtype=float)
    l = np.full(length, np.nan, dtype=float)
    for m, (oo, hh, ll) in entries.items():
        o[int(m)], h[int(m)], l[int(m)] = float(oo), float(hh), float(ll)
    return mc.MinuteBars(o, h, l, start_minute=0)


def test_touch_is_not_a_fill():
    # Buy limit 100: low touches 100 (0 bps through) in every fill minute -> no fill.
    # P1 deadline minute 20 open = 101 -> deadline taker.
    bars = _bars(80, {
        **{m: (100.0, 100.0, 100.0) for m in range(5, 20)},
        20: (101.0, 101.0, 101.0),
    })
    res = mc.simulate_order(1.0, 100.0, 0, bars, "P1")
    assert res["status"] == "taker"
    assert res["fill_minute"] == 20
    assert res["fill_price"] == 101.0
    # Sell touch at 100 also no fill -> taker at deadline open 99.
    o2, h2, l2 = np.full(80, np.nan), np.full(80, np.nan), np.full(80, np.nan)
    for m in range(5, 20):
        o2[m] = h2[m] = l2[m] = 100.0
    o2[20] = 99.0
    h2[20] = l2[20] = 99.0
    res2 = mc.simulate_order(-1.0, 100.0, 0,
                             mc.MinuteBars(o2, h2, l2, start_minute=0), "P1")
    assert res2["status"] == "taker"
    assert res2["fill_minute"] == 20
    assert res2["fill_price"] == 99.0


def test_exact_half_bps_boundary_fills_and_just_outside_does_not():
    threshold = 100.0 * (1.0 - 0.00005)  # buy at exactly 0.5 bps through limit
    o, h, l = np.full(80, np.nan), np.full(80, np.nan), np.full(80, np.nan)
    o[7] = 100.0
    h[7] = 100.5
    l[7] = threshold
    bars = mc.MinuteBars(o, h, l, start_minute=0)
    res = mc.simulate_order(1.0, 100.0, 0, bars, "P1")
    assert res["status"] == "maker"
    assert res["fill_price"] == 100.0
    assert res["fill_minute"] == 7
    # Just less than 0.5 bps through (higher low) does not fill -> deadline taker.
    o2, h2, l2 = np.full(80, np.nan), np.full(80, np.nan), np.full(80, np.nan)
    o2[7] = 100.0
    h2[7] = 100.5
    l2[7] = np.nextafter(threshold, np.inf)
    l2[20] = 100.0
    o2[20] = 100.0
    h2[20] = 100.0
    res2 = mc.simulate_order(1.0, 100.0, 0,
                             mc.MinuteBars(o2, h2, l2, start_minute=0), "P1")
    assert res2["status"] == "taker"
    # Sell exact boundary at high = 100 * (1 + 0.00005) fills.
    o3, h3, l3 = np.full(80, np.nan), np.full(80, np.nan), np.full(80, np.nan)
    o3[9] = 100.0
    h3[9] = 100.0 * (1.0 + 0.00005)
    l3[9] = 99.5
    res3 = mc.simulate_order(-1.0, 100.0, 0,
                             mc.MinuteBars(o3, h3, l3, start_minute=0), "P1")
    assert res3["status"] == "maker"
    assert res3["fill_price"] == 100.0
    assert res3["fill_minute"] == 9


def test_fill_in_last_allowed_minute_is_maker_and_deadline_minute_is_taker():
    # P1 posting minute 5; allowed fill minutes 5..19; deadline minute 20.
    o, h, l = np.full(80, np.nan), np.full(80, np.nan), np.full(80, np.nan)
    for m in range(5, 19):
        o[m], h[m], l[m] = 100.0, 100.0, 100.0  # touch only
    o[19], h[19], l[19] = 100.0, 100.0, 99.0  # last allowed minute penetrates
    o[20], h[20], l[20] = 999.0, 999.0, 999.0  # deadline open must not be used
    res = mc.simulate_order(1.0, 100.0, 0,
                            mc.MinuteBars(o, h, l, start_minute=0), "P1")
    assert res["status"] == "maker"
    assert res["fill_minute"] == 19
    assert res["fill_price"] == 100.0
    # If only the deadline minute (20) penetrates, it is not a fill minute:
    # the order is taken at minute 20 open with 6.5 bps.
    o2, h2, l2 = np.full(80, np.nan), np.full(80, np.nan), np.full(80, np.nan)
    for m in range(5, 20):
        o2[m], h2[m], l2[m] = 100.0, 100.0, 100.0
    o2[20], h2[20], l2[20] = 100.0, 100.0, 95.0
    res2 = mc.simulate_order(1.0, 100.0, 0,
                             mc.MinuteBars(o2, h2, l2, start_minute=0), "P1")
    assert res2["status"] == "taker"
    assert res2["fill_minute"] == 20
    assert res2["fill_price"] == 100.0
    assert res2["net_cost_bps"] == pytest.approx(6.5)


def test_p4_reposting_uses_new_limit_and_deadline_at_65_minutes():
    # First window [5,20) limit 100 touches only. At minute 20 open=101, re-post
    # at 101; minute 22 low=100.9 goes through 101 by >=0.5 bps but is above
    # the old 100 limit, so only the re-posted limit can fill.
    o, h, l = np.full(180, np.nan), np.full(180, np.nan), np.full(180, np.nan)
    for m in range(5, 20):
        o[m], h[m], l[m] = 100.0, 100.0, 100.0
    o[20], h[20], l[20] = 101.0, 101.0, 101.0
    o[22], h[22], l[22] = 101.0, 101.0, 100.9
    res = mc.simulate_order(1.0, 100.0, 0,
                            mc.MinuteBars(o, h, l, start_minute=0), "P4")
    assert res["status"] == "maker"
    assert res["fill_minute"] == 22
    assert res["fill_price"] == 101.0
    # All windows touch -> deadline taker at minute 65 (posting 5 + 60).
    o2, h2, l2 = np.full(180, np.nan), np.full(180, np.nan), np.full(180, np.nan)
    for m in range(5, 65):
        o2[m], h2[m], l2[m] = 100.0, 100.0, 100.0
    o2[65], h2[65], l2[65] = 102.0, 102.0, 102.0
    res2 = mc.simulate_order(1.0, 100.0, 0,
                             mc.MinuteBars(o2, h2, l2, start_minute=0), "P4")
    assert res2["status"] == "taker"
    assert res2["fill_minute"] == 65
    assert res2["fill_price"] == 102.0
    # Last allowed minute of the fourth window is 64.
    o3, h3, l3 = np.full(180, np.nan), np.full(180, np.nan), np.full(180, np.nan)
    for m in range(5, 64):
        o3[m], h3[m], l3[m] = 100.0, 100.0, 100.0
    o3[64], h3[64], l3[64] = 100.0, 100.0, 99.0
    o3[65], h3[65], l3[65] = 999.0, 999.0, 999.0
    res3 = mc.simulate_order(1.0, 100.0, 0,
                             mc.MinuteBars(o3, h3, l3, start_minute=0), "P4")
    assert res3["status"] == "maker"
    assert res3["fill_minute"] == 64
    assert res3["fill_price"] == 100.0


def test_net_cost_sign_for_buys_and_sells():
    # Buy cheaper than reference lowers cost; sell dearer lowers cost.
    c, s = mc.cost_saving(1.0, 100.0, 99.99, is_taker=False)
    assert c == pytest.approx(1.0)
    assert s == pytest.approx(5.5)
    c, s = mc.cost_saving(1.0, 100.0, 100.01, is_taker=False)
    assert c == pytest.approx(3.0)
    assert s == pytest.approx(3.5)
    c, s = mc.cost_saving(1.0, 100.0, 100.01, is_taker=True)
    assert c == pytest.approx(7.5)
    assert s == pytest.approx(-1.0)
    c, s = mc.cost_saving(-1.0, 100.0, 100.01, is_taker=False)
    assert c == pytest.approx(1.0)
    assert s == pytest.approx(5.5)
    c, s = mc.cost_saving(-1.0, 100.0, 100.01, is_taker=True)
    assert c == pytest.approx(5.5)
    assert s == pytest.approx(1.0)
    c, s = mc.cost_saving(-1.0, 100.0, 99.99, is_taker=True)
    assert c == pytest.approx(7.5)
    assert s == pytest.approx(-1.0)
    # Taker at the reference has zero saving.
    c, s = mc.cost_saving(0.5, 100.0, 100.0, is_taker=True)
    assert c == pytest.approx(6.5)
    assert s == pytest.approx(0.0)


def test_profit_by_hand_for_small_path():
    # Decision 0 at minute 0: target +1, P1 buy limit 100 (ref 100), fills at
    # minute 10 low=99. Decision 1 at minute 240: target 0 from held +1, sell
    # limit 110 (ref 110) never penetrated, deadline at minute 260 open=108.
    bars = _bars(486, {
        10: (100.0, 100.5, 99.0),
        260: (108.0, 108.0, 108.0),
    })
    res = mc.simulate_strategy(
        decision_minutes=[0, 240],
        period_end_minutes=[245, 485],
        ref_prices=[100.0, 110.0],
        end_ref_prices=[110.0, 120.0],
        target_positions=[1.0, 0.0],
        bars=bars,
        funding_minutes=[120, 360],
        funding_rates=[1.0, -0.5],
        policy="P1",
    )
    # Period 0: price +1000 bps, funding -1.0 (long at minute 120), fee 2*1.
    # Period 1: old 1 marked to sell fill 108: (108/110-1)*1e4; new 0; funding
    # on new 0 at minute 360 = 0; taker cost 6.5.
    exp0 = 1000.0 - 1.0 - 2.0
    exp1 = 1.0 * ((108.0 / 110.0 - 1.0) * 1e4) - 0.0 - 6.5
    assert res["pnl"][0] == pytest.approx(exp0, abs=1e-9)
    assert res["pnl"][1] == pytest.approx(exp1, abs=1e-9)
    o0, o1 = res["orders"]
    assert o0["status"] == "maker" and o0["weight"] == 1.0
    assert o0["fill_minute"] == 10 and o0["fill_price"] == 100.0
    assert o0["net_cost_bps"] == pytest.approx(2.0)
    assert o0["saving_bps"] == pytest.approx(4.5)
    assert o1["status"] == "taker" and o1["fill_minute"] == 260
    assert o1["fill_price"] == 108.0
    # Sell 1 below the reference: raw price move is negative; signed cost is
    # +181.818 bps, so saving = 6.5 - (6.5 + 181.818) = raw price move.
    exp_saving1 = (108.0 / 110.0 - 1.0) * 1e4
    assert o1["saving_bps"] == pytest.approx(exp_saving1, abs=1e-9)
    assert res["weighted_saving"] == pytest.approx((4.5 + exp_saving1) / 2.0)


def test_p3_carry_merges_with_next_target_without_double_charge():
    # D0 target +0.5 fills maker at 100. D1 target +1.0 (delta +0.5) unfilled by
    # deadline minute 485 -> carried; held stays +0.5 over period 1 (price and
    # funding accrue on 0.5, no cost). D2 target -0.5 (opposite sign): delta
    # from actually held +0.5 is -1.0 (not -0.5 minus unfilled +1.0), fills at
    # minute 490 at 120; the carried order is never charged/counted separately.
    bars = _bars(726, {
        10: (100.0, 100.5, 99.0),
        490: (120.0, 121.0, 119.0),
    })
    res = mc.simulate_strategy(
        decision_minutes=[0, 240, 480],
        period_end_minutes=[245, 485, 725],
        ref_prices=[100.0, 110.0, 120.0],
        end_ref_prices=[110.0, 120.0, 130.0],
        target_positions=[0.5, 1.0, -0.5],
        bars=bars,
        funding_minutes=[120, 360, 600],
        funding_rates=[1.0, 1.0, 1.0],
        policy="P3",
    )
    o0, o1, o2 = res["orders"]
    assert o0["status"] == "maker" and o0["weight"] == 0.5
    assert o1["status"] == "carried" and o1["weight"] == 0.5
    assert o1["fill_price"] is None and o1["saving_bps"] is None
    assert o2["status"] == "maker" and o2["weight"] == 1.0
    assert o2["side"] == -1.0 and o2["fill_price"] == 120.0
    # Period 0: 0.5 * 1000 bps price, funding 0.5*1.0, fee 2*0.5.
    assert res["pnl"][0] == pytest.approx(500.0 - 0.5 - 1.0, abs=1e-9)
    # Period 1: held old +0.5, price 0.5 * 909.0909..., funding 0.5*1.0, no cost.
    assert res["pnl"][1] == pytest.approx(
        0.5 * ((120.0 / 110.0 - 1.0) * 1e4) - 0.5, abs=1e-9)
    # Period 2: old +0.5 marked at 120, new -0.5 to 130; funding on -0.5 at
    # minute 600 gives +0.5; fee 2*1.0.
    exp2 = (0.5 * ((120.0 / 120.0 - 1.0) * 1e4)
            + (-0.5) * ((130.0 / 120.0 - 1.0) * 1e4)
            + 0.5 - 2.0)
    assert res["pnl"][2] == pytest.approx(exp2, abs=1e-9)
    # Only actual orders count: weights 0.5 and 1.0 (carried 0.5 excluded).
    assert res["total_weight"] == pytest.approx(1.5)
    # This 4.5 is the sealed metric, blind to carries: it excludes the carried change.
    assert res["weighted_saving"] == pytest.approx(4.5)
    assert res["carried_count"] == 1
    assert o1["net_cost_bps"] is None


def test_taker_policy_matches_frozen_pnl_series_exactly():
    # Proof engine case: TAKER fills every change at the minute-5 open with 6.5
    # bps and must equal evaluate.pnl_series on the same path.
    decision_minutes = [0, 240, 480]
    period_end_minutes = [245, 485, 725]
    refs = np.array([100.0, 110.0, 120.0])
    end_refs = np.array([110.0, 120.0, 130.0])
    targets = np.array([0.5, 1.0, -0.5])
    funding_minutes = np.array([120, 360, 600])
    funding_rates = np.array([1.0, -0.5, 0.7])
    bars = mc.MinuteBars(np.full(1, np.nan), np.full(1, np.nan),
                         np.full(1, np.nan), start_minute=0)
    res = mc.simulate_strategy(
        decision_minutes, period_end_minutes, refs, end_refs, targets,
        bars, funding_minutes, funding_rates, policy="TAKER")
    R = (end_refs / refs - 1.0) * 1e4
    fu = funding_rates  # exactly one funding event in each period
    frozen = mc.ev.pnl_series(targets, R, fu, cost_bps=6.5)
    assert np.max(np.abs(res["pnl"] - frozen)) <= 1e-9
    assert np.allclose(res["pnl"], frozen, rtol=0, atol=1e-9)


def test_selection_and_gate_boundaries():
    base = {"annual": 10.0, "sharpe": 1.0, "drawdown": 5.0}
    good = {"annual": 10.0, "sharpe": 1.0, "drawdown": 5.0}
    metrics = {
        "P1": {**good, "weighted_saving": 0.0},       # saving must be > 0
        "P2": {**good, "weighted_saving": 0.000001},  # eligible at equality
        "P3": {**good, "annual": 9.999999, "weighted_saving": 5.0},  # annual below
        "P4": {**good, "annual": 10.5, "sharpe": 1.1,
               "weighted_saving": 1.5},               # eligible, highest saving
    }
    sel = mc.select_policy(metrics, base)
    assert sel["chosen"] == "P4"
    assert sel["eligible"] == {"P1": False, "P2": True,
                               "P3": False, "P4": True}
    # Ties in saving are broken by fixed order P1 < P2 < P3 < P4.
    tied = {
        "P1": {**good, "weighted_saving": 2.0},
        "P2": {**good, "weighted_saving": 2.0},
        "P3": {**good, "weighted_saving": 2.0},
        "P4": {**good, "weighted_saving": 2.0},
    }
    assert mc.select_policy(tied, base)["chosen"] == "P1"
    # None eligible -> chosen None.
    none = {k: {**good, "weighted_saving": 0.0} for k in ("P1", "P2", "P3", "P4")}
    assert mc.select_policy(none, base)["chosen"] is None

    assert mc.gate_e1(1.0) is True
    assert mc.gate_e1(0.999999) is False
    assert mc.gate_e2(0.05) is True
    assert mc.gate_e2(0.0500001) is False
    # E3: annual and Sharpe strictly above; drawdown <= base + 1 inclusive.
    assert mc.gate_e3(10.0001, 1.0001, 6.0, base) is True
    assert mc.gate_e3(10.0, 1.0001, 5.0, base) is False
    assert mc.gate_e3(10.0001, 1.0, 5.0, base) is False
    assert mc.gate_e3(10.0001, 1.0001, 6.0000001, base) is False
    # E4: positive in each year, zero fails.
    assert mc.gate_e4({2024: 0.1, 2025: 0.1, 2026: 0.1}) is True
    assert mc.gate_e4({2024: 0.1, 2025: 0.0, 2026: 0.1}) is False
    assert mc.gate_e4({"2024": 0.1, "2025": 1e-9, "2026": 0.1}) is True
    # E5: stress saving strictly positive.
    assert mc.gate_e5(0.000001) is True
    assert mc.gate_e5(0.0) is False
    all_g = {"E1": True, "E2": True, "E3": True, "E4": True, "E5": True}
    assert mc.verdict(all_g, chosen=True) == "IMPROVES"
    prom = {"E1": True, "E2": False, "E3": True, "E4": False, "E5": True}
    assert mc.verdict(prom, chosen=True) == "PROMISING"
    for k in ("E1", "E3", "E5"):
        g = {"E1": True, "E2": True, "E3": True, "E4": True, "E5": True}
        g[k] = False
        assert mc.verdict(g, chosen=True) == "NOT CONFIRMED"
    assert mc.verdict(all_g, chosen=False) == "NO IMPROVEMENT"


def test_order_enforced_selection_timestamp_then_b(tmp_path):
    calls = []
    missing = tmp_path / "selection.json"
    with pytest.raises(mc.OrderViolation):
        mc.compute_b_after_selection(missing, lambda: calls.append("b"))
    assert calls == []
    payload = mc.write_selection(tmp_path / "selection.json",
                                 {"chosen": "P2", "eligible": {"P2": True}})
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", payload["timestamp"])
    loaded = mc.load_selection_checked(tmp_path / "selection.json")
    assert loaded["chosen"] == "P2"
    out = mc.compute_b_after_selection(
        tmp_path / "selection.json", lambda: calls.append("b") or 42)
    assert out == 42 and calls == ["b"]
    # A selection file without a valid timestamp is rejected before B.
    bad = tmp_path / "bad.json"
    bad.write_text('{"chosen": "P1"}', encoding="utf-8")
    with pytest.raises(mc.OrderViolation):
        mc.compute_b_after_selection(bad, lambda: calls.append("bad"))
    assert calls == ["b"]


def test_p3_runaway_carry_must_reduce_the_honest_saving():
    o = np.full(486, 101.0); h = np.full(486, 102.0); l = np.full(486, 101.0)
    o[5] = 100.0; l[245:] = 100.0; o[245:] = 110.0; h[245:] = 111.0
    bars = mc.MinuteBars(o, h, l)
    args = ([0, 240], [245, 485], [100.0, 110.0], [110.0, 110.0], [1.0, 1.0], bars)
    p3 = mc.simulate_strategy(*args, policy="P3")
    ref = mc.simulate_strategy(*args, policy="TAKER")
    honest = (p3["pnl"].sum() - ref["pnl"].sum()) / ref["total_weight"]
    assert p3["carried_count"] == 1
    assert honest == pytest.approx(4.5 - 1000.0)
    assert p3["weighted_saving"] == pytest.approx(4.5)
