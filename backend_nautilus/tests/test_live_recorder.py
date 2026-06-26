"""Unit tests for LiveTradeRecorder — T1 (RED → GREEN, SDD-3 PR2).

Tests:
  1. test_schema_columns_and_dtypes       — parquet has exact DataLoader-compatible schema
  2. test_timestamp_is_embedded_exchange_ts — timestamp = ts_event//1_000_000 (NOT wall-clock)
  3. test_is_buyer_maker_aggressor_seller  — SELLER maps to is_buyer_maker=True, BUYER=False
  4. test_utc_day_bucket                  — ticks spanning midnight split into two day files
  5. test_append_safety                   — two flushes → combined rows, monotone timestamp
  6. test_reconnect_dup_dropped_by_trade_id — same trade_id → one row; same values diff id → two rows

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
