"""Fidelity, memory and latency tests for the incremental TimeframeAggregator.

The aggregator must not retain raw trade dicts (the 1D buffer used to pin
every aggTrade of the UTC day, ~4 GB by day's end) and its per-period
aggregates (delta, vwap, buy/sell volume, trade_count) must stay BIT-EXACT
(``==``, never approx) with the retired full-list reference functions
``calculate_delta`` / ``calculate_vwap`` for the same trade sequence.

Bit-exactness is non-trivial: CPython >= 3.12 computes ``sum()`` over floats
with Neumaier compensated summation, so a plain ``acc += x`` loop is NOT
bit-identical to ``sum(list)``. The buffer therefore maintains
:class:`NeumaierSum` accumulators that replicate the interpreter's float
fast path element by element.

Preserved semantics (both asserted here):
- close-time delta/vwap == ``calculate_delta`` / ``calculate_vwap`` (Neumaier)
- intra-period vwap == plain ``VWAPCalculator`` (``get_current_state`` never
  used ``calculate_vwap``; that pre-existing split is preserved bit-for-bit)
"""

from __future__ import annotations

import asyncio
import random
import sys
import time

import pytest

from backend.engine.aggregator import TimeframeAggregator, _TimeframeBuffer
from backend.engine.delta import DeltaAccumulator, NeumaierSum, calculate_delta
from backend.engine.vwap import VWAPCalculator, calculate_vwap


def _make_trades(n: int, seed: int, start_ts_ms: int = 1_750_000_000_000,
                 spacing_ms: int = 7) -> list[dict]:
    """Build a deterministic randomized trade sequence."""
    rng = random.Random(seed)
    trades = []
    ts = start_ts_ms
    for _ in range(n):
        trades.append({
            "timestamp": ts,
            "price": 60_000.0 + rng.uniform(-500.0, 500.0),
            "quantity": rng.uniform(0.001, 2.5),
            "is_buyer_maker": rng.random() < 0.5,
        })
        ts += spacing_ms
    return trades


def _feed(agg: TimeframeAggregator, trades: list[dict]) -> None:
    async def _run() -> None:
        for t in trades:
            await agg.process_trade(t)
    asyncio.run(_run())


# ---------------------------------------------------------------------------
# NeumaierSum: incremental reads must equal built-in sum() on every prefix
# ---------------------------------------------------------------------------

def _naive_sum(values: list[float]) -> float:
    """Oráculo del ``sum()`` de CPython < 3.12: acumulación naive (acc + x)."""
    acc: float = 0
    for x in values:
        acc = acc + x
    return acc


def _rand_values(seed: int, n: int = 5_000) -> list[float]:
    rng = random.Random(seed)
    return [rng.uniform(-1e9, 1e9) * (10.0 ** rng.randint(-12, 12))
            for _ in range(n)]


class TestNeumaierSum:
    def test_prefix_reads_bit_exact_vs_builtin_sum(self) -> None:
        # Autodetección: en el intérprete que corre, el default DEBE ser
        # bit-idéntico al sum() builtin real (sea 3.11 naive o >=3.12
        # compensado). Este test es el contrato principal de fidelidad.
        values = _rand_values(2024)
        acc = NeumaierSum()
        for i, x in enumerate(values, start=1):
            acc.add(x)
            if i % 137 == 0 or i == len(values):
                assert acc.value == sum(values[:i]), f"diverged at prefix {i}"

    def test_default_strategy_tracks_running_interpreter(self) -> None:
        # El default debe elegir la rama según el intérprete en ejecución:
        # compensada en >=3.12 (gh-100425), naive en <3.12.
        assert NeumaierSum()._compensated is (sys.version_info >= (3, 12))

    def test_naive_branch_bit_exact_vs_311_sum_semantics(self) -> None:
        # Rama forzada <3.12: en CPython 3.11 sum() es un loop naive
        # (pre gh-100425). No podemos invocar un 3.11 real acá, así que el
        # oráculo es el loop naive explícito — que ES la semántica 3.11.
        values = _rand_values(7331)
        acc = NeumaierSum(compensated=False)
        for i, x in enumerate(values, start=1):
            acc.add(x)
            if i % 137 == 0 or i == len(values):
                assert acc.value == _naive_sum(values[:i]), f"diverged at prefix {i}"

    @pytest.mark.skipif(sys.version_info < (3, 12),
                        reason="el sum() compensado existe desde 3.12")
    def test_compensated_branch_bit_exact_vs_builtin_sum(self) -> None:
        # Rama forzada >=3.12 contra el sum() REAL del intérprete (no un
        # oráculo reimplementado): solo corre donde sum() es compensado.
        values = _rand_values(1337)
        acc = NeumaierSum(compensated=True)
        for i, x in enumerate(values, start=1):
            acc.add(x)
            if i % 137 == 0 or i == len(values):
                assert acc.value == sum(values[:i]), f"diverged at prefix {i}"

    def test_branches_actually_differ(self) -> None:
        # Guard de honestidad: si ambas ramas dieran los mismos bits para
        # todo input, el condicional sería teatro. Este input los separa.
        values = [1e16, 1.0, 1.0, -1e16]
        comp = NeumaierSum(compensated=True)
        naive = NeumaierSum(compensated=False)
        for x in values:
            comp.add(x)
            naive.add(x)
        assert comp.value == 2.0
        assert naive.value != comp.value

    def test_empty_value_matches_builtin_sum_empty(self) -> None:
        # sum([]) retorna int 0 (no 0.0) — el acumulador vacío también debe.
        for compensated in (True, False):
            acc = NeumaierSum(compensated=compensated)
            assert acc.value == sum([])
            assert type(acc.value) is type(sum([]))

    def test_reset(self) -> None:
        for compensated in (True, False):
            acc = NeumaierSum(compensated=compensated)
            acc.add(1e300)
            acc.add(-1e300)
            acc.reset()
            assert acc.value == sum([])
            assert type(acc.value) is type(sum([]))
            acc.add(0.1)
            assert acc.value == sum([0.1])


# ---------------------------------------------------------------------------
# Bit-exactness: incremental accumulators == full-list reference functions
# ---------------------------------------------------------------------------

class TestBitExactness:
    def test_buffer_delta_bit_exact_vs_calculate_delta(self) -> None:
        trades = _make_trades(50_000, seed=1234)
        buf = _TimeframeBuffer("1D", 86400)
        buf.reset(0)
        for t in trades:
            buf.add_trade(t)
        assert buf.get_delta() == calculate_delta(trades)

    def test_buffer_close_vwap_bit_exact_vs_calculate_vwap(self) -> None:
        trades = _make_trades(50_000, seed=4321)
        buf = _TimeframeBuffer("1D", 86400)
        buf.reset(0)
        for t in trades:
            buf.add_trade(t)
        assert buf.get_close_vwap() == calculate_vwap(trades)

    def test_empty_buffer_reads_zero(self) -> None:
        # El caso vacío también se contrasta contra el ORÁCULO, no contra un
        # literal: calculate_delta([]) retorna int 0 (sum([]) es int), y el
        # buffer debe reproducirlo bit a bit, tipo incluido.
        buf = _TimeframeBuffer("5m", 300)
        buf.reset(0)
        assert buf.get_delta() == calculate_delta([])
        assert type(buf.get_delta()) is type(calculate_delta([]))
        assert buf.get_close_vwap() == calculate_vwap([])
        assert type(buf.get_close_vwap()) is type(calculate_vwap([]))
        assert buf.trade_count == 0

    def test_get_current_state_bit_exact_all_timeframes(self) -> None:
        # 20k trades spaced 40ms apart -> ~800s span, crosses 5m boundaries
        trades = _make_trades(20_000, seed=99, spacing_ms=40)
        agg = TimeframeAggregator(DeltaAccumulator())
        _feed(agg, trades)

        state = agg.get_current_state()
        durations = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400,
                     "1D": 86400}
        for tf, tf_state in state.items():
            duration = durations[tf]
            last_period = (trades[-1]["timestamp"] // 1000 // duration) \
                * duration * 1000
            period_trades = [t for t in trades
                             if (t["timestamp"] // 1000 // duration)
                             * duration * 1000 == last_period]
            # Intra-period vwap reference is the plain VWAPCalculator, the
            # exact source get_current_state always used (not calculate_vwap).
            ref_vwap = VWAPCalculator()
            for t in period_trades:
                ref_vwap.add_trade(t["price"], t["quantity"])
            assert tf_state["period_start"] == last_period
            assert tf_state["delta"] == calculate_delta(period_trades)
            assert tf_state["vwap"] == ref_vwap.get_vwap()
            assert tf_state["trade_count"] == len(period_trades)

    def test_get_current_state_publishes_master_float_zero_when_idle(self) -> None:
        """F2 (JD r2): el contrato PUBLICADO de get_current_state en periodos
        sin trades siempre fue ``float 0.0`` (master:
        ``calculate_delta(buf.trades) if buf.trades else 0.0``) — el ``int 0``
        de ``NeumaierSum.value`` (semántica interna de ``sum([])``) no debe
        filtrarse al wire (JSON ``0`` vs ``0.0`` en cada poll idle del WS)."""

        def _master_delta(trades: list[dict]) -> float:
            # Oráculo literal de origin/master para _buf_state.
            return calculate_delta(trades) if trades else 0.0

        agg = TimeframeAggregator(DeltaAccumulator())

        # 1) Periodo vacío (idle, sin trade alguno): float 0.0, jamás int 0.
        state = agg.get_current_state("5m")
        assert state["delta"] == _master_delta([])
        assert type(state["delta"]) is float
        assert type(state["vwap"]) is float

        # 2) Periodo con trades: bit-igual al oráculo de master, float.
        t1 = _make_trades(3, seed=11, start_ts_ms=1_750_000_200_000)
        _feed(agg, t1)
        state = agg.get_current_state("5m")
        assert state["delta"] == _master_delta(t1)
        assert type(state["delta"]) is float
        assert type(state["vwap"]) is float

        # 3) Inmediatamente tras un rollover (primer trade del periodo nuevo).
        t2 = _make_trades(1, seed=12, start_ts_ms=1_750_000_500_000)
        _feed(agg, t2)
        state = agg.get_current_state("5m")
        assert state["period_start"] == 1_750_000_500_000
        assert state["delta"] == _master_delta(t2)
        assert type(state["delta"]) is float
        assert type(state["vwap"]) is float

    def test_period_close_payload_bit_exact(self) -> None:
        """Close a 5m period and compare the payload with the reference."""
        closed: list[tuple[str, dict]] = []

        async def on_close(tf: str, data: dict) -> None:
            closed.append((tf, data))

        # Period 1 fully inside one 5m bucket, then one trade in the next
        p1 = _make_trades(5_000, seed=7, start_ts_ms=1_750_000_200_000,
                          spacing_ms=10)
        p2 = _make_trades(1, seed=8, start_ts_ms=1_750_000_500_000)
        agg = TimeframeAggregator(DeltaAccumulator(), on_period_close=on_close)
        _feed(agg, p1 + p2)

        closes_5m = [d for tf, d in closed if tf == "5m"]
        assert len(closes_5m) == 1
        data = closes_5m[0]
        assert data["delta"] == calculate_delta(p1)
        assert data["vwap"] == calculate_vwap(p1)
        assert data["trade_count"] == len(p1)
        # buy/sell volume are plain accumulators in the payload (pre-existing
        # semantics, distinct from the Neumaier delta) -> plain loop reference.
        ref_buy = 0.0
        ref_sell = 0.0
        for t in p1:
            if t["is_buyer_maker"]:
                ref_sell += t["quantity"]
            else:
                ref_buy += t["quantity"]
        assert data["buy_volume"] == ref_buy
        assert data["sell_volume"] == ref_sell


# ---------------------------------------------------------------------------
# Memory: no per-trade structure may be retained
# ---------------------------------------------------------------------------

class TestBoundedMemory:
    def test_no_raw_trade_retention(self) -> None:
        n = 30_000
        # 1ms spacing keeps the whole run inside one 5m bucket, so every
        # timeframe buffer sees all n trades without a rollover reset.
        trades = _make_trades(n, seed=55, spacing_ms=1)
        agg = TimeframeAggregator(DeltaAccumulator())
        _feed(agg, trades)

        for tf, buf in agg._buffers.items():
            # The buffer must expose only O(1) accumulators: any retained
            # list-like per-trade structure would reintroduce the leak.
            retained = getattr(buf, "trades", None)
            assert retained is None or len(retained) == 0, (
                f"{tf} buffer retains {len(retained)} raw trade dicts"
            )
            assert buf.trade_count == n


# ---------------------------------------------------------------------------
# Latency: get_current_state must not scale with trades-in-bar
# ---------------------------------------------------------------------------

class TestConstantTimeRead:
    @staticmethod
    def _median_call_time(agg: TimeframeAggregator, reps: int = 30) -> float:
        times = []
        for _ in range(reps):
            t0 = time.perf_counter()
            agg.get_current_state()
            times.append(time.perf_counter() - t0)
        times.sort()
        return times[len(times) // 2]

    def test_get_current_state_does_not_scale_with_trades(self) -> None:
        # Same 1D period for both runs (spacing 1ms keeps 200k trades in-bar)
        agg_small = TimeframeAggregator(DeltaAccumulator())
        _feed(agg_small, _make_trades(10_000, seed=3, spacing_ms=1))
        agg_big = TimeframeAggregator(DeltaAccumulator())
        _feed(agg_big, _make_trades(200_000, seed=3, spacing_ms=1))

        t_small = self._median_call_time(agg_small)
        t_big = self._median_call_time(agg_big)

        # O(1) read: 20x more trades must NOT cost ~20x. Allow a generous
        # constant factor to stay robust on noisy CI machines.
        floor = 5e-6  # guard against sub-resolution medians
        assert t_big <= max(t_small, floor) * 8, (
            f"get_current_state scales with trades-in-bar: "
            f"{t_small * 1e6:.1f}us @10k vs {t_big * 1e6:.1f}us @200k"
        )
