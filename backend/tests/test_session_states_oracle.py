"""Independent oracle for study H samples (proposed by the T5 verifier, S1/S2/S4/S6)."""
import random

import pandas as pd
import pytest

from backend.probability.calendar import date_str_to_day_start_ms
from backend.probability.events.session_states import samples_for_day


@pytest.mark.parametrize("seed", range(3))
def test_session_h_against_independent_oracle(seed):
    day = "2024-01-01"
    start = date_str_to_day_start_ms(day)
    rng = random.Random(seed)
    prices = [rng.choice([85., 90., 100., 110., 115.]) for _ in range(1440)]
    df = pd.DataFrame({
        "open_time": [start + i * 60000 for i in range(1440)],
        **{name: prices for name in ("open", "high", "low", "close")},
    })
    names = ("above", "inside", "below")

    def location(x):
        return "above" if x > 110 else "below" if x < 90 else "inside"

    opening = location(prices[0])
    closes = [location(prices[i]) for i in range(4, 1440, 5)]
    visited, expected = {opening}, {}
    for i in range(287):
        visited.add(closes[i])
        key = "|".join((opening, closes[i], "+".join(x for x in names if x in visited)))
        identity = (key, str(((i + 1) * 5) // 360))
        if identity in expected:
            continue
        future = prices[(i + 1) * 5:]
        outcomes = {f"reach_{x}": x in closes[i + 1:] for x in names}
        outcomes["reach_vpoc"] = any(min(future[j:j + 5]) <= 100 <= max(future[j:j + 5]) for j in range(0, len(future), 5))
        outcomes.update({f"close_{x}": closes[-1] == x for x in names})
        expected[identity] = ("2024", outcomes)
    status, rows = samples_for_day(day, df, dict(val_1D=90, vpoc_1D=100, vah_1D=110))
    assert status == "complete"
    assert len(rows) == len(expected)
    assert {(k, b): (y, o) for k, b, y, o in rows} == expected
