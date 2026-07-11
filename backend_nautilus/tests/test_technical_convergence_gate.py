"""ADR-0012 regression — TechnicalIndicatorsActor per-(indicator, tf) converged gate.

`initialized == True` only means a recursive smoother (EMA/Wilder RMA/MACD)
has SEEDED, not that it has shed its cold-start bias (~3x the slowest
feeding period). `_publish()` / `get_indicators()` now gate on
`initialized AND fed_count >= _CONVERGE_BARS[name]` (see technical_actor.py
module docstring + `_CONVERGE_BARS`).

Contract under test:
  1. A MASKED high-TF recursive key (e.g. ema_1D_200) is None at a
     chunk-start bar (few bars fed) even once `.initialized` flips True, and
     becomes a real value once its fed-count reaches the ADR-0012 threshold.
  2. A KEEP finite-window low-TF key (e.g. rsi_5m at its recursive-but-fast
     threshold, and wma_5m_20 at its finite no-op threshold) is NOT
     over-gated — it publishes as soon as the threshold (== init window for
     finite indicators) is reached, same as before this change.
"""
from __future__ import annotations

from nautilus_trader.common.component import MessageBus, TestClock
from nautilus_trader.model.data import Bar, BarSpecification, BarType
from nautilus_trader.model.enums import PriceType
from nautilus_trader.model.identifiers import InstrumentId, TraderId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.technical.technical_actor import (
    _CONVERGE_BARS,
    INSTRUMENT_ID_STR,
    TechnicalIndicatorsActor,
    _TF_TO_BAR_SPEC,
)
from backend_nautilus.registry.adapter import RegistryAdapter

INSTRUMENT_ID = InstrumentId.from_str(INSTRUMENT_ID_STR)


def _make_actor(trader_id: str = "TECH-CONV-001") -> tuple[TechnicalIndicatorsActor, RegistryAdapter]:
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


def _make_bar(tf: str, close: float, ts_ms: int) -> Bar:
    step, agg = _TF_TO_BAR_SPEC[tf]
    spec = BarSpecification(step, agg, PriceType.LAST)
    bar_type = BarType(INSTRUMENT_ID, spec)
    ts_ns = ts_ms * 1_000_000
    high = close + 1.0
    low = max(0.01, close - 1.0)
    return Bar(
        bar_type=bar_type,
        open=Price.from_str(f"{close:.2f}"),
        high=Price.from_str(f"{high:.2f}"),
        low=Price.from_str(f"{low:.2f}"),
        close=Price.from_str(f"{close:.2f}"),
        volume=Quantity.from_str("1.00000000"),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


_STEP_S = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1D": 86400}
_BASE_TS_MS = 1_741_564_800_000  # fixed sim-time anchor (2025-03-10 00:00:00 UTC)


def _feed(actor: TechnicalIndicatorsActor, tf: str, n_bars: int, start_price: float = 95_000.0) -> None:
    """Feed n_bars synthetic (mildly trending) bars for the given TF."""
    step_s = _STEP_S[tf]
    price = start_price
    for i in range(n_bars):
        price += 3.0 * ((i % 7) - 3)  # bounded oscillation, deterministic
        price = max(1_000.0, price)
        ts_ms = _BASE_TS_MS + i * step_s * 1_000
        actor.on_bar(_make_bar(tf, price, ts_ms))


# ---------------------------------------------------------------------------
# 1. MASKED high-TF key: ema_1D_200 (converge threshold = 600 fed bars)
# ---------------------------------------------------------------------------

def test_ema_200_masked_at_chunk_start_stays_none_below_converge_threshold():
    """A chunk-start bar count (well past .initialized at 200, well below the
    ADR-0012 converge threshold of 600) must publish ema_{tf}_200 = None."""
    actor, registry = _make_actor()
    threshold = _CONVERGE_BARS["ema_200"]
    assert threshold == 600

    # Feed 1 more bar than .initialized needs (200) but far below converge (600).
    _feed(actor, "5m", 210)
    assert registry.get("ema_5m_200") is None, (
        "ema_5m_200 must stay masked (None) below its ADR-0012 converge "
        "threshold, even though the underlying EMA(200) already .initialized"
    )


def test_ema_200_publishes_once_converge_threshold_reached():
    """Once fed_count >= 600, ema_{tf}_200 must publish a real (non-None) value."""
    actor, registry = _make_actor()
    threshold = _CONVERGE_BARS["ema_200"]

    _feed(actor, "5m", threshold + 5)
    value = registry.get("ema_5m_200")
    assert value is not None, (
        f"ema_5m_200 must publish once fed_count >= {threshold} (ADR-0012 converge)"
    )
    assert isinstance(value, float)


def test_ema_200_transition_bar_exact():
    """Bit-exact transition: None at exactly (threshold - 1) fed bars, a real
    value at exactly `threshold` fed bars. Proves the gate is `>=`, not `>`."""
    actor, registry = _make_actor()
    threshold = _CONVERGE_BARS["ema_200"]

    _feed(actor, "5m", threshold - 1)
    assert registry.get("ema_5m_200") is None, (
        f"ema_5m_200 must still be None at fed_count == {threshold - 1}"
    )

    # One more bar reaches the threshold exactly.
    price = 95_000.0 + 3.0 * (((threshold - 1) % 7) - 3)
    ts_ms = _BASE_TS_MS + threshold * _STEP_S["5m"] * 1_000
    actor.on_bar(_make_bar("5m", price, ts_ms))
    assert registry.get("ema_5m_200") is not None, (
        f"ema_5m_200 must publish at fed_count == {threshold} (gate is >=)"
    )


# ---------------------------------------------------------------------------
# 2. KEEP low-TF keys — not over-gated
# ---------------------------------------------------------------------------

def test_rsi_5m_not_over_gated_publishes_at_its_own_threshold():
    """rsi_5m (recursive, converge threshold 42) must publish as soon as
    fed_count >= 42 — NOT delayed further by any other indicator's threshold."""
    actor, registry = _make_actor()
    threshold = _CONVERGE_BARS["rsi"]
    assert threshold == 42

    _feed(actor, "5m", threshold - 1)
    assert registry.get("rsi_5m") is None

    _feed(actor, "5m", 1)  # one more bar -> fed_count == 42
    assert registry.get("rsi_5m") is not None, (
        "rsi_5m must publish exactly at its own ADR-0012 converge threshold "
        "(42), not be gated by some other indicator's larger threshold"
    )


def test_wma_20_gate_is_a_no_op_vs_initialized():
    """wma_{tf}_20 is finite-window: its converge threshold EQUALS its init
    window (20), so the gate must be a strict no-op — publish the bar it
    initializes, same as before ADR-0012."""
    actor, registry = _make_actor()
    threshold = _CONVERGE_BARS["wma_20"]
    assert threshold == 20

    _feed(actor, "5m", threshold - 1)
    assert registry.get("wma_5m_20") is None, "wma_5m_20 should not init before 20 bars"

    _feed(actor, "5m", 1)
    assert registry.get("wma_5m_20") is not None, (
        "wma_5m_20 must publish immediately on its init bar (finite-window "
        "gate is a no-op vs .initialized)"
    )


def test_get_indicators_agrees_with_publish_gate():
    """get_indicators() (test/inspection API) must apply the identical gate
    as _publish() (registry) — no drift between the two read paths."""
    actor, registry = _make_actor()
    _feed(actor, "5m", 210)  # ema_200 .initialized but NOT converged

    inspected = actor.get_indicators("5m")
    assert inspected["ema_5m_200"] is None, (
        "get_indicators() must apply the same ADR-0012 gate as the registry "
        "publish path"
    )
    assert inspected["rsi_5m"] == registry.get("rsi_5m")


# ---------------------------------------------------------------------------
# 3. Cross-flag gate (ema_20_50_cross_{tf} / macd_cross_{tf}) — the existing
# cross tests in test_technical_pass1_improvements.py feed a genuine flip
# only AFTER both inputs are already converged (e.g. 160 flat bars before the
# ramp for ema_20/50), so they pass identically whether the gate is
# `_converged(...)` (ADR-0012, correct) or `.initialized`-only (regressed).
# These tests instead force a genuine sign flip INSIDE the
# initialized-but-NOT-converged window and pin the None/0.0/±1.0 contract
# across the convergence transition.
# ---------------------------------------------------------------------------

def _make_bar_ohlc_flag(tf: str, o: float, h: float, l: float, c: float, ts_ms: int) -> Bar:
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


def test_ema_20_50_cross_masked_during_convergence_window_then_pins_at_transition():
    """A genuine ema_20 vs ema_50 sign flip INSIDE the initialized-but-NOT-
    converged window (ema_20 init=20/converge=60, ema_50 init=50/converge=150)
    must NOT leak into the registry as a real cross. The FIRST converged bar
    must publish exactly 0.0 (prev_sign was reset while masked -- never a
    fabricated ±1.0 carried over from the masked pre-convergence flip). A
    later genuine flip AFTER convergence must fire ±1.0."""
    actor, registry = _make_actor()
    ind = actor._inds["5m"]
    step_s = _STEP_S["5m"]
    threshold_20 = _CONVERGE_BARS["ema_20"]
    threshold_50 = _CONVERGE_BARS["ema_50"]
    assert threshold_20 == 60 and threshold_50 == 150

    ts_ms = _BASE_TS_MS

    def _feed(close: float) -> None:
        nonlocal ts_ms
        actor.on_bar(_make_bar("5m", close, ts_ms))
        ts_ms += step_s * 1_000

    price = 100_000.0

    # Phase 0: flat until both EMAs are .initialized (ema_50 needs 50 bars).
    for _ in range(50):
        _feed(price)
    assert ind.ema_20.initialized and ind.ema_50.initialized
    assert ind.fed.get("ema_50", 0) < threshold_50, "test setup: must still be masked"

    # Phase 1: sharp sustained DROP -> ema_20 (faster) falls under ema_50.
    for _ in range(15):
        price -= 400.0
        _feed(price)
        assert registry.get("ema_20_50_cross_5m") is None, (
            "cross flag must stay masked while ema_50 has not converged"
        )
    assert ind.ema_20.value < ind.ema_50.value, (
        "test setup: expected ema_20 below ema_50 after the sustained drop"
    )

    # Phase 2: sharp sustained RISE -> genuine sign flip INSIDE the masked
    # window (fed count for ema_50 still below its 150-bar converge threshold).
    flipped_inside_window = False
    for _ in range(60):
        price += 400.0
        _feed(price)
        assert registry.get("ema_20_50_cross_5m") is None, (
            "cross flag leaked before ema_50 converged -- ADR-0012 gate regressed"
        )
        if ind.ema_20.value > ind.ema_50.value:
            flipped_inside_window = True
        if ind.fed.get("ema_50", 0) >= threshold_50 - 1:
            break
    assert flipped_inside_window, (
        "test setup: expected a genuine sign flip inside the masked window"
    )
    assert ind.fed.get("ema_50", 0) < threshold_50

    # Keep the SAME direction (no further flip) up to (but not including) the
    # FIRST converged bar.
    while ind.fed.get("ema_50", 0) < threshold_50 - 1:
        price += 10.0
        _feed(price)
        assert registry.get("ema_20_50_cross_5m") is None

    # Feed exactly the FIRST converged bar.
    price += 10.0
    _feed(price)
    assert ind.fed.get("ema_50", 0) == threshold_50
    flag = registry.get("ema_20_50_cross_5m")
    assert flag == 0.0, (
        f"first converged bar must publish exactly 0.0 (prev_sign reset), got {flag}"
    )

    # Phase 3: sustained DROP AFTER convergence -> genuine flip must fire -1.0.
    saw_down_cross = False
    for _ in range(40):
        price -= 400.0
        _feed(price)
        f = registry.get("ema_20_50_cross_5m")
        if f == -1.0:
            saw_down_cross = True
        elif f is not None:
            assert f == 0.0
    assert saw_down_cross, "expected a genuine down-cross after convergence"


def test_macd_cross_masked_during_convergence_window_then_pins_at_transition():
    """Same contract as the ema_20/50 test above, for macd_{tf} vs
    macd_signal_{tf} (converge thresholds 78 / 87)."""
    actor, registry = _make_actor()
    ind = actor._inds["5m"]
    step_s = _STEP_S["5m"]
    threshold_macd = _CONVERGE_BARS["macd"]
    threshold_sig = _CONVERGE_BARS["macd_signal"]
    assert threshold_macd == 78 and threshold_sig == 87

    ts_ms = _BASE_TS_MS

    def _feed(close: float) -> None:
        nonlocal ts_ms
        actor.on_bar(_make_bar("5m", close, ts_ms))
        ts_ms += step_s * 1_000

    price = 100_000.0

    # Phase 0: flat until both macd/macd_signal are .initialized.
    guard = 0
    while not (ind.macd.initialized and ind.macd_signal.initialized):
        _feed(price)
        guard += 1
        assert guard < 200, "test setup: macd_signal never initialized"
    assert ind.fed.get("macd_signal", 0) < threshold_sig, "test setup: must still be masked"

    # Phase 1: sharp sustained DROP -> macd line falls under its signal.
    for _ in range(20):
        price -= 400.0
        _feed(price)
        assert registry.get("macd_cross_5m") is None, (
            "cross flag must stay masked while macd_signal has not converged"
        )
    assert ind.macd.value < ind.macd_signal.value, (
        "test setup: expected macd below macd_signal after the sustained drop"
    )

    # Phase 2: sharp sustained RISE -> genuine sign flip INSIDE the masked window.
    flipped_inside_window = False
    for _ in range(60):
        price += 400.0
        _feed(price)
        assert registry.get("macd_cross_5m") is None, (
            "cross flag leaked before macd_signal converged -- ADR-0012 gate regressed"
        )
        if ind.macd.value > ind.macd_signal.value:
            flipped_inside_window = True
        if ind.fed.get("macd_signal", 0) >= threshold_sig - 1:
            break
    assert flipped_inside_window, (
        "test setup: expected a genuine sign flip inside the masked window"
    )
    assert ind.fed.get("macd_signal", 0) < threshold_sig

    # Keep the SAME direction (no further flip) up to (but not including) the
    # FIRST converged bar.
    while ind.fed.get("macd_signal", 0) < threshold_sig - 1:
        price += 10.0
        _feed(price)
        assert registry.get("macd_cross_5m") is None

    # Feed exactly the FIRST converged bar.
    price += 10.0
    _feed(price)
    assert ind.fed.get("macd_signal", 0) == threshold_sig
    flag = registry.get("macd_cross_5m")
    assert flag == 0.0, (
        f"first converged bar must publish exactly 0.0 (prev_sign reset), got {flag}"
    )

    # Phase 3: sustained DROP AFTER convergence -> genuine flip must fire -1.0.
    saw_down_cross = False
    for _ in range(40):
        price -= 400.0
        _feed(price)
        f = registry.get("macd_cross_5m")
        if f == -1.0:
            saw_down_cross = True
        elif f is not None:
            assert f == 0.0
    assert saw_down_cross, "expected a genuine down-cross after convergence"


def test_stoch_cross_low_tf_sanity_fires_normally_once_converged():
    """Low-TF (5m) sanity: stoch's converge threshold (17) equals its init
    window, so the gate is effectively a no-op for it. A genuine %K/%D
    crossing must fire ±1.0 as soon as both are initialized, proving the
    convergence-gate mechanism generalizes across indicator pairs without
    introducing false negatives for fast-converging indicators."""
    actor, registry = _make_actor()
    step_s = _STEP_S["5m"]
    threshold = _CONVERGE_BARS["stoch"]
    assert threshold == 17

    ts_ms = _BASE_TS_MS

    def _feed(c: float) -> None:
        nonlocal ts_ms
        actor.on_bar(_make_bar_ohlc_flag("5m", c, c + 0.5, c - 0.5, c, ts_ms))
        ts_ms += step_s * 1_000

    price = 100.0
    for _ in range(20):
        _feed(price)  # flat settle -> stoch initialized + converged

    up_cross = False
    for _ in range(20):
        price += 5.0
        _feed(price)
        if registry.get("stoch_cross_5m") == 1.0:
            up_cross = True
    assert up_cross, "expected an up-cross once %K outruns %D on a sharp rally"

    down_cross = False
    for _ in range(20):
        price -= 5.0
        _feed(price)
        if registry.get("stoch_cross_5m") == -1.0:
            down_cross = True
    assert down_cross, "expected a down-cross once %K outruns %D on a sharp drop"
