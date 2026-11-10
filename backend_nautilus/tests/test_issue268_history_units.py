"""Issue #268 (S2): Nautilus delta/cvd histories must use ONE timestamp unit (ms).

Warm-up seeds already store the klines `open_time` in milliseconds; the live
bar close used to store `period_start_ms / 1000.0` (seconds), so the published
history mixed units until the seeded bars rolled out of the deque.
"""
from __future__ import annotations

import pandas as pd
import pytest

nautilus_trader = pytest.importorskip("nautilus_trader")

from backend_nautilus.indicators.orderflow.delta import TIMEFRAMES  # noqa: E402
from backend_nautilus.tests import test_cvd_parity as cvd_h  # noqa: E402
from backend_nautilus.tests import test_delta_parity as delta_h  # noqa: E402

REPLAY_START_MS = 1_767_225_600_000  # 2026-01-01T00:00:00Z
# CVD seeds only bars at/after the current reset horizon (UTC midnight for the
# daily TFs), so its replay start sits 6 h into the day to have seedable bars.
CVD_START_MS = REPLAY_START_MS + 6 * 3_600_000
MS_FLOOR = 1_000_000_000_000  # any ms epoch after 2001 exceeds this; seconds never do


def _klines_1m(end_ms: int = REPLAY_START_MS, hours: int = 6) -> pd.DataFrame:
    n = hours * 60
    start = end_ms - n * 60_000
    rows = []
    for i in range(n):
        rows.append({
            "open_time": start + i * 60_000, "open": 90_000.0, "high": 90_010.0, "low": 89_990.0,
            "close": 90_000.0 + (i % 7), "volume": 10.0 + (i % 3), "taker_buy_volume": 6.0 + (i % 2),
            "num_trades": 100,
        })
    return pd.DataFrame(rows)


def _assert_single_unit_ms(hist: list[dict], tf: str, expected_live_start_ms: int) -> None:
    assert hist, f"{tf}: empty history"
    ts = [float(b["timestamp"]) for b in hist]
    seconds_like = [t for t in ts if t < MS_FLOOR]
    assert not seconds_like, f"{tf}: entries in SECONDS found among ms entries: {seconds_like[:3]} ... {ts[-3:]}"
    assert ts == sorted(ts) and len(set(ts)) == len(ts), f"{tf}: timestamps not strictly increasing: {ts[-5:]}"
    assert ts[-1] == float(expected_live_start_ms), (tf, ts[-1], expected_live_start_ms)
    assert ts[-2] == float(expected_live_start_ms - TIMEFRAMES[tf] * 1000), (tf, ts[-2])


@pytest.mark.parametrize("tf", ["5m", "1h"])
def test_delta_history_seed_and_live_share_ms_unit(monkeypatch, tf):
    actor, registry, clock = delta_h._make_actor()
    monkeypatch.setattr(actor, "_load_klines_df", lambda replay_start_ms=None: _klines_1m())
    delta_h._start_actor_no_warmup(actor)
    actor._seed_all(REPLAY_START_MS)
    bar_close_ms = REPLAY_START_MS + TIMEFRAMES[tf] * 1000
    actor.on_bar(delta_h._make_bar(bar_close_ms * 1_000_000, tf))
    hist = registry.get(f"delta_history_{tf}")
    _assert_single_unit_ms(hist, tf, REPLAY_START_MS)


@pytest.mark.parametrize("tf", ["5m", "1h"])
def test_cvd_history_seed_and_live_share_ms_unit(monkeypatch, tf):
    actor, registry, clock = cvd_h._make_actor()
    monkeypatch.setattr(actor, "_load_klines_bounded", lambda replay_start_ms=None: _klines_1m(CVD_START_MS))
    cvd_h._start_actor_no_warmup(actor)
    actor._seed_all_from_parquet(CVD_START_MS)
    assert list(actor._cvd_calc._history[tf]), "precondition: CVD seed produced bars"
    bar_close_ms = CVD_START_MS + TIMEFRAMES[tf] * 1000
    actor.on_bar(cvd_h._make_bar(bar_close_ms * 1_000_000, tf))
    hist = registry.get(f"cvd_history_{tf}")
    _assert_single_unit_ms(hist, tf, CVD_START_MS)
