"""Causality / boundary tests for the zone-flow feature helpers."""
from __future__ import annotations

import numpy as np
import pytest

from backend_nautilus.analysis.zone_flow.engine import (
    _day_flow_features, null_admit,
)
from backend_nautilus.analysis.zone_flow.inputs import FootprintDay


def _make_day(seed: int, scale: float = 1.0) -> FootprintDay:
    rng = np.random.default_rng(seed)
    buy = rng.uniform(0.5, 5.0, 1440) * scale
    sell = rng.uniform(0.5, 5.0, 1440) * scale
    buy_t = rng.uniform(0.1, 3.0, (4, 1440)) * scale
    sell_t = rng.uniform(0.1, 3.0, (4, 1440)) * scale
    return FootprintDay(True, buy, sell, buy_t, sell_t, {})


def test_day_flow_features_bar_k_unchanged_when_flow_after_5k_plus_5_replaced():
    previous = _make_day(11)
    current = _make_day(12)
    baseline = _day_flow_features(previous, current)
    k = 100
    cutoff = 5 * k + 5
    buy = current.buy.copy()
    sell = current.sell.copy()
    buy_t = current.buy_t.copy()
    sell_t = current.sell_t.copy()
    after = np.arange(1440) > cutoff
    buy[after] = 999.0
    sell[after] = 1.0
    buy_t[:, after] = 999.0
    sell_t[:, after] = 1.0
    poisoned = FootprintDay(True, buy, sell, buy_t, sell_t, {})
    modified = _day_flow_features(previous, poisoned)
    for base_arr, mod_arr in zip(baseline, modified):
        if np.isnan(base_arr[k]):
            assert np.isnan(mod_arr[k])
        else:
            assert mod_arr[k] == pytest.approx(base_arr[k])
    # The poison is real: the next bar's 15m window includes minutes after
    # the cutoff and must differ.
    assert not np.isclose(modified[0][k + 1], baseline[0][k + 1],
                          equal_nan=True)


def test_prior_2h_delta_is_5k_minus_120_to_5k_and_excludes_touch_bar():
    previous = _make_day(21)
    current = _make_day(22)
    features = _day_flow_features(previous, current)
    prior_delta = features[3]
    k = 120
    start = 5 * k - 120
    end = 5 * k
    expected = float(np.sum(current.buy[start:end] - current.sell[start:end]))
    assert prior_delta[k] == pytest.approx(expected)

    # Mutating the touch bar [5k, 5k+5) must not change the prior window.
    buy = current.buy.copy()
    sell = current.sell.copy()
    buy[end:end + 5] = 1000.0
    sell[end:end + 5] = 1.0
    mutated = FootprintDay(True, buy, sell, current.buy_t,
                           current.sell_t, {})
    changed = _day_flow_features(previous, mutated)
    assert changed[3][k] == pytest.approx(prior_delta[k])


def test_null_admit_entries_5_10_11_admits_5_and_11():
    candidates = [
        {'entry_rel': 5, 'block_until_rel': 10, 'net_bps': 1.0,
         'valid': True},
        {'entry_rel': 10, 'block_until_rel': 20, 'net_bps': 2.0,
         'valid': True},
        {'entry_rel': 11, 'block_until_rel': 30, 'net_bps': 3.0,
         'valid': True},
    ]
    admitted = null_admit(candidates)
    assert [item['entry_rel'] for item in admitted] == [5, 11]
