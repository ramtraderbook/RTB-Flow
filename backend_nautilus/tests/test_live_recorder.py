"""Unit tests for LiveTradeRecorder — T1 (RED → GREEN, SDD-3 PR2).

Tests:
  1. test_schema_columns_and_dtypes       — parquet has exact DataLoader-compatible schema
  2. test_timestamp_is_embedded_exchange_ts — timestamp = ts_event//1_000_000 (NOT wall-clock)
  3. test_is_buyer_maker_aggressor_seller  — SELLER maps to is_buyer_maker=True, BUYER=False
  4. test_utc_day_bucket                  — ticks spanning midnight split into two day files
  5. test_append_safety                   — two flushes → combined rows, monotone timestamp
  6. test_reconnect_dup_dropped_by_trade_id — same trade_id → one row; same values diff id → two rows

G8 (append-only shard hardening):
  7. test_periodic_flush_is_shard_only_no_day_read — periodic/non-finalizing flush never
     calls pd.read_parquet and never creates the canonical file; only finalize() merges.
  8. test_finalize_merge_content_equivalence_to_full_buffer — merged canonical file after
     finalize() == sorted concatenation of everything buffered across periodic flushes.

F-B1 (RONDA 2 — G13 high-watermark REMOVED, set-dedup-only reinstated):
  9. test_set_dedup_never_drops_a_genuinely_new_out_of_order_id — a numeric
     trade_id lower than one already seen (out-of-order redelivery after a
     reconnect) is still ACCEPTED as long as it is not an exact repeat — the
     watermark that used to drop it is gone.

G8 (orphan-shard crash recovery):
  10. test_orphan_shard_recovery_on_init — shards left by a crashed prior session
      (no finalize ever ran) are merged into the canonical {date}.parquet by a new
      recorder instance constructed against the same capture dir.

F-A3 (RONDA 2 — crash-safe shard consumption):
  11. test_orphan_recovery_does_not_duplicate_rows_when_shards_survive_delete —
      simulates a crash/AV-lock between canonical publish and shard deletion
      (shards left on disk after a successful merge); a second orphan-recovery
      pass must NOT re-fold those already-merged shards into the canonical file.

Run (must use .venv-nautilus):
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_live_recorder.py -v
"""
from __future__ import annotations

import os
from pathlib import Path

import pandas as pd
import pytest

from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TradeId
from nautilus_trader.model.objects import Price, Quantity

# RED: this import will fail with ImportError until T2 creates live_recorder.py
from backend_nautilus.live.live_recorder import LiveTradeRecorder
from backend_nautilus.backtest.data_loader import DataLoader

INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

# 2026-06-10 08:00:00 UTC in nanoseconds
_BASE_TS_NS = 1_781_078_400_000_000_000


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_tick(
    ts_ns: int,
    price: float,
    qty: float,
    aggressor: AggressorSide,
    trade_id: str,
) -> TradeTick:
    return TradeTick(
        instrument_id=INSTRUMENT_ID,
        price=Price.from_str(f"{price:.1f}"),
        size=Quantity.from_str(f"{qty:.8f}"),
        aggressor_side=aggressor,
        trade_id=TradeId(trade_id),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _make_recorder(tmp_path: Path, session_id: str = "test_session") -> LiveTradeRecorder:
    return LiveTradeRecorder(
        capture_root=str(tmp_path / "live_capture"),
        symbol="btcusdt",
        session_id=session_id,
        buffer_size=5000,
        periodic_flush_s=3600,  # suppress periodic flush during tests
    )


def _load_capture(tmp_path: Path, session_id: str, date: str) -> pd.DataFrame:
    data_dir = str(tmp_path / "live_capture" / session_id)
    loader = DataLoader(data_dir=data_dir)
    return loader.load_agg_trades(date, date)


# ---------------------------------------------------------------------------
# T1.1 — Schema columns and dtypes
# ---------------------------------------------------------------------------

def test_schema_columns_and_dtypes(tmp_path):
    """Parquet output has exactly the DataLoader-compatible columns and dtypes."""
    recorder = _make_recorder(tmp_path)

    ts_ns = _BASE_TS_NS  # 2026-06-10 08:00:00 UTC
    for i in range(5):
        tick = _make_tick(ts_ns + i * 1_000_000_000, 50000.0 + i, 0.1, AggressorSide.BUYER, f"T{i}")
        recorder._buffer_tick(tick)
    recorder.flush()

    df = _load_capture(tmp_path, "test_session", "2026-06-10")

    assert list(df.columns) == ["timestamp", "price", "quantity", "is_buyer_maker"], (
        f"Wrong columns: {list(df.columns)}"
    )
    assert df["timestamp"].dtype == "int64", f"timestamp dtype: {df['timestamp'].dtype}"
    assert df["price"].dtype == "float64", f"price dtype: {df['price'].dtype}"
    assert df["quantity"].dtype == "float64", f"quantity dtype: {df['quantity'].dtype}"
    assert df["is_buyer_maker"].dtype == bool, f"is_buyer_maker dtype: {df['is_buyer_maker'].dtype}"


# ---------------------------------------------------------------------------
# T1.2 — Embedded exchange timestamp
# ---------------------------------------------------------------------------

def test_timestamp_is_embedded_exchange_ts(tmp_path):
    """Stored timestamp = tick.ts_event // 1_000_000 (exchange ts), NOT wall-clock."""
    recorder = _make_recorder(tmp_path)

    ts_ns = _BASE_TS_NS + 12_345_678_000_000  # arbitrary embedded exchange ts
    expected_ms = ts_ns // 1_000_000

    tick = _make_tick(ts_ns, 50000.0, 0.1, AggressorSide.BUYER, "TX1")
    recorder._buffer_tick(tick)
    recorder.flush()

    df = _load_capture(tmp_path, "test_session", "2026-06-10")
    assert len(df) == 1
    stored_ms = int(df.iloc[0]["timestamp"])
    assert stored_ms == expected_ms, (
        f"timestamp mismatch: stored={stored_ms} expected={expected_ms}"
    )
    # The stored value must be ts_event//1_000_000, never wall-clock
    # (wall-clock would differ by thousands of ms from the synthetic ts_event)
    assert stored_ms == ts_ns // 1_000_000


# ---------------------------------------------------------------------------
# T1.3 — Aggressor-to-is_buyer_maker mapping
# ---------------------------------------------------------------------------

def test_is_buyer_maker_aggressor_seller(tmp_path):
    """SELLER aggressor → is_buyer_maker=True; BUYER aggressor → is_buyer_maker=False."""
    recorder = _make_recorder(tmp_path)

    ts_base = _BASE_TS_NS
    # SELLER tick → buyer_maker=True (maker was the buyer, aggressor is seller)
    recorder._buffer_tick(_make_tick(ts_base + 0, 50000.0, 0.1, AggressorSide.SELLER, "TS1"))
    # BUYER tick → buyer_maker=False (aggressor is buyer)
    recorder._buffer_tick(_make_tick(ts_base + 1_000_000_000, 50001.0, 0.1, AggressorSide.BUYER, "TB1"))
    recorder.flush()

    df = _load_capture(tmp_path, "test_session", "2026-06-10")
    df = df.sort_values("timestamp").reset_index(drop=True)

    assert bool(df.iloc[0]["is_buyer_maker"]) is True, "SELLER tick should have is_buyer_maker=True"
    assert bool(df.iloc[1]["is_buyer_maker"]) is False, "BUYER tick should have is_buyer_maker=False"


# ---------------------------------------------------------------------------
# T1.4 — UTC day bucketing across midnight
# ---------------------------------------------------------------------------

def test_utc_day_bucket(tmp_path):
    """Ticks spanning UTC midnight are split into two day-named parquet files."""
    recorder = _make_recorder(tmp_path)

    # 2026-06-10 23:59:00 UTC → belongs to 2026-06-10
    ts_day0_ns = 1_781_078_400_000_000_000 + (15 * 3600 + 59 * 60) * 1_000_000_000
    # 2026-06-11 00:01:00 UTC → belongs to 2026-06-11
    ts_day1_ns = ts_day0_ns + 2 * 60 * 1_000_000_000

    recorder._buffer_tick(_make_tick(ts_day0_ns, 50000.0, 0.1, AggressorSide.BUYER, "D0T1"))
    recorder._buffer_tick(_make_tick(ts_day1_ns, 50010.0, 0.1, AggressorSide.SELLER, "D1T1"))
    recorder.flush()

    capture_dir = str(tmp_path / "live_capture" / "test_session")
    loader = DataLoader(data_dir=capture_dir)

    # Each file must exist and contain exactly the rows for that UTC day
    df0 = loader.load_agg_trades("2026-06-10", "2026-06-10")
    df1 = loader.load_agg_trades("2026-06-11", "2026-06-11")

    assert len(df0) == 1, f"Expected 1 row for 2026-06-10, got {len(df0)}"
    assert len(df1) == 1, f"Expected 1 row for 2026-06-11, got {len(df1)}"

    # Verify correct day assignment by checking UTC date of stored timestamp
    from datetime import datetime, timezone
    ts0_utc = datetime.fromtimestamp(df0.iloc[0]["timestamp"] / 1000, tz=timezone.utc)
    ts1_utc = datetime.fromtimestamp(df1.iloc[0]["timestamp"] / 1000, tz=timezone.utc)
    assert ts0_utc.date().isoformat() == "2026-06-10"
    assert ts1_utc.date().isoformat() == "2026-06-11"


# ---------------------------------------------------------------------------
# T1.5 — Append safety
# ---------------------------------------------------------------------------

def test_append_safety(tmp_path):
    """Two flush calls within the same day produce a combined file, monotone timestamp."""
    recorder = _make_recorder(tmp_path)

    ts_base = _BASE_TS_NS

    # Flush 1: 3 ticks
    for i in range(3):
        recorder._buffer_tick(
            _make_tick(ts_base + i * 1_000_000_000, 50000.0 + i, 0.1, AggressorSide.BUYER, f"A{i}")
        )
    recorder.flush()

    # Flush 2: 3 more ticks (later timestamps)
    for i in range(3, 6):
        recorder._buffer_tick(
            _make_tick(ts_base + i * 1_000_000_000, 50000.0 + i, 0.1, AggressorSide.BUYER, f"A{i}")
        )
    recorder.flush()

    df = _load_capture(tmp_path, "test_session", "2026-06-10")

    assert len(df) == 6, f"Expected 6 rows after two flushes, got {len(df)}"
    # Timestamps must be monotonically non-decreasing
    ts_values = list(df["timestamp"])
    assert ts_values == sorted(ts_values), f"Timestamps not sorted: {ts_values}"


# ---------------------------------------------------------------------------
# T1.6 — Reconnect dedup by trade_id (NOT value columns)
# ---------------------------------------------------------------------------

def test_reconnect_dup_dropped_by_trade_id(tmp_path):
    """Exact trade_id duplicate → one row. Same values but different trade_ids → two rows."""
    recorder = _make_recorder(tmp_path)

    ts_ns = _BASE_TS_NS

    # First occurrence of trade_id "DUP1"
    recorder._buffer_tick(_make_tick(ts_ns, 50000.0, 0.1, AggressorSide.BUYER, "DUP1"))
    # Reconnect re-delivery of the exact same trade_id → must be dropped
    recorder._buffer_tick(_make_tick(ts_ns, 50000.0, 0.1, AggressorSide.BUYER, "DUP1"))

    # Two ticks with identical (ts, price, qty, side) but DIFFERENT trade_ids → both kept
    ts2_ns = ts_ns + 2_000_000_000
    recorder._buffer_tick(_make_tick(ts2_ns, 50000.0, 0.1, AggressorSide.SELLER, "SAME_VAL_A"))
    recorder._buffer_tick(_make_tick(ts2_ns, 50000.0, 0.1, AggressorSide.SELLER, "SAME_VAL_B"))

    recorder.flush()

    df = _load_capture(tmp_path, "test_session", "2026-06-10")

    # DUP1 appears once; SAME_VAL_A and SAME_VAL_B both appear → 3 total
    assert len(df) == 3, (
        f"Expected 3 rows (1 deduped DUP1 + 2 same-value different-id), got {len(df)}"
    )


# ---------------------------------------------------------------------------
# T1.7 — FIX 1: no duplicate executor submits under sustained buffer-full ticks
# ---------------------------------------------------------------------------

def test_no_duplicate_flush_submit_under_buffer_full(tmp_path):
    """Repeated buffer-full ticks must NOT submit more than one pending flush at a time.

    Patches the executor so submit() is counted. With 3× buffer_size ticks fired
    synchronously (no real executor threads), only ONE submit should occur because
    _flush_pending blocks further submits until the in-flight flush clears the flag.
    """
    from unittest.mock import MagicMock, patch

    recorder = LiveTradeRecorder(
        capture_root=str(tmp_path / "live_capture"),
        symbol="btcusdt",
        session_id="test_no_dup",
        buffer_size=3,        # tiny buffer → triggers quickly
        periodic_flush_s=3600,  # suppress periodic flush
    )

    submit_count = 0

    def fake_submit(fn, *args, **kwargs):
        nonlocal submit_count
        submit_count += 1
        # Do NOT actually run fn — simulate "in-flight" flush (never clears pending)
        mock_future = MagicMock()
        return mock_future

    ts_base = _BASE_TS_NS
    with patch.object(recorder._executor, "submit", side_effect=fake_submit):
        # Fire 3× buffer_size ticks — every group of 3 would trigger a submit
        # without the FIX 1 guard; WITH the guard only the first submit goes through.
        for i in range(9):
            recorder._buffer_tick(
                _make_tick(ts_base + i * 1_000_000_000, 50000.0, 0.1, AggressorSide.BUYER, f"NDS{i}")
            )

    assert submit_count == 1, (
        f"Expected exactly 1 executor submit (flush already pending), got {submit_count}. "
        "FIX 1 guard (_flush_pending) is not working."
    )


# ---------------------------------------------------------------------------
# T1.8 — FIX 4: read-failure writes recovery file, preserves original
# ---------------------------------------------------------------------------

def test_parquet_read_failure_preserves_original(tmp_path):
    """When an existing parquet file cannot be read, original is kept intact
    and new batch goes to a .recovery file — no data is silently lost.
    """
    recorder = _make_recorder(tmp_path)

    ts_base = _BASE_TS_NS

    # First flush: 2 ticks → creates the day parquet file
    recorder._buffer_tick(_make_tick(ts_base + 0, 50000.0, 0.1, AggressorSide.BUYER, "ORIG1"))
    recorder._buffer_tick(_make_tick(ts_base + 1_000_000_000, 50001.0, 0.1, AggressorSide.BUYER, "ORIG2"))
    recorder.flush()

    # Verify original was written
    capture_dir = str(tmp_path / "live_capture" / "test_session" / "btcusdt" / "aggTrades")
    orig_path = os.path.join(capture_dir, "2026-06-10.parquet")
    assert os.path.exists(orig_path), "Original parquet must exist after first flush"

    # Corrupt the existing parquet file so pd.read_parquet raises
    with open(orig_path, "wb") as f:
        f.write(b"CORRUPTED_DATA_NOT_A_VALID_PARQUET")

    # Second flush: 2 more ticks → must NOT overwrite the original
    recorder._buffer_tick(_make_tick(ts_base + 2_000_000_000, 50002.0, 0.1, AggressorSide.BUYER, "NEW1"))
    recorder._buffer_tick(_make_tick(ts_base + 3_000_000_000, 50003.0, 0.1, AggressorSide.BUYER, "NEW2"))
    recorder.flush()

    # Original parquet must still contain only corrupted bytes (not replaced)
    with open(orig_path, "rb") as f:
        contents = f.read()
    assert contents == b"CORRUPTED_DATA_NOT_A_VALID_PARQUET", (
        "FIX 4 failed: original parquet was overwritten. Prior data was lost."
    )

    # A .recovery file must have been created alongside the original
    recovery_files = [
        f for f in os.listdir(capture_dir)
        if f.startswith("2026-06-10.parquet.recovery")
    ]
    assert len(recovery_files) == 1, (
        f"Expected exactly 1 recovery file, found: {recovery_files}. "
        "FIX 4: new batch should be written to a .recovery file on read error."
    )

    # Recovery file must contain the 2 new ticks
    recovery_df = pd.read_parquet(os.path.join(capture_dir, recovery_files[0]))
    assert len(recovery_df) == 2, (
        f"Recovery file should have 2 new ticks, got {len(recovery_df)}"
    )


# ---------------------------------------------------------------------------
# T1.9 — FIX 5: constructor raises ValueError when capture_dir == canonical
# ---------------------------------------------------------------------------

def test_canonical_dir_raises_value_error(tmp_path):
    """Constructor raises ValueError if capture_dir resolves to canonical aggTrades path.

    This hardens the INVIOLABLE invariant that the recorder never clobbers
    the canonical data/btcusdt/aggTrades/ directory.

    After P2 hardening: canonical path is anchored to _PROJECT_ROOT, so
    capture_root=_PROJECT_ROOT + session_id="data" → direct collision.
    """
    import backend_nautilus.live.live_recorder as ltr

    with pytest.raises(ValueError, match="canonical"):
        LiveTradeRecorder(
            capture_root=ltr._PROJECT_ROOT,
            symbol="btcusdt",
            session_id="data",  # → _PROJECT_ROOT/data/btcusdt/aggTrades == canonical
        )


# ---------------------------------------------------------------------------
# T1.10 — P2: canonical guard is cwd-independent
# ---------------------------------------------------------------------------

def test_canonical_dir_guarded_regardless_of_cwd(tmp_path, monkeypatch):
    """The canonical path guard works even when cwd differs from project root.

    Before the P2 hardening, the canonical path was resolved relative to cwd
    (``os.path.join("data", ...)``).  If the class was reused from a different
    cwd, the guard could silently fail to detect a collision.

    After hardening, the canonical path is anchored to _PROJECT_ROOT.
    The guard must fire even when the process cwd is somewhere else.
    """
    import backend_nautilus.live.live_recorder as ltr

    # Change cwd to a temp directory far from the project root
    monkeypatch.chdir(tmp_path)

    # Same collision scenario as above — must still be rejected
    with pytest.raises(ValueError, match="canonical"):
        LiveTradeRecorder(
            capture_root=ltr._PROJECT_ROOT,
            symbol="btcusdt",
            session_id="data",
        )


# ---------------------------------------------------------------------------
# T1.11 — P2: descendant path under canonical dir is rejected
# ---------------------------------------------------------------------------

def test_descendant_under_canonical_dir_raises_value_error(tmp_path, monkeypatch):
    """Constructor raises ValueError when capture_dir is a strict descendant
    of the canonical aggTrades directory.

    The pre-P2 string-based ``startswith(canonical + os.sep)`` check was
    fragile against case differences and symlink-ish paths.  The hardened
    guard uses ``realpath``, ``normcase``, and ``commonpath`` to catch
    descendants robustly.
    """
    import backend_nautilus.live.live_recorder as ltr

    # Redirect _PROJECT_ROOT to a tmp_path we control so we can create
    # a canonical-like directory and a capture_dir nested inside it.
    monkeypatch.setattr(ltr, "_PROJECT_ROOT", str(tmp_path))

    # canonical = tmp_path / data / btcusdt / aggTrades
    canonical = os.path.join(str(tmp_path), "data", "btcusdt", "aggTrades")
    os.makedirs(canonical, exist_ok=True)

    # capture_root is a subdirectory INSIDE canonical
    evil_base = os.path.join(canonical, "evil_subdir")
    os.makedirs(evil_base, exist_ok=True)

    # _capture_dir = evil_base / session_id / btcusdt / aggTrades
    #               = canonical / evil_subdir / session_id / btcusdt / aggTrades
    # commonpath(_capture_dir, canonical) = canonical  →  descendant detected
    with pytest.raises(ValueError, match="inside the canonical"):
        LiveTradeRecorder(
            capture_root=evil_base,
            symbol="btcusdt",
            session_id="test_descendant",
        )


# ---------------------------------------------------------------------------
# T1.12 — P2: canonical guard rejects case-differing path on Windows
# ---------------------------------------------------------------------------

def test_canonical_guard_case_insensitive_on_windows(tmp_path, monkeypatch):
    """On Windows, differently-cased paths to the canonical dir are rejected
    via ``os.path.normcase`` applied after ``realpath``.

    Because the Windows filesystem is case-insensitive, the same directory
    can be referenced with different casing.  The guard must detect the
    collision regardless of the casing used on the capture_root.
    """
    import platform
    import backend_nautilus.live.live_recorder as ltr

    if platform.system() != "Windows":
        pytest.skip("case-insensitive guard test only meaningful on Windows")

    monkeypatch.setattr(ltr, "_PROJECT_ROOT", str(tmp_path))

    # Create the canonical directory with normal (lowercase) casing
    canonical = os.path.join(str(tmp_path), "data", "btcusdt", "aggTrades")
    os.makedirs(canonical, exist_ok=True)

    # Build the same path but with "DATA" instead of "data".
    # On Windows this refers to the SAME directory — the filesystem
    # is case-insensitive.
    alt_data_root = os.path.join(str(tmp_path), "DATA")
    alt_canonical = os.path.join(alt_data_root, "btcusdt", "aggTrades")

    # capture_root = alt_canonical (which on disk IS canonical).
    # _capture_dir = alt_canonical / session_id / btcusdt / aggTrades
    #   = canonical / session_id / btcusdt / aggTrades
    # realpath resolves alt_canonical prefix → canonical.
    # normcase lowercases everything → commonpath detects descendant.
    with pytest.raises(ValueError, match="canonical"):
        LiveTradeRecorder(
            capture_root=alt_canonical,
            symbol="btcusdt",
            session_id="test_case",
        )


# ---------------------------------------------------------------------------
# G8.1 — periodic/non-finalizing flush is shard-only (no whole-day read)
# ---------------------------------------------------------------------------

def test_periodic_flush_is_shard_only_no_day_read(tmp_path, monkeypatch):
    """Periodic (non-finalizing) flushes never read the accumulated canonical
    file — only a finalizing flush (public flush()/on_stop()) does. This
    bounds per-flush I/O cost independent of how much data has already
    accumulated this session, instead of growing with session length.
    """
    recorder = _make_recorder(tmp_path, session_id="test_shard_only")

    ts_base = _BASE_TS_NS
    read_calls: list = []
    orig_read_parquet = pd.read_parquet

    def spy_read_parquet(*args, **kwargs):
        read_calls.append(args[0] if args else kwargs.get("path"))
        return orig_read_parquet(*args, **kwargs)

    monkeypatch.setattr(pd, "read_parquet", spy_read_parquet)

    # Simulate 10 periodic (non-finalizing) flush cycles, as would happen
    # repeatedly over a long-running live session.
    for cycle in range(10):
        for i in range(5):
            idx = cycle * 5 + i
            recorder._buffer_tick(
                _make_tick(
                    ts_base + idx * 1_000_000_000, 50000.0 + idx, 0.1,
                    AggressorSide.BUYER, f"S{idx}",
                )
            )
        recorder._flush_locked(finalize=False)  # periodic/buffer-full hot path

    assert read_calls == [], (
        "periodic/shard-only flush must never call pd.read_parquet "
        f"(bounded-cost invariant), got {len(read_calls)} call(s)"
    )

    capture_dir = str(tmp_path / "live_capture" / "test_shard_only" / "btcusdt" / "aggTrades")
    shard_files = [f for f in os.listdir(capture_dir) if ".part" in f]
    assert len(shard_files) == 10, (
        f"expected 10 shard files (one per periodic flush cycle), got {len(shard_files)}"
    )

    canonical_path = os.path.join(capture_dir, "2026-06-10.parquet")
    assert not os.path.exists(canonical_path), (
        "canonical DataLoader-readable file must not exist yet — "
        "only a finalizing flush merges shards into it"
    )

    # The ONE finalizing flush is allowed to read/merge the accumulated shards.
    recorder.flush()
    assert len(read_calls) >= 1, "finalize() must merge pending shards"
    assert os.path.exists(canonical_path)
    assert not [f for f in os.listdir(capture_dir) if ".part" in f], (
        "shard files must be cleaned up after a successful merge"
    )


# ---------------------------------------------------------------------------
# G8.2 — finalize merge is content-equivalent to the old whole-day rewrite
# ---------------------------------------------------------------------------

def test_finalize_merge_content_equivalence_to_full_buffer(tmp_path):
    """The merged canonical file produced by finalize() contains exactly the
    rows buffered across all periodic flushes, sorted by timestamp ascending
    — row-equivalent to what a single whole-day rewrite of the same buffered
    rows would have produced under the old read-concat-rewrite-every-flush
    design.
    """
    recorder = _make_recorder(tmp_path, session_id="test_merge_equiv")
    ts_base = _BASE_TS_NS

    expected_timestamps_ms: list[int] = []
    for cycle in range(4):
        for i in range(5):
            idx = cycle * 5 + i
            ts_ns = ts_base + idx * 1_000_000_000
            expected_timestamps_ms.append(ts_ns // 1_000_000)
            recorder._buffer_tick(
                _make_tick(ts_ns, 50000.0 + idx, 0.1, AggressorSide.BUYER, f"E{idx}")
            )
        recorder._flush_locked(finalize=False)  # periodic hot path: shard-only

    recorder.flush()  # finalize: merges all 4 pending shards into one file

    df = _load_capture(tmp_path, "test_merge_equiv", "2026-06-10")
    assert len(df) == 20, f"expected all 20 buffered rows to survive the merge, got {len(df)}"
    assert list(df["timestamp"]) == sorted(expected_timestamps_ms), (
        "merged canonical file must contain every buffered row in ascending "
        "timestamp order, identical to the old whole-day-rewrite output"
    )


# ---------------------------------------------------------------------------
# F-B1 — set-dedup-only: never drops a genuinely new out-of-order id
# ---------------------------------------------------------------------------

def test_set_dedup_never_drops_a_genuinely_new_out_of_order_id(tmp_path):
    """RONDA 2 fix: the G13 monotonic high-watermark was removed because it
    could permanently drop a genuinely NEW tick delivered out of order across
    a WS reconnect (its trade_id <= the running max, but never seen before).

    Dedup must be exact-trade_id-set-only: an EXACT repeat of an id already
    in the bounded window is dropped, but a DISTINCT id — even one numerically
    lower than ids already seen — is always accepted.
    """
    recorder = _make_recorder(tmp_path, session_id="test_set_dedup_only")

    ts_base = _BASE_TS_NS
    # Higher ids arrive first (as if a later batch was delivered before an
    # earlier one after a reconnect), then a genuinely new LOWER id arrives.
    for i, tid in enumerate(["200", "201", "202"]):
        recorder._buffer_tick(
            _make_tick(ts_base + i * 1_000_000_000, 50000.0 + i, 0.1, AggressorSide.BUYER, tid)
        )
    assert len(recorder._buffer) == 3

    # Distinct id "150" (< max seen 202) must be ACCEPTED — no watermark exists
    # anymore to wrongly treat it as a stale replay.
    recorder._buffer_tick(
        _make_tick(ts_base + 3_000_000_000, 50003.0, 0.1, AggressorSide.BUYER, "150")
    )
    assert len(recorder._buffer) == 4, (
        "a distinct out-of-order trade_id must be accepted — the watermark "
        "hardening was removed (F-B1) because it could drop real new ticks"
    )

    # An EXACT repeat of an already-seen id must still be dropped.
    recorder._buffer_tick(
        _make_tick(ts_base + 4_000_000_000, 50004.0, 0.1, AggressorSide.BUYER, "202")
    )
    assert len(recorder._buffer) == 4, "exact trade_id repeat must still be dropped"

    recorder.flush()
    df = _load_capture(tmp_path, "test_set_dedup_only", "2026-06-10")
    assert len(df) == 4, "all 4 distinct ticks must reach parquet, exact dup excluded"


# ---------------------------------------------------------------------------
# G8.3 — orphan-shard crash recovery on init
# ---------------------------------------------------------------------------

def test_orphan_shard_recovery_on_init(tmp_path):
    """Shards left behind by a crashed prior session (no finalize ever ran)
    are folded into the canonical {date}.parquet by a NEW recorder instance
    constructed against the same capture dir — no captured data is stranded,
    even if the live session later rolls past that date's UTC midnight.
    """
    session_id = "test_crash_recovery"
    ts_base = _BASE_TS_NS

    # "Crashed" session: two periodic (shard-only) flush cycles, then the
    # process dies — on_stop()/flush() (the finalizing/merging path) NEVER runs.
    crashed = _make_recorder(tmp_path, session_id=session_id)
    expected_ts_ms: list[int] = []
    for cycle in range(2):
        for i in range(3):
            idx = cycle * 3 + i
            ts_ns = ts_base + idx * 1_000_000_000
            expected_ts_ms.append(ts_ns // 1_000_000)
            crashed._buffer_tick(
                _make_tick(ts_ns, 50000.0 + idx, 0.1, AggressorSide.BUYER, f"C{idx}")
            )
        crashed._flush_locked(finalize=False)  # periodic hot path only — no finalize

    capture_dir = str(tmp_path / "live_capture" / session_id / "btcusdt" / "aggTrades")
    canonical_path = os.path.join(capture_dir, "2026-06-10.parquet")

    shard_files_before = [f for f in os.listdir(capture_dir) if ".part" in f]
    assert len(shard_files_before) == 2, (
        f"expected 2 orphan shards from the crashed session, got {shard_files_before}"
    )
    assert not os.path.exists(canonical_path), (
        "no finalize ever ran — canonical file must not exist before recovery"
    )

    # "Restart": a NEW recorder instance targets the SAME capture dir. Its
    # __init__ must sweep and merge the orphan shards left by `crashed`.
    recovered = _make_recorder(tmp_path, session_id=session_id)

    assert os.path.exists(canonical_path), (
        "orphan shard recovery must run at construction and produce the canonical file"
    )
    shard_files_after = [f for f in os.listdir(capture_dir) if ".part" in f]
    assert shard_files_after == [], (
        f"orphan shards must be consumed (merged + deleted) by recovery, found {shard_files_after}"
    )

    df = _load_capture(tmp_path, session_id, "2026-06-10")
    assert len(df) == 6, f"expected all 6 rows from the crashed session's shards, got {len(df)}"
    assert list(df["timestamp"]) == sorted(expected_ts_ms), (
        "recovered canonical file must contain every orphaned row in ascending timestamp order"
    )

    # The recovered instance must be able to continue writing normally
    # afterwards (recovery must not leave it in a broken state).
    extra_ts_ns = ts_base + 6_000_000_000
    recovered._buffer_tick(
        _make_tick(extra_ts_ns, 50006.0, 0.1, AggressorSide.BUYER, "C-EXTRA")
    )
    recovered.flush()
    df_after = _load_capture(tmp_path, session_id, "2026-06-10")
    assert len(df_after) == 7, "recorder must remain fully functional after orphan recovery"


# ---------------------------------------------------------------------------
# F-A3 — crash-safe shard consumption: a shard already folded into the
# canonical file must NEVER be re-merged, even if it survives on disk past
# the merge that consumed it (crash / locked-file delete failure).
# ---------------------------------------------------------------------------

def test_orphan_recovery_does_not_duplicate_rows_when_shards_survive_delete(tmp_path):
    """Simulates a crash (or a Windows AV/indexer-locked delete) that leaves a
    successfully-merged shard's `.merged` marker on disk instead of being
    swept away. A second orphan-recovery pass (a brand-new recorder instance
    against the same capture dir) must NOT re-fold that already-merged
    shard's rows into the canonical file — the canonical row count must stay
    exactly what the first merge produced, never doubled.
    """
    session_id = "test_merge_survives_delete"
    ts_base = _BASE_TS_NS

    # "Crashed" session: one periodic (shard-only) flush cycle, then a
    # finalize (the merge that publishes the canonical file + consumes the
    # shard via the F-A3 rename-then-sweep commit).
    first = _make_recorder(tmp_path, session_id=session_id)
    expected_ts_ms: list[int] = []
    for i in range(3):
        ts_ns = ts_base + i * 1_000_000_000
        expected_ts_ms.append(ts_ns // 1_000_000)
        first._buffer_tick(
            _make_tick(ts_ns, 50000.0 + i, 0.1, AggressorSide.BUYER, f"M{i}")
        )

    capture_dir = str(tmp_path / "live_capture" / session_id / "btcusdt" / "aggTrades")
    canonical_path = os.path.join(capture_dir, "2026-06-10.parquet")

    # Simulate the delete-sweep failing (AV/indexer lock): os.remove raises
    # for the ".merged" marker specifically, leaving it stranded on disk —
    # while letting every OTHER os.remove call (e.g. the ".tmp" rename inside
    # to_parquet's internals, none used here) behave normally.
    orig_remove = os.remove

    def _flaky_remove(path, *a, **kw):
        if str(path).endswith(".merged"):
            raise OSError("simulated AV/indexer lock: cannot delete .merged marker")
        return orig_remove(path, *a, **kw)

    import backend_nautilus.live.live_recorder as ltr_mod
    ltr_mod.os.remove = _flaky_remove
    try:
        first.flush()  # finalize: merge shard → canonical + rename-commit (delete-sweep fails)
    finally:
        ltr_mod.os.remove = orig_remove

    assert os.path.exists(canonical_path), "canonical file must exist after the first merge"
    df_first = _load_capture(tmp_path, session_id, "2026-06-10")
    assert len(df_first) == 3, f"expected 3 rows after the first merge, got {len(df_first)}"

    # The ".merged" marker must have survived the (simulated-failed) sweep —
    # this is the "shard left on disk" crash scenario from the finding.
    merged_markers = [f for f in os.listdir(capture_dir) if f.endswith(".merged")]
    assert len(merged_markers) == 1, (
        f"expected exactly 1 stranded .merged marker (simulated delete failure), "
        f"got {merged_markers}"
    )
    # Crucially, NO un-merged ".parquet" shard remains — the commit (rename)
    # itself succeeded; only the cosmetic delete-sweep failed.
    live_shards = [
        f for f in os.listdir(capture_dir)
        if ".part" in f and f.endswith(".parquet")
    ]
    assert live_shards == [], (
        f"the rename commit must have consumed the shard's original .parquet "
        f"name even though the delete-sweep failed, found {live_shards}"
    )

    # "Restart": a NEW recorder instance targets the SAME capture dir. Its
    # __init__ orphan-shard sweep must IGNORE the stranded ".merged" marker
    # (it never matches the ".part...parquet" glob) and must NOT re-merge it.
    recovered = _make_recorder(tmp_path, session_id=session_id)

    df_after_recovery = _load_capture(tmp_path, session_id, "2026-06-10")
    assert len(df_after_recovery) == 3, (
        f"orphan recovery must NOT duplicate rows from an already-merged shard "
        f"that survived on disk as a stranded .merged marker; expected 3 rows, "
        f"got {len(df_after_recovery)}"
    )
    assert list(df_after_recovery["timestamp"]) == sorted(expected_ts_ms)

    # The stranded .merged marker is untouched (recovery doesn't touch it —
    # it simply never matches the glob); still harmless either way.
    merged_markers_after = [f for f in os.listdir(capture_dir) if f.endswith(".merged")]
    assert merged_markers_after == merged_markers, (
        "orphan recovery must not touch a stranded .merged marker at all"
    )

    # The recovered instance must remain fully functional afterwards.
    extra_ts_ns = ts_base + 4_000_000_000
    recovered._buffer_tick(
        _make_tick(extra_ts_ns, 50004.0, 0.1, AggressorSide.BUYER, "M-EXTRA")
    )
    recovered.flush()
    df_final = _load_capture(tmp_path, session_id, "2026-06-10")
    assert len(df_final) == 4, "recorder must remain fully functional after the near-miss recovery"


# ---------------------------------------------------------------------------
# G6 (RONDA 2) — restarted recorder must never overwrite a surviving orphan
# shard when orphan recovery could not fold it (per-date exception path).
# ---------------------------------------------------------------------------

def test_restart_never_overwrites_surviving_orphan_shard(tmp_path):
    """A prior process's orphan shard(s) that recovery FAILED to fold must
    never be clobbered by a freshly restarted recorder writing new shards
    for the same UTC date. Before the G6 fix, `_shard_seq` reset to 0 in the
    new process, so its very first shard for that date would recompute
    `{date}.part00000000.parquet` and silently os.replace over the orphan.
    """
    session_id = "test_g6_no_overwrite"
    ts_base = _BASE_TS_NS

    # "Crashed" prior process: one periodic (shard-only) flush → orphan
    # shard {date}.part00000000.parquet with a distinguishable price.
    crashed = _make_recorder(tmp_path, session_id=session_id)
    crashed._buffer_tick(_make_tick(ts_base, 12345.0, 0.1, AggressorSide.BUYER, "ORPHAN0"))
    crashed._flush_locked(finalize=False)

    capture_dir = str(tmp_path / "live_capture" / session_id / "btcusdt" / "aggTrades")
    orphan_shard_path = os.path.join(capture_dir, "2026-06-10.part00000000.parquet")
    assert os.path.exists(orphan_shard_path)
    orphan_mtime_before = os.path.getmtime(orphan_shard_path)
    orphan_df_before = pd.read_parquet(orphan_shard_path)
    assert list(orphan_df_before["price"]) == [12345.0]

    # Simulate orphan recovery FAILING for this date (e.g. a corrupted shard
    # read, per the "plain-exception path leaves shards in place" scenario):
    # patch pd.read_parquet to raise ONLY while reading shard files (paths
    # containing ".part"), restoring immediately after construction so the
    # new recorder's own subsequent I/O is unaffected.
    orig_read_parquet = pd.read_parquet

    def _flaky_read_parquet(path, *a, **kw):
        if ".part" in str(path):
            raise OSError("simulated corrupted/locked orphan shard read")
        return orig_read_parquet(path, *a, **kw)

    import backend_nautilus.live.live_recorder as ltr_mod
    ltr_mod.pd.read_parquet = _flaky_read_parquet
    try:
        # "Restart": new recorder instance, same capture dir. Its __init__
        # orphan-shard sweep must fail for this date and leave the shard
        # untouched (existing behavior — asserted here as the precondition
        # for the G6 regression this test guards).
        restarted = _make_recorder(tmp_path, session_id=session_id)
    finally:
        ltr_mod.pd.read_parquet = orig_read_parquet

    # Precondition: recovery indeed failed to fold the orphan — it must
    # still exist, byte-identical (same mtime — never rewritten).
    assert os.path.exists(orphan_shard_path), "orphan shard must survive a failed recovery attempt"
    assert os.path.getmtime(orphan_shard_path) == orphan_mtime_before, (
        "orphan shard must not have been touched/rewritten by the failed recovery attempt"
    )
    canonical_path = os.path.join(capture_dir, "2026-06-10.parquet")
    assert not os.path.exists(canonical_path), "no successful merge happened yet"

    # The restarted recorder now writes NEW ticks for the SAME UTC date.
    # G6 invariant under test: this must NEVER produce a shard filename that
    # collides with (and os.replace's over) the surviving orphan.
    restarted._buffer_tick(
        _make_tick(ts_base + 1_000_000_000, 99999.0, 0.1, AggressorSide.SELLER, "NEWTICK0")
    )
    restarted._flush_locked(finalize=False)

    shard_files_after_write = sorted(
        f for f in os.listdir(capture_dir) if ".part" in f and f.endswith(".parquet")
    )
    assert orphan_shard_path.split(os.sep)[-1] in shard_files_after_write, (
        "orphan shard filename must still be present (not overwritten)"
    )
    assert len(shard_files_after_write) == 2, (
        f"expected the surviving orphan shard PLUS one new distinctly-named "
        f"shard, got {shard_files_after_write}"
    )
    # Orphan content must be byte-identical to before the restarted write.
    orphan_df_after_write = pd.read_parquet(orphan_shard_path)
    assert list(orphan_df_after_write["price"]) == [12345.0], (
        "G6 regression: the orphan shard's rows were overwritten by the restarted recorder"
    )

    # A finalize now must merge BOTH the orphan's row and the new row —
    # no data lost, none duplicated.
    restarted.flush()
    df = _load_capture(tmp_path, session_id, "2026-06-10")
    assert len(df) == 2, f"expected orphan row + new row to both survive to canonical, got {len(df)}"
    assert sorted(df["price"].tolist()) == [12345.0, 99999.0], (
        "both the orphan's and the restarted recorder's rows must be present, "
        f"got prices={sorted(df['price'].tolist())}"
    )


# ---------------------------------------------------------------------------
# G12a (RONDA 2) — dedup window size is env-overridable, fail-safe fallback
# ---------------------------------------------------------------------------

def test_dedup_max_env_override(tmp_path, monkeypatch):
    """RTB_RECORDER_DEDUP_MAX overrides the default dedup window size."""
    monkeypatch.setenv("RTB_RECORDER_DEDUP_MAX", "10")
    recorder = _make_recorder(tmp_path, session_id="test_dedup_env_override")
    assert recorder._dedup_max == 10


@pytest.mark.parametrize("bad_value", ["not_a_number", "0", "-5", ""])
def test_dedup_max_env_override_fail_safe_fallback(tmp_path, monkeypatch, bad_value):
    """A malformed/non-positive RTB_RECORDER_DEDUP_MAX falls back to the default."""
    monkeypatch.setenv("RTB_RECORDER_DEDUP_MAX", bad_value)
    recorder = _make_recorder(tmp_path, session_id=f"test_dedup_env_bad_{abs(hash(bad_value))}")
    assert recorder._dedup_max == LiveTradeRecorder._DEDUP_MAX


def test_dedup_max_no_env_var_uses_default(tmp_path, monkeypatch):
    """No env var set → default 100_000 window size is used."""
    monkeypatch.delenv("RTB_RECORDER_DEDUP_MAX", raising=False)
    recorder = _make_recorder(tmp_path, session_id="test_dedup_no_env")
    assert recorder._dedup_max == LiveTradeRecorder._DEDUP_MAX == 100_000
