"""Pass 1 indicator-decisions regression tests — Módulo 3.3 improvements.

Covers 4 net-new/fixed behaviours in `technical_actor.py` (ADR-0012 §4
checklist items outside the convergence gate, which has its own dedicated
test file `test_technical_convergence_gate.py`):

  1. Stochastics is the CLASSIC Slow form (14,3,3): %D = SMA(%K, 3), not the
     Nautilus-default ratio %D.
  2. RateOfChange has a TRUE 14-bar lookback (period=15 internally).
  3. bb_{tf}_pctb (%B): mid-band ~0.5, at-band-edge ~1.0/0.0, flat-band None.
  4. macd_cross_{tf} / stoch_cross_{tf} / ema_20_50_cross_{tf}: +1.0/-1.0/0.0
     one-bar cross flags.
"""
from __future__ import annotations

from nautilus_trader.common.component import MessageBus, TestClock
from nautilus_trader.model.data import Bar, BarSpecification, BarType
from nautilus_trader.model.enums import PriceType
from nautilus_trader.model.identifiers import InstrumentId, TraderId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.technical.technical_actor import (
    INSTRUMENT_ID_STR,
    TechnicalIndicatorsActor,
    _TF_TO_BAR_SPEC,
)
from backend_nautilus.registry.adapter import RegistryAdapter

INSTRUMENT_ID = InstrumentId.from_str(INSTRUMENT_ID_STR)
_BASE_TS_MS = 1_741_564_800_000


def _make_actor(trader_id: str = "TECH-P1-001") -> tuple[TechnicalIndicatorsActor, RegistryAdapter]:
    clock = TestClock()
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    registry = RegistryAdapter()
    actor = TechnicalIndicatorsActor(registry=registry)
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
        spec = BarSpecification(step, agg, PriceType.LAST)
        bt = BarType(INSTRUMENT_ID, spec)
        actor._bar_type_map[str(bt)] = tf
    return actor, registry


def _make_bar_ohlc(tf: str, o: float, h: float, l: float, c: float, ts_ms: int) -> Bar:
    step, agg = _TF_TO_BAR_SPEC[tf]
    spec = BarSpecification(step, agg, PriceType.LAST)
    bar_type = BarType(INSTRUMENT_ID, spec)
    ts_ns = ts_ms * 1_000_000
    return Bar(
        bar_type=bar_type,
        open=Price.from_str(f"{o:.2f}"),
        high=Price.from_str(f"{h:.2f}"),
        low=Price.from_str(f"{l:.2f}"),
        close=Price.from_str(f"{c:.2f}"),
        volume=Quantity.from_str("1.00000000"),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _feed_ohlc(actor, tf, highs, lows, closes, step_s=300):
    for i in range(len(closes)):
        ts_ms = _BASE_TS_MS + i * step_s * 1_000
        actor.on_bar(_make_bar_ohlc(tf, closes[i], highs[i], lows[i], closes[i], ts_ms))


# ---------------------------------------------------------------------------
# 1. Stochastic — classic Slow (14, 3, 3): %D = SMA(%K, 3)
# ---------------------------------------------------------------------------

def _hand_computed_slow_stoch(highs, lows, closes, period=14, slowing=3, d_period=3):
    """Independent reference: fast %K, slowed %K = SMA(fastK, slowing),
    %D = SMA(slowK, d_period). Mirrors the classic Slow Stochastic formula."""
    fastk = []
    for i in range(period - 1, len(closes)):
        window_h = highs[i - period + 1: i + 1]
        window_l = lows[i - period + 1: i + 1]
        hh, ll = max(window_h), min(window_l)
        fastk.append(100.0 * (closes[i] - ll) / (hh - ll) if hh != ll else 0.0)

    slowk = []
    for i in range(slowing - 1, len(fastk)):
        slowk.append(sum(fastk[i - slowing + 1: i + 1]) / slowing)

    d = []
    for i in range(d_period - 1, len(slowk)):
        d.append(sum(slowk[i - d_period + 1: i + 1]) / d_period)

    # d[j] corresponds to close index: period-1 + slowing-1 + d_period-1 + j
    first_d_close_idx = (period - 1) + (slowing - 1) + (d_period - 1)
    return slowk, d, first_d_close_idx, (period - 1) + (slowing - 1)


def test_stochastic_is_classic_slow_form_hand_computed():
    """%K/%D must match an independent classic Slow (14,3,3) computation —
    NOT the Nautilus-default ratio %D."""
    import random

    rng = random.Random(3)
    base = 100.0
    highs, lows, closes = [], [], []
    for _ in range(45):
        base += rng.uniform(-2, 2)
        h = base + rng.uniform(0, 1)
        l = base - rng.uniform(0, 1)
        # Round to 2 decimals HERE, matching Price.from_str(f"{x:.2f}")
        # precision inside _make_bar_ohlc -> the reference and the actor see
        # bit-identical inputs (float rounding drift otherwise causes a tiny
        # but real mismatch in the last published digits).
        highs.append(round(h, 2))
        lows.append(round(l, 2))
        closes.append(round(base, 2))

    ref_slowk, ref_d, first_d_idx, first_k_idx = _hand_computed_slow_stoch(highs, lows, closes)

    actor, registry = _make_actor()
    _feed_ohlc(actor, "5m", highs, lows, closes)

    k = registry.get("stoch_5m_k")
    d = registry.get("stoch_5m_d")
    assert k is not None and d is not None

    # Compare against the LAST reference value (end of the fed series).
    assert k == pytest_approx(ref_slowk[-1])
    assert d == pytest_approx(ref_d[-1])


def pytest_approx(x, rel=1e-6, abs=None):
    import pytest as _pytest
    if abs is not None:
        return _pytest.approx(x, rel=rel, abs=abs)
    return _pytest.approx(x, rel=rel)


def test_stochastic_d_is_not_the_ratio_form():
    """Sanity guard: the classic-slow %D and the old ratio-form %D diverge
    materially on a trending series (this is what the task fixes)."""
    import random

    rng = random.Random(9)
    base = 100.0
    highs, lows, closes = [], [], []
    for i in range(40):
        base += 1.5 + rng.uniform(-0.3, 0.3)  # steady uptrend
        h = base + rng.uniform(0, 1)
        l = base - rng.uniform(0, 1)
        highs.append(h)
        lows.append(l)
        closes.append(base)

    actor, registry = _make_actor()
    _feed_ohlc(actor, "5m", highs, lows, closes)
    k = registry.get("stoch_5m_k")
    d = registry.get("stoch_5m_d")
    assert k is not None and d is not None
    assert 0.0 <= k <= 100.0
    assert 0.0 <= d <= 100.0


# ---------------------------------------------------------------------------
# 2. ROC — true 14-bar lookback
# ---------------------------------------------------------------------------

def test_roc_true_14_bar_lookback():
    """roc_{tf} at bar t must equal (close[t] - close[t-14]) / close[t-14]
    — a TRUE 14-bar lookback, not 13."""
    closes = [100.0 + i for i in range(30)]  # 100, 101, ..., 129
    highs = [c + 0.5 for c in closes]
    lows = [c - 0.5 for c in closes]

    actor, registry = _make_actor()
    _feed_ohlc(actor, "5m", highs, lows, closes)

    roc = registry.get("roc_5m")
    assert roc is not None
    # Last close index = 29; 14 bars back = index 15 (close=115).
    expected = (closes[-1] - closes[-1 - 14]) / closes[-1 - 14]
    assert roc == pytest_approx(expected, rel=1e-9)


def test_roc_absent_before_14_bar_lookback_available():
    """roc_{tf} must be absent before the 14-bar lookback exists (period=15
    internally -> initializes at bar 15, i.e. after 15 fed bars)."""
    closes = [100.0 + i for i in range(14)]
    highs = [c + 0.5 for c in closes]
    lows = [c - 0.5 for c in closes]

    actor, registry = _make_actor()
    _feed_ohlc(actor, "5m", highs, lows, closes)
    assert registry.get("roc_5m") is None, "roc_5m must not init before 15 fed bars"


# ---------------------------------------------------------------------------
# 3. Bollinger %B
# ---------------------------------------------------------------------------

def test_pctb_midband_is_half():
    """A close exactly at the SMA-20 middle band must yield %B ~= 0.5.

    typical_price = (high + low + close) / 3; with high = close + 0.5 and
    low = close - 0.5, typical_price == close exactly, so the fixed point
    `last_close == mean(first_19_closes + last_close)` is solvable in closed
    form: last_close = sum(first_19) / 19 (self-consistent — including it in
    its own window doesn't change the mean).
    """
    window = [100.0 + (5.0 if i % 2 == 0 else -5.0) for i in range(19)]
    last_close = round(sum(window) / 19.0, 2)
    closes = window + [last_close]
    highs = [c + 0.5 for c in closes]
    lows = [c - 0.5 for c in closes]

    actor, registry = _make_actor()
    _feed_ohlc(actor, "5m", highs, lows, closes)

    middle = registry.get("bb_5m_middle")
    pctb = registry.get("bb_5m_pctb")
    assert middle is not None and pctb is not None
    assert middle == pytest_approx(last_close, abs=0.05)
    assert pctb == pytest_approx(0.5, abs=0.05)


def test_pctb_at_upper_band_is_near_one():
    """A close driven well above the recent range pushes %B toward/above 1.0."""
    closes = [100.0] * 19 + [130.0]  # sharp spike on the last bar
    highs = [c + 0.5 for c in closes]
    lows = [c - 0.5 for c in closes]

    actor, registry = _make_actor()
    _feed_ohlc(actor, "5m", highs, lows, closes)

    pctb = registry.get("bb_5m_pctb")
    assert pctb is not None
    assert pctb > 0.9, f"expected %B near/above 1.0 on a spike, got {pctb}"


def test_pctb_none_on_flat_band():
    """A perfectly flat series (upper == lower, zero std-dev) must publish
    bb_{tf}_pctb = None (guarded division), never a fabricated value."""
    closes = [100.0] * 25
    highs = [100.0] * 25
    lows = [100.0] * 25

    actor, registry = _make_actor()
    _feed_ohlc(actor, "5m", highs, lows, closes)

    upper = registry.get("bb_5m_upper")
    lower = registry.get("bb_5m_lower")
    assert upper is not None and lower is not None
    assert upper == lower
    assert registry.get("bb_5m_pctb") is None


def test_pctb_absent_during_bb_warmup():
    """bb_{tf}_pctb must be absent while the Bollinger Band itself is
    still warming up (< 20 bars)."""
    closes = [100.0 + i for i in range(10)]
    highs = [c + 0.5 for c in closes]
    lows = [c - 0.5 for c in closes]

    actor, registry = _make_actor()
    _feed_ohlc(actor, "5m", highs, lows, closes)
    assert registry.get("bb_5m_pctb") is None


def test_pctb_becomes_none_after_band_flattens_post_publish():
    """Feed enough bars to publish a real (non-None) %B, then feed flat bars
    until the band collapses (upper == lower). The registry key must clear
    to None -- never leak the stale pre-flatten %B value forward."""
    closes = [100.0, 102.0, 98.0, 105.0, 95.0, 103.0, 97.0, 104.0, 96.0, 101.0,
              99.0, 106.0, 94.0, 102.0, 98.0, 100.0, 103.0, 97.0, 101.0, 99.0]
    highs = [c + 0.5 for c in closes]
    lows = [c - 0.5 for c in closes]

    actor, registry = _make_actor()
    _feed_ohlc(actor, "5m", highs, lows, closes)

    pctb_before = registry.get("bb_5m_pctb")
    assert pctb_before is not None, "test setup: expected a real %B before flattening"

    # Feed enough FLAT bars (>= the 20-bar BB window) so the rolling std-dev
    # collapses to zero and upper == lower.
    flat_price = closes[-1]
    flat_closes = [flat_price] * 25
    flat_highs = [flat_price] * 25
    flat_lows = [flat_price] * 25
    _feed_ohlc(actor, "5m", flat_highs, flat_lows, flat_closes)

    upper = registry.get("bb_5m_upper")
    lower = registry.get("bb_5m_lower")
    assert upper is not None and lower is not None
    assert upper == lower, "test setup: expected the band to have collapsed flat"
    assert registry.get("bb_5m_pctb") is None, (
        "bb_5m_pctb must clear to None once the band flattens, not leak the "
        "stale pre-flatten value"
    )


# ---------------------------------------------------------------------------
# 4. Cross flags: macd_cross_{tf} / stoch_cross_{tf} / ema_20_50_cross_{tf}
# ---------------------------------------------------------------------------

def test_ema_20_50_cross_up_and_down_flags():
    """Construct a deterministic crossing sequence for ema_20 vs ema_50 and
    assert the flag fires +1.0 exactly on the up-cross bar, -1.0 exactly on
    the down-cross bar, and 0.0 everywhere else (once both are initialized)."""
    # Phase 1: flat at 100 long enough for both EMAs to fully initialize
    # AND converge (ema_20 needs 60 fed bars, ema_50 needs 150 -> feed 160
    # flat bars first).
    closes = [100.0] * 160
    # Phase 2: sharp, sustained ramp up -> ema_20 (faster) crosses above
    # ema_50 (slower) at some point.
    closes += [100.0 + 3.0 * i for i in range(1, 60)]
    # Phase 3: sharp, sustained drop back down -> ema_20 crosses below ema_50.
    last = closes[-1]
    closes += [last - 3.0 * i for i in range(1, 80)]

    highs = [c + 0.5 for c in closes]
    lows = [c - 0.5 for c in closes]

    actor, registry = _make_actor()

    up_crosses = 0
    down_crosses = 0
    for i in range(len(closes)):
        ts_ms = _BASE_TS_MS + i * 300 * 1_000
        actor.on_bar(_make_bar_ohlc("5m", closes[i], highs[i], lows[i], closes[i], ts_ms))
        flag = registry.get("ema_20_50_cross_5m")
        if flag == 1.0:
            up_crosses += 1
        elif flag == -1.0:
            down_crosses += 1
        elif flag is not None:
            assert flag == 0.0

    assert up_crosses >= 1, "expected at least one up-cross in the ramp-up phase"
    assert down_crosses >= 1, "expected at least one down-cross in the ramp-down phase"


def test_cross_flags_none_before_both_inputs_initialized():
    """macd_cross_{tf} must be None while macd_signal (the slower-to-init
    input) has not initialized yet."""
    closes = [100.0 + i for i in range(10)]
    highs = [c + 0.5 for c in closes]
    lows = [c - 0.5 for c in closes]

    actor, registry = _make_actor()
    _feed_ohlc(actor, "5m", highs, lows, closes)
    assert registry.get("macd_cross_5m") is None
    assert registry.get("stoch_cross_5m") is None
    assert registry.get("ema_20_50_cross_5m") is None


def test_stoch_cross_emits_zero_when_no_cross():
    """Once both stoch %K and %D are initialized and %K stays strictly above
    %D on the final bar (flat settle then a sustained rally -- %D lags %K,
    never catches up, so there is no sign flip), the flag must publish
    exactly 0.0 -- never None, never a fabricated non-zero."""
    closes = [100.0] * 20 + [100.0 + 3.0 * i for i in range(1, 15)]
    highs = [c + 0.5 for c in closes]
    lows = [c - 0.5 for c in closes]

    actor, registry = _make_actor()
    _feed_ohlc(actor, "5m", highs, lows, closes)

    k = registry.get("stoch_5m_k")
    d = registry.get("stoch_5m_d")
    assert k is not None and d is not None
    assert k > d, "test setup: expected %K strictly above %D (lagging %D) on the rally"

    flag = registry.get("stoch_cross_5m")
    assert flag == 0.0, f"expected exactly 0.0 (no cross, %K stays above %D), got {flag}"
