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

import os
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
    df = pd.DataFrame(events)
    # Pin timestamp to int64 ms explicitly at write time — matches the
    # dtype the actor coerces to on read (mirrors test_net_backtest_feed_asof.py).
    df = df.assign(timestamp=df["timestamp"].astype("int64"))
    # Atomic write (tmp file + os.replace): eliminates a Windows
    # write-visibility race where a reader (glob + read_parquet) in the
    # SAME test could observe a partially-flushed or stale file.
    tmp_path_ = path.with_suffix(".parquet.tmp")
    df.to_parquet(tmp_path_, index=False)
    os.replace(tmp_path_, path)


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


# ═══════════════════════════════════════════════════════════════════════
# 5. Pre-replay-window backlog filtering (CRITICAL fix, JD Round 1 C1)
# ═══════════════════════════════════════════════════════════════════════


class TestPreReplayWindowBacklogFiltering:
    """Recorded liquidation Parquet covers the FULL available history, not
    just the backtest window. Without filtering, `_drain_up_to()` at the
    first tick would dump the entire pre-window backlog into the
    calculator's period counters (period counters are only reset on
    `close_period`, not window-pruned) — a false signal at the opening
    bar(s) that live never sees (live starts cold). This test MUST fail
    against the unfiltered (pre-fix) code and pass after the fix.
    """

    def test_pre_window_backlog_dropped_opening_period_starts_cold(self, tmp_path):
        """Events strictly before replay_start_ms must NOT reach the calculator.

        Two events are BEFORE replay_start_ms (the historical backlog) and
        one event is AT/AFTER it (inside the backtest window). Draining at
        the first in-window tick must reflect ONLY the in-window event.
        """
        replay_start_ms = _DAY_START_MS + 150_000

        backlog_1 = {
            "timestamp": _DAY_START_MS + 60_000,  # strictly before window
            "price": 85_000.0,
            "quantity": 1.0,
            "side": "SELL",
        }
        backlog_2 = {
            "timestamp": _DAY_START_MS + 120_000,  # strictly before window
            "price": 85_100.0,
            "quantity": 2.0,
            "side": "SELL",
        }
        in_window = {
            "timestamp": _DAY_START_MS + 180_000,  # at/after replay_start_ms
            "price": 85_200.0,
            "quantity": 3.0,
            "side": "BUY",
        }
        _write_liq_parquet(tmp_path, "btcusdt", _DAY, [backlog_1, backlog_2, in_window])

        registry = RegistryAdapter()
        actor = LiquidationActor(
            registry=registry,
            data_dir=tmp_path,
            symbol="btcusdt",
            replay_start_ms=replay_start_ms,
        )

        # The pre-window backlog must never even be loaded into the passive queue.
        assert len(actor._events) == 1, (
            f"Expected only the in-window event to be loaded, got "
            f"{len(actor._events)} events — pre-replay-start backlog leaked into "
            f"the passive queue."
        )

        # First tick of the backtest arrives at (or after) the in-window event's
        # timestamp — mirrors the real replay, where the first tick's sim-time
        # is >= replay_start_ms and >= any in-window event that happened by then.
        # WITHOUT the fix, this single drain call would sweep up BOTH backlog
        # events (their timestamp <= sim_ts) plus the in-window event, since the
        # unfiltered `_events` queue still contains all 3 in sorted order.
        actor._drain_up_to(in_window["timestamp"])

        indicators = actor._get_current_indicators()
        assert indicators["liq_total_count_5m"] == 1, (
            f"Expected exactly 1 event (the in-window one) at the opening tick, "
            f"got {indicators['liq_total_count_5m']} — pre-replay-start backlog "
            f"leaked into the current-period counter."
        )
        assert indicators["liq_short_volume_5m"] == pytest.approx(3.0)
        assert indicators["liq_long_volume_5m"] == 0.0, (
            "backlog_1/backlog_2 (LONG liquidations) must not contribute volume "
            "— they predate replay_start_ms."
        )

    def test_event_exactly_at_replay_start_ms_is_kept(self, tmp_path):
        """Boundary: an event with timestamp == replay_start_ms is INCLUSIVE (kept).

        Locks the `>=` filter against a future refactor flipping it to `>`.
        One event strictly before replay_start_ms (dropped) and one exactly
        AT replay_start_ms (kept).
        """
        replay_start_ms = _DAY_START_MS + 150_000

        before = {
            "timestamp": replay_start_ms - 1,  # strictly before → dropped
            "price": 85_000.0,
            "quantity": 1.0,
            "side": "SELL",
        }
        at_boundary = {
            "timestamp": replay_start_ms,  # exactly at → KEPT
            "price": 85_200.0,
            "quantity": 3.0,
            "side": "BUY",
        }
        _write_liq_parquet(tmp_path, "btcusdt", _DAY, [before, at_boundary])

        registry = RegistryAdapter()
        actor = LiquidationActor(
            registry=registry,
            data_dir=tmp_path,
            symbol="btcusdt",
            replay_start_ms=replay_start_ms,
        )

        assert len(actor._events) == 1, (
            "The boundary event (ts == replay_start_ms) must be KEPT and the "
            "strictly-before event dropped — filter must be inclusive (>=)."
        )
        assert actor._events[0]["timestamp"] == replay_start_ms

        actor._drain_up_to(replay_start_ms)
        indicators = actor._get_current_indicators()
        assert indicators["liq_total_count_5m"] == 1
        assert indicators["liq_short_volume_5m"] == pytest.approx(3.0)

    def test_replay_start_ms_none_keeps_legacy_unfiltered_behavior(self, tmp_path):
        """replay_start_ms=None (fixture-gen path) must keep loading all events."""
        t1, t2, t3 = _three_events()
        _write_liq_parquet(tmp_path, "btcusdt", _DAY, [t1, t2, t3])

        registry = RegistryAdapter()
        actor = LiquidationActor(
            registry=registry, data_dir=tmp_path, symbol="btcusdt", replay_start_ms=None,
        )

        assert len(actor._events) == 3
