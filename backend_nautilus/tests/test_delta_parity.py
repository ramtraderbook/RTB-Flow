"""Delta parity tests — Phase B.

Tests:
1. test_polarity_smoke        — basic buy/sell accumulation
2. test_synthetic_byte_exact  — 5000 trades seed=1337, byte-exact vs master DeltaCalculator
3. test_real_day_parity       — 2026-03-10 real aggTrades, max_abs_diff < 1e-9
4. test_history_field         — delta_history_{tf} element-wise (I-4 + FR-CF-3)
5. test_daily_reset           — reset_daily() clears session_delta, NOT history
6. test_delta_ratio_buyer_fraction — delta_ratio_{tf} is buyer / (buy + sell)
"""
from __future__ import annotations

import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

from nautilus_trader.common.component import TestClock, MessageBus
from nautilus_trader.model.data import Bar, BarType, BarSpecification, TradeTick
from nautilus_trader.model.enums import AggressorSide, BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId, TraderId, TradeId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.orderflow.delta import DeltaCalculator, TIMEFRAMES, DELTA_ACCUM_BARS_BY_TF
from backend_nautilus.indicators.orderflow.delta_actor import DeltaActor
from backend_nautilus.indicators.base_accumulator_actor import _make_bar_type, _bar_type_to_tf
from backend_nautilus.registry.adapter import RegistryAdapter

MASTER_DATA = Path(str(Path(__file__).resolve().parents[2] / "data"))
AGG_TRADES_DIR = MASTER_DATA / "btcusdt" / "aggTrades"
INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")


# ---------------------------------------------------------------------------
# Harness helpers
# ---------------------------------------------------------------------------

def _make_actor(
    data_dir: str | Path = MASTER_DATA,
    initial_time_ns: int = 0,
    trader_id: str = "DELTA-TESTER-001",
) -> tuple[DeltaActor, RegistryAdapter, TestClock]:
    clock = TestClock()
    if initial_time_ns > 0:
        clock.set_time(initial_time_ns)
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    registry = RegistryAdapter()
    actor = DeltaActor(registry=registry, data_dir=data_dir, strict_warmup=False)
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    return actor, registry, clock


def _start_actor_no_warmup(actor: DeltaActor) -> None:
    for tf in TIMEFRAMES:
        actor._bar_types[tf] = _make_bar_type(actor._instrument_id, tf)
    actor.subscribe_trade_ticks(actor._instrument_id)
    for tf, bar_type in actor._bar_types.items():
        actor.subscribe_bars(bar_type)
    actor._schedule_daily_reset()
    for tf in TIMEFRAMES:
        actor._is_warmed_up[tf] = True


def _make_tick(
    ts_ns: int,
    price: float = 68000.0,
    size: float = 0.1,
    aggressor: AggressorSide = AggressorSide.BUYER,
    trade_id: int = 1,
) -> TradeTick:
    return TradeTick(
        instrument_id=INSTRUMENT_ID,
        price=Price.from_str(str(price)),
        size=Quantity.from_str(str(round(size, 8))),
        aggressor_side=aggressor,
        trade_id=TradeId(str(trade_id)),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _make_bar(ts_close_ns: int, tf: str, price: float = 68000.0, volume: float = 1.0) -> Bar:
    bar_type = _make_bar_type(INSTRUMENT_ID, tf)
    return Bar(
        bar_type=bar_type,
        open=Price.from_str(str(price)),
        high=Price.from_str(str(price + 10)),
        low=Price.from_str(str(price - 10)),
        close=Price.from_str(str(price)),
        volume=Quantity.from_str(str(round(volume, 8))),
        ts_event=ts_close_ns,
        ts_init=ts_close_ns,
    )


def _gen_trades(n: int, rng: random.Random) -> list[dict]:
    trades = []
    price = 68000.0
    for _ in range(n):
        price += rng.uniform(-50, 50)
        qty = round(rng.uniform(0.001, 2.0), 3)
        is_buyer_maker = rng.choice([True, False])
        trades.append({
            "price": round(price, 1),
            "quantity": qty,
            "is_buyer_maker": is_buyer_maker,
            "timestamp": 0,
        })
    return trades


# ---------------------------------------------------------------------------
# Test 1: Polarity smoke
# ---------------------------------------------------------------------------

class TestDeltaPolarity:
    def test_polarity_smoke(self):
        """4 trades: 2 buys + 2 sells, verify delta_5m == net delta."""
        actor, registry, clock = _make_actor()
        _start_actor_no_warmup(actor)

        base_ns = 1_700_000_000_000_000_000

        # BUY 0.5 + SELL 0.2 + BUY 0.1 + SELL 0.3 = net +0.1
        trades = [
            (0.5, AggressorSide.BUYER),
            (0.2, AggressorSide.SELLER),
            (0.1, AggressorSide.BUYER),
            (0.3, AggressorSide.SELLER),
        ]
        for i, (size, side) in enumerate(trades):
            tick = _make_tick(base_ns + i * 1_000_000, size=size, aggressor=side, trade_id=i + 1)
            actor.on_trade_tick(tick)

        bar_close_ns = base_ns + TIMEFRAMES["5m"] * 1_000_000_000
        bar = _make_bar(bar_close_ns, "5m")
        actor.on_bar(bar)

        delta_5m = registry.get("delta_5m")
        assert delta_5m is not None, "delta_5m not in registry"
        assert abs(delta_5m - 0.1) < 1e-9, f"Expected 0.1, got {delta_5m}"

        # Sell-side dominance check
        buy_vol = registry.get("delta_buy_volume_5m")
        sell_vol = registry.get("delta_sell_volume_5m")
        assert buy_vol is not None and sell_vol is not None
        assert abs(buy_vol - 0.6) < 1e-9
        assert abs(sell_vol - 0.5) < 1e-9


# ---------------------------------------------------------------------------
# Test 2: Synthetic byte-exact
# ---------------------------------------------------------------------------

class TestDeltaSyntheticParity:
    def test_synthetic_byte_exact(self):
        """5000 trades seed=1337 — all 65 numeric keys byte-exact vs master."""
        rng = random.Random(1337)
        trades = _gen_trades(5000, rng)

        epoch_ns = 1_735_689_600_000_000_000
        total_span_s = 8 * 86400
        trade_interval_ns = int(total_span_s / 5000 * 1e9)

        master_calc = DeltaCalculator()
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns)
        _start_actor_no_warmup(actor)

        next_bar_close = {tf: epoch_ns + TIMEFRAMES[tf] * 1_000_000_000 for tf in TIMEFRAMES}
        next_daily_reset_ns = epoch_ns + 86400 * 1_000_000_000

        comparison_points: list[tuple[str, dict, dict]] = []

        for i, trade in enumerate(trades):
            ts_ns = epoch_ns + i * trade_interval_ns

            while ts_ns >= next_daily_reset_ns:
                master_calc.reset_daily()
                next_daily_reset_ns += 86400 * 1_000_000_000

            master_calc.add_trade(trade)

            clock_events = clock.advance_time(ts_ns)
            for handler in clock_events:
                handler.handle()

            tick = _make_tick(
                ts_ns=ts_ns,
                price=trade["price"],
                size=trade["quantity"],
                aggressor=AggressorSide.BUYER if not trade["is_buyer_maker"] else AggressorSide.SELLER,
                trade_id=i + 1,
            )
            actor.on_trade_tick(tick)

            for tf in TIMEFRAMES:
                while ts_ns >= next_bar_close[tf]:
                    bar_close_ns = next_bar_close[tf]
                    period_start_ms = float(bar_close_ns // 1_000_000 - TIMEFRAMES[tf] * 1000)  # issue #268: ms

                    master_calc.close_period(tf, period_start_ms)
                    master_snap = master_calc.get_all_indicators(tf)

                    bar = _make_bar(bar_close_ns, tf, price=trade["price"])
                    actor.on_bar(bar)

                    nautilus_snap = {
                        key: registry.get(key)
                        for key in master_snap.keys()
                    }
                    comparison_points.append((tf, nautilus_snap, master_snap))
                    next_bar_close[tf] += TIMEFRAMES[tf] * 1_000_000_000

        assert comparison_points, "No bar closes — test is vacuous"

        failures = []
        for tf, nautilus_snap, master_snap in comparison_points:
            for key, m_val in master_snap.items():
                n_val = nautilus_snap.get(key)

                # Skip history list (checked in test_history_field)
                if key == f"delta_history_{tf}":
                    continue

                # OF1-A-001: intentional divergence at bar close. The master
                # reference calls DeltaCalculator.close_period() then
                # get_all_indicators() directly — close_period() resets the
                # running buffer, so master's delta_current_{tf} reads back
                # 0.0 right after close. DeltaActor.on_bar() (the fixed code
                # under test) deliberately overrides delta_current_{tf} with
                # the just-closed bar's delta at bar-close time so
                # cache/Cribado snapshots aren't frozen at 0.0 (see
                # TestDeltaCurrentAtBarClose). Compare against master's
                # delta_{tf} (the closed-bar delta) instead for this one key.
                if key == f"delta_current_{tf}":
                    m_val = master_snap[f"delta_{tf}"]

                if isinstance(m_val, float):
                    if m_val is None and n_val is None:
                        continue
                    if n_val is None:
                        failures.append(f"{key}: nautilus=None, master={m_val}")
                    elif abs(float(n_val) - float(m_val)) > 1e-9:
                        failures.append(f"{key}: {n_val:.12f} != {m_val:.12f}")
                elif isinstance(m_val, int):
                    if n_val != m_val:
                        failures.append(f"{key}: {n_val} != {m_val}")
                elif isinstance(m_val, str):
                    if n_val != m_val:
                        failures.append(f"{key}: {n_val!r} != {m_val!r}")
                elif m_val is None:
                    if n_val is not None:
                        failures.append(f"{key}: nautilus={n_val!r}, master=None")

        if failures:
            summary = "\n".join(failures[:10])
            pytest.fail(f"Synthetic parity FAILED ({len(failures)} mismatches):\n{summary}")


# ---------------------------------------------------------------------------
# Test 3: Real-day parity
# ---------------------------------------------------------------------------

class TestDeltaRealDayParity:
    def test_real_day_parity(self):
        """2026-03-10 real aggTrades: max_abs_diff < 1e-9 post-cutpoint."""
        parquet_file = AGG_TRADES_DIR / "2026-03-10.parquet"
        if not parquet_file.exists():
            pytest.skip(f"Real-day parquet not found: {parquet_file}")

        df = pd.read_parquet(parquet_file)
        df = df.sort_values("timestamp").reset_index(drop=True)

        midnight_ms = int(datetime(2026, 3, 10, tzinfo=timezone.utc).timestamp() * 1000)
        cutpoint_ms = midnight_ms + 15 * 3600 * 1000
        tf_cut = "15m"
        tf_ms = TIMEFRAMES[tf_cut] * 1000
        cutpoint_bar_close_ms = ((cutpoint_ms + tf_ms - 1) // tf_ms) * tf_ms

        epoch_ns = midnight_ms * 1_000_000

        master_calc = DeltaCalculator()
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns, trader_id="DELTA-TESTER-002")
        _start_actor_no_warmup(actor)

        next_bar_close = {
            tf: (midnight_ms + TIMEFRAMES[tf] * 1000) * 1_000_000
            for tf in TIMEFRAMES
        }
        next_daily_reset_ns = (midnight_ms + 86400 * 1000) * 1_000_000

        comparison_points_after_cut: list[tuple[str, dict, dict]] = []
        past_cutpoint = False

        for _, row in df.iterrows():
            ts_ms = int(row["timestamp"])
            ts_ns = ts_ms * 1_000_000
            price = float(row["price"])
            qty = float(row["quantity"])
            is_buyer_maker = bool(row["is_buyer_maker"])

            while ts_ns >= next_daily_reset_ns:
                master_calc.reset_daily()
                next_daily_reset_ns += 86400 * 1_000_000_000

            trade = {"price": price, "quantity": qty, "is_buyer_maker": is_buyer_maker, "timestamp": ts_ms}
            master_calc.add_trade(trade)

            clock_events = clock.advance_time(ts_ns)
            for handler in clock_events:
                handler.handle()

            tick = _make_tick(
                ts_ns=ts_ns, price=price, size=qty,
                aggressor=AggressorSide.SELLER if is_buyer_maker else AggressorSide.BUYER,
                trade_id=int(row["agg_trade_id"]),
            )
            actor.on_trade_tick(tick)

            for tf in TIMEFRAMES:
                while ts_ns >= next_bar_close[tf]:
                    bar_close_ns = next_bar_close[tf]
                    bar_close_ms_k = bar_close_ns // 1_000_000
                    period_start_ms = float(bar_close_ms_k - TIMEFRAMES[tf] * 1000)  # issue #268: ms

                    master_calc.close_period(tf, period_start_ms)
                    master_snap = master_calc.get_all_indicators(tf)

                    bar = _make_bar(bar_close_ns, tf, price=price)
                    actor.on_bar(bar)

                    if bar_close_ms_k >= cutpoint_bar_close_ms:
                        past_cutpoint = True
                        nautilus_snap = {key: registry.get(key) for key in master_snap.keys()}
                        comparison_points_after_cut.append((tf, nautilus_snap, master_snap))

                    next_bar_close[tf] += TIMEFRAMES[tf] * 1_000_000_000

        if not past_cutpoint:
            pytest.fail("Cut-point not reached — test vacuous")

        failures = []
        for tf, nautilus_snap, master_snap in comparison_points_after_cut:
            for key, m_val in master_snap.items():
                if key == f"delta_history_{tf}":
                    continue
                n_val = nautilus_snap.get(key)
                if isinstance(m_val, float):
                    if n_val is None and m_val is None:
                        continue
                    if n_val is None or m_val is None:
                        failures.append(f"{key}: one is None ({n_val}, {m_val})")
                    elif abs(float(n_val) - float(m_val)) > 1e-9:
                        failures.append(f"{key}: diff={abs(float(n_val) - float(m_val)):.2e}")
                elif isinstance(m_val, (int, str)):
                    if n_val != m_val:
                        failures.append(f"{key}: {n_val!r} != {m_val!r}")
                elif m_val is None:
                    if n_val is not None:
                        failures.append(f"{key}: nautilus={n_val!r}, master=None")

        if failures:
            summary = "\n".join(failures[:10])
            pytest.fail(f"Real-day parity FAILED ({len(failures)} mismatches):\n{summary}")


# ---------------------------------------------------------------------------
# Test 4: History field element-wise (I-4 + FR-CF-3)
# ---------------------------------------------------------------------------

class TestDeltaHistoryField:
    def test_history_field(self):
        """delta_history_{tf} element-wise byte-exact vs master, and history NOT cleared on reset."""
        rng = random.Random(42)
        trades = _gen_trades(500, rng)

        epoch_ns = 1_735_689_600_000_000_000
        total_span_s = 2 * 86400
        trade_interval_ns = int(total_span_s / 500 * 1e9)

        master_calc = DeltaCalculator()
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns)
        _start_actor_no_warmup(actor)

        next_bar_close = {tf: epoch_ns + TIMEFRAMES[tf] * 1_000_000_000 for tf in TIMEFRAMES}
        next_daily_reset_ns = epoch_ns + 86400 * 1_000_000_000

        for i, trade in enumerate(trades):
            ts_ns = epoch_ns + i * trade_interval_ns

            while ts_ns >= next_daily_reset_ns:
                master_calc.reset_daily()
                next_daily_reset_ns += 86400 * 1_000_000_000

            master_calc.add_trade(trade)
            clock_events = clock.advance_time(ts_ns)
            for handler in clock_events:
                handler.handle()

            tick = _make_tick(
                ts_ns=ts_ns, price=trade["price"], size=trade["quantity"],
                aggressor=AggressorSide.BUYER if not trade["is_buyer_maker"] else AggressorSide.SELLER,
                trade_id=i + 1,
            )
            actor.on_trade_tick(tick)

            for tf in TIMEFRAMES:
                while ts_ns >= next_bar_close[tf]:
                    bar_close_ns = next_bar_close[tf]
                    period_start_ms = float(bar_close_ns // 1_000_000 - TIMEFRAMES[tf] * 1000)  # issue #268: ms
                    master_calc.close_period(tf, period_start_ms)
                    master_snap = master_calc.get_all_indicators(tf)

                    bar = _make_bar(bar_close_ns, tf, price=trade["price"])
                    actor.on_bar(bar)
                    next_bar_close[tf] += TIMEFRAMES[tf] * 1_000_000_000

        # Compare histories for all TFs at final state
        failures = []
        for tf in TIMEFRAMES:
            m_hist = list(master_calc._history[tf])
            n_hist = registry.get(f"delta_history_{tf}") or []

            if len(m_hist) != len(n_hist):
                failures.append(f"delta_history_{tf}: len master={len(m_hist)}, nautilus={len(n_hist)}")
                continue

            for i, (m_entry, n_entry) in enumerate(zip(m_hist, n_hist)):
                for hkey in ["delta", "buy_volume", "sell_volume", "total_volume", "timestamp"]:
                    mv = m_entry.get(hkey)
                    nv = n_entry.get(hkey)
                    if mv is None and nv is None:
                        continue
                    if isinstance(mv, float) and isinstance(nv, float):
                        if abs(mv - nv) > 1e-9:
                            failures.append(f"delta_history_{tf}[{i}][{hkey}]: {mv} != {nv}")
                    elif mv != nv:
                        failures.append(f"delta_history_{tf}[{i}][{hkey}]: {mv!r} != {nv!r}")

        if failures:
            summary = "\n".join(failures[:10])
            pytest.fail(f"History field FAILED ({len(failures)} mismatches):\n{summary}")

        # Verify history is NOT cleared after daily reset (I-4)
        pre_reset_hist_len = len(registry.get("delta_history_5m") or [])
        master_calc.reset_daily()
        post_master_hist_len = len(list(master_calc._history["5m"]))
        assert post_master_hist_len == pre_reset_hist_len, \
            f"reset_daily() must NOT clear history: before={pre_reset_hist_len}, after={post_master_hist_len}"


# ---------------------------------------------------------------------------
# Test 5: Daily reset
# ---------------------------------------------------------------------------

class TestDeltaDailyReset:
    def test_daily_reset(self):
        """reset_daily() clears session_delta but NOT history."""
        actor, registry, clock = _make_actor()
        _start_actor_no_warmup(actor)

        epoch_ns = 1_735_689_600_000_000_000
        clock.set_time(epoch_ns)

        # Feed 10 buy trades
        for i in range(10):
            tick = _make_tick(
                epoch_ns + i * 1_000_000,
                size=1.0,
                aggressor=AggressorSide.BUYER,
                trade_id=i + 1,
            )
            actor.on_trade_tick(tick)

        # Close a 5m bar to build history
        bar = _make_bar(epoch_ns + TIMEFRAMES["5m"] * 1_000_000_000, "5m")
        actor.on_bar(bar)

        hist_before = registry.get("delta_history_5m") or []
        assert len(hist_before) > 0, "Expected history before reset"

        # Manually trigger daily reset
        actor._delta_calc.reset_daily()

        # History must be intact (I-4)
        hist_after_direct = list(actor._delta_calc._history["5m"])
        assert len(hist_after_direct) == len(hist_before), \
            f"History was cleared by reset_daily! before={len(hist_before)}, after={len(hist_after_direct)}"

        # Session delta must be 0 after reset
        assert actor._delta_calc._session_delta == 0.0, \
            f"session_delta should be 0 after reset, got {actor._delta_calc._session_delta}"


# ---------------------------------------------------------------------------
# Test 6: delta_ratio buyer fraction (I-5)
# ---------------------------------------------------------------------------

class TestDeltaRatioBuyerFraction:
    def test_delta_ratio_buyer_fraction(self):
        """delta_ratio_{tf} stores buyer fraction buy / (buy + sell)."""
        actor, registry, clock = _make_actor()
        _start_actor_no_warmup(actor)

        base_ns = 1_700_000_000_000_000_000

        trades = [
            (30.0, AggressorSide.BUYER),
            (50.0, AggressorSide.SELLER),
        ]
        for i, (size, side) in enumerate(trades):
            tick = _make_tick(base_ns + i * 1_000_000, size=size, aggressor=side, trade_id=i + 1)
            actor.on_trade_tick(tick)

        bar = _make_bar(base_ns + TIMEFRAMES["5m"] * 1_000_000_000, "5m")
        actor.on_bar(bar)

        ratio = registry.get("delta_ratio_5m")
        buy_vol = registry.get("delta_buy_volume_5m")
        sell_vol = registry.get("delta_sell_volume_5m")

        assert buy_vol == 30.0
        assert sell_vol == 50.0
        assert ratio == pytest.approx(0.375)

    def test_delta_current_is_visible_intrabar(self):
        actor, registry, clock = _make_actor()
        _start_actor_no_warmup(actor)

        base_ns = 1_700_000_000_000_000_000
        actor.on_trade_tick(_make_tick(base_ns, size=2.0, aggressor=AggressorSide.BUYER, trade_id=1))
        actor.on_trade_tick(_make_tick(base_ns + 1_000_000, size=0.5, aggressor=AggressorSide.SELLER, trade_id=2))

        assert registry.get("delta_current_5m") == pytest.approx(1.5)
        assert registry.get("delta_current_15m") == pytest.approx(1.5)


# ---------------------------------------------------------------------------
# FIX-4: zero-volume bar must be NEUTRAL, not SELLERS (forensic audit)
# ---------------------------------------------------------------------------

class TestDeltaZeroVolumeNeutral:
    """An empty bar (total_vol == 0) must be labelled NEUTRAL.

    BUG (pre-fix): total=0 -> neutral_threshold=0 -> `abs(0) < 0` is False ->
    `delta > 0` is False (delta is also 0) -> falls through to SELLERS.
    """

    def test_zero_volume_bar_is_neutral(self):
        calc = DeltaCalculator()
        # Close a period with no trades at all -> delta=0, total_volume=0.
        calc.close_period("5m", 0.0)
        ind = calc.get_all_indicators("5m")
        assert ind["delta_dominance_5m"] == "NEUTRAL", (
            f"Zero-volume bar must be NEUTRAL, got {ind['delta_dominance_5m']}"
        )

    def test_zero_volume_bar_actor_registry(self):
        actor, registry, clock = _make_actor()
        _start_actor_no_warmup(actor)

        base_ns = 1_700_000_000_000_000_000
        # No trades fed at all -> bar close with zero volume.
        bar = _make_bar(base_ns + TIMEFRAMES["5m"] * 1_000_000_000, "5m")
        actor.on_bar(bar)

        assert registry.get("delta_dominance_5m") == "NEUTRAL"


# ---------------------------------------------------------------------------
# OF1-A-001: delta_current_{tf} must equal the closed bar's delta at bar
# close, not 0.0 (close_period() resets the running buffer BEFORE
# get_all_indicators() reads delta_current_{tf} from get_current()).
# ---------------------------------------------------------------------------

class TestDeltaCurrentAtBarClose:
    def test_delta_current_matches_closed_bar_not_zero(self):
        """Bar-close snapshot: delta_current_{tf} must equal the just-closed
        bar's delta (buy - sell), NOT the post-reset 0.0.

        Regression: DeltaActor.on_bar() called close_period(tf, ...) (which
        resets self._current[tf] to zero) THEN get_all_indicators(tf), whose
        delta_current_{tf} reads get_current(tf)["delta"] == 0.0. Cribado
        cache snapshots taken at 5m bar close froze delta_current_5m at 0.0
        forever, so conditions like `delta_current_5m > X` could never fire.
        """
        actor, registry, clock = _make_actor()
        _start_actor_no_warmup(actor)

        base_ns = 1_700_000_000_000_000_000
        # Buy 3.0, sell 1.0 -> expected closed-bar delta = 2.0
        actor.on_trade_tick(_make_tick(base_ns, size=3.0, aggressor=AggressorSide.BUYER, trade_id=1))
        actor.on_trade_tick(_make_tick(base_ns + 1_000_000, size=1.0, aggressor=AggressorSide.SELLER, trade_id=2))

        bar = _make_bar(base_ns + TIMEFRAMES["5m"] * 1_000_000_000, "5m")
        actor.on_bar(bar)

        delta_5m = registry.get("delta_5m")
        delta_current_5m = registry.get("delta_current_5m")

        assert delta_5m == pytest.approx(2.0), f"delta_5m should be 2.0, got {delta_5m}"
        assert delta_current_5m == pytest.approx(2.0), (
            f"delta_current_5m at bar close must equal the closed bar's delta "
            f"(2.0), not the post-reset buffer (0.0) — got {delta_current_5m}"
        )
        # delta_current and delta must agree at bar-close time (they describe
        # the same just-closed period).
        assert delta_current_5m == delta_5m

    def test_delta_current_resets_for_next_period_after_new_ticks(self):
        """After a bar close, new intrabar ticks must still correctly drive
        delta_current_{tf} for the NEXT period (the fix must not freeze
        delta_current at the previous bar's value forever)."""
        actor, registry, clock = _make_actor()
        _start_actor_no_warmup(actor)

        base_ns = 1_700_000_000_000_000_000
        actor.on_trade_tick(_make_tick(base_ns, size=3.0, aggressor=AggressorSide.BUYER, trade_id=1))
        actor.on_trade_tick(_make_tick(base_ns + 1_000_000, size=1.0, aggressor=AggressorSide.SELLER, trade_id=2))
        bar1 = _make_bar(base_ns + TIMEFRAMES["5m"] * 1_000_000_000, "5m")
        actor.on_bar(bar1)
        assert registry.get("delta_current_5m") == pytest.approx(2.0)

        # New period: single sell tick -> intrabar delta_current should be -0.5
        next_tick_ns = base_ns + TIMEFRAMES["5m"] * 1_000_000_000 + 1_000_000
        actor.on_trade_tick(_make_tick(next_tick_ns, size=0.5, aggressor=AggressorSide.SELLER, trade_id=3))
        assert registry.get("delta_current_5m") == pytest.approx(-0.5), (
            "delta_current_5m must track the new period's running partial after "
            "the previous bar's close-time override, not stay frozen at 2.0"
        )
