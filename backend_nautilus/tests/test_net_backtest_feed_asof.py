"""Load-bearing no-lookahead fidelity test for NetPositionsActor's sim-time cursor feed.

Proves the central contract of `net-positions-backtest-feed`: recorded
topLongShortPositionRatio rows are LOADED once (passive), but only FED into
the calculator up to the current sim-time via `_drain_up_to()` — never
bulk-fed at t=0. Mirrors the synthetic-fixture harness style used by
`test_liq_backtest_feed_asof.py` and the parquet layout used by
`test_data_loader_sort_stability_and_gaps.py`.

Coverage:
  1. No-lookahead as-of: draining to t2 reflects t1+t2 only, NOT t3 — and the
     assertion is structured to FAIL against a bulk-seed-all implementation.
  2. Empty data: no parquet files -> all net_* None, no exception.
  3. Determinism: two fresh actor instances, same fixtures -> bit-identical
     net_* output at each checkpoint sim-time.
  4. Cursor integrity: monotonically increasing sim-times drain each row
     exactly once, in order, none skipped, none re-processed.
  5. Pre-replay-window backlog filtering (mirrors the liq_ CRITICAL fix):
     rows strictly before replay_start_ms must never reach the calculator;
     a row exactly at replay_start_ms must be kept.
"""
from __future__ import annotations

import os
from pathlib import Path

import pandas as pd
import pytest

from backend_nautilus.indicators.general.net_positions_actor import NetPositionsActor
from backend_nautilus.registry.adapter import RegistryAdapter

_DAY = "2026-03-01"
_DAY_START_MS = 1_772_323_200_000  # 2026-03-01T00:00:00Z


def _write_net_parquet(data_dir: Path, symbol: str, day: str, events: list[dict]) -> None:
    path = data_dir / symbol.lower() / "net_positions" / f"{day}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    # Written parquet mirrors the downloader's schema (no `price` column —
    # the endpoint has none; the actor injects the current sim-tick price).
    cols = ["timestamp", "longAccount", "shortAccount", "longShortRatio"]
    df = pd.DataFrame(events)[cols]
    # Pin timestamp to int64 ms explicitly at write time — matches the
    # dtype the actor coerces to on read, so the fixture never depends on
    # pandas' column-dtype inference from a plain python-int list.
    df = df.assign(timestamp=df["timestamp"].astype("int64"))
    # Atomic write (tmp file + os.replace): eliminates a Windows
    # write-visibility race where a reader (glob + read_parquet) in the
    # SAME test could observe a partially-flushed or stale file if a
    # previous run's numbered tmp_path directory lingered on disk.
    tmp_path_ = path.with_suffix(".parquet.tmp")
    df.to_parquet(tmp_path_, index=False)
    os.replace(tmp_path_, path)


def _three_events() -> tuple[dict, dict, dict]:
    """Three synthetic topLongShortPositionRatio rows at t1 < t2 < t3, same UTC day."""
    t1 = {
        "timestamp": _DAY_START_MS + 60_000,
        "longAccount": 0.60,
        "shortAccount": 0.40,
        "longShortRatio": 1.5,
    }
    t2 = {
        "timestamp": _DAY_START_MS + 120_000,
        "longAccount": 0.65,
        "shortAccount": 0.35,
        "longShortRatio": 1.857,
    }
    t3 = {
        "timestamp": _DAY_START_MS + 180_000,
        "longAccount": 0.70,
        "shortAccount": 0.30,
        "longShortRatio": 2.333,
    }
    return t1, t2, t3


# ═══════════════════════════════════════════════════════════════════════
# 1. No-lookahead as-of
# ═══════════════════════════════════════════════════════════════════════


class TestNoLookaheadAsOf:
    def test_drain_up_to_t2_excludes_t3(self, tmp_path):
        """At sim-time t2, published net_* reflects t1+t2 only, NOT t3.

        Structured so this test FAILS against a bulk-seed (seed_events(all))
        implementation: a bulk feed at construction time would make
        `timestamp` == t3's timestamp immediately, regardless of which
        sim-time is drained to. The cursor implementation must show t2.
        """
        t1, t2, t3 = _three_events()
        _write_net_parquet(tmp_path, "btcusdt", _DAY, [t1, t2, t3])

        registry = RegistryAdapter()
        actor = NetPositionsActor(registry=registry, data_dir=tmp_path, symbol="btcusdt")

        # Sanity: loading is passive — nothing fed into the calculator yet.
        assert actor._has_data is False
        assert actor._next_idx == 0
        assert len(actor._events) == 3

        actor._current_price = 90_000.0
        actor._drain_up_to(t2["timestamp"])

        indicators = actor._get_current_indicators()
        assert indicators["timestamp"] == t2["timestamp"], (
            f"Expected timestamp == t2 ({t2['timestamp']}), got "
            f"{indicators['timestamp']} — t3 leaked (lookahead) or a "
            f"bulk-seed path was used instead of the sim-time cursor."
        )
        assert indicators["net_ls_ratio"] == pytest.approx(t2["longShortRatio"], abs=1e-4)
        assert actor._next_idx == 2

    def test_future_event_becomes_visible_after_t3(self, tmp_path):
        """Once sim-time reaches t3, the third row becomes visible."""
        t1, t2, t3 = _three_events()
        _write_net_parquet(tmp_path, "btcusdt", _DAY, [t1, t2, t3])

        registry = RegistryAdapter()
        actor = NetPositionsActor(registry=registry, data_dir=tmp_path, symbol="btcusdt")
        actor._current_price = 90_000.0

        actor._drain_up_to(t2["timestamp"])
        actor._drain_up_to(t3["timestamp"])

        indicators = actor._get_current_indicators()
        assert indicators["timestamp"] == t3["timestamp"]
        assert indicators["net_ls_ratio"] == pytest.approx(t3["longShortRatio"], abs=1e-4)
        assert actor._next_idx == 3


# ═══════════════════════════════════════════════════════════════════════
# 2. Empty data
# ═══════════════════════════════════════════════════════════════════════


class TestEmptyData:
    def test_no_parquet_files_all_none(self, tmp_path):
        """No net_positions parquet for the range -> all net_* None, no exception."""
        registry = RegistryAdapter()
        actor = NetPositionsActor(registry=registry, data_dir=tmp_path, symbol="btcusdt")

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
        _write_net_parquet(tmp_path, "btcusdt", _DAY, [t1, t2, t3])

        checkpoints = [t1["timestamp"], t2["timestamp"], t3["timestamp"]]
        prices = [85_000.0, 85_500.0, 86_000.0]

        def _run() -> list[dict]:
            registry = RegistryAdapter()
            actor = NetPositionsActor(registry=registry, data_dir=tmp_path, symbol="btcusdt")
            snapshots = []
            for ts, price in zip(checkpoints, prices):
                actor._current_price = price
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
        """Monotonically increasing sim-times drain each row exactly once."""
        t1, t2, t3 = _three_events()
        _write_net_parquet(tmp_path, "btcusdt", _DAY, [t1, t2, t3])

        registry = RegistryAdapter()
        actor = NetPositionsActor(registry=registry, data_dir=tmp_path, symbol="btcusdt")
        actor._current_price = 90_000.0

        call_count = {"n": 0}
        original_feed = actor._calc.feed

        def _spy_feed(data):
            call_count["n"] += 1
            return original_feed(data)

        actor._calc.feed = _spy_feed  # type: ignore[method-assign]

        sim_times = [
            t1["timestamp"] - 1,       # before any event — no-op
            t1["timestamp"],           # drains row 1
            t1["timestamp"],           # repeat — must NOT re-drain row 1
            t2["timestamp"] - 1,       # between t1 and t2 — no-op
            t2["timestamp"],           # drains row 2
            t3["timestamp"],           # drains row 3
            t3["timestamp"] + 10_000,  # repeat past end — no-op
        ]
        for ts in sim_times:
            actor._drain_up_to(ts)

        assert call_count["n"] == 3, (
            f"Expected exactly 3 feed() calls (one per row), got "
            f"{call_count['n']} — cursor re-processed or skipped a row."
        )
        assert actor._next_idx == 3
        indicators = actor._get_current_indicators()
        assert indicators["timestamp"] == t3["timestamp"]

    def test_no_event_left_undrained_when_timestamp_reached(self, tmp_path):
        """A single drain call to the max timestamp drains ALL reached rows."""
        t1, t2, t3 = _three_events()
        _write_net_parquet(tmp_path, "btcusdt", _DAY, [t1, t2, t3])

        registry = RegistryAdapter()
        actor = NetPositionsActor(registry=registry, data_dir=tmp_path, symbol="btcusdt")
        actor._current_price = 90_000.0

        actor._drain_up_to(t3["timestamp"])

        assert actor._next_idx == len(actor._events) == 3
        indicators = actor._get_current_indicators()
        assert indicators["timestamp"] == t3["timestamp"]


# ═══════════════════════════════════════════════════════════════════════
# 5. Pre-replay-window backlog filtering (mirrors liq_ CRITICAL fix)
# ═══════════════════════════════════════════════════════════════════════


class TestPreReplayWindowBacklogFiltering:
    """Recorded net_positions Parquet covers the FULL available history, not
    just the backtest window. Without filtering, `_drain_up_to()` at the
    first tick would dump the entire pre-window backlog into the
    calculator's rolling deques — a false-warm state that live never sees
    (live starts cold). This test MUST fail against the unfiltered
    (pre-fix) code and pass after the fix.
    """

    def test_pre_window_backlog_dropped_opening_period_starts_cold(self, tmp_path):
        """Rows strictly before replay_start_ms must NOT reach the calculator.

        Two rows are BEFORE replay_start_ms (the historical backlog) and one
        row is AT/AFTER it (inside the backtest window). Draining at the
        first in-window tick must reflect ONLY the in-window row.
        """
        replay_start_ms = _DAY_START_MS + 150_000

        backlog_1 = {
            "timestamp": _DAY_START_MS + 60_000,  # strictly before window
            "longAccount": 0.60, "shortAccount": 0.40, "longShortRatio": 1.5,
        }
        backlog_2 = {
            "timestamp": _DAY_START_MS + 120_000,  # strictly before window
            "longAccount": 0.62, "shortAccount": 0.38, "longShortRatio": 1.632,
        }
        in_window = {
            "timestamp": _DAY_START_MS + 180_000,  # at/after replay_start_ms
            "longAccount": 0.70, "shortAccount": 0.30, "longShortRatio": 2.333,
        }
        _write_net_parquet(tmp_path, "btcusdt", _DAY, [backlog_1, backlog_2, in_window])

        registry = RegistryAdapter()
        actor = NetPositionsActor(
            registry=registry,
            data_dir=tmp_path,
            symbol="btcusdt",
            replay_start_ms=replay_start_ms,
        )

        # The pre-window backlog must never even be loaded into the passive queue.
        assert len(actor._events) == 1, (
            f"Expected only the in-window row to be loaded, got "
            f"{len(actor._events)} rows — pre-replay-start backlog leaked into "
            f"the passive queue."
        )
        # Pin the dtype: the `>= replay_start_ms` filter must compare
        # int64-vs-int, never a Timestamp/ns/float sneaking in from the
        # parquet round-trip.
        assert isinstance(actor._events[0]["timestamp"], (int,)) or str(
            type(actor._events[0]["timestamp"])
        ).endswith("int64'>"), (
            f"Expected timestamp to be an int/int64, got "
            f"{type(actor._events[0]['timestamp'])!r}"
        )

        actor._current_price = 90_000.0
        actor._drain_up_to(in_window["timestamp"])

        indicators = actor._get_current_indicators()
        assert indicators["timestamp"] == in_window["timestamp"], (
            "Expected only the in-window row's timestamp at the opening tick — "
            "pre-replay-start backlog leaked into the drained state."
        )
        assert indicators["net_ls_ratio"] == pytest.approx(
            in_window["longShortRatio"], abs=1e-4,
        ), (
            "backlog_1/backlog_2 must not contribute to net_ls_ratio — they "
            "predate replay_start_ms."
        )

    def test_event_exactly_at_replay_start_ms_is_kept(self, tmp_path):
        """Boundary: a row with timestamp == replay_start_ms is INCLUSIVE (kept).

        Locks the `>=` filter against a future refactor flipping it to `>`.
        One row strictly before replay_start_ms (dropped) and one exactly AT
        replay_start_ms (kept).
        """
        replay_start_ms = _DAY_START_MS + 150_000

        before = {
            "timestamp": replay_start_ms - 1,  # strictly before → dropped
            "longAccount": 0.60, "shortAccount": 0.40, "longShortRatio": 1.5,
        }
        at_boundary = {
            "timestamp": replay_start_ms,  # exactly at → KEPT
            "longAccount": 0.70, "shortAccount": 0.30, "longShortRatio": 2.333,
        }
        _write_net_parquet(tmp_path, "btcusdt", _DAY, [before, at_boundary])

        registry = RegistryAdapter()
        actor = NetPositionsActor(
            registry=registry,
            data_dir=tmp_path,
            symbol="btcusdt",
            replay_start_ms=replay_start_ms,
        )

        assert len(actor._events) == 1, (
            "The boundary row (ts == replay_start_ms) must be KEPT and the "
            "strictly-before row dropped — filter must be inclusive (>=)."
        )
        assert actor._events[0]["timestamp"] == replay_start_ms

        actor._current_price = 90_000.0
        actor._drain_up_to(replay_start_ms)
        indicators = actor._get_current_indicators()
        assert indicators["timestamp"] == replay_start_ms
        assert indicators["net_ls_ratio"] == pytest.approx(
            at_boundary["longShortRatio"], abs=1e-4,
        )

    def test_replay_start_ms_none_keeps_legacy_unfiltered_behavior(self, tmp_path):
        """replay_start_ms=None (fixture-gen path) must keep loading all events."""
        t1, t2, t3 = _three_events()
        _write_net_parquet(tmp_path, "btcusdt", _DAY, [t1, t2, t3])

        registry = RegistryAdapter()
        actor = NetPositionsActor(
            registry=registry, data_dir=tmp_path, symbol="btcusdt", replay_start_ms=None,
        )

        assert len(actor._events) == 3


# ═══════════════════════════════════════════════════════════════════════
# 6. Price injection (endpoint has no price — documented approximation)
# ═══════════════════════════════════════════════════════════════════════


class TestPriceInjection:
    def test_current_sim_tick_price_is_injected_at_drain(self, tmp_path):
        """The row fed to the calculator carries `price=self._current_price`
        as tracked at drain time, NOT a stale/default 0.0 — this is what
        makes `net_divergence` computable at all.
        """
        t1, _, _ = _three_events()
        _write_net_parquet(tmp_path, "btcusdt", _DAY, [t1])

        registry = RegistryAdapter()
        actor = NetPositionsActor(registry=registry, data_dir=tmp_path, symbol="btcusdt")

        actor._current_price = 95_432.5
        actor._drain_up_to(t1["timestamp"])

        assert actor._calc._current_price == pytest.approx(95_432.5)
