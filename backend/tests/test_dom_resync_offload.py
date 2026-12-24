"""Offline tests of serialized REST/WS alignment and persisted checkpoints."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

import pyarrow.parquet as pq

import backend.main as main_mod
from backend.engine.dom import DOMProcessor
from backend.recorder.depth_l2_raw_recorder import DepthL2RawRecorder
from backend.recorder.depth_l2_reconstructor import DepthL2Reconstructor

BASE = 1767225600000


class TestSwapBookMatchesInitializeBook:
    def test_swap_book_produces_identical_state_to_initialize_book(self) -> None:
        bids = [[100.0, 1.0], [99.0, 0.0], [98.0, 2.5]]  # incluye qty=0 a filtrar
        asks = [[101.0, 1.5], [102.0, 0.0]]

        proc_init = DOMProcessor()
        proc_init.initialize_book(bids, asks)

        filtered_bids = {p: q for p, q in bids if q > 0}
        filtered_asks = {p: q for p, q in asks if q > 0}
        proc_swap = DOMProcessor()
        proc_swap.swap_book(filtered_bids, filtered_asks)

        assert proc_swap._bids == proc_init._bids
        assert proc_swap._asks == proc_init._asks
        assert proc_swap._last_update_id == proc_init._last_update_id
        assert proc_swap._book_valid == proc_init._book_valid
        assert proc_swap._initialized == proc_init._initialized
        assert proc_init.is_book_valid()
        assert proc_swap.is_book_valid()

    def test_initialize_book_now_delegates_to_swap_book_without_changing_contract(self) -> None:
        """Regresión: `initialize_book` sigue filtrando qty<=0 igual que
        siempre, aunque internamente delegue a `swap_book`."""
        proc = DOMProcessor()
        proc.initialize_book(
            bids=[[10.0, 5.0], [9.0, 0.0]],
            asks=[[11.0, 0.0], [12.0, 3.0]],
        )
        assert proc._bids == {10.0: 5.0}
        assert proc._asks == {12.0: 3.0}


class TestParseDepthSnapshot:
    def test_parse_depth_snapshot_filters_zero_qty_like_initialize_book(self) -> None:
        raw = rest(42, bids=(("100.5", "1.2"), ("99.0", "0")),
                   asks=(("101.0", "0.5"), ("103.25", "0.0")))

        last_u, bids, asks = main_mod._parse_depth_snapshot(raw)

        assert last_u == 42
        assert bids == {100.5: 1.2}
        assert asks == {101.0: 0.5}

    def test_parse_depth_snapshot_output_feeds_swap_book_bit_exact(self) -> None:
        raw_bids = [["100.5", "1.2"], ["99.0", "3.4"]]
        raw_asks = [["101.0", "0.5"]]
        legacy = DOMProcessor()
        legacy.initialize_book(
            bids=[[float(p), float(q)] for p, q in raw_bids],
            asks=[[float(p), float(q)] for p, q in raw_asks],
        )

        _, bids, asks = main_mod._parse_depth_snapshot(rest(42, bids=raw_bids, asks=raw_asks))
        parsed = DOMProcessor()
        parsed.swap_book(bids, asks)

        assert parsed._bids == legacy._bids
        assert parsed._asks == legacy._asks


def depth(U, u, pu, offset, *, bids=(), asks=(), generation=1):
    return {"first_update_id": U, "final_update_id": u, "prev_final_update_id": pu,
            "timestamp": BASE + offset, "bids": list(bids), "asks": list(asks),
            "source_generation": generation}


def rest(last_u, *, bids=((47516, 1),), asks=((47516.3, .014),)):
    return json.dumps({"lastUpdateId": last_u, "bids": bids, "asks": asks}).encode()


async def send(state, frame):
    await main_mod._on_depth(frame)
    await asyncio.wait_for(state._critical_event_queue.join(), 2)


async def close_tasks(*tasks):
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def test_startup_offloads_parse_and_checkpoints_replay_across_healthy_timer(monkeypatch, tmp_path):
    async def run():
        state = main_mod.AppState()
        monkeypatch.setattr(main_mod, "state", state)
        monkeypatch.setattr(state, "_dom_emergency_resync_min_interval_s", 0)
        recorder = DepthL2RawRecorder(data_dir=str(tmp_path), symbol="btcusdt",
                                      checkpoint_interval_s=1, max_gb=0)
        state.depth_l2_raw_recorder = recorder
        assert await recorder.start()
        requested = asyncio.Event()
        parsing = asyncio.Event()
        release = asyncio.Event()
        real_executor = asyncio.get_running_loop().run_in_executor
        calls = []

        async def get_depth_raw(**kwargs):
            calls.append(kwargs)
            requested.set()
            return rest(10)

        async def delayed(executor, fn, *args):
            if fn is main_mod._parse_depth_snapshot:
                parsing.set()
                await release.wait()
            return await real_executor(executor, fn, *args)

        state.rest_client = SimpleNamespace(get_depth_raw=get_depth_raw)
        monkeypatch.setattr(asyncio.get_running_loop(), "run_in_executor", delayed)
        critical = asyncio.create_task(state._critical_event_worker())
        fetch = asyncio.create_task(main_mod._periodic_depth_rest_fetch())
        try:
            await send(state, depth(8, 9, 7, 100, asks=((47516.3, .9),)))
            await asyncio.wait_for(requested.wait(), 2)
            await asyncio.wait_for(parsing.wait(), 2)
            await send(state, depth(10, 11, 9, 200, bids=((40000, 7),)))
            await send(state, depth(12, 12, 11, 300, bids=((40000, 7.123456),), asks=((47516.3, .003),)))
            assert not state.dom_processor.is_book_valid()
            release.set()
            for _ in range(200):
                if state.dom_processor.is_book_valid():
                    break
                await asyncio.sleep(.005)
            assert state.dom_processor.copy_book_raw() == {
                "bids": {47516: 1, 40000: 7.123456}, "asks": {47516.3: .003},
                "timestamp": BASE + 300,
                "generation": 1,
            }
            # Healthy timer wake must not fetch/replace a limited REST book.
            state._dom_resync_event.set()
            await send(state, depth(13, 13, 12, 1200))
            await send(state, depth(14, 14, 13, 2200, bids=((40000, 0),)))
            assert len(calls) == 1
            assert state.dom_processor.copy_book_raw()["asks"] == {47516.3: .003}
        finally:
            await close_tasks(fetch, critical)
            await recorder.stop()

        def rows(kind):
            paths = (tmp_path / "btcusdt" / "depth_l2_raw" / kind).glob("*/*.parquet")
            return [r for p in paths for r in pq.read_table(p).to_pylist()]

        checkpoints = sorted(rows("checkpoint"), key=lambda r: r["last_u"])
        diffs = sorted(rows("diff"), key=lambda r: r["u"])
        assert [c["last_u"] for c in checkpoints] == [11, 13, 14]
        assert [(d["U"], d["u"], d["pu"]) for d in diffs] == [(12, 12, 11), (13, 13, 12), (14, 14, 13)]
        assert checkpoints[0]["ask_qtys"] == [.014]
        assert checkpoints[1]["ask_qtys"] == [.003]
        assert checkpoints[1]["bid_prices"] == [47516, 40000]
        for previous, current in zip(checkpoints, checkpoints[1:]):
            last_u = previous["last_u"]
            book = unpack(previous)
            for diff in diffs:
                if not previous["last_u"] < diff["u"] <= current["last_u"]:
                    continue
                assert diff["pu"] == last_u
                last_u = diff["u"]
                for side, levels in unpack(diff).items():
                    for price, qty in levels.items():
                        if qty:
                            book[side][price] = qty
                        else:
                            book[side].pop(price, None)
            assert last_u == current["last_u"]
            assert book == unpack(current)

    asyncio.run(run())


@pytest.mark.parametrize("loss", ["gap", "disconnect", "buffer_overflow"])
def test_loss_rejects_stale_completion_and_reseeds_without_inventing_pu(monkeypatch, tmp_path, loss):
    async def run():
        state = main_mod.AppState()
        monkeypatch.setattr(main_mod, "state", state)
        state._dom_emergency_resync_min_interval_s = 0
        requests = asyncio.Queue()
        finished = asyncio.Queue()
        loop = asyncio.get_running_loop()
        real_executor = loop.run_in_executor

        async def observed_executor(executor, fn, *args):
            value = await real_executor(executor, fn, *args)
            if fn is main_mod._parse_depth_snapshot:
                # The poller consumes the parsed result synchronously before
                # this callback releases the test.
                loop.call_soon(finished.put_nowait, None)
            return value

        async def get_depth_raw(**kwargs):
            call = loop.create_future()
            requests.put_nowait(call)
            return await call

        async def reply(payload, request=None):
            if request is None:
                request = await asyncio.wait_for(requests.get(), 2)
            request.set_result(payload)
            await asyncio.wait_for(finished.get(), 2)

        monkeypatch.setattr(loop, "run_in_executor", observed_executor)
        state.rest_client = SimpleNamespace(get_depth_raw=get_depth_raw)
        recorder = DepthL2RawRecorder(data_dir=str(tmp_path), symbol="btcusdt", max_gb=0)
        state.depth_l2_raw_recorder = recorder
        assert await recorder.start()
        critical = asyncio.create_task(state._critical_event_worker())
        fetch = asyncio.create_task(main_mod._periodic_depth_rest_fetch())
        try:
            await send(state, depth(9, 11, 8, 100))
            await reply(rest(10))
            await send(state, depth(12, 12, 11, 200))
            assert state.dom_processor.is_book_valid()

            await send(state, depth(19, 20, 18, 300, asks=((47516.3, 99),)))
            assert not state.dom_processor.is_book_valid()
            assert state.dom_processor.copy_book_raw()["asks"] == {47516.3: .014}
            pending = await asyncio.wait_for(requests.get(), 2)
            if loss == "disconnect":
                state._on_depth_transport_closed(1)
                await send(state, depth(20, 21, 20, 350))  # queued old generation
            elif loss == "buffer_overflow":
                state.depth_alignment.buffer_limit = 1
                await send(state, depth(21, 22, 20, 350))
            else:
                await send(state, depth(22, 23, 21, 350))  # second gap while REST awaits
            await reply(rest(19, asks=((47516.3, 99),)), pending)
            assert not state.dom_processor.is_book_valid()
            generation = 2 if loss == "disconnect" else 1
            await send(state, depth(30, 31, 29, 400, generation=generation))
            # Below the last valid book ID: must never publish even if buffered.
            await reply(rest(10, asks=((47516.3, 88),)))
            assert not state.dom_processor.is_book_valid()
            await reply(rest(30, asks=((47516.3, .003),)))
            await send(state, depth(32, 32, 31, 500, generation=generation))
            assert state.dom_processor.is_book_valid()
            assert state.dom_processor.copy_book_raw()["asks"] == {47516.3: .003}
        finally:
            await close_tasks(fetch, critical)
            await recorder.stop()

        root = tmp_path / "btcusdt" / "depth_l2_raw"
        checkpoints = [r for p in (root / "checkpoint").glob("*/*.parquet") for r in pq.read_table(p).to_pylist()]
        diffs = [r for p in (root / "diff").glob("*/*.parquet") for r in pq.read_table(p).to_pylist()]
        assert sorted((c["last_u"], c["ask_qtys"]) for c in checkpoints) == [(11, [.014]), (31, [.003])]
        assert sorted((d["U"], d["u"], d["pu"]) for d in diffs) == [(12, 12, 11), (32, 32, 31)]
        reader = DepthL2Reconstructor(str(tmp_path))
        reader.load(BASE, BASE + 500)
        assert reader.has_reference_boundary(BASE + 200, BASE + 500)
        recovered = reader.reconstruct_book_at(BASE + 500)
        assert not recovered["gap"] and recovered["asks"] == {47516.3: .003}

    asyncio.run(run())


def test_queued_depth_loss_fences_old_frames_and_persists_same_book_restart(monkeypatch, tmp_path):
    async def run():
        state = main_mod.AppState()
        monkeypatch.setattr(main_mod, "state", state)
        recorder = DepthL2RawRecorder(data_dir=str(tmp_path), symbol="btcusdt", max_gb=0)
        state.depth_l2_raw_recorder = recorder
        assert await recorder.start()
        owner = state.depth_alignment
        critical = asyncio.create_task(state._critical_event_worker())
        try:
            await send(state, depth(9, 11, 8, 100))
            initial_ticket = owner.request_ticket
            assert initial_ticket is not None
            owner.complete(initial_ticket, main_mod._parse_depth_snapshot(rest(10)))
            assert state.dom_processor.is_book_valid()
            initial_book = state.dom_processor.copy_book_raw()

            # A gap starts a REST attempt in the still-active WS generation.
            await send(state, depth(12, 13, 10, 200))
            stale_ticket = owner.request_ticket
            assert stale_ticket is not None
            # _on_depth enqueues without yielding to the FIFO worker. Cut the
            # ingress while this same-generation frame is still queued.
            await main_mod._on_depth(depth(14, 15, 13, 300, asks=((47516.3, 99),)))
            assert state._critical_event_queue.qsize() == 1
            state._on_depth_transport_lost(1)
            await asyncio.wait_for(state._critical_event_queue.join(), 2)
            assert owner.request_ticket is None
            assert not state.dom_processor.is_book_valid()
            # invalidate_book() incrementa generation aunque el contenido del
            # libro no cambie (señal conservadora de nuevo seed para OB Depth).
            assert state.dom_processor.copy_book_raw() == {
                **initial_book, "generation": initial_book["generation"] + 1,
            }

            await send(state, depth(16, 17, 15, 400))
            next_ticket = owner.request_ticket
            assert next_ticket is not None and next_ticket != stale_ticket
            # The old response has an ID that *could* bridge the new frame;
            # only its pre-loss ticket makes it ineligible.
            owner.complete(stale_ticket, main_mod._parse_depth_snapshot(rest(16, asks=((47516.3, 88),))))
            assert owner.request_ticket == next_ticket
            assert not state.dom_processor.is_book_valid()
            assert state.dom_processor.copy_book_raw() == {
                **initial_book, "generation": initial_book["generation"] + 1,
            }
            status = recorder.get_status()
            assert (status["current_session_checkpoints"], status["current_session_diffs"]) == (1, 0)

            owner.complete(next_ticket, main_mod._parse_depth_snapshot(rest(16)))
            assert state.dom_processor.is_book_valid()
            assert state.dom_processor.copy_book_raw() == {
                **initial_book,
                "timestamp": BASE + 400,
                "generation": initial_book["generation"] + 2,
            }
        finally:
            await close_tasks(critical)
            stopped = await recorder.stop()

        assert (stopped["session_checkpoints"], stopped["session_diffs"]) == (2, 0)
        root = tmp_path / "btcusdt" / "depth_l2_raw"
        checkpoints = sorted(
            (row for path in (root / "checkpoint").glob("*/*.parquet") for row in pq.read_table(path).to_pylist()),
            key=lambda row: row["timestamp"],
        )
        assert [(row["timestamp"], row["last_u"]) for row in checkpoints] == [(BASE + 100, 11), (BASE + 400, 17)]
        assert unpack(checkpoints[0]) == unpack(checkpoints[1]) == {"bid": {47516: 1}, "ask": {47516.3: .014}}
        assert not list((root / "diff").glob("*/*.parquet"))
        reader = DepthL2Reconstructor(str(tmp_path))
        reader.load(BASE + 100, BASE + 400)
        assert reader.has_reference_boundary(BASE + 100, BASE + 400)

    asyncio.run(run())


def unpack(row):
    return {side: dict(zip(row[f"{side}_prices"], row[f"{side}_qtys"]))
            for side in ("bid", "ask")}
