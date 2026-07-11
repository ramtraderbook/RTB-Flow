"""ChangepointActor tests — Nautilus seam (requires nautilus_trader / .venv-nautilus).

Mirrors test_delta_parity.py harness conventions: TestClock + MessageBus +
TestComponentStubs + RegistryAdapter, no real kernel.
"""
from __future__ import annotations

import math
from pathlib import Path

import pytest

from nautilus_trader.common.component import TestClock, MessageBus
from nautilus_trader.model.data import Bar, TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TraderId, TradeId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.orderflow.changepoint_actor import ChangepointActor
from backend_nautilus.indicators.orderflow.changepoint import (
    ChangepointDetector,
    CHANGEPOINT_PUBLISH_THROTTLE_MS,
)
from backend_nautilus.indicators.base_accumulator_actor import (
    TIMEFRAMES,
    _make_bar_type,
)
from backend_nautilus.registry.adapter import RegistryAdapter

INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")


def _make_actor(
    initial_time_ns: int = 0,
    trader_id: str = "CP-TESTER-001",
) -> tuple[ChangepointActor, RegistryAdapter, TestClock]:
    clock = TestClock()
    if initial_time_ns > 0:
        clock.set_time(initial_time_ns)
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    registry = RegistryAdapter()
    actor = ChangepointActor(registry=registry, strict_warmup=False)
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    return actor, registry, clock


def _start_actor(actor: ChangepointActor) -> None:
    for tf in TIMEFRAMES:
        actor._bar_types[tf] = _make_bar_type(actor._instrument_id, tf)
    actor.subscribe_trade_ticks(actor._instrument_id)
    for tf, bar_type in actor._bar_types.items():
        actor.subscribe_bars(bar_type)
    for tf in TIMEFRAMES:
        actor._is_warmed_up[tf] = True


def _make_tick(ts_ns: int, size: float = 0.1, aggressor: AggressorSide = AggressorSide.BUYER, trade_id: int = 1) -> TradeTick:
    return TradeTick(
        instrument_id=INSTRUMENT_ID,
        price=Price.from_str("68000.0"),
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


# ---------------------------------------------------------------------------
# 4.1 — subscribes to Bar data for all canonical TFs; no-op on trade tick
# ---------------------------------------------------------------------------

class TestChangepointSubscriptions:
    def test_subscribes_to_all_tf_bars(self):
        actor, registry, clock = _make_actor()
        _start_actor(actor)
        assert set(actor._bar_types.keys()) == set(TIMEFRAMES.keys())

    def test_on_trade_tick_is_noop(self):
        actor, registry, clock = _make_actor()
        _start_actor(actor)
        tick = _make_tick(1_000_000)
        # Must not raise, must not touch registry.
        actor.on_trade_tick(tick)
        for tf in TIMEFRAMES:
            assert registry.get(f"changepoint_prob_{tf}") is None


# ---------------------------------------------------------------------------
# 4.2 / 4.3 — on_bar reads delta_{tf}, updates detector, publishes 3 keys
# ---------------------------------------------------------------------------

class TestChangepointPublish:
    def test_on_bar_reads_delta_and_publishes(self):
        actor, registry, clock = _make_actor()
        _start_actor(actor)

        registry.set("delta_5m", 12.5)
        bar = _make_bar(1_000_000_000, "5m")
        actor.on_bar(bar)

        # ADR-0012: ALL THREE keys are gated to None before convergence
        # (n_obs >= CHANGEPOINT_CONVERGE_BARS = 250) — run_length no longer
        # leaks a chunk-relative `n_obs - 1` count during warmup.
        assert registry.get("changepoint_prob_5m") is None
        assert registry.get("changepoint_detected_5m") is None
        assert registry.get("changepoint_run_length_5m") is None

    def test_missing_delta_defaults_to_zero_not_crash(self):
        actor, registry, clock = _make_actor()
        _start_actor(actor)
        bar = _make_bar(1_000_000_000, "5m")
        actor.on_bar(bar)  # no delta_5m set
        # Warmup still fails closed (None), even though the underlying delta
        # observation itself was defaulted to 0.0 (Round-2 Judgment-Day fix).
        assert registry.get("changepoint_prob_5m") is None
        assert registry.get("changepoint_detected_5m") is None

    def test_nan_delta_does_not_poison_posterior(self):
        # A non-finite upstream delta (NaN/inf from a degraded bar) must be
        # neutralized to 0.0 — otherwise it poisons the log-space posterior
        # permanently (NaN propagates to every subsequent bar).
        actor, registry, clock = _make_actor()
        _start_actor(actor)

        for i, bad in enumerate((float("nan"), float("inf"), float("-inf"))):
            registry.set("delta_5m", bad)
            actor.on_bar(_make_bar(1_000_000_000 * (i + 1), "5m"))

        # Follow the degraded bars with a clean observation; the posterior
        # must remain finite and well-formed (not NaN). Still inside warmup
        # (4 obs < CHANGEPOINT_WARMUP_BARS=20), so the PUBLISHED prob is None
        # (fail-closed) — assert non-poisoning via the internal detector state
        # instead of the (intentionally None) published indicator.
        registry.set("delta_5m", 5.0)
        actor.on_bar(_make_bar(1_000_000_000 * 10, "5m"))

        assert registry.get("changepoint_prob_5m") is None
        state = actor._calc._states["5m"]
        assert all(math.isfinite(v) for v in state.logp)
        total = sum(math.exp(v) for v in state.logp)
        assert 0.0 <= total <= 1.0 + 1e-9
        assert abs(total - 1.0) < 1e-9


# ---------------------------------------------------------------------------
# 4.4 / 4.5 — throttle never alters posterior math
# ---------------------------------------------------------------------------

class TestChangepointThrottle:
    def test_throttled_publish_still_updates_posterior_every_bar(self):
        actor, registry, clock = _make_actor()
        _start_actor(actor)

        base_ns = 1_700_000_000_000_000_000
        for i in range(3):
            registry.set("delta_5m", 1.0 + i)
            bar = _make_bar(base_ns + i * 1_000_000, "5m")  # well within throttle window
            actor.on_bar(bar)

        # Internal detector state must reflect 3 updates.
        state = actor._calc._states["5m"]
        assert state.n_obs == 3

    def test_throttle_does_not_change_final_posterior_value(self):
        base_ns = 1_700_000_000_000_000_000
        deltas = [1.0, -2.0, 3.5, 0.2, -1.1]

        # Run A: throttle effectively disabled (bars spaced far apart in sim-time).
        actor_a, registry_a, _ = _make_actor(trader_id="CP-A")
        _start_actor(actor_a)
        for i, d in enumerate(deltas):
            registry_a.set("delta_5m", d)
            bar = _make_bar(base_ns + i * 10_000_000_000, "5m")  # 10s apart
            actor_a.on_bar(bar)

        # Run B: throttle enabled, bars close together (within 500ms window).
        actor_b, registry_b, _ = _make_actor(trader_id="CP-B")
        _start_actor(actor_b)
        for i, d in enumerate(deltas):
            registry_b.set("delta_5m", d)
            bar = _make_bar(base_ns + i * 1_000_000, "5m")  # 1ms apart
            actor_b.on_bar(bar)

        state_a = actor_a._calc._states["5m"]
        state_b = actor_b._calc._states["5m"]
        assert state_a.logp == state_b.logp
        assert state_a.n_obs == state_b.n_obs == len(deltas)


# ---------------------------------------------------------------------------
# 4.6 — independent per-TF posteriors
# ---------------------------------------------------------------------------

class TestChangepointPerTfIndependence:
    def test_5m_bar_close_does_not_touch_1h_keys(self):
        actor, registry, clock = _make_actor()
        _start_actor(actor)

        registry.set("delta_1h", 5.0)
        bar_1h = _make_bar(1_000_000_000, "1h")
        actor.on_bar(bar_1h)
        # ADR-0012: still pre-convergence (1 obs < CHANGEPOINT_CONVERGE_BARS=250)
        # — ALL THREE keys, including run_length, are None (fail-closed).
        prior_1h_prob = registry.get("changepoint_prob_1h")
        assert prior_1h_prob is None
        assert registry.get("changepoint_run_length_1h") is None

        registry.set("delta_5m", 2.0)
        bar_5m = _make_bar(1_300_000_000, "5m")
        actor.on_bar(bar_5m)

        assert registry.get("changepoint_prob_1h") == prior_1h_prob


# ---------------------------------------------------------------------------
# M5(a) — ordering/integration: DeltaActor produces delta_{tf}, then
# ChangepointActor.on_bar consumes it for the SAME bar-close event (design
# "Nautilus delivers bars to actors in registration order", DeltaActor
# before ChangepointActor in FULL_ACTOR_ORDER).
# ---------------------------------------------------------------------------

class TestChangepointConsumesDeltaActorOutput:
    def test_delta_actor_produces_input_changepoint_actor_consumes(self):
        from backend_nautilus.indicators.orderflow.delta_actor import DeltaActor

        clock = TestClock()
        msgbus = MessageBus(trader_id=TraderId("CP-ORDER-TESTER-001"), clock=clock)
        cache = TestComponentStubs.cache()
        portfolio = TestComponentStubs.portfolio()
        registry = RegistryAdapter()  # shared registry — the actual coupling point

        delta_actor = DeltaActor(
            registry=registry,
            data_dir=str(Path(__file__).resolve().parents[2] / "data"),
            strict_warmup=False,
        )
        delta_actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
        for tf in TIMEFRAMES:
            delta_actor._bar_types[tf] = _make_bar_type(delta_actor._instrument_id, tf)
        delta_actor.subscribe_trade_ticks(delta_actor._instrument_id)
        for tf, bar_type in delta_actor._bar_types.items():
            delta_actor.subscribe_bars(bar_type)
        for tf in TIMEFRAMES:
            delta_actor._is_warmed_up[tf] = True

        cp_actor = ChangepointActor(registry=registry, strict_warmup=False)
        cp_actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
        _start_actor(cp_actor)

        base_ns = 1_700_000_000_000_000_000
        for i in range(5):
            tick = _make_tick(
                base_ns + i * 1_000_000,
                size=1.0,
                aggressor=AggressorSide.BUYER,
                trade_id=i + 1,
            )
            delta_actor.on_trade_tick(tick)

        bar = _make_bar(base_ns + 300_000_000_000, "5m")
        delta_actor.on_bar(bar)  # DeltaActor publishes delta_5m first (registration order)
        delta_5m = registry.get("delta_5m")
        assert delta_5m is not None and delta_5m > 0, "expected buy-heavy closed delta"

        cp_actor.on_bar(bar)  # ChangepointActor consumes the SAME closed-bar delta_5m

        # An independent detector fed the identical observed delta value must
        # produce identical indicators — proving ChangepointActor consumed
        # DeltaActor's published value, not a stale/zero fallback.
        ref_detector = ChangepointDetector()
        ref_detector.update("5m", delta_5m, now_ts_ms=bar.ts_event // 1_000_000)
        expected = ref_detector.get_all_indicators("5m")

        assert cp_actor._calc._states["5m"].n_obs == 1
        assert cp_actor._calc.get_all_indicators("5m") == expected
        assert registry.get("changepoint_run_length_5m") == expected["changepoint_run_length_5m"]


# ---------------------------------------------------------------------------
# M5(b) — registry-level determinism: running the actor path twice over the
# same bar sequence must produce bit-exact identical published series.
# ---------------------------------------------------------------------------

class TestChangepointActorDeterminism:
    def test_two_runs_over_same_bar_sequence_are_bit_exact(self):
        deltas = [1.0, -2.0, 3.5, 0.2, -1.1, 4.0, -0.3, 2.2, -3.3, 0.0]
        base_ns = 1_700_000_000_000_000_000

        def _run() -> list[dict]:
            actor, registry, _ = _make_actor(trader_id="CP-DET-TESTER")
            _start_actor(actor)
            results = []
            for i, d in enumerate(deltas):
                registry.set("delta_5m", d)
                bar = _make_bar(base_ns + i * 1_000_000_000, "5m")
                actor.on_bar(bar)
                results.append(
                    {
                        "prob": registry.get("changepoint_prob_5m"),
                        "detected": registry.get("changepoint_detected_5m"),
                        "run_length": registry.get("changepoint_run_length_5m"),
                    }
                )
            return results

        run_a = _run()
        run_b = _run()

        assert run_a == run_b, "changepoint_* series must be bit-exact across identical replays"


# ---------------------------------------------------------------------------
# 4.8 — zero import of market_mode module
# ---------------------------------------------------------------------------

def test_no_market_mode_import():
    src = Path(__file__).resolve().parents[1] / "indicators" / "orderflow" / "changepoint_actor.py"
    for line in src.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("import ") or stripped.startswith("from "):
            assert "market_mode" not in stripped
            assert "MarketModeClassifier" not in stripped
