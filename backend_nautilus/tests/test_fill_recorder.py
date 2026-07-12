"""Unit tests for LiveFillRecorder (WU5 -- finding H3).

Tests:
  1. test_schema_columns              -- JSONL row has the exact documented schema
  2. test_latency_to_fill_computed    -- OrderSubmitted + OrderFilled -> correct latency_ms
  3. test_latency_null_without_submit -- OrderFilled with no matching OrderSubmitted -> latency None
  4. test_flush_writes_and_clears     -- flush() writes JSONL rows and empties the buffer
  5. test_dedup_by_composite_key      -- (client_order_id, venue_order_id, ts_event) dedup
  6. test_non_order_event_ignored     -- non-OrderSubmitted/OrderFilled events are dropped silently
  7. test_two_flushes_append          -- JSONL is append-only across flushes
  10. test_buffer_is_bounded_drop_oldest        -- buffer drop-oldest at cap
  11. test_flush_append_race_preserves_newest_rows -- flush-vs-append race
      at buffer cap never loses newest rows

Run (must use .venv-nautilus):
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_fill_recorder.py -v
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from nautilus_trader.model.enums import LiquiditySide, OrderSide, OrderType
from nautilus_trader.model.events import OrderFilled, OrderSubmitted
from nautilus_trader.model.identifiers import (
    AccountId,
    ClientOrderId,
    InstrumentId,
    PositionId,
    StrategyId,
    TradeId,
    TraderId,
    VenueOrderId,
)
from nautilus_trader.model.objects import Money, Price, Quantity
from nautilus_trader.model.currencies import USDT
from nautilus_trader.core.uuid import UUID4

from backend_nautilus.live.fill_recorder import LiveFillRecorder

INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
TRADER_ID = TraderId("TESTER-001")
STRATEGY_ID = StrategyId("YAML-001")
ACCOUNT_ID = AccountId("BINANCE-001")

# 2026-06-10 08:00:00 UTC in nanoseconds
_BASE_TS_NS = 1_781_078_400_000_000_000


def _make_recorder(tmp_path: Path, session_id: str = "test_session") -> LiveFillRecorder:
    return LiveFillRecorder(
        capture_root=str(tmp_path / "live_capture"),
        session_id=session_id,
        buffer_size=500,
        periodic_flush_s=3600,  # suppress periodic flush during tests
    )


def _make_submitted(client_order_id: str, ts_event: int) -> OrderSubmitted:
    return OrderSubmitted(
        trader_id=TRADER_ID,
        strategy_id=STRATEGY_ID,
        instrument_id=INSTRUMENT_ID,
        client_order_id=ClientOrderId(client_order_id),
        account_id=ACCOUNT_ID,
        event_id=UUID4(),
        ts_event=ts_event,
        ts_init=ts_event,
    )


def _make_filled(
    client_order_id: str,
    venue_order_id: str,
    trade_id: str,
    ts_event: int,
    *,
    order_side: OrderSide = OrderSide.BUY,
    last_qty: float = 0.1,
    last_px: float = 50000.0,
    commission: float = 0.05,
) -> OrderFilled:
    return OrderFilled(
        trader_id=TRADER_ID,
        strategy_id=STRATEGY_ID,
        instrument_id=INSTRUMENT_ID,
        client_order_id=ClientOrderId(client_order_id),
        venue_order_id=VenueOrderId(venue_order_id),
        account_id=ACCOUNT_ID,
        trade_id=TradeId(trade_id),
        position_id=PositionId("P-1"),
        order_side=order_side,
        order_type=OrderType.MARKET,
        last_qty=Quantity.from_str(f"{last_qty:.8f}"),
        last_px=Price.from_str(f"{last_px:.1f}"),
        currency=USDT,
        commission=Money(commission, USDT),
        liquidity_side=LiquiditySide.TAKER,
        event_id=UUID4(),
        ts_event=ts_event,
        ts_init=ts_event,
    )


def _load_jsonl(tmp_path: Path, session_id: str = "test_session") -> list[dict]:
    path = os.path.join(str(tmp_path / "live_capture"), session_id, "fills", "fills.jsonl")
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


# ---------------------------------------------------------------------------
# T1 -- schema
# ---------------------------------------------------------------------------

def test_schema_columns(tmp_path):
    recorder = _make_recorder(tmp_path)
    ts_ns = _BASE_TS_NS
    recorder._on_order_event(_make_filled("C1", "V1", "T1", ts_ns))
    recorder.flush()

    rows = _load_jsonl(tmp_path)
    assert len(rows) == 1
    row = rows[0]
    expected_keys = {
        "client_order_id", "venue_order_id", "ts_submit_ms", "ts_event_ms",
        "latency_to_fill_ms", "order_side", "order_type", "last_qty",
        "last_px", "avg_px", "commission", "commission_currency", "liquidity_side",
    }
    assert set(row.keys()) == expected_keys
    assert row["client_order_id"] == "C1"
    assert row["venue_order_id"] == "V1"
    assert row["order_side"] == "BUY"
    assert row["order_type"] == "MARKET"
    assert row["last_qty"] == pytest.approx(0.1)
    assert row["last_px"] == pytest.approx(50000.0)
    assert row["commission"] == pytest.approx(0.05)
    assert row["commission_currency"] == "USDT"
    assert row["liquidity_side"] == "TAKER"


# ---------------------------------------------------------------------------
# T2 -- latency-to-fill computed from OrderSubmitted + OrderFilled
# ---------------------------------------------------------------------------

def test_latency_to_fill_computed(tmp_path):
    recorder = _make_recorder(tmp_path)
    ts_submit_ns = _BASE_TS_NS
    ts_fill_ns = _BASE_TS_NS + 250_000_000  # +250ms in ns

    recorder._on_order_event(_make_submitted("C2", ts_submit_ns))
    recorder._on_order_event(_make_filled("C2", "V2", "T2", ts_fill_ns))
    recorder.flush()

    rows = _load_jsonl(tmp_path)
    assert len(rows) == 1
    expected_submit_ms = ts_submit_ns // 1_000_000
    expected_fill_ms = ts_fill_ns // 1_000_000
    assert rows[0]["ts_submit_ms"] == expected_submit_ms
    assert rows[0]["ts_event_ms"] == expected_fill_ms
    assert rows[0]["latency_to_fill_ms"] == expected_fill_ms - expected_submit_ms
    assert rows[0]["latency_to_fill_ms"] == 250


# ---------------------------------------------------------------------------
# T3 -- latency is null without a matching OrderSubmitted
# ---------------------------------------------------------------------------

def test_latency_null_without_submit(tmp_path):
    recorder = _make_recorder(tmp_path)
    recorder._on_order_event(_make_filled("C3", "V3", "T3", _BASE_TS_NS))
    recorder.flush()

    rows = _load_jsonl(tmp_path)
    assert len(rows) == 1
    assert rows[0]["ts_submit_ms"] is None
    assert rows[0]["latency_to_fill_ms"] is None


# ---------------------------------------------------------------------------
# T4 -- flush writes JSONL and clears the buffer
# ---------------------------------------------------------------------------

def test_flush_writes_and_clears(tmp_path):
    recorder = _make_recorder(tmp_path)
    recorder._on_order_event(_make_filled("C4", "V4", "T4", _BASE_TS_NS))
    assert len(recorder._buffer) == 1

    recorder.flush()

    assert len(recorder._buffer) == 0
    rows = _load_jsonl(tmp_path)
    assert len(rows) == 1


# ---------------------------------------------------------------------------
# T5 -- dedup by (client_order_id, venue_order_id, ts_event)
# ---------------------------------------------------------------------------

def test_dedup_by_composite_key(tmp_path):
    recorder = _make_recorder(tmp_path)
    ts_ns = _BASE_TS_NS

    # Exact re-delivery of the same fill (same composite key) -> dropped.
    recorder._on_order_event(_make_filled("C5", "V5", "T5", ts_ns))
    recorder._on_order_event(_make_filled("C5", "V5", "T5", ts_ns))
    # A genuinely different partial fill on the same order (different ts_event
    # and trade_id) -> kept.
    recorder._on_order_event(_make_filled("C5", "V5", "T5b", ts_ns + 1_000_000_000))
    recorder.flush()

    rows = _load_jsonl(tmp_path)
    assert len(rows) == 2


# ---------------------------------------------------------------------------
# T6 -- non order-fill/submit events are ignored (observe-only, no crash)
# ---------------------------------------------------------------------------

def test_non_order_event_ignored(tmp_path):
    recorder = _make_recorder(tmp_path)

    class _FakeUnrelatedEvent:
        pass

    recorder._on_order_event(_FakeUnrelatedEvent())
    recorder.flush()

    rows = _load_jsonl(tmp_path)
    assert rows == []
    assert recorder._total_fills == 0


# ---------------------------------------------------------------------------
# T7 -- two flushes append (never overwrite)
# ---------------------------------------------------------------------------

def test_two_flushes_append(tmp_path):
    recorder = _make_recorder(tmp_path)

    recorder._on_order_event(_make_filled("C7a", "V7a", "T7a", _BASE_TS_NS))
    recorder.flush()
    recorder._on_order_event(_make_filled("C7b", "V7b", "T7b", _BASE_TS_NS + 1_000_000_000))
    recorder.flush()

    rows = _load_jsonl(tmp_path)
    assert len(rows) == 2
    assert {r["client_order_id"] for r in rows} == {"C7a", "C7b"}


# ---------------------------------------------------------------------------
# T8 -- a malformed event (attribute access raises) must NEVER propagate.
# `MessageBus.publish_c` has no try/except of its own -- an uncaught
# exception here would abort delivery to OTHER subscribers of the same
# topic (e.g. the strategy's own OrderFilled handler). Observe-only means
# the recorder must fail silently-to-the-trading-path: log + drop the row.
# ---------------------------------------------------------------------------

def test_malformed_event_does_not_propagate(tmp_path, monkeypatch):
    recorder = _make_recorder(tmp_path)
    event = _make_filled("C8", "V8", "T8", _BASE_TS_NS)

    # Force an exception deep inside the fill-buffering path, simulating a
    # malformed/unexpected event shape (e.g. an attribute access raising)
    # without needing to fight cython attribute descriptors on the real
    # OrderFilled object. This exercises the SAME outer guard
    # (`_on_order_event`'s try/except) regardless of where in the call
    # chain the exception originates.
    original_buffer_fill = recorder._buffer_fill

    def _boom(_event):
        raise AttributeError("simulated malformed event: attribute access failed")

    monkeypatch.setattr(recorder, "_buffer_fill", _boom)

    # Must not raise -- the exception is caught, logged, and dropped.
    recorder._on_order_event(event)

    # Buffer stays consistent: nothing was appended for the failed event.
    assert len(recorder._buffer) == 0
    assert recorder._total_fills == 0

    # Restore the real method -- recorder remains usable afterwards for a
    # well-formed event (proves the failure was isolated, not corrupting).
    monkeypatch.setattr(recorder, "_buffer_fill", original_buffer_fill)
    good_event = _make_filled("C8b", "V8b", "T8b", _BASE_TS_NS + 1_000_000_000)
    recorder._on_order_event(good_event)
    recorder.flush()
    rows = _load_jsonl(tmp_path)
    assert len(rows) == 1
    assert rows[0]["client_order_id"] == "C8b"


# ---------------------------------------------------------------------------
# T9 -- an event delivered after on_stop() is dropped without raising
# (executor is shut down; guarded by the `_stopped` flag before submit()).
# ---------------------------------------------------------------------------

def test_event_after_stop_is_dropped_without_raising(tmp_path):
    recorder = _make_recorder(tmp_path)
    # Simulate the on_stop() lifecycle without registering the actor on a
    # live msgbus/trader (not needed for this unit test): final flush, mark
    # stopped, shut the executor down -- same sequence on_stop() performs.
    recorder.flush()
    recorder._stopped = True
    recorder._executor.shutdown(wait=True)
    assert recorder._stopped is True

    # A late fill arrives after shutdown -- must not raise RuntimeError from
    # submitting to a shut-down ThreadPoolExecutor.
    late_event = _make_filled("C9", "V9", "T9", _BASE_TS_NS)
    recorder._on_order_event(late_event)

    # The row is still buffered (appended before the flush-scheduling guard)
    # but no background flush was scheduled -- calling flush() explicitly
    # drains it, proving no crash occurred anywhere in the path.
    recorder.flush()
    rows = _load_jsonl(tmp_path)
    assert len(rows) == 1
    assert rows[0]["client_order_id"] == "C9"


# ---------------------------------------------------------------------------
# T10 -- in-memory buffer is bounded (drop-oldest), never grows unbounded on
# persistent flush failure (24/7 live process heap-leak concern).
# ---------------------------------------------------------------------------

def test_buffer_is_bounded_drop_oldest(tmp_path):
    recorder = _make_recorder(tmp_path)
    recorder._BUFFER_MAX = 3  # instance-level shadow of the class constant
    recorder._buffer = recorder._buffer.__class__(maxlen=3)

    for i in range(5):
        recorder._on_order_event(
            _make_filled(f"CB{i}", f"VB{i}", f"TB{i}", _BASE_TS_NS + i * 1_000_000_000)
        )

    # Only the last 3 (maxlen) survive -- oldest 2 were dropped.
    assert len(recorder._buffer) == 3
    surviving_ids = {row["client_order_id"] for row in recorder._buffer}
    assert surviving_ids == {"CB2", "CB3", "CB4"}


# ---------------------------------------------------------------------------
# T11 -- flush-vs-append race at buffer cap never drops rows that were never
# written. `_flush_locked`'s snapshot+drain and `_buffer_fill`'s append both
# hold `_flush_lock`, so a concurrent append can never interleave with a
# flush in progress -- it either lands entirely before the snapshot (and
# gets written) or entirely after the drain (and survives in the buffer).
# Regression guard for: at-cap buffer + concurrent append during a slow
# flush used to have `_flush_locked` blind-`popleft(written)` remove NEWEST
# rows appended mid-flush instead of the intended oldest ones.
# ---------------------------------------------------------------------------

def test_flush_append_race_preserves_newest_rows(tmp_path, monkeypatch):
    import threading
    import time as _time

    recorder = _make_recorder(tmp_path)
    recorder._BUFFER_MAX = 3
    recorder._buffer = recorder._buffer.__class__(maxlen=3)

    # Fill the buffer to exactly maxlen (the at-cap precondition for the race).
    for i in range(3):
        recorder._on_order_event(
            _make_filled(f"CR{i}", f"VR{i}", f"TR{i}", _BASE_TS_NS + i * 1_000_000_000)
        )
    assert len(recorder._buffer) == 3

    # Make the write slow enough that a concurrent append is attempted while
    # the flush thread is inside `with self._flush_lock:` doing the write.
    real_write = recorder._write_jsonl
    write_started = threading.Event()

    def _slow_write(rows):
        write_started.set()
        _time.sleep(0.15)
        real_write(rows)

    monkeypatch.setattr(recorder, "_write_jsonl", _slow_write)

    flush_thread = threading.Thread(target=recorder.flush)
    flush_thread.start()
    assert write_started.wait(timeout=2.0)

    # This append happens WHILE the flush thread is mid-write, still holding
    # the lock (write started ~0s ago, sleeps 0.15s). It must block on
    # _flush_lock until the flush's snapshot+drain finishes, then land
    # cleanly on the now-drained buffer -- never causing the drain to
    # mistake it for one of the 3 already-written rows.
    recorder._on_order_event(
        _make_filled("CR_NEW", "VR_NEW", "TR_NEW", _BASE_TS_NS + 3 * 1_000_000_000)
    )
    flush_thread.join(timeout=2.0)
    assert not flush_thread.is_alive()

    # All 3 original rows were written (none lost), and the newest append
    # survived in the buffer (not silently dropped by the drain).
    written_rows = _load_jsonl(tmp_path)
    assert {r["client_order_id"] for r in written_rows} == {"CR0", "CR1", "CR2"}
    assert len(recorder._buffer) == 1
    assert recorder._buffer[0]["client_order_id"] == "CR_NEW"
