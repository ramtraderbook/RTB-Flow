"""T42 — one exchange-time sampling rule for raw-L2 Replay and live.

RED before the fix: live emitted one snapshot per diff at the diff's arbitrary
millisecond while Replay samples the fixed 100 ms exchange-time grid.
"""
from __future__ import annotations

import asyncio
import base64
import copy
import gzip
import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

from backend_nautilus.backtest.data_loader import DataLoader
from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.data.depth_data import RawL2Snapshot
from backend_nautilus.live.live_depth import (
    ACTOR_KEYS,
    BUCKETED_DEPTH_ACTOR_NAMES,
    ALL_DEPTH_ACTOR_NAMES,
    LiveDepthSession,
    build_live_depth_actors,
)
from backend_nautilus.live.live_l2_feed import LiveL2FeedThread
from backend_nautilus.registry.adapter import RegistryAdapter

# 40 real consecutive diffs captured during short120d (2026-12-28, one minute
# after the common warm-up), compressed to keep the test small (<300 KB).
SHORT120D_DIFFS_GZ_B64 = (
    "H4sIAAAAAAAC/6V9264kPW/du/zXg0GJOvs9cmUYgZP4wggMOLF9EQR+91DkkkSxqnr3fLmYrdm9u6tPEg+Li4t//3//9u///C//9G///o//8q9/+7tQe0uR"
    "cklX7b/+9l/4Fv6FYis5pkL119/+w9yUUm5807/+x3G3FK9ff/tv//w//uu//u9//u//9G9/+7u/Ty1ev+svij3H3+kXpSvn3xlr/5ViquX39SuVQo3/ngpf"
    "h++farja74aV71drrr8jr43i7/IrtavI39tV6TeNtcnf+c/pdxhrusb1eA38fGON43l4LeP6vFZ5POUmj6fc9e+lYO16v0Z63Rb1frzq70kf3y99vi6vk1dc"
    "h9eEtWCtWBvWcf94XXL/sRLWjLVgbVj1/gH3D7h/kOcZq96P8HfC3wnXofV3vU7E/SLul/D3LO9nrHpd/rz+Qb/V//Xv/2d8p+MF84tKjX/G8kt/va4kP6v8"
    "lFtDkL/x6y2d/0c9jt9j3/fQ/6eKaxD1X/Q7Z7kDb5LfoY/nCGXcEnLFXfivNG5JNY+Ld3mai+T28cKKPkPYryqU9f8Q5I6XvJar/SL+2JLcNSW+Wo9136mN"
    "Z2nyxzZeiL7oHPFyx/Pz/+p8+bnNv1y4Yl2v9aKA/0d+vsgf6D/+2/88j0nRzz9csr/GmrAWrBWr3g/fe9D9PVa9nfB4wt8jHpf0e+ZVf8/4veB+BdepeL6K"
    "+1VcV/dvJOxXwv7jNWKVxxP2HeF1UNH9RriunvMWI/Yfn0+5bkp6/4L9W6tep+nrSjgHKej+TPx8skY9N4nP3/g9pybXqU3PF19A/t6K7vPGdmLc3oM+vgd9"
    "fb3q4zufb1477+Rxf17lffcrDvuVLxrnFV8fzgNfUPfL3tjYgiS7ZGy7HGQvhLb/qhtCT4DZsHkdo6w7TTZvKPJzbFg+CXL/GMZ+1Svy7fx1privwEeLN0gb"
    "1+lh/L/Guv8a4nqtUY/p1fAO+Ava56l23Br0VMoxCFXvy19w0+PPW4yPCX9xcbwONun8fDHyzVck/hnq+HlV2APemL39w3/+enE/gS91uJ+UCp+0w/1kirk5"
    "9wOXdLifcIl59e5nuZ3M37+4n8buRd2PbGt2O7LtthvKYjan++G1Hm4o4NiFruZ7bBMx/xfMPaXlnsSNRN3GFAtWvQ6/UrglPb5UcL/llnD/TnAzcE89He5m"
    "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"
    "AA=="
)

_DAY = "2026-12-28"


def _captured_diffs() -> list[dict]:
    return json.loads(gzip.decompress(base64.b64decode(SHORT120D_DIFFS_GZ_B64)))


def _seed():
    bids = {48306.7 - 0.1 * i: 0.5 + 0.01 * i for i in range(20)}
    asks = {48306.8 + 0.1 * i: 0.6 + 0.01 * i for i in range(20)}
    return bids, asks


class _FakeWSConnection:
    def __init__(self, messages):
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
    def __init__(self, messages):
        self._messages = messages

    def connect(self, url, ping_interval=20, ping_timeout=20):
        return _FakeWSConnection(self._messages)


def _diff_frame(row: dict) -> str:
    return json.dumps({
        "e": "depthUpdate", "T": row["timestamp"],
        "U": row["U"], "u": row["u"], "pu": row["pu"],
        "b": [[p, q] for p, q in zip(row["bid_prices"], row["bid_qtys"])],
        "a": [[p, q] for p, q in zip(row["ask_prices"], row["ask_qtys"])],
    })


def _live_snapshots(diffs: list[dict], seed_bids: dict, seed_asks: dict) -> list[RawL2Snapshot]:
    iid = make_instrument().id
    emitted: list[RawL2Snapshot] = []
    feed = LiveL2FeedThread(iid, on_snapshot=emitted.append)
    feed._reconstructor.apply_snapshot(
        int(diffs[0]["U"]) - 1, seed_bids, seed_asks,
    )
    ws = _FakeWebsocketsModule([_diff_frame(row) for row in diffs])
    asyncio.run(feed._run_session(ws, "wss://fake"))
    return [s for s in emitted if not s.no_data]


def _write_replay_fixture(root: Path, diffs: list[dict], seed_bids: dict,
                          seed_asks: dict, replay_start_ms: int) -> None:
    day_dir = root / "btcusdt" / "depth_l2_raw"
    diff_dir = day_dir / "diff" / _DAY
    ckpt_dir = day_dir / "checkpoint" / _DAY
    diff_dir.mkdir(parents=True, exist_ok=True)
    ckpt_dir.mkdir(parents=True, exist_ok=True)
    first_ts = int(diffs[0]["timestamp"])
    last_ts = int(diffs[-1]["timestamp"])
    ckpt_ts = replay_start_ms - 1000
    ckpt = pd.DataFrame([{
        "timestamp": ckpt_ts,
        "last_u": int(diffs[0]["pu"]),
        "bid_prices": [float(p) for p in seed_bids],
        "bid_qtys": [float(q) for q in seed_bids.values()],
        "ask_prices": [float(p) for p in seed_asks],
        "ask_qtys": [float(q) for q in seed_asks.values()],
    }])
    ckpt.to_parquet(ckpt_dir / f"{ckpt_ts:013d}-{ckpt_ts:013d}.000000001.parquet", index=False)
    frame = pd.DataFrame([{
        "timestamp": int(r["timestamp"]),
        "U": int(r["U"]), "u": int(r["u"]), "pu": int(r["pu"]),
        "bid_prices": [float(p) for p in r["bid_prices"]],
        "bid_qtys": [float(q) for q in r["bid_qtys"]],
        "ask_prices": [float(p) for p in r["ask_prices"]],
        "ask_qtys": [float(q) for q in r["ask_qtys"]],
    } for r in diffs])
    frame.to_parquet(diff_dir / f"{first_ts:013d}-{last_ts:013d}.000000002.parquet", index=False)


def _replay_snapshots(root: Path, monkeypatch, replay_start_ms: int,
                      first_boundary: int, last_boundary: int) -> list[RawL2Snapshot]:
    monkeypatch.setattr(
        DataLoader, "_day_start_ms", staticmethod(lambda date_str: replay_start_ms),
    )
    loader = DataLoader(str(root))
    out: list[RawL2Snapshot] = []
    for snap in loader.iter_raw_l2(_DAY, _DAY, symbol="btcusdt", sample_interval_ms=100):
        ts_ms = int(snap.ts_event // 1_000_000)
        if ts_ms < first_boundary:
            continue
        if ts_ms > last_boundary:
            break
        out.append(snap)
    return out


def _snapshot_tuple(s: RawL2Snapshot):
    return (
        int(s.ts_event // 1_000_000), int(s.ts_init // 1_000_000),
        tuple(s.bid_prices), tuple(s.bid_qtys),
        tuple(s.ask_prices), tuple(s.ask_qtys),
        bool(s.gap), bool(s.no_data), bool(s.reseed),
    )


def _actor_publication_log(snapshots: list[RawL2Snapshot]) -> dict[int, dict]:
    instrument = make_instrument()
    registry = RegistryAdapter()
    actors = build_live_depth_actors(ALL_DEPTH_ACTOR_NAMES, registry, instrument.id)
    raw_actors = {
        n: a for n, a in actors.items() if n not in BUCKETED_DEPTH_ACTOR_NAMES
    }
    bucketed_actors = {
        n: a for n, a in actors.items() if n in BUCKETED_DEPTH_ACTOR_NAMES
    }
    session = LiveDepthSession(
        instrument_id=instrument.id, registry=registry,
        raw_actors=raw_actors, bucketed_actors=bucketed_actors,
        strategy=None,
    )
    keys = sorted({key for name in ALL_DEPTH_ACTOR_NAMES for key in ACTOR_KEYS[name]})
    log: dict[int, dict] = {}
    for snap in snapshots:
        ts_ms = int(snap.ts_event // 1_000_000)
        session.process_snapshot(snap, 48_300.0, mark_price_ts_ms=ts_ms)
        log[ts_ms] = {key: copy.deepcopy(registry.get(key)) for key in keys}
    return log


def test_live_grid_sampler_matches_replay_rule_on_irregular_times():
    from backend_nautilus.data.depth_sampling import DepthGridSampler

    sampler = DepthGridSampler()
    # First diff at 1050 starts the schedule at the first boundary >= it (1100).
    assert sampler.boundaries_before(1050) == []
    # Diff at 1250 proves 1100 and 1200 complete (state repeated across an
    # empty grid slot); diff at 1300 proves nothing extra before itself.
    assert sampler.boundaries_before(1250) == [1100, 1200]
    assert sampler.boundaries_before(1300) == []
    assert sampler.boundaries_through(1300) == [1300]
    assert sampler.boundaries_through(1300) == []
    assert sampler.boundaries_before(1450) == [1400]
    with pytest.raises(ValueError):
        DepthGridSampler(0)
    with pytest.raises(ValueError):
        DepthGridSampler(True)


def test_short120d_diffs_produce_identical_live_and_replay_snapshots_and_actors(
    tmp_path, monkeypatch,
):
    diffs = _captured_diffs()
    seed_bids, seed_asks = _seed()
    first_ts = int(diffs[0]["timestamp"])
    last_ts = int(diffs[-1]["timestamp"])
    first_boundary = ((first_ts + 99) // 100) * 100
    last_boundary = (last_ts // 100) * 100
    replay_start_ms = first_boundary - 1000
    _write_replay_fixture(tmp_path, diffs, seed_bids, seed_asks, replay_start_ms)
    replay_snaps = _replay_snapshots(
        tmp_path, monkeypatch, replay_start_ms, first_boundary, last_boundary,
    )
    live_snaps = _live_snapshots(diffs, seed_bids, seed_asks)
    live_snaps = [
        s for s in live_snaps
        if first_boundary <= int(s.ts_event // 1_000_000) <= last_boundary
    ]
    assert live_snaps, "live path produced no grid snapshots"
    assert [int(s.ts_event // 1_000_000) for s in live_snaps] == [
        int(s.ts_event // 1_000_000) for s in replay_snaps
    ]
    # Equality, not tolerance: flags, timestamps, levels and quantities.
    assert [_snapshot_tuple(s) for s in live_snaps] == [
        _snapshot_tuple(s) for s in replay_snaps
    ]
    # Every raw and bucketed depth actor publishes equal values at each time.
    live_log = _actor_publication_log(live_snaps)
    replay_log = _actor_publication_log(replay_snaps)
    assert live_log.keys() == replay_log.keys()
    for ts in sorted(live_log):
        assert live_log[ts] == replay_log[ts], ts
