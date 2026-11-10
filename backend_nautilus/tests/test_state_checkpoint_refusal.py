"""Spec: odd/tasks/cache-state-checkpoint.md — S3.

A checkpoint is refused (never partially restored) when its context differs,
its SHA-256 does not match, or the file is truncated/corrupt. The builder
prints the exact reason, renames the file to ``*.stale`` and starts fresh.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pytest

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
if _PROJECT_ROOT in sys.path:
    sys.path.remove(_PROJECT_ROOT)
sys.path.insert(0, _PROJECT_ROOT)

from backend_nautilus.backtest.state_checkpoint import (  # noqa: E402
    CheckpointContext,
    CheckpointRefused,
    read_checkpoint,
    write_checkpoint,
)


def _ctx(**overrides) -> CheckpointContext:
    base = dict(
        code_hash="1f15e06d72896c4a",
        actor_plan_hash="5f49419e79e1b9be",
        execution_mode="compat_fixed_slippage",
        engine_order_hash="c81528e3ae0e0978",
        symbol="btcusdt",
        chunk_start_day="2026-03-10",
        chunk_end_day="2026-03-13",
        chunk_days=("2026-03-10", "2026-03-11", "2026-03-12", "2026-03-13"),
        chunk_warmup_count=2,
        save_from="2026-03-12",
        cache_dir="C:/tmp/cache",
        data_dir="C:/tmp/data",
    )
    base.update(overrides)
    return CheckpointContext(**base)


def _write_raw(path: Path, header_obj, state: bytes = b"xyz") -> None:
    """Write a checkpoint file with an arbitrary (possibly malformed) header."""
    import json
    import struct

    hb = json.dumps(header_obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    path.write_bytes(b"RTBCKPT1" + struct.pack(">I", len(hb)) + hb + state)


def _valid_header(path: Path):
    import json
    import struct

    raw = path.read_bytes()
    (hlen,) = struct.unpack(">I", raw[8:12])
    return json.loads(raw[12:12 + hlen]), raw[12 + hlen:]


def _write(path: Path, ctx: CheckpointContext, state: bytes = b"\x80\x05N.") -> None:
    write_checkpoint(
        path, context=ctx, next_day_index=3,
        counters={"warmup_days_achieved": 2, "days_cached": 1, "total_ticks": 1800},
        state=state, actor_names_=("00:A", "01:B"),
    )


def test_roundtrip_header_is_verified_and_returned(tmp_path: Path) -> None:
    p = tmp_path / "c.ckpt"
    _write(p, _ctx())
    ck = read_checkpoint(p, expected_context=_ctx())
    assert ck.next_day_index == 3
    assert ck.counters == {"warmup_days_achieved": 2, "days_cached": 1, "total_ticks": 1800}
    assert ck.actor_names == ("00:A", "01:B")
    assert ck.state == b"\x80\x05N."
    assert not list(tmp_path.glob("*.tmp")), "atomic write must leave no temp file behind"


@pytest.mark.parametrize(
    "field,value,expected_fragment",
    [
        ("code_hash", "deadbeefdeadbeef", "code_hash: checkpoint='1f15e06d72896c4a' current='deadbeefdeadbeef'"),
        ("chunk_warmup_count", 60, "chunk_warmup_count: checkpoint=2 current=60"),
        ("save_from", "2026-03-13", "save_from: checkpoint='2026-03-12' current='2026-03-13'"),
        ("cache_dir", "D:/other", "cache_dir: checkpoint='C:/tmp/cache' current='D:/other'"),
        ("data_dir", "D:/data", "data_dir: checkpoint='C:/tmp/data' current='D:/data'"),  # JD-A-002
    ],
)
def test_context_mismatch_is_refused_with_exact_field(tmp_path: Path, field, value, expected_fragment) -> None:
    p = tmp_path / "c.ckpt"
    _write(p, _ctx())
    with pytest.raises(CheckpointRefused) as info:
        read_checkpoint(p, expected_context=_ctx(**{field: value}))
    assert info.value.reason.startswith("context mismatch — ")
    assert expected_fragment in info.value.reason
    assert p.read_bytes()[:8] == b"RTBCKPT1", "refusal must not modify the file"


def test_state_sha_mismatch_is_refused(tmp_path: Path) -> None:
    p = tmp_path / "c.ckpt"
    _write(p, _ctx(), state=b"0123456789")
    raw = bytearray(p.read_bytes())
    raw[-1] ^= 0xFF  # flip one byte of the state
    p.write_bytes(bytes(raw))
    with pytest.raises(CheckpointRefused) as info:
        read_checkpoint(p, expected_context=_ctx())
    assert info.value.reason == "state SHA-256 mismatch (corrupt checkpoint)"


def test_truncated_state_is_refused(tmp_path: Path) -> None:
    p = tmp_path / "c.ckpt"
    _write(p, _ctx(), state=b"0123456789")
    raw = p.read_bytes()
    p.write_bytes(raw[:-4])
    with pytest.raises(CheckpointRefused) as info:
        read_checkpoint(p, expected_context=_ctx())
    assert info.value.reason == "truncated checkpoint (state 6 bytes, header says 10)"


def test_truncated_header_and_bad_magic_are_refused(tmp_path: Path) -> None:
    p = tmp_path / "c.ckpt"
    _write(p, _ctx())
    raw = p.read_bytes()
    p.write_bytes(raw[:20])
    with pytest.raises(CheckpointRefused) as info:
        read_checkpoint(p, expected_context=_ctx())
    assert info.value.reason == "truncated checkpoint (header incomplete)"

    p.write_bytes(b"NOTACKPT" + raw[8:])
    with pytest.raises(CheckpointRefused) as info2:
        read_checkpoint(p, expected_context=_ctx())
    assert info2.value.reason == "not a checkpoint file (bad magic)"


def test_missing_file_is_refused_not_crashing(tmp_path: Path) -> None:
    with pytest.raises(CheckpointRefused) as info:
        read_checkpoint(tmp_path / "absent.ckpt", expected_context=_ctx())
    assert info.value.reason.startswith("cannot read checkpoint ")


def test_schema_version_mismatch_is_refused(tmp_path: Path) -> None:
    import json
    import struct

    p = tmp_path / "c.ckpt"
    _write(p, _ctx())
    raw = p.read_bytes()
    (hlen,) = struct.unpack(">I", raw[8:12])
    header = json.loads(raw[12:12 + hlen])
    header["schema_version"] = 99
    hb = json.dumps(header, sort_keys=True).encode()
    p.write_bytes(raw[:8] + struct.pack(">I", len(hb)) + hb + raw[12 + hlen:])
    with pytest.raises(CheckpointRefused) as info:
        read_checkpoint(p, expected_context=_ctx())
    assert info.value.reason == "checkpoint schema_version 99 != 1"


# ── Builder integration: refused checkpoint is quarantined, chunk starts fresh ──

nautilus_trader = pytest.importorskip("nautilus_trader")


def test_builder_quarantines_refused_checkpoint_and_builds_fresh(tmp_path: Path, capsys) -> None:
    for _mod_name in list(sys.modules):
        if _mod_name == "scripts" or _mod_name.startswith("scripts."):
            del sys.modules[_mod_name]
    import scripts.build_cache_nautilus as cli
    from backend_nautilus.backtest.cache import CacheStorage
    from backend_nautilus.tests.test_state_checkpoint_roundtrip import (
        _days, _key_for, _write_synthetic_day,
    )

    data_dir = tmp_path / "data"
    chunk = _days("2026-03-10", 2)
    for i, (day, ms) in enumerate(chunk):
        _write_synthetic_day(data_dir / "btcusdt" / "aggTrades" / f"{day}.parquet", ms, seed=7 + i, ticks=200)
    cache_dir = tmp_path / "cache"
    args = argparse.Namespace(
        date_from=chunk[0][0], date_to=chunk[-1][0], strategy=None, symbol="btcusdt",
        data_dir=str(data_dir),
        strategies_dir=str(Path(_PROJECT_ROOT) / "backend" / "signals" / "strategies"),
        cache_dir=str(cache_dir), chunk_days=2, warmup_days=1, workers=1, verbose=False,
        dry_run=False, force=False, imbalance_warmup_days=0,
    )
    # A checkpoint for a DIFFERENT code version at the default path.
    ckpt_path = cli._checkpoint_path(args, chunk)
    assert ckpt_path == cache_dir / "_checkpoints" / "2026-03-10__2026-03-11.ckpt"
    bogus = _ctx(
        code_hash="0000000000000000", chunk_start_day=chunk[0][0], chunk_end_day=chunk[-1][0],
        chunk_days=tuple(d for d, _ in chunk), chunk_warmup_count=1, save_from=chunk[1][0],
        cache_dir=str(cache_dir.resolve()),
    )
    _write(ckpt_path, bogus, state=b"junk")

    result = cli._build_chunk(chunk, chunk[1][0], args)

    out = capsys.readouterr().out
    assert "[checkpoint] REFUSED 2026-03-10__2026-03-11.ckpt: context mismatch — code_hash: checkpoint='0000000000000000'" in out
    assert "renamed to 2026-03-10__2026-03-11.ckpt.stale; chunk starts fresh." in out
    assert (cache_dir / "_checkpoints" / "2026-03-10__2026-03-11.ckpt.stale").read_bytes().endswith(b"junk")
    assert not ckpt_path.exists(), "a completed chunk must delete its own checkpoint"
    assert result.errors == []
    assert result.days_cached == 1
    assert CacheStorage(cache_dir).load(_key_for(chunk[1][0])) is not None


def test_force_never_resumes_from_checkpoint(tmp_path: Path, capsys) -> None:
    """R4-force-resume: --force re-converts every day; a checkpoint must not skip any."""
    for _mod_name in list(sys.modules):
        if _mod_name == "scripts" or _mod_name.startswith("scripts."):
            del sys.modules[_mod_name]
    import scripts.build_cache_nautilus as cli
    from backend_nautilus.backtest.cache import CacheStorage
    from backend_nautilus.tests.test_state_checkpoint_roundtrip import (
        _days, _key_for, _write_synthetic_day,
    )

    data_dir = tmp_path / "data"
    chunk = _days("2026-03-10", 2)
    for i, (day, ms) in enumerate(chunk):
        _write_synthetic_day(data_dir / "btcusdt" / "aggTrades" / f"{day}.parquet", ms, seed=11 + i, ticks=200)
    cache_dir = tmp_path / "cache"
    args = argparse.Namespace(
        date_from=chunk[0][0], date_to=chunk[-1][0], strategy=None, symbol="btcusdt",
        data_dir=str(data_dir),
        strategies_dir=str(Path(_PROJECT_ROOT) / "backend" / "signals" / "strategies"),
        cache_dir=str(cache_dir), chunk_days=2, warmup_days=1, workers=1, verbose=False,
        dry_run=False, force=True, imbalance_warmup_days=0,
    )
    ckpt_path = cli._checkpoint_path(args, chunk)
    _write(ckpt_path, _ctx(), state=b"would-skip-days")  # any checkpoint: force must not even read it

    result = cli._build_chunk(chunk, chunk[1][0], args)

    out = capsys.readouterr().out
    assert ("[checkpoint] IGNORED 2026-03-10__2026-03-11.ckpt: --force requested, resume disabled — "
            "renamed to 2026-03-10__2026-03-11.ckpt.stale; chunk starts fresh and re-converts every day.") in out
    assert "RESUME" not in out and "REFUSED" not in out
    assert (cache_dir / "_checkpoints" / "2026-03-10__2026-03-11.ckpt.stale").read_bytes().endswith(b"would-skip-days")
    assert not ckpt_path.exists()
    assert result.errors == [] and result.days_cached == 1
    assert CacheStorage(cache_dir).load(_key_for(chunk[1][0])) is not None


# ── JD-A-003: progress/counters are integrity-bound and range-validated ──────


def test_header_tampering_within_range_is_refused(tmp_path: Path) -> None:
    """Flipping next_day_index 3 → 2 keeps the state SHA valid; the digest must catch it."""
    p = tmp_path / "c.ckpt"
    _write(p, _ctx())
    header, state = _valid_header(p)
    header["next_day_index"] = 2
    _write_raw(p, header, state)
    with pytest.raises(CheckpointRefused) as info:
        read_checkpoint(p, expected_context=_ctx())
    assert info.value.reason == "checkpoint integrity SHA-256 mismatch (header or state tampered)"


@pytest.mark.parametrize("index", [0, 5, -1])
def test_out_of_range_index_is_refused(tmp_path: Path, index: int) -> None:
    p = tmp_path / "c.ckpt"
    write_checkpoint(p, context=_ctx(), next_day_index=index, counters={}, state=b"x", actor_names_=())
    with pytest.raises(CheckpointRefused) as info:
        read_checkpoint(p, expected_context=_ctx())
    assert info.value.reason == f"invalid next_day_index {index!r} (chunk has 4 days)"


@pytest.mark.parametrize("index", [True, "3", 3.0, None])
def test_non_integer_index_is_refused(tmp_path: Path, index) -> None:
    p = tmp_path / "c.ckpt"
    write_checkpoint(p, context=_ctx(), next_day_index=index, counters={}, state=b"x", actor_names_=())  # type: ignore[arg-type]
    with pytest.raises(CheckpointRefused) as info:
        read_checkpoint(p, expected_context=_ctx())
    assert info.value.reason == "corrupt checkpoint header: invalid field 'next_day_index'"


@pytest.mark.parametrize("counters,field", [
    ({"days_cached": -1}, "days_cached"),
    ({"total_ticks": "12"}, "total_ticks"),
    ({"errors": "not-a-list"}, "errors"),
    ({"days_cached": True}, "days_cached"),
])
def test_malformed_counters_are_refused(tmp_path: Path, counters, field) -> None:
    p = tmp_path / "c.ckpt"
    write_checkpoint(p, context=_ctx(), next_day_index=1, counters=counters, state=b"x", actor_names_=())
    with pytest.raises(CheckpointRefused) as info:
        read_checkpoint(p, expected_context=_ctx())
    assert info.value.reason == f"corrupt checkpoint header: invalid counter {field!r}"


def test_malformed_header_shapes_raise_only_checkpoint_refused(tmp_path: Path) -> None:
    """A list header, a non-numeric state_len and a missing next_day_index are all
    refused (quarantined by the builder) instead of raising AttributeError/ValueError/KeyError."""
    p = tmp_path / "c.ckpt"
    _write(p, _ctx())
    header, state = _valid_header(p)

    _write_raw(p, [header], state)
    with pytest.raises(CheckpointRefused) as info:
        read_checkpoint(p, expected_context=_ctx())
    assert info.value.reason == "corrupt checkpoint header: expected a JSON object"

    bad = dict(header); bad["state_len"] = "three"
    _write_raw(p, bad, state)
    with pytest.raises(CheckpointRefused) as info:
        read_checkpoint(p, expected_context=_ctx())
    assert info.value.reason == "corrupt checkpoint header: invalid field 'state_len'"

    bad = dict(header); del bad["next_day_index"]
    _write_raw(p, bad, state)
    with pytest.raises(CheckpointRefused) as info:
        read_checkpoint(p, expected_context=_ctx())
    assert info.value.reason == "corrupt checkpoint header: missing field 'next_day_index'"


def test_input_fingerprint_roundtrips_in_header(tmp_path: Path) -> None:
    p = tmp_path / "c.ckpt"
    write_checkpoint(p, context=_ctx(), next_day_index=2, counters={}, state=b"x", actor_names_=(), input_fingerprint="ab" * 32)
    assert read_checkpoint(p, expected_context=_ctx()).input_fingerprint == "ab" * 32
