"""Spec: odd/tasks/cache-state-checkpoint.md — S1, S2, S6.

Round-trip proof for durable per-day state checkpoints in the CLI cache
builder: a chunk interrupted by a simulated process kill (BaseException
raised inside the day-4 replay) and resumed from its checkpoint must
produce cache artifacts bit-identical to an uninterrupted build.

Uses the real Nautilus engine on small synthetic aggTrades days (same
pattern as test_cache_metadata_schema_parity.py), so the actors accumulate
real state across days: 2 warmup days + 2 saved days.
"""
from __future__ import annotations


def test_bar_carry_restored_before_first_resumed_day():
    from types import SimpleNamespace
    import pandas as pd
    from backend_nautilus.backtest.state_checkpoint import capture_state, restore_bar_carry
    from backend_nautilus.data.catalog_helpers import BarCarry, bars_from_df, make_instrument
    day = 86_400_000
    start = 1_800_057_600_000 // day * day
    instrument = make_instrument()
    frame = pd.DataFrame({'timestamp': [start+1000, start+day+600001], 'price': [100000., 100100.], 'quantity': [1., 2.]})
    carry = BarCarry()
    first = bars_from_df(frame.iloc[:1], instrument, carry=carry, window_end_ms=start+day)
    registry, snapper = SimpleNamespace(_store={}), SimpleNamespace()
    raw = capture_state([], registry, snapper, bar_carry=carry)
    resumed = BarCarry()
    restore_bar_carry(raw, [], registry, snapper, bar_carry=resumed)
    second = bars_from_df(frame.iloc[1:], instrument, carry=resumed, window_end_ms=start+2*day)
    whole = bars_from_df(frame, instrument, window_end_ms=start+2*day)
    def shape(b): return (str(b.bar_type), b.ts_event, str(b.open), str(b.high), str(b.low), str(b.close), str(b.volume))
    assert [shape(x) for x in sorted(first+second, key=lambda x:x.ts_init)] == [shape(x) for x in sorted(whole, key=lambda x:x.ts_init)]

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
for _p in (_PROJECT_ROOT,):
    if _p in sys.path:
        sys.path.remove(_p)
    sys.path.insert(0, _p)

for _mod_name in list(sys.modules):
    if _mod_name == "scripts" or _mod_name.startswith("scripts."):
        del sys.modules[_mod_name]

nautilus_trader = pytest.importorskip("nautilus_trader")

_VOLATILE_METADATA_KEYS = {"cache_dir"}


class _SimulatedKill(BaseException):
    """Mimics a hard process termination (not an ``Exception`` subclass)."""


def _day_start_ms(day_str: str) -> int:
    dt = datetime.strptime(day_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def _write_synthetic_day(path: Path, base_ms: int, seed: int, ticks: int = 600) -> None:
    """Deterministic random-walk ticks spread over the UTC day (~1 per 2.4 min)."""
    rng = np.random.default_rng(seed)
    offsets = np.sort(rng.integers(0, 86_400_000, size=ticks))
    prices = 90_000.0 + np.cumsum(rng.normal(0.0, 5.0, size=ticks)).round(1)
    rows = {
        "timestamp": (base_ms + offsets).astype("int64"),
        "price": prices,
        "quantity": rng.uniform(0.001, 0.5, size=ticks).round(3),
        "is_buyer_maker": rng.integers(0, 2, size=ticks).astype(bool),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_parquet(path)


def _days(first: str, count: int) -> list[tuple[str, int]]:
    d0 = datetime.strptime(first, "%Y-%m-%d")
    out = []
    for i in range(count):
        day = (d0 + timedelta(days=i)).strftime("%Y-%m-%d")
        out.append((day, _day_start_ms(day)))
    return out


def _make_args(data_dir: Path, cache_dir: Path, **overrides) -> argparse.Namespace:
    base = dict(
        date_from="2026-03-10",
        date_to="2026-03-13",
        strategy=None,
        symbol="btcusdt",
        data_dir=str(data_dir),
        strategies_dir=str(Path(_PROJECT_ROOT) / "backend" / "signals" / "strategies"),
        cache_dir=str(cache_dir),
        chunk_days=4,
        warmup_days=2,
        workers=1,
        verbose=False,
        dry_run=False,
        force=False,
        imbalance_warmup_days=0,
        no_checkpoint=False,
        checkpoint_dir=None,
    )
    base.update(overrides)
    return argparse.Namespace(**base)


def _key_for(day: str):
    from backend_nautilus.backtest.actor_planner import full_actor_plan
    from backend_nautilus.backtest.cache import (
        CacheKey,
        actor_plan_with_imbalance_warmup,
        resolve_nautilus_cache_context,
    )

    plan = full_actor_plan()
    actor_plan_metadata = actor_plan_with_imbalance_warmup(
        {
            "runtime_plan": "full_canonical",
            "plan_source": "actor_planner.full_actor_plan",
            "plan": plan.to_metadata(),
        },
        enabled=False,
        lookback_days=0,
    )
    context = resolve_nautilus_cache_context(
        symbol="btcusdt",
        execution_mode="compat_fixed_slippage",
        actor_plan=actor_plan_metadata,
    )
    return CacheKey.from_context(context, date=day)


def _comparable(day_cache) -> dict:
    return {
        "total_ticks": day_cache.total_ticks,
        "metadata": {k: v for k, v in day_cache.metadata.items() if k not in _VOLATILE_METADATA_KEYS},
        "snapshots": [
            (s.timestamp_ms, s.values, s.metadata) for s in day_cache.snapshots
        ],
    }


@pytest.fixture()
def synthetic_data(tmp_path: Path) -> tuple[Path, list[tuple[str, int]]]:
    data_dir = tmp_path / "data"
    chunk = _days("2026-03-10", 4)
    for i, (day, ms) in enumerate(chunk):
        _write_synthetic_day(data_dir / "btcusdt" / "aggTrades" / f"{day}.parquet", ms, seed=100 + i)
    return data_dir, chunk


def test_interrupted_build_resumes_from_checkpoint_bit_identical(
    tmp_path: Path, synthetic_data, monkeypatch
) -> None:
    """S1+S2: kill during day 4 → checkpoint after day 3 → resume → identical artifacts."""
    import scripts.build_cache_nautilus as cli
    from backend_nautilus.backtest.cache import CacheStorage

    data_dir, chunk = synthetic_data
    save_from = chunk[2][0]  # 2 warmup days, 2 saved days
    saved_days = [chunk[2][0], chunk[3][0]]

    # ── Reference: uninterrupted, checkpoints disabled ────────────────────
    ref_cache = tmp_path / "cache_ref"
    ref_result = cli._build_chunk(chunk, save_from, _make_args(data_dir, ref_cache, no_checkpoint=True))
    assert ref_result.days_cached == 2, ref_result.errors
    assert ref_result.errors == []
    ref_storage = CacheStorage(ref_cache)
    reference = {d: _comparable(ref_storage.load(_key_for(d))) for d in saved_days}
    assert all(reference[d]["snapshots"] for d in saved_days), "reference build produced empty snapshots"

    # ── Interrupted: simulated kill inside the 4th replay_one_day call ─────
    int_cache = tmp_path / "cache_int"
    ckpt_dir = tmp_path / "ckpt"
    args = _make_args(data_dir, int_cache, checkpoint_dir=str(ckpt_dir))

    original_replay = cli.replay_one_day
    calls = {"n": 0}

    def killing_replay(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 4:
            raise _SimulatedKill("power loss during day 4")
        return original_replay(*a, **kw)

    monkeypatch.setattr(cli, "replay_one_day", killing_replay)
    with pytest.raises(_SimulatedKill):
        cli._build_chunk(chunk, save_from, args)
    resumed_calls = {"n": 0}

    def counting_replay(*a, **kw):
        resumed_calls["n"] += 1
        return original_replay(*a, **kw)

    monkeypatch.setattr(cli, "replay_one_day", counting_replay)

    ckpt_files = sorted(ckpt_dir.glob("*.ckpt"))
    assert len(ckpt_files) == 1, f"expected exactly one checkpoint after the kill, got {ckpt_files}"
    int_storage = CacheStorage(int_cache)
    day3_key = _key_for(saved_days[0])
    day3_file = int_storage.path_for(day3_key) if hasattr(int_storage, "path_for") else None
    assert int_storage.load(day3_key) is not None, "day 3 must already be on disk before the kill"
    assert int_storage.load(_key_for(saved_days[1])) is None, "day 4 must NOT exist before resume"
    day3_mtime = os.stat(day3_file).st_mtime_ns if day3_file else None

    # ── Resume: same chunk, same args, fresh engine ───────────────────────
    resumed = cli._build_chunk(chunk, save_from, args)
    assert resumed.errors == [], resumed.errors
    # Chunk-level counters are cumulative (restored from the checkpoint + day 4).
    assert resumed.days_cached == 2, resumed
    assert resumed.total_ticks == ref_result.total_ticks, (resumed.total_ticks, ref_result.total_ticks)
    assert resumed_calls["n"] == 1, (
        "resume must replay ONLY day 4 (days 1-3 completed before the kill), "
        f"got {resumed_calls['n']} replay call(s)"
    )
    if day3_file is not None:
        assert os.stat(day3_file).st_mtime_ns == day3_mtime, "day 3 artifact must not be rewritten"

    resumed_days = {d: _comparable(int_storage.load(_key_for(d))) for d in saved_days}
    for d in saved_days:
        assert resumed_days[d]["total_ticks"] == reference[d]["total_ticks"]
        assert resumed_days[d]["metadata"] == reference[d]["metadata"]
        assert len(resumed_days[d]["snapshots"]) == len(reference[d]["snapshots"])
        for got, exp in zip(resumed_days[d]["snapshots"], reference[d]["snapshots"]):
            assert got[0] == exp[0], f"{d}: snapshot timestamp differs"
            assert got[1] == exp[1], f"{d}: registry values differ at {got[0]}"
            assert got[2] == exp[2], f"{d}: snapshot metadata differs at {got[0]}"


def _interrupt_during_day4(cli, chunk, save_from, args, monkeypatch) -> None:
    original_replay = cli.replay_one_day
    calls = {"n": 0}

    def killing_replay(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 4:
            raise _SimulatedKill("kill during day 4")
        return original_replay(*a, **kw)

    monkeypatch.setattr(cli, "replay_one_day", killing_replay)
    with pytest.raises(_SimulatedKill):
        cli._build_chunk(chunk, save_from, args)
    monkeypatch.setattr(cli, "replay_one_day", original_replay)


def test_resume_refuses_when_an_earlier_saved_artifact_is_missing(tmp_path: Path, synthetic_data, monkeypatch, capsys) -> None:
    """JD-A-001: a checkpoint must not skip a day whose artifact no longer exists."""
    import scripts.build_cache_nautilus as cli
    from backend_nautilus.backtest.cache import CacheStorage

    data_dir, chunk = synthetic_data
    save_from = chunk[2][0]
    saved_days = [chunk[2][0], chunk[3][0]]
    ref_cache = tmp_path / "cache_ref"
    cli._build_chunk(chunk, save_from, _make_args(data_dir, ref_cache, no_checkpoint=True))
    reference = {d: _comparable(CacheStorage(ref_cache).load(_key_for(d))) for d in saved_days}

    int_cache = tmp_path / "cache_int"
    args = _make_args(data_dir, int_cache, checkpoint_dir=str(tmp_path / "ckpt"))
    _interrupt_during_day4(cli, chunk, save_from, args, monkeypatch)
    storage = CacheStorage(int_cache)
    day3_path = storage._path_for(_key_for(saved_days[0]))
    assert day3_path.exists()
    day3_path.unlink()  # the artifact the checkpoint believes is saved disappears
    capsys.readouterr()

    resumed = cli._build_chunk(chunk, save_from, args)

    out = capsys.readouterr().out
    assert f"[checkpoint] REFUSED {chunk[0][0]}__{chunk[-1][0]}.ckpt: earlier saved day {saved_days[0]} has no valid cache artifact" in out
    assert "chunk starts fresh" in out and "RESUME" not in out
    assert resumed.errors == [] and resumed.days_cached == 2
    for d in saved_days:
        assert _comparable(storage.load(_key_for(d))) == reference[d], f"{d}: fresh rebuild differs from reference"


def test_resume_refuses_when_replayed_inputs_changed(tmp_path: Path, synthetic_data, monkeypatch, capsys) -> None:
    """JD-A-002: state accumulated from one dataset must not resume against another."""
    import scripts.build_cache_nautilus as cli

    data_dir, chunk = synthetic_data
    save_from = chunk[2][0]
    int_cache = tmp_path / "cache_int"
    args = _make_args(data_dir, int_cache, checkpoint_dir=str(tmp_path / "ckpt"))
    _interrupt_during_day4(cli, chunk, save_from, args, monkeypatch)
    # Replace an already-replayed warmup day with different trades (a "corrected" dataset).
    day2, ms2 = chunk[1]
    _write_synthetic_day(data_dir / "btcusdt" / "aggTrades" / f"{day2}.parquet", ms2, seed=999)
    capsys.readouterr()

    resumed = cli._build_chunk(chunk, save_from, args)

    out = capsys.readouterr().out
    assert f"[checkpoint] REFUSED {chunk[0][0]}__{chunk[-1][0]}.ckpt: input fingerprint mismatch" in out
    assert "chunk starts fresh" in out and "RESUME" not in out
    assert resumed.errors == [] and resumed.days_cached == 2


def test_different_data_dir_is_a_context_mismatch(tmp_path: Path, synthetic_data, monkeypatch, capsys) -> None:
    """JD-A-002: the input root is part of the checkpoint identity."""
    import shutil

    import scripts.build_cache_nautilus as cli

    data_dir, chunk = synthetic_data
    save_from = chunk[2][0]
    int_cache = tmp_path / "cache_int"
    args = _make_args(data_dir, int_cache, checkpoint_dir=str(tmp_path / "ckpt"))
    _interrupt_during_day4(cli, chunk, save_from, args, monkeypatch)
    other_root = tmp_path / "data_b"
    shutil.copytree(data_dir, other_root)
    capsys.readouterr()

    resumed = cli._build_chunk(chunk, save_from, _make_args(other_root, int_cache, checkpoint_dir=str(tmp_path / "ckpt")))

    out = capsys.readouterr().out
    assert "[checkpoint] REFUSED" in out and "context mismatch — " in out and "data_dir: checkpoint=" in out
    assert resumed.errors == [] and resumed.days_cached == 2
