"""Load-bearing no-lookahead fidelity test for LiquidationActor's sim-time cursor feed.

Proves the central contract of `liq-backtest-seeding`: recorded forceOrder
liquidation events are LOADED once (passive), but only FED into the
calculator up to the current sim-time via `_drain_up_to()` — never bulk-fed
at t=0. Mirrors the synthetic-fixture harness style used by
`test_liquidation_parity.py` (`_gen_synthetic_liq_events`) and the parquet
layout used by `test_data_loader_sort_stability_and_gaps.py`.

Coverage:
  1. No-lookahead as-of: draining to t2 reflects t1+t2 only, NOT t3 — and the
     assertion is structured to FAIL against a bulk-seed-all implementation.
  2. Empty data: no parquet files -> all liq_* None, no exception.
  3. Determinism: two fresh actor instances, same fixtures -> bit-identical
     liq_* output at each checkpoint sim-time.
  4. Cursor integrity: monotonically increasing sim-times drain each event
     exactly once, in order, none skipped, none re-processed.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from backend_nautilus.indicators.orderflow.liquidations_actor import LiquidationActor
from backend_nautilus.registry.adapter import RegistryAdapter

_DAY = "2026-03-01"
_DAY_START_MS = 1_772_323_200_000  # 2026-03-01T00:00:00Z


def _write_liq_parquet(data_dir: Path, symbol: str, day: str, events: list[dict]) -> None:
    path = data_dir / symbol.lower() / "liquidations" / f"{day}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(events).to_parquet(path, index=False)


def _three_events() -> tuple[dict, dict, dict]:
    """Three synthetic forceOrder events at t1 < t2 < t3, same UTC day."""
    t1 = {
        "timestamp": _DAY_START_MS + 60_000,
        "price": 85_000.0,
        "quantity": 1.0,
        "side": "SELL",  # LONG liquidation
    }
    t2 = {
        "timestamp": _DAY_START_MS + 120_000,
        "price": 85_100.0,
        "quantity": 2.0,
        "side": "SELL",
    }
    t3 = {
        "timestamp": _DAY_START_MS + 180_000,
        "price": 85_200.0,
        "quantity": 3.0,
        "side": "BUY",  # SHORT liquidation
    }
    return t1, t2, t3


# ═══════════════════════════════════════════════════════════════════════
# 1. No-lookahead as-of
# ═══════════════════════════════════════════════════════════════════════


class TestNoLookaheadAsOf:
    def test_drain_up_to_t2_excludes_t3(self, tmp_path):
        """At sim-time t2, published liq_* reflects t1+t2 only, NOT t3.

        Structured so this test FAILS against a bulk-seed (seed_events(all))
        implementation: a bulk feed at construction time would make
        liq_total_count_5m == 3 immediately, regardless of which sim-time is
        drained to. The cursor implementation must show exactly 2.
        """
        t1, t2, t3 = _three_events()
        _write_liq_parquet(tmp_path, "btcusdt", _DAY, [t1, t2, t3])

        registry = RegistryAdapter()
        actor = LiquidationActor(registry=registry, data_dir=tmp_path, symbol="btcusdt")

        # Sanity: loading is passive — nothing fed into the calculator yet.
        assert actor._has_data is False
        assert actor._next_idx == 0
        assert len(actor._events) == 3

        # Drain only up to t2's timestamp.
        actor._drain_up_to(t2["timestamp"])

        indicators = actor._get_current_indicators()
        assert indicators["liq_total_count_5m"] == 2, (
            f"Expected exactly 2 events drained (t1+t2), got "
            f"{indicators['liq_total_count_5m']} — t3 leaked (lookahead) or a "
            f"bulk-seed path was used instead of the sim-time cursor."
        )
        # Long liq at t1 (1.0 qty) + long liq at t2 (2.0 qty) = 3.0 long volume.
        assert indicators["liq_long_volume_5m"] == pytest.approx(3.0)
        assert indicators["liq_short_volume_5m"] == 0.0
        assert actor._next_idx == 2

    def test_future_event_becomes_visible_after_t3(self, tmp_path):
        """Once sim-time reaches t3, the third event becomes visible."""
        t1, t2, t3 = _three_events()
        _write_liq_parquet(tmp_path, "btcusdt", _DAY, [t1, t2, t3])

        registry = RegistryAdapter()
        actor = LiquidationActor(registry=registry, data_dir=tmp_path, symbol="btcusdt")

        actor._drain_up_to(t2["timestamp"])
        actor._drain_up_to(t3["timestamp"])

        indicators = actor._get_current_indicators()
        assert indicators["liq_total_count_5m"] == 3
        assert indicators["liq_short_volume_5m"] == pytest.approx(3.0)
        assert actor._next_idx == 3


# ═══════════════════════════════════════════════════════════════════════
# 2. Empty data
# ═══════════════════════════════════════════════════════════════════════


class TestEmptyData:
    def test_no_parquet_files_all_none(self, tmp_path):
        """No liquidation parquet for the range -> all liq_* None, no exception."""
        registry = RegistryAdapter()
        actor = LiquidationActor(registry=registry, data_dir=tmp_path, symbol="btcusdt")

        assert actor._events == []
        assert actor._has_data is False

        # Driving the cursor over an empty event list must not raise.
        actor._drain_up_to(_DAY_START_MS + 999_999)

        indicators = actor._get_current_indicators()
        for key, val in indicators.items():
            assert val is None, f"Expected None for {key} with no recorded data, got {val!r}"


# ═══════════════════════════════════════════════════════════════════════
# 3. Determinism
# ═══════════════════════════════════════════════════════════════════════


class TestDeterminism:
    def test_two_runs_bit_identical(self, tmp_path):
        """Two fresh actor instances over the same fixtures produce identical output."""
        t1, t2, t3 = _three_events()
        _write_liq_parquet(tmp_path, "btcusdt", _DAY, [t1, t2, t3])

        checkpoints = [t1["timestamp"], t2["timestamp"], t3["timestamp"]]

        def _run() -> list[dict]:
            registry = RegistryAdapter()
            actor = LiquidationActor(registry=registry, data_dir=tmp_path, symbol="btcusdt")
            snapshots = []
            for ts in checkpoints:
                actor._drain_up_to(ts)
                snapshots.append(actor._get_current_indicators())
            return snapshots

        run_a = _run()
        run_b = _run()

        assert len(run_a) == len(run_b) == len(checkpoints)
        for i, (snap_a, snap_b) in enumerate(zip(run_a, run_b)):
            assert snap_a == snap_b, f"Checkpoint {i}: non-deterministic output"


# ═══════════════════════════════════════════════════════════════════════
# 4. Cursor integrity
# ═══════════════════════════════════════════════════════════════════════


class TestCursorIntegrity:
    def test_each_event_drained_exactly_once(self, tmp_path):
        """Monotonically increasing sim-times drain each event exactly once."""
        t1, t2, t3 = _three_events()
        _write_liq_parquet(tmp_path, "btcusdt", _DAY, [t1, t2, t3])

        registry = RegistryAdapter()
        actor = LiquidationActor(registry=registry, data_dir=tmp_path, symbol="btcusdt")

        call_count = {"n": 0}
        original_add = actor._calc.add_liquidation

        def _spy_add(data):
            call_count["n"] += 1
            return original_add(data)

        actor._calc.add_liquidation = _spy_add  # type: ignore[method-assign]

        # Drive with monotonically increasing sim-times, including a
        # repeated call at the same sim-time (must be a strict no-op) and a
        # call between t1 and t2 (must not skip ahead of t2).
        sim_times = [
            t1["timestamp"] - 1,       # before any event — no-op
            t1["timestamp"],           # drains event 1
            t1["timestamp"],           # repeat — must NOT re-drain event 1
            t2["timestamp"] - 1,       # between t1 and t2 — no-op
            t2["timestamp"],           # drains event 2
            t3["timestamp"],           # drains event 3
            t3["timestamp"] + 10_000,  # repeat past end — no-op
        ]
        for ts in sim_times:
            actor._drain_up_to(ts)

        assert call_count["n"] == 3, (
            f"Expected exactly 3 add_liquidation calls (one per event), got "
            f"{call_count['n']} — cursor re-processed or skipped an event."
        )
        assert actor._next_idx == 3
        indicators = actor._get_current_indicators()
        assert indicators["liq_total_count_5m"] == 3

    def test_no_event_left_undrained_when_timestamp_reached(self, tmp_path):
        """A single drain call to the max timestamp drains ALL reached events."""
        t1, t2, t3 = _three_events()
        _write_liq_parquet(tmp_path, "btcusdt", _DAY, [t1, t2, t3])

        registry = RegistryAdapter()
        actor = LiquidationActor(registry=registry, data_dir=tmp_path, symbol="btcusdt")

        actor._drain_up_to(t3["timestamp"])

        assert actor._next_idx == len(actor._events) == 3
        indicators = actor._get_current_indicators()
        assert indicators["liq_total_count_5m"] == 3
