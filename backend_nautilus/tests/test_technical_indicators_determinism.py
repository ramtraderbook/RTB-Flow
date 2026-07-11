"""Dedicated bit-exact determinism gate for TechnicalIndicatorsActor (Módulo 3.3).

Contexto de fidelidad: el contrato CORE del proyecto exige que cualquier
módulo de indicadores sea determinístico (mismo código+datos+config -> salida
bit-exact) — ver CLAUDE.md § "Fidelity Backtester ↔ Live/Paper/Real". Módulo
3.3 es net-new en Nautilus (26 keys x 5 TFs, TechnicalIndicatorsActor) y solo
tenía cobertura FUNCIONAL en test_technical_indicators.py (incl. un
`test_two_run_determinism` de fin-de-corrida sobre un único TF). Este archivo
es el gate DEDICADO que ancla el contrato de determinismo explícitamente,
siguiendo el patrón de comparación INCREMENTAL bar-a-bar de
test_changepoint_determinism.py (dos detectores independientes avanzados en
lockstep, comparados en CADA paso — no solo al final) y extendiéndolo a las
5 TFs y a las 26 keys completas (incluye ADX/MACD-signal/MACD-hist, cuyo
warmup más largo es justo donde un leak de estado incremental se notaría
primero).

Solo timestamps sim-time crecientes y deterministas (bar.ts_event) — cero
wall-clock, igual que el actor bajo test (ver test_no_wallclock_in_on_bar en
test_technical_indicators.py para el guard estático del propio módulo).
"""
from __future__ import annotations

import math

from nautilus_trader.common.component import MessageBus, TestClock
from nautilus_trader.model.data import Bar, BarSpecification, BarType
from nautilus_trader.model.enums import BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId, TraderId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.technical.technical_actor import (
    ALL_TFS,
    INSTRUMENT_ID_STR,
    TechnicalIndicatorsActor,
    _TF_TO_BAR_SPEC,
)
from backend_nautilus.registry.adapter import RegistryAdapter

INSTRUMENT_ID = InstrumentId.from_str(INSTRUMENT_ID_STR)
_STEP_S = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1D": 86400}
_BASE_TS_MS = 1_741_564_800_000  # 2025-03-10 00:00:00 UTC — fixed sim-time anchor


def _make_actor(trader_id: str) -> tuple[TechnicalIndicatorsActor, RegistryAdapter]:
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


def _make_bar(tf: str, o: float, h: float, l: float, c: float, ts_ms: int) -> Bar:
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


def _gen_ohlc(n: int, seed: int) -> tuple[list[float], list[float], list[float]]:
    """Fixed, seeded synthetic OHLC series — deterministic across test runs.

    Mix of a sinusoid + a slow drift + occasional strong-trend legs so ADX
    and MACD-signal actually initialize (needs a real directional leg, not
    pure oscillation) while staying 100% reproducible (no RNG — a closed-form
    function of `i` and `seed`).
    """
    closes = []
    for i in range(n):
        trend = 0.4 * i if (i // 20) % 2 == 0 else -0.1 * i
        wave = 8.0 * math.sin((i + seed) / 3.7) + 3.0 * math.cos((i + seed) / 11.0)
        closes.append(round(100.0 + trend + wave, 2))
    highs = [round(c + 1.5, 2) for c in closes]
    lows = [round(max(0.01, c - 1.5), 2) for c in closes]
    return highs, lows, closes


def _snapshot(registry: RegistryAdapter, tf: str) -> dict[str, float | None]:
    return {k: registry.get(k) for k in TechnicalIndicatorsActor.expected_keys(tf)}


class TestTechnicalIndicatorsDeterminismIncremental:
    """Two independent actors fed the identical bar-by-bar stream, in
    lockstep, must publish byte-identical values for EVERY key at EVERY bar
    — not just at the final bar. Catches order-dependent / accumulating
    state leaks that an end-of-run-only comparison can hide (see
    project memory: ADX/MACD-signal derived-indicator duplicate-sample bug
    caught precisely by tracking per-step, not per-run, divergence)."""

    def test_all_tfs_bit_exact_across_two_independent_runs(self) -> None:
        n_bars = 120
        for tf in ALL_TFS:
            # Deterministic seed derived from `tf` — NOT Python's hash() (its
            # str hashing is salted by PYTHONHASHSEED unless disabled, so the
            # gate's input would vary between processes/runs, breaking
            # reproducibility of this fidelity gate itself).
            seed = sum(ord(ch) for ch in tf) % 97
            highs, lows, closes = _gen_ohlc(n_bars, seed=seed)

            actor_a, reg_a = _make_actor(f"TECH-DET-A-{tf}")
            actor_b, reg_b = _make_actor(f"TECH-DET-B-{tf}")

            for i in range(n_bars):
                ts_ms = _BASE_TS_MS + i * _STEP_S[tf] * 1_000
                bar = _make_bar(tf, closes[i], highs[i], lows[i], closes[i], ts_ms)
                actor_a.on_bar(bar)
                actor_b.on_bar(bar)

                snap_a = _snapshot(reg_a, tf)
                snap_b = _snapshot(reg_b, tf)
                assert snap_a.keys() == snap_b.keys()
                for key in snap_a:
                    va, vb = snap_a[key], snap_b[key]
                    assert repr(va) == repr(vb), (
                        f"tf={tf} bar={i} key={key}: non-deterministic "
                        f"{va!r} != {vb!r}"
                    )

    def test_adx_and_macd_signal_survive_incremental_check_once_warmed(self) -> None:
        """Focused check: adx_5m / macd_signal_5m / macd_hist_5m (the longest
        warmup, derived-indicator keys — historically the site of a real
        non-determinism bug per project memory) must be present and
        bit-identical between two independent runs once warmed up."""
        n_bars = 150
        highs, lows, closes = _gen_ohlc(n_bars, seed=7)

        actor_a, reg_a = _make_actor("TECH-DET-ADX-A")
        actor_b, reg_b = _make_actor("TECH-DET-ADX-B")

        saw_adx = False
        saw_macd_signal = False
        for i in range(n_bars):
            ts_ms = _BASE_TS_MS + i * _STEP_S["5m"] * 1_000
            bar = _make_bar("5m", closes[i], highs[i], lows[i], closes[i], ts_ms)
            actor_a.on_bar(bar)
            actor_b.on_bar(bar)

            adx_a, adx_b = reg_a.get("adx_5m"), reg_b.get("adx_5m")
            assert repr(adx_a) == repr(adx_b), f"bar={i}: adx_5m diverged {adx_a!r} != {adx_b!r}"
            if adx_a is not None:
                saw_adx = True

            sig_a, sig_b = reg_a.get("macd_signal_5m"), reg_b.get("macd_signal_5m")
            hist_a, hist_b = reg_a.get("macd_hist_5m"), reg_b.get("macd_hist_5m")
            assert repr(sig_a) == repr(sig_b), f"bar={i}: macd_signal_5m diverged"
            assert repr(hist_a) == repr(hist_b), f"bar={i}: macd_hist_5m diverged"
            if sig_a is not None:
                saw_macd_signal = True

        assert saw_adx, "adx_5m never initialized over 150 bars — check the synthetic series"
        assert saw_macd_signal, "macd_signal_5m never initialized over 150 bars"

    def test_multi_tf_interleaved_bit_exact_across_two_independent_runs(self) -> None:
        """A single actor fed bars from all 5 TFs INTERLEAVED in timestamp
        order (as a real backtest replay does — TFs don't arrive segregated
        one-at-a-time) must publish a byte-identical sequence across two
        independent runs. The single-TF lockstep test above cannot catch
        order-dependence BETWEEN timeframes (e.g. shared/derived state
        touched by on_bar() for one TF leaking into another) because it
        replays each TF in isolation; this test interleaves them on one
        actor to close that gap."""
        n_bars = 40

        # Build one interleaved, deterministically-ordered event stream:
        # (ts_ms, tf, close, high, low). Ties at identical ts_ms (TF period
        # boundaries coincide, e.g. all TFs start at _BASE_TS_MS) are broken
        # by TF index in ALL_TFS — deterministic, not insertion-order-lucky.
        events: list[tuple[int, int, str, float, float, float]] = []
        for tf_idx, tf in enumerate(ALL_TFS):
            seed = sum(ord(ch) for ch in tf) % 97
            highs, lows, closes = _gen_ohlc(n_bars, seed=seed)
            for i in range(n_bars):
                ts_ms = _BASE_TS_MS + i * _STEP_S[tf] * 1_000
                events.append((ts_ms, tf_idx, tf, closes[i], highs[i], lows[i]))
        events.sort(key=lambda e: (e[0], e[1]))

        def _run(trader_id: str) -> list[dict[str, float | None]]:
            actor, registry = _make_actor(trader_id)
            snapshots = []
            for ts_ms, _tf_idx, tf, close, high, low in events:
                bar = _make_bar(tf, close, high, low, close, ts_ms)
                actor.on_bar(bar)
                snap = {}
                for t in ALL_TFS:
                    for key, val in _snapshot(registry, t).items():
                        snap[key] = val
                snapshots.append(snap)
            return snapshots

        snaps_a = _run("TECH-DET-MULTI-A")
        snaps_b = _run("TECH-DET-MULTI-B")

        assert len(snaps_a) == len(snaps_b) == len(events)
        for step, (snap_a, snap_b, event) in enumerate(zip(snaps_a, snaps_b, events)):
            assert snap_a.keys() == snap_b.keys()
            for key in snap_a:
                va, vb = snap_a[key], snap_b[key]
                assert repr(va) == repr(vb), (
                    f"step={step} ts_ms={event[0]} tf={event[2]} key={key}: "
                    f"non-deterministic under multi-TF interleaving "
                    f"{va!r} != {vb!r}"
                )
