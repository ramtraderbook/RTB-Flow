"""Gate and verdict logic for the V5 stress test (pure, no model imports)."""

import numpy as np


def gate_late(frozen_annual, late1_annual, late4_annual):
    """G1: 1 h late >= 70% of the frozen annual return, 4 h late > 0."""
    return bool(late1_annual >= 0.70 * frozen_annual and late4_annual > 0.0)


def gate_cost(annual, sharpe):
    """G2: 13 bps costs, annual >= 8 and Sharpe >= 0.5."""
    return bool(annual >= 8.0 and sharpe >= 0.5)


def gate_concentration(annual_after_5ep, annual_after_quarter):
    """G3: annual stays > 0 after removing 5 best episodes and after best quarter."""
    return bool(annual_after_5ep > 0.0 and annual_after_quarter > 0.0)


def gate_nearby(sharpes):
    """G4: >= 8 of 10 variants Sharpe >= 0.5 and median Sharpe >= 0.8."""
    arr = np.asarray(sharpes, dtype=float)
    return bool(int(np.sum(arr >= 0.5)) >= 8 and float(np.median(arr)) >= 0.8)


def gate_market_state(state_annuals, state_counts):
    """G5: >= 2 populated states positive, no populated state < -10% annualized."""
    populated = [float(state_annuals[k]) for k in state_annuals if int(state_counts[k]) > 0]
    positive = sum(1 for a in populated if a > 0.0)
    return bool(positive >= 2 and all(a >= -10.0 for a in populated))


def gate_vs_btc(strategy_sharpe, btc_sharpe, alpha_t):
    """G6: Sharpe strictly above BTC and one-sided alpha t >= 1.65."""
    return bool(strategy_sharpe > btc_sharpe and alpha_t >= 1.65)


def verdict(passed_count):
    """HOLDS = 6/6, MIXED = 5/6, FAILS = 4 or fewer."""
    passed_count = int(passed_count)
    if passed_count >= 6:
        return "HOLDS"
    if passed_count == 5:
        return "MIXED"
    return "FAILS"
