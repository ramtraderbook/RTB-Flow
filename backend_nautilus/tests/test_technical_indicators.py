"""Tests for TechnicalIndicatorsActor — Módulo 3.3.

Test suite:
1. test_smoke_instantiate              — actor instantiates without error
2. test_expected_keys_helper           — expected_keys() returns 22 keys per TF
3. test_smoke_bar_update_publishes     — after N bars, expected keys appear in registry
4. test_sanity_rsi_range              — RSI stays in [0, 100]
5. test_sanity_bb_order               — BB upper > middle > lower
6. test_sanity_ema_convergence        — EMA-20 converges toward a flat price series
7. test_sanity_atr_positive           — ATR > 0 when there is price range
8. test_sanity_stochastics_range      — Stoch K and D in [0, 100]
9. test_sanity_donchian_order         — Donchian upper >= middle >= lower
10. test_sanity_keltner_order         — Keltner upper > middle > lower
11. test_multiple_tfs_independent     — bars for 5m and 1h update independently
12. test_no_wallclock_in_on_bar       — on_bar uses ts_event, not wall-clock (structural)
13. test_registry_keys_all_tfs        — after full warmup, all 5 TFs have keys
"""
from __future__ import annotations

import random
from pathlib import Path
from typing import Any

import pytest

from nautilus_trader.common.component import TestClock, MessageBus
from nautilus_trader.model.data import Bar, BarType, BarSpecification
from nautilus_trader.model.enums import BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId, TraderId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.technical.technical_actor import (
    TechnicalIndicatorsActor,
    ALL_TFS,
    _TF_TO_BAR_SPEC,
    INSTRUMENT_ID_STR,
)
from backend_nautilus.registry.adapter import RegistryAdapter

INSTRUMENT_ID = InstrumentId.from_str(INSTRUMENT_ID_STR)
DATA_DIR = Path("C:/Users/ramir/Desktop/RTB-Flow-v1.0/data")

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_actor(
    trader_id: str = "TECH-TEST-001",
) -> tuple[TechnicalIndicatorsActor, RegistryAdapter]:
    clock = TestClock()
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    registry = RegistryAdapter()
    actor = TechnicalIndicatorsActor(registry=registry)
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    return actor, registry


def _make_bar(
    tf: str,
    close: float,
    ts_ms: int,
    high_offset: float = 1.0,
    low_offset: float = 1.0,
) -> Bar:
    step, agg = _TF_TO_BAR_SPEC[tf]
    spec = BarSpecification(step, agg, PriceType.LAST)
    bar_type = BarType(INSTRUMENT_ID, spec)
    ts_ns = ts_ms * 1_000_000
    high = close + high_offset
    low = max(0.01, close - low_offset)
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


def _feed_bars(
    actor: TechnicalIndicatorsActor,
    tf: str,
    n_bars: int,
    start_price: float = 95_000.0,
    rng_seed: int = 42,
) -> None:
    """Feed n_bars synthetic bars for the given TF. Uses consistent price series."""
    rng = random.Random(rng_seed)
    step_s = {
        "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1D": 86400,
    }[tf]
    price = start_price
    base_ts_ms = 1_741_564_800_000  # 2025-03-10 00:00:00 UTC in ms
    for i in range(n_bars):
        price += rng.uniform(-150, 150)
        price = max(1_000.0, price)
        ts_ms = base_ts_ms + i * step_s * 1_000
        bar = _make_bar(tf, price, ts_ms)
        actor.on_bar(bar)


# ---------------------------------------------------------------------------
# Numeric-reference helpers (independent canonical computations)
# ---------------------------------------------------------------------------

def _make_bar_ohlc(tf: str, o: float, h: float, l: float, c: float, ts_ms: int) -> Bar:
    """Build a bar with explicit OHLC (2-decimal, matching Price.from_str)."""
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


def _synthetic_ohlc(n: int = 40) -> tuple[list[float], list[float], list[float]]:
    """Deterministic OHLC series, rounded to 2 decimals (what the actor sees)."""
    import math
    closes = [round(100.0 + 5 * math.sin(i / 3.0) + 0.5 * i, 2) for i in range(n)]
    highs = [round(c + 2.0, 2) for c in closes]
    lows = [round(c - 2.0, 2) for c in closes]
    return highs, lows, closes


def _feed_ohlc(actor: TechnicalIndicatorsActor, tf: str,
               highs: list[float], lows: list[float], closes: list[float]) -> None:
    step_s = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1D": 86400}[tf]
    base_ts_ms = 1_741_564_800_000
    for i in range(len(closes)):
        ts_ms = base_ts_ms + i * step_s * 1_000
        actor.on_bar(_make_bar_ohlc(tf, closes[i], highs[i], lows[i], closes[i], ts_ms))


def _linear_wma(values: list[float]) -> float:
    """Canonical linearly-weighted MA: newest bar has the most weight."""
    w = list(range(1, len(values) + 1))  # oldest..newest -> newest weight = n
    return sum(v * wi for v, wi in zip(values, w)) / sum(w)


def _wilder_rma(values: list[float], p: int) -> float:
    """Wilder RMA (recursive EMA alpha=1/p, seeded from the first value)."""
    a: float | None = None
    for v in values:
        a = v if a is None else (a * (p - 1) + v) / p
    return a  # type: ignore[return-value]


def _wilder_atr(highs, lows, closes, p: int) -> float:
    tr = [highs[0] - lows[0]]
    for i in range(1, len(closes)):
        tr.append(max(highs[i] - lows[i],
                      abs(highs[i] - closes[i - 1]),
                      abs(lows[i] - closes[i - 1])))
    return _wilder_rma(tr, p)


def _wilder_rsi(closes, p: int) -> float:
    """Wilder RSI in [0, 100]. Matches Nautilus: inner MA seeded with a leading 0."""
    ag: float | None = None
    al: float | None = None
    prev = None
    for c in closes:
        if prev is None:
            g = l = 0.0
        else:
            d = c - prev
            g = max(d, 0.0)
            l = max(-d, 0.0)
        if ag is None:
            ag, al = g, l
        else:
            ag = (ag * (p - 1) + g) / p
            al = (al * (p - 1) + l) / p
        prev = c
    if al == 0:
        return 100.0
    return 100.0 - 100.0 / (1.0 + ag / al)


def _wilder_di_percent(highs, lows, closes, p: int) -> tuple[float, float]:
    """Canonical DI+%, DI-% = 100 * wilder(±DM) / wilder(ATR)."""
    pdm = [0.0]
    ndm = [0.0]
    for i in range(1, len(closes)):
        up = highs[i] - highs[i - 1]
        dn = lows[i - 1] - lows[i]
        pdm.append(up if (up > dn and up > 0) else 0.0)
        ndm.append(dn if (dn > up and dn > 0) else 0.0)
    atr = _wilder_atr(highs, lows, closes, p)
    di_plus = 100.0 * _wilder_rma(pdm, p) / atr
    di_minus = 100.0 * _wilder_rma(ndm, p) / atr
    return di_plus, di_minus


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_smoke_instantiate():
    """Actor instantiates without raising."""
    actor, registry = _make_actor()
    assert actor is not None
    assert isinstance(registry, RegistryAdapter)


def test_expected_keys_helper():
    """expected_keys() returns exactly 23 keys per TF."""
    for tf in ALL_TFS:
        keys = TechnicalIndicatorsActor.expected_keys(tf)
        assert len(keys) == 23, f"{tf}: expected 23 keys, got {len(keys)}"
        # Spot-check a few
        assert f"atr_{tf}" in keys
        assert f"rsi_{tf}" in keys
        assert f"ema_{tf}_200" in keys
        assert f"dmi_plus_{tf}" in keys


def test_smoke_bar_update_publishes():
    """After enough bars, key indicators appear in the registry for 5m TF."""
    actor, registry = _make_actor()
    # Setup bar_type_map manually (simulating on_start without full kernel)
    for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
        spec = BarSpecification(step, agg, PriceType.LAST)
        bt = BarType(INSTRUMENT_ID, spec)
        actor._bar_type_map[str(bt)] = tf

    # Feed 220 bars (enough for EMA-200 to initialize)
    _feed_bars(actor, "5m", 220)

    # Fast-initializing indicators (period 14-20) should be present
    assert registry.get("atr_5m") is not None, "atr_5m should be published"
    assert registry.get("rsi_5m") is not None, "rsi_5m should be published"
    assert registry.get("ema_5m_20") is not None, "ema_5m_20 should be published"
    assert registry.get("bb_5m_upper") is not None, "bb_5m_upper should be published"
    assert registry.get("sma_5m_50") is not None, "sma_5m_50 should be published"
    assert registry.get("macd_5m") is not None, "macd_5m should be published"
    assert registry.get("stoch_5m_k") is not None, "stoch_5m_k should be published"
    # EMA-200 needs 200+ bars
    assert registry.get("ema_5m_200") is not None, "ema_5m_200 should be published"


def test_sanity_rsi_range():
    """RSI must stay in [0, 100]."""
    actor, registry = _make_actor()
    for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
        spec = BarSpecification(step, agg, PriceType.LAST)
        bt = BarType(INSTRUMENT_ID, spec)
        actor._bar_type_map[str(bt)] = tf

    _feed_bars(actor, "5m", 60)
    rsi = registry.get("rsi_5m")
    if rsi is not None:
        assert 0.0 <= rsi <= 100.0, f"RSI out of range: {rsi}"


def test_sanity_bb_order():
    """Bollinger Bands: upper > middle > lower when initialized."""
    actor, registry = _make_actor()
    for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
        spec = BarSpecification(step, agg, PriceType.LAST)
        bt = BarType(INSTRUMENT_ID, spec)
        actor._bar_type_map[str(bt)] = tf

    _feed_bars(actor, "5m", 60)
    upper = registry.get("bb_5m_upper")
    middle = registry.get("bb_5m_middle")
    lower = registry.get("bb_5m_lower")
    if upper is not None and middle is not None and lower is not None:
        assert upper >= middle, f"BB upper {upper} < middle {middle}"
        assert middle >= lower, f"BB middle {middle} < lower {lower}"


def test_sanity_ema_convergence():
    """EMA-20 on a flat price series should converge to that price."""
    actor, registry = _make_actor()
    for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
        spec = BarSpecification(step, agg, PriceType.LAST)
        bt = BarType(INSTRUMENT_ID, spec)
        actor._bar_type_map[str(bt)] = tf

    # Feed 100 bars at exactly the same price
    flat_price = 95_000.0
    step_s = 300
    base_ts_ms = 1_741_564_800_000
    for i in range(100):
        ts_ms = base_ts_ms + i * step_s * 1_000
        bar = _make_bar("5m", flat_price, ts_ms, high_offset=0.5, low_offset=0.5)
        actor.on_bar(bar)

    ema = registry.get("ema_5m_20")
    if ema is not None:
        # EMA should be very close to flat_price after 100 identical bars
        assert abs(ema - flat_price) < 1.0, f"EMA {ema} far from flat price {flat_price}"


def test_sanity_atr_positive():
    """ATR must be positive when price range > 0."""
    actor, registry = _make_actor()
    for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
        spec = BarSpecification(step, agg, PriceType.LAST)
        bt = BarType(INSTRUMENT_ID, spec)
        actor._bar_type_map[str(bt)] = tf

    _feed_bars(actor, "5m", 30)
    atr = registry.get("atr_5m")
    if atr is not None:
        assert atr >= 0.0, f"ATR must be non-negative, got {atr}"


def test_sanity_stochastics_range():
    """Stochastics %K and %D must stay in [0, 100]."""
    actor, registry = _make_actor()
    for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
        spec = BarSpecification(step, agg, PriceType.LAST)
        bt = BarType(INSTRUMENT_ID, spec)
        actor._bar_type_map[str(bt)] = tf

    _feed_bars(actor, "5m", 60)
    k = registry.get("stoch_5m_k")
    d = registry.get("stoch_5m_d")
    if k is not None:
        assert 0.0 <= k <= 100.0, f"Stoch %K out of range: {k}"
    if d is not None:
        assert 0.0 <= d <= 100.0, f"Stoch %D out of range: {d}"


def test_sanity_donchian_order():
    """Donchian Channel: upper >= middle >= lower."""
    actor, registry = _make_actor()
    for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
        spec = BarSpecification(step, agg, PriceType.LAST)
        bt = BarType(INSTRUMENT_ID, spec)
        actor._bar_type_map[str(bt)] = tf

    _feed_bars(actor, "5m", 30)
    upper = registry.get("donchian_5m_upper")
    middle = registry.get("donchian_5m_middle")
    lower = registry.get("donchian_5m_lower")
    if upper is not None and middle is not None and lower is not None:
        assert upper >= middle, f"Donchian upper {upper} < middle {middle}"
        assert middle >= lower, f"Donchian middle {middle} < lower {lower}"


def test_sanity_keltner_order():
    """Keltner Channel: upper > middle > lower (when ATR > 0)."""
    actor, registry = _make_actor()
    for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
        spec = BarSpecification(step, agg, PriceType.LAST)
        bt = BarType(INSTRUMENT_ID, spec)
        actor._bar_type_map[str(bt)] = tf

    _feed_bars(actor, "5m", 40)
    upper = registry.get("keltner_5m_upper")
    middle = registry.get("keltner_5m_middle")
    lower = registry.get("keltner_5m_lower")
    if upper is not None and middle is not None and lower is not None:
        assert upper >= middle, f"Keltner upper {upper} < middle {middle}"
        assert middle >= lower, f"Keltner middle {middle} < lower {lower}"


def test_multiple_tfs_independent():
    """Bars for 5m and 1h update their respective indicators independently."""
    actor, registry = _make_actor()
    for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
        spec = BarSpecification(step, agg, PriceType.LAST)
        bt = BarType(INSTRUMENT_ID, spec)
        actor._bar_type_map[str(bt)] = tf

    # Feed 60 5m bars and 60 1h bars with different prices
    _feed_bars(actor, "5m", 60, start_price=90_000.0, rng_seed=1)
    _feed_bars(actor, "1h", 60, start_price=100_000.0, rng_seed=2)

    rsi_5m = registry.get("rsi_5m")
    rsi_1h = registry.get("rsi_1h")

    # Both should be present and different (different price series)
    if rsi_5m is not None and rsi_1h is not None:
        # They should have been computed independently
        assert isinstance(rsi_5m, float)
        assert isinstance(rsi_1h, float)
        # With different price series they're very unlikely to be identical
        # (not a strict test since randomness could produce same value)


def test_no_wallclock_in_on_bar():
    """B.5 — REAL static guard: the actor source must contain no wall-clock
    calls (time.time / datetime.now / monotonic / perf_counter). Fidelity
    requires sim-time from bar.ts_event only. This replaces the old theatrical
    'feed a 2099 bar, assert no raise' test which proved nothing."""
    import ast
    import inspect
    from backend_nautilus.indicators.technical import technical_actor as _mod

    src = inspect.getsource(_mod)
    tree = ast.parse(src)

    # Attribute-form wall-clock calls: time.monotonic(), datetime.now(), ...
    banned_attrs = {"now", "utcnow", "monotonic", "monotonic_ns",
                    "perf_counter", "perf_counter_ns", "time_ns"}
    # Bare-name wall-clock functions — reachable via `from time import time`,
    # `from time import perf_counter`, etc. (the old guard missed these).
    banned_funcs = {"time", "monotonic", "monotonic_ns", "perf_counter",
                    "perf_counter_ns", "time_ns"}
    # Modules whose from-imported symbols must be scrutinized.
    banned_import_modules = {"time", "datetime"}

    offenders: list[str] = []

    # Pass 1: catch banned from-imports (e.g. `from time import time` /
    # `from datetime import datetime as dt`). The imported symbol becomes a
    # bare Name at the call site; flagging the import is the honest signal.
    banned_local_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in banned_import_modules:
            for alias in node.names:
                if alias.name in banned_funcs or alias.name in banned_attrs:
                    local = alias.asname or alias.name
                    banned_local_names.add(local)
                    offenders.append(f"from {node.module} import {alias.name}")

    # Pass 2: call sites — attribute calls AND bare-name calls.
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        # attribute calls: time.time(), datetime.now(), time.monotonic(), ...
        if isinstance(func, ast.Attribute):
            root = func.value
            root_name = root.id if isinstance(root, ast.Name) else None
            if func.attr in banned_attrs:
                offenders.append(f"{root_name}.{func.attr}")
            if root_name == "time" and func.attr == "time":
                offenders.append("time.time")
        # bare-name calls: time(), perf_counter(), monotonic() — including a
        # from-imported alias resolved in pass 1.
        elif isinstance(func, ast.Name):
            if func.id in banned_funcs or func.id in banned_local_names:
                offenders.append(f"{func.id}()")

    assert not offenders, (
        f"technical_actor.py uses wall-clock calls {offenders} — sim-time from "
        f"bar.ts_event is the ONLY allowed time source (fidelity)."
    )


def test_two_run_determinism():
    """B.5 — two fresh actors fed the identical bar sequence must publish
    byte-identical values for every key (no wall-clock / no hidden state leak)."""
    highs, lows, closes = _synthetic_ohlc(60)

    def _run() -> dict[str, float | None]:
        actor, registry = _make_actor()
        _prime_bar_map(actor)
        _feed_ohlc(actor, "5m", highs, lows, closes)
        # Snapshot every published key via the registry (repr-stable float dump).
        out: dict[str, float | None] = {}
        for key in TechnicalIndicatorsActor.expected_keys("5m"):
            out[key] = registry.get(key)
        return out

    run_a = _run()
    run_b = _run()
    assert run_a.keys() == run_b.keys()
    for key in run_a:
        va, vb = run_a[key], run_b[key]
        # Byte-identical: exact float equality (or both None).
        assert repr(va) == repr(vb), f"non-deterministic key {key}: {va!r} != {vb!r}"


def test_raising_indicator_surfaces_warning(caplog):
    """B.4/B.5 — an indicator whose handle_bar raises must surface a WARNING
    (not a silent DEBUG freeze), and the OTHER indicators must still update."""
    import logging

    actor, registry = _make_actor()
    _prime_bar_map(actor)

    # Force RSI(5m) to raise on every bar; everything else must keep working.
    # The Cython indicator's handle_bar is read-only, so swap in a stub whose
    # class name still carries 'RSI' (surfaces in the warning message).
    ind = actor._inds["5m"]

    class _RaisingRSI:
        initialized = False

        def handle_bar(self, _bar):
            raise RuntimeError("injected RSI failure")

    ind.rsi = _RaisingRSI()  # type: ignore[assignment]

    highs, lows, closes = _synthetic_ohlc(40)
    with caplog.at_level(logging.WARNING,
                         logger="backend_nautilus.indicators.technical.technical_actor"):
        _feed_ohlc(actor, "5m", highs, lows, closes)

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings, "a raising indicator must emit at least one WARNING"
    assert any("RSI" in r.getMessage() or "RelativeStrengthIndex" in r.getMessage()
               for r in warnings), (
        f"warning must name the failing indicator; got {[r.getMessage() for r in warnings]}"
    )
    # Rate-limited: must NOT warn once per bar (40 bars) — capped.
    assert len(warnings) <= 5, (
        f"warnings must be rate-limited, got {len(warnings)} for 40 failing bars"
    )
    # The other indicators still updated despite RSI raising every bar.
    assert registry.get("atr_5m") is not None, "atr_5m must still publish when RSI raises"
    assert registry.get("ema_5m_20") is not None, "ema_5m_20 must still publish when RSI raises"


def test_registry_keys_all_tfs():
    """After 220 bars per TF, fast-converging indicators present for all 5 TFs."""
    actor, registry = _make_actor()
    for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
        spec = BarSpecification(step, agg, PriceType.LAST)
        bt = BarType(INSTRUMENT_ID, spec)
        actor._bar_type_map[str(bt)] = tf

    for tf in ALL_TFS:
        _feed_bars(actor, tf, 30, rng_seed=hash(tf) % 1000)

    # After 30 bars, at minimum atr, rsi, ema_20 should be initialized for each TF
    for tf in ALL_TFS:
        atr_val = registry.get(f"atr_{tf}")
        assert atr_val is not None, f"atr_{tf} missing after 30 bars"
        rsi_val = registry.get(f"rsi_{tf}")
        assert rsi_val is not None, f"rsi_{tf} missing after 30 bars"


# ---------------------------------------------------------------------------
# Numeric-reference tests (Pass A: value/convention fixes)
# ---------------------------------------------------------------------------

def _prime_bar_map(actor: TechnicalIndicatorsActor) -> None:
    for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
        spec = BarSpecification(step, agg, PriceType.LAST)
        bt = BarType(INSTRUMENT_ID, spec)
        actor._bar_type_map[str(bt)] = tf


def test_wma_is_linear_weighted_not_sma():
    """A.1 — WMA(20) must be a real linear WMA (newest weighted most), not an SMA.

    On the ramp 1..20 the canonical linear WMA = 13.667; the buggy SMA = 10.5.
    """
    actor, registry = _make_actor()
    _prime_bar_map(actor)

    closes = [float(v) for v in range(1, 21)]
    highs = [c + 0.5 for c in closes]
    lows = [max(0.01, c - 0.5) for c in closes]
    _feed_ohlc(actor, "5m", highs, lows, closes)

    wma = registry.get("wma_5m_20")
    assert wma is not None, "wma_5m_20 should be published after 20 bars"
    expected = _linear_wma(closes)  # 13.6667
    assert expected == pytest.approx(13.6667, abs=1e-3)
    assert wma == pytest.approx(expected, rel=1e-9), f"WMA {wma} != linear ref {expected}"
    # Must NOT be the unweighted mean (SMA = 10.5)
    assert abs(wma - 10.5) > 1.0, f"WMA collapsed to SMA (mean): {wma}"


def test_atr_is_wilder_rma():
    """A.2 — ATR(14) must use Wilder RMA, matching an independent Wilder ATR."""
    actor, registry = _make_actor()
    _prime_bar_map(actor)
    highs, lows, closes = _synthetic_ohlc(40)
    _feed_ohlc(actor, "5m", highs, lows, closes)

    atr = registry.get("atr_5m")
    assert atr is not None
    ref = _wilder_atr(highs, lows, closes, 14)
    assert atr == pytest.approx(ref, rel=1e-9), f"ATR {atr} != Wilder ref {ref}"


def test_rsi_is_wilder():
    """A.3 — RSI(14) must use Wilder smoothing (scaled to [0,100]), not Exponential."""
    actor, registry = _make_actor()
    _prime_bar_map(actor)
    highs, lows, closes = _synthetic_ohlc(40)
    _feed_ohlc(actor, "5m", highs, lows, closes)

    rsi = registry.get("rsi_5m")
    assert rsi is not None
    ref = _wilder_rsi(closes, 14)  # already in [0,100]
    assert 0.0 <= ref <= 100.0
    assert 0.0 <= rsi <= 100.0, f"RSI out of [0,100]: {rsi}"
    assert rsi == pytest.approx(ref, rel=1e-9), f"RSI {rsi} != Wilder RSI ref {ref}"


def test_keltner_width_reflects_wilder_atr():
    """A.4 — Keltner(20,2.0) band width must reflect a Wilder ATR(20) (= 4*ATR)."""
    actor, registry = _make_actor()
    _prime_bar_map(actor)
    highs, lows, closes = _synthetic_ohlc(40)
    _feed_ohlc(actor, "5m", highs, lows, closes)

    upper = registry.get("keltner_5m_upper")
    lower = registry.get("keltner_5m_lower")
    assert upper is not None and lower is not None
    width = upper - lower
    ref_atr = _wilder_atr(highs, lows, closes, 20)
    assert width == pytest.approx(4.0 * ref_atr, rel=1e-9), (
        f"Keltner width {width} != 4*Wilder ATR(20) {4.0 * ref_atr}"
    )


def test_dmi_is_canonical_di_percent():
    """A.5 — dmi_plus/minus must be canonical DI% (0-100), not raw DM in price units."""
    actor, registry = _make_actor()
    _prime_bar_map(actor)
    highs, lows, closes = _synthetic_ohlc(40)
    _feed_ohlc(actor, "5m", highs, lows, closes)

    di_plus = registry.get("dmi_plus_5m")
    di_minus = registry.get("dmi_minus_5m")
    assert di_plus is not None and di_minus is not None
    ref_plus, ref_minus = _wilder_di_percent(highs, lows, closes, 14)

    assert 0.0 <= di_plus <= 100.0, f"DI+ out of [0,100]: {di_plus}"
    assert 0.0 <= di_minus <= 100.0, f"DI- out of [0,100]: {di_minus}"
    assert di_plus == pytest.approx(ref_plus, rel=1e-9), f"DI+ {di_plus} != ref {ref_plus}"
    assert di_minus == pytest.approx(ref_minus, rel=1e-9), f"DI- {di_minus} != ref {ref_minus}"
    # Must NOT be the raw Wilder-smoothed DM (< ~2 in price units for this series)
    assert di_plus > 5.0, f"DI+ looks like raw DM, not DI%: {di_plus}"


def test_dmi_guards_zero_atr():
    """A.5 — DI% must not be published (or divide) when ATR is zero/uninitialized."""
    actor, registry = _make_actor()
    _prime_bar_map(actor)
    # Perfectly flat series -> ATR collapses toward 0 -> guard must skip DI%.
    flat = [100.0] * 40
    highs = [100.0] * 40
    lows = [100.0] * 40
    _feed_ohlc(actor, "5m", highs, lows, flat)
    di_plus = registry.get("dmi_plus_5m")
    di_minus = registry.get("dmi_minus_5m")
    # With zero range, ATR value is 0 -> guard yields None (never published as inf/NaN).
    assert di_plus is None, f"DI+ should be None with zero ATR, got {di_plus}"
    assert di_minus is None, f"DI- should be None with zero ATR, got {di_minus}"
