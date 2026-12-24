"""LiveL2BookReconstructor tests — Phase 6, raw-L2 depth feed pilot.

Pure, network-free tests of the Binance Futures L2 sync procedure state
machine (`LiveL2BookReconstructor`) plus the WS-message parser
(`_parse_diff_message`). Covers spec "RawL2Snapshot contract parity" on the
LIVE rail and the sim-time discipline (`ts_event`/`ts_init` derive ONLY from
the caller-supplied `ts_ms`, never wall-clock).

JD round1 LIVE-RAIL fix classes covered here:
  - fix #1 (CRITICAL): gap latches into a desynced state until re-seed.
  - fix #2 (CRITICAL): ts_event stays monotonic across a resync episode.
  - fix #6 (WARNING): bounded pre-sync buffer + exponential backoff.
  - fix #8 (SUGGESTION): graceful stop() does not log a false "crashed".
"""
from __future__ import annotations

import asyncio
import logging

import pytest

from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.data.depth_data import RawL2Snapshot
from backend_nautilus.live.live_l2_feed import (
    LiveL2BookReconstructor,
    LiveL2FeedThread,
    _backoff_delay_s,
    _parse_diff_message,
)


def _instrument_id():
    return make_instrument().id


class TestPreSync:
    def test_process_diff_before_sync_returns_none(self):
        r = LiveL2BookReconstructor(_instrument_id())
        result = r.process_diff(
            first_update_id=1, final_update_id=2, prev_final_update_id=-1,
            ts_ms=1_000_000, bids=[(100.0, 1.0)], asks=[(101.0, 1.0)],
        )
        assert result is None
        assert r.synced is False

    def test_no_data_snapshot_has_empty_book_and_no_data_true(self):
        iid = _instrument_id()
        snap = LiveL2BookReconstructor.no_data_snapshot(iid, ts_ms=5_000)
        assert isinstance(snap, RawL2Snapshot)
        assert snap.no_data is True
        assert snap.gap is False
        assert snap.bid_prices == []
        assert snap.ask_prices == []
        assert snap.ts_event == 5_000 * 1_000_000
        assert snap.ts_init == 5_000 * 1_000_000


class TestSyncAndBridge:
    def test_apply_snapshot_then_bridging_diff_yields_no_gap(self):
        r = LiveL2BookReconstructor(_instrument_id())
        r.apply_snapshot(last_update_id=100, bids={100.0: 1.0, 99.0: 2.0}, asks={101.0: 1.5})

        snap = r.process_diff(
            first_update_id=99, final_update_id=101, prev_final_update_id=100,
            ts_ms=10_000, bids=[(100.0, 1.2)], asks=[],
        )
        assert snap is not None
        assert snap.gap is False
        assert snap.no_data is False
        assert snap.bid_prices == [100.0, 99.0]  # descending
        assert snap.bid_qtys == [1.2, 2.0]
        assert snap.ask_prices == [101.0]
        assert snap.ts_event == 10_000 * 1_000_000
        assert snap.ts_init == 10_000 * 1_000_000

    def test_first_diff_that_does_not_bridge_snapshot_sets_gap_but_still_applies(self):
        r = LiveL2BookReconstructor(_instrument_id())
        r.apply_snapshot(last_update_id=100, bids={100.0: 1.0}, asks={101.0: 1.0})

        # U > last_update_id+1 -> does not bridge cleanly.
        snap = r.process_diff(
            first_update_id=150, final_update_id=160, prev_final_update_id=149,
            ts_ms=1_000, bids=[(102.0, 3.0)], asks=[],
        )
        assert snap is not None
        assert snap.gap is True
        # Diff is still applied (best-effort, never silently dropped).
        assert 102.0 in snap.bid_prices

    def test_stale_diff_at_or_before_last_update_id_returns_none(self):
        r = LiveL2BookReconstructor(_instrument_id())
        r.apply_snapshot(last_update_id=100, bids={100.0: 1.0}, asks={101.0: 1.0})

        result = r.process_diff(
            first_update_id=1, final_update_id=100, prev_final_update_id=-1,
            ts_ms=1_000, bids=[(99.0, 5.0)], asks=[],
        )
        assert result is None

    def test_pu_mismatch_after_first_bridge_sets_gap(self):
        r = LiveL2BookReconstructor(_instrument_id())
        r.apply_snapshot(last_update_id=100, bids={100.0: 1.0}, asks={101.0: 1.0})

        first = r.process_diff(
            first_update_id=100, final_update_id=101, prev_final_update_id=100,
            ts_ms=1_000, bids=[], asks=[],
        )
        assert first.gap is False

        # pu (200) != prev.u (101) -> sequence break.
        second = r.process_diff(
            first_update_id=200, final_update_id=201, prev_final_update_id=200,
            ts_ms=2_000, bids=[], asks=[],
        )
        assert second.gap is True

    def test_qty_zero_removes_price_level(self):
        r = LiveL2BookReconstructor(_instrument_id())
        r.apply_snapshot(last_update_id=100, bids={100.0: 1.0, 99.0: 2.0}, asks={101.0: 1.0})

        snap = r.process_diff(
            first_update_id=100, final_update_id=101, prev_final_update_id=100,
            ts_ms=1_000, bids=[(99.0, 0.0)], asks=[],
        )
        assert 99.0 not in snap.bid_prices
        assert snap.bid_prices == [100.0]

    def test_gap_latches_desync_until_fresh_apply_snapshot(self):
        """JD round1 fix #1 (CRITICAL): a sequence break must NOT be a
        one-diff blip — it latches `synced=False` so every diff AFTER the
        break is refused (pre-sync semantics) until a fresh
        `apply_snapshot()` genuinely re-seeds the book. Before the fix,
        `_prev_u` kept advancing and `gap` silently went back to False on
        the very next diff, chaining `gap=False` over a corrupted book."""
        r = LiveL2BookReconstructor(_instrument_id())
        r.apply_snapshot(last_update_id=100, bids={100.0: 1.0}, asks={101.0: 1.0})

        first = r.process_diff(
            first_update_id=100, final_update_id=101, prev_final_update_id=100,
            ts_ms=1_000, bids=[], asks=[],
        )
        assert first.gap is False
        assert r.synced is True

        # pu (200) != prev.u (101) -> sequence break -> latches desync.
        second = r.process_diff(
            first_update_id=200, final_update_id=201, prev_final_update_id=200,
            ts_ms=2_000, bids=[], asks=[],
        )
        assert second.gap is True
        # THE FIX: synced flips to False right after the break-detecting
        # diff, forcing the caller back into pre-sync/resync semantics.
        assert r.synced is False

        # Every diff AFTER the break is refused — no silent gap=False
        # chaining over the still-corrupted book.
        third = r.process_diff(
            first_update_id=201, final_update_id=202, prev_final_update_id=201,
            ts_ms=3_000, bids=[], asks=[],
        )
        assert third is None

        # Only a genuine re-seed clears the latch.
        r.apply_snapshot(last_update_id=300, bids={100.0: 1.0}, asks={101.0: 1.0})
        assert r.synced is True
        fourth = r.process_diff(
            first_update_id=300, final_update_id=301, prev_final_update_id=300,
            ts_ms=4_000, bids=[], asks=[],
        )
        assert fourth is not None
        assert fourth.gap is False

    def test_reset_forces_no_data_until_resynced(self):
        r = LiveL2BookReconstructor(_instrument_id())
        r.apply_snapshot(last_update_id=100, bids={100.0: 1.0}, asks={101.0: 1.0})
        assert r.synced is True

        r.reset()
        assert r.synced is False
        result = r.process_diff(
            first_update_id=1, final_update_id=2, prev_final_update_id=-1,
            ts_ms=1_000, bids=[], asks=[],
        )
        assert result is None


class TestDeterminism:
    def test_same_diff_sequence_produces_bit_identical_snapshots(self):
        def _run() -> list:
            r = LiveL2BookReconstructor(_instrument_id())
            r.apply_snapshot(last_update_id=100, bids={100.0: 1.0}, asks={101.0: 1.0})
            out = []
            for i in range(1, 6):
                snap = r.process_diff(
                    first_update_id=100 + i, final_update_id=100 + i,
                    prev_final_update_id=99 + i,
                    ts_ms=1_000 * i,
                    bids=[(100.0 - i, float(i))], asks=[],
                )
                out.append((
                    tuple(snap.bid_prices), tuple(snap.bid_qtys),
                    tuple(snap.ask_prices), tuple(snap.ask_qtys),
                    snap.gap, snap.no_data, snap.ts_event, snap.ts_init,
                ))
            return out

        run_1 = _run()
        run_2 = _run()
        run_3 = _run()
        assert run_1 == run_2 == run_3


class TestParseDiffMessage:
    def test_parses_valid_depth_update(self):
        import json
        raw = json.dumps({
            "e": "depthUpdate", "E": 123456, "T": 123450,
            "U": 10, "u": 20, "pu": 9,
            "b": [["100.5", "1.2"], ["100.4", "0.0"]],
            "a": [["101.0", "0.5"]],
        })
        msg = _parse_diff_message(raw)
        assert msg is not None
        assert msg["U"] == 10
        assert msg["u"] == 20
        assert msg["pu"] == 9
        # Prefers T (transaction time) over E (event time).
        assert msg["ts_ms"] == 123450
        assert msg["bids"] == [(100.5, 1.2), (100.4, 0.0)]
        assert msg["asks"] == [(101.0, 0.5)]

    def test_falls_back_to_event_time_when_transaction_time_absent(self):
        import json
        raw = json.dumps({
            "e": "depthUpdate", "E": 999, "U": 1, "u": 2, "pu": -1, "b": [], "a": [],
        })
        msg = _parse_diff_message(raw)
        assert msg["ts_ms"] == 999

    def test_non_depth_update_message_returns_none(self):
        import json
        raw = json.dumps({"e": "markPriceUpdate", "E": 1, "p": "100.0"})
        assert _parse_diff_message(raw) is None

    def test_malformed_json_returns_none_never_raises(self):
        assert _parse_diff_message("not json{{{") is None

    def test_missing_required_field_returns_none_never_raises(self):
        import json
        raw = json.dumps({"e": "depthUpdate", "U": 1})  # missing u
        assert _parse_diff_message(raw) is None


# ══════════════════════════════════════════════════════════════════════════
# LiveL2FeedThread._run_session() async harness — no real network, no real
# thread. `_run_session` is a plain coroutine method: it can be driven
# directly via `asyncio.run(feed._run_session(fake_ws_module, url))` with a
# tiny fake `websockets`-shaped module (an async-context-manager connection
# that is itself an async iterator over pre-canned raw WS text frames).
# ══════════════════════════════════════════════════════════════════════════

def _raw_diff(u: int, pu: int, ts_ms: int, first_u: "int | None" = None,
              bids: "list | None" = None, asks: "list | None" = None) -> str:
    import json
    return json.dumps({
        "e": "depthUpdate", "T": ts_ms,
        "U": first_u if first_u is not None else u,
        "u": u, "pu": pu,
        "b": bids or [], "a": asks or [],
    })


class _FakeWSConnection:
    def __init__(self, messages: list) -> None:
        self._messages = list(messages)
        self._idx = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._idx >= len(self._messages):
            raise StopAsyncIteration
        msg = self._messages[self._idx]
        self._idx += 1
        return msg


class _FakeWebsocketsModule:
    def __init__(self, messages: list) -> None:
        self._messages = messages

    def connect(self, url, ping_interval=20, ping_timeout=20):
        return _FakeWSConnection(self._messages)


class TestBackoffHelper:
    """JD round1 fix #6: exponential backoff w/ cap + jitter."""

    def test_delay_respects_exponential_ceiling(self):
        assert _backoff_delay_s(0, base=1.0, cap=100.0) <= 1.0
        assert _backoff_delay_s(1, base=1.0, cap=100.0) <= 2.0
        assert _backoff_delay_s(2, base=1.0, cap=100.0) <= 4.0

    def test_delay_never_exceeds_cap_at_high_attempt_count(self):
        assert _backoff_delay_s(50, base=1.0, cap=10.0) <= 10.0

    def test_delay_never_negative(self):
        for attempt in range(10):
            assert _backoff_delay_s(attempt, base=5.0, cap=60.0) >= 0.0


class TestResyncMonotonicity:
    """JD round1 fix #2 (CRITICAL): ts_event delivered to on_snapshot must
    stay monotonic non-decreasing across a resync episode that needs
    multiple REST snapshot retries (the exact scenario that produced a
    backward jump before the fix: no_data(ts1..tsN) then real(ts1..tsN))."""

    def test_ts_event_monotonic_non_decreasing_across_multi_retry_resync(self, monkeypatch):
        import backend_nautilus.live.live_l2_feed as mod
        monkeypatch.setattr(mod, "SNAPSHOT_RETRY_BASE_S", 0.001)
        monkeypatch.setattr(mod, "SNAPSHOT_RETRY_MAX_S", 0.001)

        msgs = [
            _raw_diff(u=101, pu=100, ts_ms=1_000),
            _raw_diff(u=102, pu=101, ts_ms=1_100),
            _raw_diff(u=103, pu=102, ts_ms=1_200),
        ]
        ws_module = _FakeWebsocketsModule(msgs)
        emitted: list[RawL2Snapshot] = []
        feed = LiveL2FeedThread(_instrument_id(), on_snapshot=emitted.append)

        class _FlakyFetch:
            def __init__(self) -> None:
                self.calls = 0

            async def __call__(self):
                self.calls += 1
                if self.calls <= 2:
                    return None  # REST fetch fails twice, then succeeds.
                return (100, {100.0: 1.0}, {101.0: 1.0})

        feed._fetch_snapshot = _FlakyFetch()

        asyncio.run(feed._run_session(ws_module, "wss://fake"))

        ts_sequence = [s.ts_event for s in emitted]
        assert ts_sequence == sorted(ts_sequence), (
            "ts_event must be monotonic non-decreasing across the whole "
            f"resync episode, got {ts_sequence}"
        )
        # Exactly ONE no_data marker for the whole episode (fix #2), never
        # one per buffered message.
        assert sum(1 for s in emitted if s.no_data) == 1
        assert sum(1 for s in emitted if not s.no_data) == 3

    def test_mid_replay_re_desync_never_silently_drops_leftover_diffs(self, monkeypatch):
        """Edge case discovered while writing this fix: a freshly-fetched
        REST snapshot can itself fail to cleanly bridge the buffered diffs
        (a "bad re-seed") -- fix #1's latch fires again PARTWAY through the
        replay loop. The remaining un-replayed buffered diffs must be
        carried into the NEXT episode's buffer (never silently discarded),
        and ts_event must still never go backward."""
        import backend_nautilus.live.live_l2_feed as mod
        monkeypatch.setattr(mod, "SNAPSHOT_RETRY_BASE_S", 0.001)
        monkeypatch.setattr(mod, "SNAPSHOT_RETRY_MAX_S", 0.001)

        msgs = [
            _raw_diff(u=103, pu=102, ts_ms=1_000),
            _raw_diff(u=104, pu=103, ts_ms=1_100),
            _raw_diff(u=105, pu=104, ts_ms=1_200),
            # A 4th message arrives AFTER the mid-replay re-desync — this is
            # what finally flushes the carried-over leftovers (u=104, 105)
            # via a second successful resync.
            _raw_diff(u=106, pu=105, ts_ms=1_300),
        ]
        ws_module = _FakeWebsocketsModule(msgs)
        emitted: list[RawL2Snapshot] = []
        feed = LiveL2FeedThread(_instrument_id(), on_snapshot=emitted.append)

        class _FetchTwice:
            """1st call: succeeds but with a `last_update_id` that does NOT
            cleanly bridge u=103 (deliberately bad re-seed -> mid-replay
            re-desync). 2nd call: succeeds cleanly."""

            def __init__(self) -> None:
                self.calls = 0

            async def __call__(self):
                self.calls += 1
                if self.calls == 1:
                    return (50, {100.0: 1.0}, {101.0: 1.0})  # bad re-seed
                return (105, {100.0: 1.0}, {101.0: 1.0})  # clean re-seed

        feed._fetch_snapshot = _FetchTwice()

        asyncio.run(feed._run_session(ws_module, "wss://fake"))

        ts_sequence = [s.ts_event for s in emitted]
        assert ts_sequence == sorted(ts_sequence), (
            f"ts_event must never go backward, got {ts_sequence}"
        )
        # u=103 got through (gap=True, best-effort) against the first BAD
        # re-seed (last_update_id=50 doesn't bridge it), which re-latches
        # desync and carries the leftover replay (empty here, since only
        # u=103 was in that batch) forward. The NEXT incoming message
        # (u=104) re-buffers and triggers the SECOND (clean) re-seed with
        # last_update_id=105 -- which folds u=104 AND u=105 in as already-
        # seeded no-ops (rule 2: "u <= lastUpdateId -> not a gap"), NOT a
        # silent drop, just the pre-existing "no new information" no-op
        # semantics. u=106 is a normal post-sync diff. Two no_data markers
        # total (one per desync episode) plus two real snapshots (u=103
        # gap=True, u=106 gap=False) -- nothing unaccounted for.
        assert sum(1 for s in emitted if s.no_data) == 2
        real_snapshots = [s for s in emitted if not s.no_data]
        assert [s.ts_event // 1_000_000 for s in real_snapshots] == [1_000, 1_300]
        assert real_snapshots[0].gap is True
        assert real_snapshots[1].gap is False


class TestMultiBufferedMidReplayRedesync:
    """JD round2 fix C1 (CRITICAL regression in round1's own fix #2/#1):
    `test_mid_replay_re_desync_never_silently_drops_leftover_diffs` above
    only covers a SINGLE buffered message before the (bad) re-seed, so the
    carried-forward leftover list is always empty and the bug never
    surfaces. With MULTIPLE buffered messages before a laggy second
    snapshot, a mid-replay re-desync carries an OLDER-ts leftover diff
    into `buffer`; the NEXT incoming message then re-enters the not-synced
    branch with `no_data_emitted_for_episode` reset to False and emits a
    SECOND no_data marker stamped with the NEW message's (newer) ts —
    which is then followed by the older carried-over leftover replaying
    with an OLDER ts_event, a backward jump."""

    def test_ts_event_stays_sorted_when_leftover_replay_follows_a_newer_episode_marker(
        self, monkeypatch,
    ):
        import backend_nautilus.live.live_l2_feed as mod
        monkeypatch.setattr(mod, "SNAPSHOT_RETRY_BASE_S", 0.001)
        monkeypatch.setattr(mod, "SNAPSHOT_RETRY_MAX_S", 0.001)

        msgs = [
            _raw_diff(u=103, pu=102, ts_ms=1_000),
            # Deliberately bad `pu` -> triggers a mid-replay re-desync on
            # THIS diff during the first episode's replay, carrying u=105
            # (the NEXT buffered msg) forward as a leftover.
            _raw_diff(u=104, pu=999, ts_ms=1_100),
            _raw_diff(u=105, pu=104, ts_ms=1_200),
            # Arrives AFTER the mid-replay re-desync, while still unsynced.
            _raw_diff(u=106, pu=105, ts_ms=1_300),
        ]
        ws_module = _FakeWebsocketsModule(msgs)
        emitted: list[RawL2Snapshot] = []
        feed = LiveL2FeedThread(_instrument_id(), on_snapshot=emitted.append)

        class _FetchSequence:
            """Calls 1-2 (triggered while u=103/u=104 are buffering): fail.
            Call 3 (triggered once u=105 is buffered): succeeds, bridges
            u=103 cleanly -> replay starts, then mid-replay re-desyncs on
            u=104 (bad pu), carrying u=105 forward. Call 4 (triggered by
            the newly-arrived u=106): succeeds, bridges u=105 cleanly."""

            def __init__(self) -> None:
                self.calls = 0

            async def __call__(self):
                self.calls += 1
                if self.calls <= 2:
                    return None
                if self.calls == 3:
                    return (102, {100.0: 1.0}, {101.0: 1.0})
                return (104, {100.0: 1.0}, {101.0: 1.0})

        feed._fetch_snapshot = _FetchSequence()

        asyncio.run(feed._run_session(ws_module, "wss://fake"))

        ts_sequence = [s.ts_event for s in emitted]
        assert ts_sequence == sorted(ts_sequence), (
            "ts_event must be monotonic non-decreasing even when a "
            "mid-replay re-desync carries an older-ts leftover diff "
            f"forward across multiple buffered messages, got {ts_sequence}"
        )


class TestBoundedPresyncBuffer:
    """JD round1 fix #6 (WARNING): the pre-sync buffer must be bounded
    (deque maxlen, drop-oldest) — a REST fetch that keeps failing must
    never grow it unboundedly."""

    def test_buffer_caps_at_maxlen_and_drops_oldest(self, monkeypatch):
        import backend_nautilus.live.live_l2_feed as mod
        monkeypatch.setattr(mod, "_MAX_PRESYNC_BUFFER", 3)
        monkeypatch.setattr(mod, "SNAPSHOT_RETRY_BASE_S", 0.001)
        monkeypatch.setattr(mod, "SNAPSHOT_RETRY_MAX_S", 0.001)

        msgs = [_raw_diff(u=100 + i, pu=99 + i, ts_ms=1_000 + i * 100) for i in range(6)]
        ws_module = _FakeWebsocketsModule(msgs)
        emitted: list[RawL2Snapshot] = []
        feed = LiveL2FeedThread(_instrument_id(), on_snapshot=emitted.append)

        class _FlakyFetch:
            def __init__(self) -> None:
                self.calls = 0

            async def __call__(self):
                self.calls += 1
                if self.calls <= 5:
                    return None  # fails for the first 5 of 6 messages.
                # last_update_id=102 cleanly bridges the retained buffer's
                # oldest surviving diff (u=103) — isolates the buffer-cap
                # assertion from fix #1's separate "bad re-seed" latch
                # behavior (covered by TestResyncMonotonicity instead).
                return (102, {100.0: 1.0}, {101.0: 1.0})

        feed._fetch_snapshot = _FlakyFetch()

        asyncio.run(feed._run_session(ws_module, "wss://fake"))

        real_snapshots = [s for s in emitted if not s.no_data]
        # 6 messages arrived while unsynced, but maxlen=3 -> only the LAST
        # 3 (oldest 3 dropped) get replayed once the fetch finally
        # succeeds — proves the buffer never grows past maxlen.
        assert len(real_snapshots) == 3
        assert all(not s.gap for s in real_snapshots)


class TestReconnectBackoffResetsAfterHealthySession:
    """JD round2 fix W1 (WARNING): `reconnect_attempt` used to reset to 0
    ONLY on a clean `_run_session` return — a real disconnect after HOURS
    of healthy streaming raised into the `except` branch, which only ever
    INCREMENTS, so isolated blips across a long session pinned the backoff
    near the 60s cap forever. An isolated blip AFTER a long healthy session
    must back off from a low base again."""

    def test_reconnect_attempt_resets_after_a_long_healthy_session(self, monkeypatch):
        import backend_nautilus.live.live_l2_feed as mod

        recorded_attempts: list[int] = []

        def _fake_backoff(attempt, base, cap):
            recorded_attempts.append(attempt)
            return 0.0  # keep the test fast — delay VALUE isn't under test here.

        monkeypatch.setattr(mod, "_backoff_delay_s", _fake_backoff)

        # `_monotonic_now()` call sequence (dedicated I/O-scheduling time
        # source — NOT the global `time.monotonic`, which asyncio's own
        # event loop relies on internally and must not be hijacked):
        # session_start(iter1), duration-check(iter1 exc, SHORT),
        # session_start(iter2), duration-check(iter2 exc, SHORT),
        # session_start(iter3), duration-check(iter3 exc, LONG — well past
        # RECONNECT_DELAY_MAX_S).
        monotonic_values = iter([0.0, 1.0, 1.0, 2.0, 2.0, 2.0 + mod.RECONNECT_DELAY_MAX_S + 10.0])
        monkeypatch.setattr(mod, "_monotonic_now", lambda: next(monotonic_values))

        feed = LiveL2FeedThread(_instrument_id(), on_snapshot=lambda s: None)

        call_count = {"n": 0}

        async def _fake_run_session(websockets_module, diff_url):
            call_count["n"] += 1
            if call_count["n"] == 3:
                feed._stop_event.set()
            raise RuntimeError(f"blip {call_count['n']}")

        feed._run_session = _fake_run_session

        async def _fake_mark_session(websockets_module, mark_url):
            while not feed._stop_event.is_set():
                await asyncio.sleep(0.01)

        feed._run_mark_session = _fake_mark_session

        asyncio.run(feed._main())

        # Two isolated/short blips climb normally (0-based attempts 0, 1).
        # The THIRD blip follows a session that ran far longer than the max
        # backoff cap -- it must back off from a LOW base again (attempt 0),
        # not keep climbing to attempt 2.
        assert recorded_attempts == [0, 1, 0], (
            f"reconnect backoff must reset after a long healthy session, got {recorded_attempts}"
        )


class TestSnapshotBackoffAppliesOnRedesyncPath:
    """JD round2 fix W2 (WARNING): `snapshot_fetch_failures` used to reset
    to 0 on ANY network-successful fetch, even when that snapshot failed
    to bridge the buffered diffs (mid-replay re-desync) -- so a
    persistently-bad-reseed loop refetched on every ~100ms incoming
    message with ZERO backoff (429/418 risk against Binance REST). A
    snapshot that succeeds at the network level but repeatedly fails to
    bridge must still count toward backoff."""

    def test_backoff_applied_and_grows_across_repeated_redesyncing_fetches(self, monkeypatch):
        import backend_nautilus.live.live_l2_feed as mod
        monkeypatch.setattr(mod, "SNAPSHOT_RETRY_BASE_S", 0.001)
        monkeypatch.setattr(mod, "SNAPSHOT_RETRY_MAX_S", 0.001)

        recorded_attempts: list[int] = []
        real_backoff = mod._backoff_delay_s

        def _spy_backoff(attempt, base, cap):
            recorded_attempts.append(attempt)
            return real_backoff(attempt, base, cap)

        monkeypatch.setattr(mod, "_backoff_delay_s", _spy_backoff)

        # Each diff individually fails to bridge last_update_id=0 (always
        # far too old) -> every fetch "succeeds" at the network level but
        # re-desyncs on replay -- the exact success-but-redesync path.
        msgs = [
            _raw_diff(u=101, pu=100, ts_ms=1_000),
            _raw_diff(u=102, pu=101, ts_ms=1_100),
            _raw_diff(u=103, pu=102, ts_ms=1_200),
        ]
        ws_module = _FakeWebsocketsModule(msgs)
        emitted: list[RawL2Snapshot] = []
        feed = LiveL2FeedThread(_instrument_id(), on_snapshot=emitted.append)

        async def _always_bad_reseed():
            return (0, {100.0: 1.0}, {101.0: 1.0})

        feed._fetch_snapshot = _always_bad_reseed

        asyncio.run(feed._run_session(ws_module, "wss://fake"))

        # Under the OLD/buggy code, `_backoff_delay_s` is NEVER called on
        # this path at all (redesync-but-success silently `continue`s with
        # zero backoff) -- so `recorded_attempts` would stay empty. The fix
        # must call it, with a STRICTLY GROWING attempt count across the
        # repeated redesyncing fetches (proving failures accumulate instead
        # of resetting to 0 on every "successful" fetch).
        assert len(recorded_attempts) >= 2, (
            f"expected backoff to be applied on repeated redesync-but-success "
            f"fetches, got {recorded_attempts}"
        )
        assert recorded_attempts == sorted(recorded_attempts), (
            f"backoff attempt count must grow across repeated redesyncing "
            f"fetches, got {recorded_attempts}"
        )
        assert recorded_attempts[0] < recorded_attempts[-1], (
            f"backoff must not stay pinned at 0 forever, got {recorded_attempts}"
        )


class TestGracefulStopDoesNotLogFalseCrash:
    """JD round1 fix #8 (SUGGESTION): stop() schedules loop.stop(), which
    makes `run_until_complete` raise "Event loop stopped before Future
    completed." on EVERY clean shutdown — that must not be logged as a
    crash."""

    def test_stop_event_set_logs_info_not_crashed_error(self, caplog):
        feed = LiveL2FeedThread(_instrument_id(), on_snapshot=lambda s: None)

        async def _boom():
            raise RuntimeError("Event loop stopped before Future completed.")

        feed._main = _boom
        feed._stop_event.set()

        with caplog.at_level(logging.DEBUG, logger="live.l2_feed"):
            feed.run()

        assert not any(
            r.levelno >= logging.ERROR and "crashed" in r.getMessage()
            for r in caplog.records
        )
        assert any("graceful" in r.getMessage().lower() for r in caplog.records)

    def test_real_crash_without_stop_still_logs_error(self, caplog):
        feed = LiveL2FeedThread(_instrument_id(), on_snapshot=lambda s: None)

        async def _boom():
            raise RuntimeError("actual network death")

        feed._main = _boom
        # stop_event NOT set -> this is a genuine crash, must still log loud.

        with caplog.at_level(logging.DEBUG, logger="live.l2_feed"):
            feed.run()

        assert any(
            r.levelno >= logging.ERROR and "crashed" in r.getMessage()
            for r in caplog.records
        )


# ══════════════════════════════════════════════════════════════════════════
# T5e — Binance Futures route split: depth on /public, markPrice on /market,
# separate connections with independent reconnect (local routed server).
# ══════════════════════════════════════════════════════════════════════════

def test_feed_urls_use_public_depth_and_market_mark_routes():
    import backend_nautilus.live.live_l2_feed as mod

    depth_url = mod.DIFF_STREAM_URL_TEMPLATE.format(symbol="btcusdt")
    assert depth_url.startswith("wss://fstream.binance.com/public/")
    assert "btcusdt@depth@100ms" in depth_url
    mark_url = mod.mark_price_stream_url("btcusdt")
    assert mark_url.startswith("wss://fstream.binance.com/market/")
    assert "btcusdt@markPrice@1s" in mark_url


def _mark_frame(price: str, ts_ms: int) -> str:
    import json

    return json.dumps({
        "stream": "btcusdt@markPrice@1s",
        "data": {
            "e": "markPriceUpdate", "E": ts_ms, "T": ts_ms + 1000,
            "s": "BTCUSDT", "p": price, "r": "0.0001",
        },
    })


def test_feed_connects_depth_and_mark_price_on_separate_routed_endpoints():
    import asyncio
    import time

    import websockets

    from backend_nautilus.live.live_l2_feed import LiveL2FeedThread

    # Run the local server and the feed thread concurrently from the same loop.
    async def run():
        paths: list[str] = []
        snapshots: list[RawL2Snapshot] = []

        async def handler(conn):
            path = conn.request.path
            paths.append(path)
            if path.startswith("/public/stream?streams=btcusdt@depth@100ms"):
                await conn.send(_raw_diff(
                    u=101, pu=100, ts_ms=1_000,
                    bids=[(70_000.0, 1.0)], asks=[(70_100.0, 1.0)],
                ))
                await conn.send(_raw_diff(
                    u=102, pu=101, ts_ms=1_100,
                    bids=[(70_000.0, 2.0)], asks=[],
                ))
                try:
                    await conn.wait_closed()
                except Exception:
                    pass
            elif path.startswith("/market/stream?streams=btcusdt@markPrice@1s"):
                await conn.send(_mark_frame("70123.45", 1_000))
                try:
                    await conn.wait_closed()
                except Exception:
                    pass
            else:
                try:
                    await conn.wait_closed()
                except Exception:
                    pass

        server = await websockets.serve(handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        feed = LiveL2FeedThread(
            _instrument_id(), on_snapshot=snapshots.append,
            public_ws_base=f"ws://127.0.0.1:{port}/public",
            market_ws_base=f"ws://127.0.0.1:{port}/market",
        )

        async def fetch():
            return (100, {70_000.0: 1.0}, {70_100.0: 1.0})

        feed._fetch_snapshot = fetch
        feed.start()
        try:
            deadline = time.time() + 5.0
            while time.time() < deadline:
                if snapshots and feed.mark_price > 0:
                    break
                await asyncio.sleep(0.02)
            assert feed.mark_price == pytest.approx(70123.45)
            assert feed.mark_price_ts_ms == 1_000
            assert snapshots, "depth snapshots must arrive over the /public route"
            assert any("btcusdt@depth@100ms" in p and p.startswith("/public/") for p in paths)
            assert any("btcusdt@markPrice@1s" in p and p.startswith("/market/") for p in paths)
            assert all(p.startswith(("/public/", "/market/")) for p in paths), paths
            assert not any(
                "depth" in p and "markPrice" in p for p in paths
            ), paths
        finally:
            feed.stop()
            await asyncio.to_thread(feed.join, 3.0)
            server.close()
            await server.wait_closed()

    asyncio.run(run())


def test_depth_and_mark_connections_reconnect_independently(monkeypatch):
    import asyncio
    import time

    import websockets

    import backend_nautilus.live.live_l2_feed as mod
    from backend_nautilus.live.live_l2_feed import LiveL2FeedThread

    monkeypatch.setattr(mod, "RECONNECT_DELAY_BASE_S", 0.05)
    monkeypatch.setattr(mod, "RECONNECT_DELAY_MAX_S", 0.05)

    async def run():
        depth_conns = {"n": 0}
        mark_conns = {"n": 0}
        snapshots: list[RawL2Snapshot] = []

        async def handler(conn):
            path = conn.request.path
            if path.startswith("/public/stream?streams=btcusdt@depth@100ms"):
                depth_conns["n"] += 1
                try:
                    for k in range(1, 50):
                        await conn.send(_raw_diff(
                            u=100 + k, pu=99 + k, ts_ms=900 + k * 100,
                            bids=[(70_000.0, float(k))], asks=[],
                        ))
                        await asyncio.sleep(0.05)
                except Exception:
                    pass
            elif path.startswith("/market/stream?streams=btcusdt@markPrice@1s"):
                mark_conns["n"] += 1
                n = mark_conns["n"]
                price = "70100.0" if n == 1 else "70200.0"
                await conn.send(_mark_frame(price, 1_000 + n * 1_000))
                if n == 1:
                    await conn.close()
                else:
                    try:
                        await conn.wait_closed()
                    except Exception:
                        pass
            else:
                try:
                    await conn.wait_closed()
                except Exception:
                    pass

        server = await websockets.serve(handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        feed = LiveL2FeedThread(
            _instrument_id(), on_snapshot=snapshots.append,
            public_ws_base=f"ws://127.0.0.1:{port}/public",
            market_ws_base=f"ws://127.0.0.1:{port}/market",
        )

        async def fetch():
            return (100, {70_000.0: 1.0}, {70_100.0: 1.0})

        feed._fetch_snapshot = fetch
        feed.start()
        try:
            deadline = time.time() + 6.0
            while time.time() < deadline:
                if feed.mark_price == pytest.approx(70200.0) and len(snapshots) >= 3:
                    break
                await asyncio.sleep(0.03)
            assert feed.mark_price == pytest.approx(70200.0)
            assert mark_conns["n"] >= 2
            assert depth_conns["n"] == 1, (
                "the depth connection must not be torn down when markPrice reconnects"
            )
            before = len(snapshots)
            deadline = time.time() + 2.0
            while time.time() < deadline and len(snapshots) <= before:
                await asyncio.sleep(0.02)
            assert len(snapshots) > before, "depth snapshots must continue after mark reconnect"
        finally:
            feed.stop()
            await asyncio.to_thread(feed.join, 3.0)
            server.close()
            await server.wait_closed()

    asyncio.run(run())


class TestBoundedLiveBook:
    def test_live_reconstructor_keeps_only_top_levels_per_side(self):
        r = LiveL2BookReconstructor(_instrument_id(), max_levels_per_side=3)
        r.apply_snapshot(
            last_update_id=100,
            bids={90.0: 1.0, 91.0: 1.0, 92.0: 1.0, 93.0: 1.0},
            asks={101.0: 1.0, 102.0: 1.0, 103.0: 1.0, 104.0: 1.0},
        )
        snap = r.process_diff(
            first_update_id=100, final_update_id=101, prev_final_update_id=100,
            ts_ms=1_000,
            bids=[(94.0, 2.0)], asks=[(100.5, 2.0)],
        )
        assert snap.bid_prices == [94.0, 93.0, 92.0]
        assert snap.ask_prices == [100.5, 101.0, 102.0]
        assert len(snap.bid_prices) <= 3 and len(snap.ask_prices) <= 3
        snap2 = r.process_diff(
            first_update_id=101, final_update_id=102, prev_final_update_id=101,
            ts_ms=1_100,
            bids=[(94.0, 0.0)], asks=[],
        )
        assert snap2.bid_prices == [93.0, 92.0]

    def test_live_reconstructor_default_is_unbounded_like_bar_close(self):
        r = LiveL2BookReconstructor(_instrument_id())
        bids = {70_000.0 - i: 1.0 for i in range(1005)}
        asks = {70_100.0 + i: 1.0 for i in range(1005)}
        r.apply_snapshot(last_update_id=1, bids=bids, asks=asks)
        snap = r.process_diff(
            first_update_id=1, final_update_id=2, prev_final_update_id=1,
            ts_ms=1_000, bids=[], asks=[],
        )
        assert len(snap.bid_prices) == 1005
        assert len(snap.ask_prices) == 1005
        assert snap.bid_prices[0] == 70_000.0
        assert snap.ask_prices[0] == 70_100.0
        stats = r.book_stats()
        assert stats["max_levels_per_side"] is None
        assert stats["stored_bid_levels"] == 1005
        assert stats["stored_ask_levels"] == 1005
        assert stats["pruned_ever"] is False

    def test_live_feed_thread_none_unbounded_and_explicit_int_bounded(self):
        default_feed = LiveL2FeedThread(
            _instrument_id(), on_snapshot=lambda s: None,
        )
        assert default_feed.book_stats()["max_levels_per_side"] is None
        bounded = LiveL2FeedThread(
            _instrument_id(), on_snapshot=lambda s: None, max_levels_per_side=1000,
        )
        assert bounded.book_stats()["max_levels_per_side"] == 1000
        for invalid in (0, -1, True, 1.5, "1000"):
            with pytest.raises(ValueError):
                LiveL2FeedThread(
                    _instrument_id(), on_snapshot=lambda s: None,
                    max_levels_per_side=invalid,
                )
