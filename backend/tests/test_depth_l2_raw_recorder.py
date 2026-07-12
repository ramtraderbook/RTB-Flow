"""Tests del DepthL2RawRecorder: round-trip nested, hot-path non-blocking,
writer-lock, sidecar recovery, retención, y fidelidad de reconstrucción del
book vs DOMProcessor (verdad independiente, no snapshot-vs-snapshot del
mismo code path)."""
from __future__ import annotations

import asyncio
import logging
import os
import stat
import tempfile
import time
from collections import deque
from types import SimpleNamespace

import pandas as pd
import pytest

from backend.engine.dom import DOMProcessor
from backend.recorder.depth_l2_raw_recorder import (
    CHECKPOINT_COLS,
    DIFF_COLS,
    DepthL2RawRecorder,
)


def _diff_msg(ts: int, u: int, pu: int, bids=None, asks=None) -> dict:
    return {
        "timestamp": ts,
        "first_update_id": u - 1,
        "final_update_id": u,
        "prev_final_update_id": pu,
        "bids": bids or [],
        "asks": asks or [],
    }


def _read_day_rows(base_dir: str, date_str: str) -> pd.DataFrame:
    """Reader-visible rows for one day: legacy `{date}.parquet` (if present)
    plus every shard under `{date}/`, sorted and deduped the same way
    `DepthL2Reconstructor.load()` does (mirrors the dual-read contract)."""
    frames = []
    legacy = os.path.join(base_dir, f"{date_str}.parquet")
    if os.path.exists(legacy):
        frames.append(DepthL2RawRecorder._read_parquet_normalized(legacy))
    day_dir = os.path.join(base_dir, date_str)
    if os.path.isdir(day_dir):
        for name in sorted(os.listdir(day_dir)):
            if name.endswith(".parquet") and not name.startswith("tmp"):
                frames.append(
                    DepthL2RawRecorder._read_parquet_normalized(os.path.join(day_dir, name))
                )
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True)
    if "last_u" in df.columns:
        # Legacy pre-`last_u` rows concat as NaN — normalize to the -1 sentinel
        # (same normalization the reconstructor applies per row).
        df["last_u"] = df["last_u"].fillna(-1).astype("int64")
    key = [c for c in ("timestamp", "U", "u", "pu", "last_u") if c in df.columns]
    return df.sort_values(key, kind="stable").drop_duplicates(subset=key).reset_index(drop=True)


def _day_shards(base_dir: str, date_str: str) -> list[str]:
    """Shard filenames written for a day (excludes atomic-write temp files)."""
    day_dir = os.path.join(base_dir, date_str)
    if not os.path.isdir(day_dir):
        return []
    return sorted(
        f for f in os.listdir(day_dir)
        if f.endswith(".parquet") and not f.startswith("tmp")
    )


# ── 1. Nested round-trip ────────────────────────────────────────────────

def test_nested_round_trip_variable_width_empty_side_and_zero_qty() -> None:
    """Diff/checkpoint rows con ancho variable, lado vacío y qty=0 sobreviven
    un ciclo write→read intactos (formato nested list-columns)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        os.makedirs(rec._diff_dir, exist_ok=True)
        os.makedirs(rec._checkpoint_dir, exist_ok=True)

        ts = 1768478400000  # 2026-01-15T12:00:00Z
        diff_rows = [
            {
                "timestamp": ts,
                "U": 100, "u": 101, "pu": 99,
                "bid_prices": [50000.0, 49999.5], "bid_qtys": [1.5, 0.0],
                "ask_prices": [], "ask_qtys": [],
            },
            {
                "timestamp": ts + 100,
                "U": 102, "u": 103, "pu": 101,
                "bid_prices": [], "bid_qtys": [],
                "ask_prices": [50010.0], "ask_qtys": [2.25],
            },
        ]
        ckpt_rows = [
            {
                "timestamp": ts,
                "bid_prices": [50000.0], "bid_qtys": [1.5],
                "ask_prices": [50010.0, 50011.0], "ask_qtys": [0.0, 3.0],
            }
        ]

        rec._write_parquet(diff_rows, ckpt_rows)

        assert _day_shards(rec._diff_dir, "2026-01-15"), "diff shard dir must exist"
        assert _day_shards(rec._checkpoint_dir, "2026-01-15"), "checkpoint shard dir must exist"

        diff_df = _read_day_rows(rec._diff_dir, "2026-01-15")
        ckpt_df = _read_day_rows(rec._checkpoint_dir, "2026-01-15")

        assert list(diff_df.columns) == DIFF_COLS
        assert list(ckpt_df.columns) == CHECKPOINT_COLS
        assert len(diff_df) == 2
        assert len(ckpt_df) == 1

        # Convención de normalización: list-columns vuelven como `list` (no ndarray).
        row0 = diff_df.iloc[0]
        assert isinstance(row0["bid_prices"], list)
        assert row0["bid_prices"] == [50000.0, 49999.5]
        assert row0["bid_qtys"] == [1.5, 0.0]
        assert row0["ask_prices"] == []  # lado vacío preservado
        assert row0["ask_qtys"] == []

        row1 = diff_df.iloc[1]
        assert row1["bid_prices"] == []
        assert row1["ask_prices"] == [50010.0]

        ckpt0 = ckpt_df.iloc[0]
        assert ckpt0["ask_qtys"] == [0.0, 3.0]  # qty=0 preservado


# ── 2. Non-blocking hot path ────────────────────────────────────────────

def test_on_depth_is_non_blocking_pure_buffer_append(monkeypatch) -> None:
    """on_depth() debe ser O(1): solo appends en memoria. Ningún I/O ni
    ejecución de executor durante la llamada — eso solo pasa en flush.

    G1: además de negar _write_parquet/executor, esto le da teeth reales
    contra el sort del book -- _checkpoint_row() (que ordena bids/asks,
    O(n log n)) NO debe invocarse desde on_depth()."""
    rec = DepthL2RawRecorder(data_dir="unused", symbol="btcusdt", buffer_size=1_000_000)
    rec._running = True
    # Evita que dispare el flush periódico (housekeeping, cubierto por su
    # propio test) — este test valida específicamente el gate por buffer_size.
    rec._last_periodic_flush_s = int(time.time())

    executor_calls: list = []

    def fake_run_in_executor(*args, **kwargs):
        executor_calls.append((args, kwargs))
        raise AssertionError("on_depth NO debe disparar run_in_executor")

    monkeypatch.setattr(
        asyncio, "get_running_loop",
        lambda: type("FakeLoop", (), {"run_in_executor": fake_run_in_executor})(),
    )

    write_calls: list = []
    monkeypatch.setattr(rec, "_write_parquet", lambda *a, **k: write_calls.append((a, k)))

    def _boom_checkpoint_row(*a, **k):
        raise AssertionError("on_depth NO debe invocar _checkpoint_row (sort) inline")

    monkeypatch.setattr(rec, "_checkpoint_row", _boom_checkpoint_row)

    for i in range(50):
        diff = _diff_msg(1000 + i, 100 + i, 99 + i, bids=[[50000.0 + i, 1.0]])
        due = rec.checkpoint_due(diff["timestamp"])
        snapshot = {"bids": [[50000.0, 1.0]], "asks": [], "timestamp": diff["timestamp"]} if due else None
        rec.on_depth(diff, snapshot)

    assert len(rec._diff_buffer) == 50
    assert len(rec._checkpoint_buffer) >= 1  # al menos el primer tick (checkpoint_due inicial True)
    assert executor_calls == []
    assert write_calls == []
    assert not os.path.isdir(os.path.join("unused", "btcusdt"))


def test_on_depth_defers_checkpoint_sort_off_hot_path_even_with_large_book(monkeypatch) -> None:
    """G1 regression: _checkpoint_row() sorts the WHOLE book (O(n log n)) --
    this must never run inline inside on_depth() (hot path), regardless of
    book size or checkpoint cadence. A large book (5000 levels/side) with
    frequent checkpoints must not trigger any inline sort work."""
    # checkpoint_interval_s=1.0 explícito (no default): este test valida que el
    # sort del book NO corre inline con checkpoints FRECUENTES — pinearlo lo
    # desacopla del default del recorder (hoy 5.0) para que el intent (cadencia
    # densa) no dependa de ese valor.
    rec = DepthL2RawRecorder(
        data_dir="unused", symbol="btcusdt", buffer_size=1_000_000, checkpoint_interval_s=1.0
    )
    rec._running = True
    rec._last_periodic_flush_s = int(time.time())

    def _boom(*_a, **_k):
        raise AssertionError("_checkpoint_row must not run inline in on_depth (hot path)")

    monkeypatch.setattr(rec, "_checkpoint_row", _boom)

    large_book = {
        "bids": [[50000.0 - i, 1.0] for i in range(5000)],
        "asks": [[50010.0 + i, 1.0] for i in range(5000)],
    }

    for i in range(20):
        ts = 1000 + i * 2000  # > checkpoint_interval_s pineado arriba (1.0s -> 1000ms)
        diff = _diff_msg(ts, 100 + i, 99 + i, bids=[[50000.0, 1.0]])
        due = rec.checkpoint_due(ts)
        snapshot = large_book if due else None
        rec.on_depth(diff, snapshot)  # must not raise

    assert len(rec._diff_buffer) == 20
    assert len(rec._checkpoint_buffer) >= 1
    # Queued entries stay RAW (unsorted) -- the sort is deferred to flush.
    queued = rec._checkpoint_buffer[0]
    assert queued["snapshot"] is large_book
    assert "bid_prices" not in queued  # not yet materialized into a row


def test_on_depth_noop_when_not_running() -> None:
    rec = DepthL2RawRecorder(data_dir="unused", symbol="btcusdt")
    rec.on_depth(_diff_msg(1, 1, 0))
    assert len(rec._diff_buffer) == 0


def test_checkpoint_due_gates_by_event_timestamp_not_wallclock() -> None:
    """El gate de checkpoint usa el timestamp del evento (sim-time), no wall-clock."""
    rec = DepthL2RawRecorder(data_dir="unused", symbol="btcusdt", checkpoint_interval_s=1.0)
    assert rec.checkpoint_due(1_000_000) is True  # primer tick siempre due
    rec._last_checkpoint_ts_ms = 1_000_000
    assert rec.checkpoint_due(1_000_500) is False  # 500ms < 1000ms interval
    assert rec.checkpoint_due(1_001_000) is True   # exactamente al límite


# ── 3. Writer lock ───────────────────────────────────────────────────────

def test_writer_lock_rejects_second_start_while_first_holds_it() -> None:
    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec1 = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
            rec2 = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")

            ok1 = await rec1.start()
            assert ok1 is True
            assert os.path.exists(rec1._writer_marker_path)

            ok2 = await rec2.start()
            assert ok2 is False, "un segundo recorder no debe poder adquirir el mismo writer_lock"

            await rec1.stop()
            assert not os.path.exists(rec1._writer_marker_path)

    asyncio.run(run())


def test_writer_lock_sweeps_stale_pid_and_reacquires() -> None:
    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
            os.makedirs(rec._base_dir, exist_ok=True)
            # Simular marker de un PID muerto (improbable que exista en la máquina).
            import json as _json
            dead_pid = 999999
            with open(rec._writer_marker_path, "w", encoding="utf-8") as f:
                _json.dump({"pid": dead_pid, "started_at": "2020-01-01T00:00:00+00:00"}, f)

            ok = await rec.start()
            assert ok is True, "writer_lock de PID muerto debe ser barrido y readquirido"
            await rec.stop()

    asyncio.run(run())


# ── 4. Writes never touch existing files (sharded, append-only) ─────────

def test_write_parquet_never_reads_or_touches_existing_day_files() -> None:
    """The sharded writer never reads existing data back, so a corrupt legacy
    day file can neither fail the write nor be overwritten — new rows land in
    a fresh shard and NO recovery sidecar is needed (that branch is gone by
    construction)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        os.makedirs(rec._diff_dir, exist_ok=True)
        os.makedirs(rec._checkpoint_dir, exist_ok=True)

        date_str = "2026-01-15"
        corrupt_path = os.path.join(rec._diff_dir, f"{date_str}.parquet")
        with open(corrupt_path, "wb") as f:
            f.write(b"garbage not parquet")

        new_rows = [{
            "timestamp": 1768478400000, "U": 1, "u": 2, "pu": 0,
            "bid_prices": [], "bid_qtys": [], "ask_prices": [], "ask_qtys": [],
        }]
        rec._write_parquet(new_rows, [])  # must not raise

        # The legacy (corrupt) file is untouched, byte for byte.
        with open(corrupt_path, "rb") as f:
            assert f.read() == b"garbage not parquet"

        # New rows landed in a shard; no recovery sidecar was created.
        shards = _day_shards(rec._diff_dir, date_str)
        assert len(shards) == 1
        assert not any("recovery_" in f for f in os.listdir(rec._diff_dir))


# ── 5. Retention / prune ────────────────────────────────────────────────

def test_delete_before_prunes_both_diff_and_checkpoint_subdirs() -> None:
    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
            os.makedirs(rec._diff_dir, exist_ok=True)
            os.makedirs(rec._checkpoint_dir, exist_ok=True)

            old_diff = os.path.join(rec._diff_dir, "2026-01-01.parquet")
            new_diff = os.path.join(rec._diff_dir, "2026-06-01.parquet")
            old_ckpt = os.path.join(rec._checkpoint_dir, "2026-01-01.parquet")
            new_ckpt = os.path.join(rec._checkpoint_dir, "2026-06-01.parquet")
            for p in (old_diff, new_diff, old_ckpt, new_ckpt):
                pd.DataFrame({"timestamp": [1]}).to_parquet(p)

            result = await rec.delete_before("2026-02-01")

            assert result["deleted_files"] == 2
            assert not os.path.exists(old_diff)
            assert not os.path.exists(old_ckpt)
            assert os.path.exists(new_diff)
            assert os.path.exists(new_ckpt)

    asyncio.run(run())


# ── 5b. Size-cap purge (fixed disk budget) ────────────────────────────

def _write_bytes(path: str, nbytes: int) -> None:
    with open(path, "wb") as f:
        f.write(b"\0" * nbytes)


def test_enforce_size_cap_drops_oldest_until_under_budget() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        os.makedirs(rec._diff_dir, exist_ok=True)
        os.makedirs(rec._checkpoint_dir, exist_ok=True)
        one_mb = 1024 * 1024
        for d in ["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04", "2026-01-05"]:
            _write_bytes(os.path.join(rec._diff_dir, f"{d}.parquet"), one_mb)
            _write_bytes(os.path.join(rec._checkpoint_dir, f"{d}.parquet"), one_mb)
        # 10 MB total (2 MB/day). Cap 6 MB → drop the 2 oldest days down to 6 MB.
        result = rec.enforce_size_cap_gb(max_gb=6 / 1024, min_keep_days=2)

        assert result["enabled"] is True
        assert result["deleted_days"] == ["2026-01-01", "2026-01-02"]  # oldest first
        assert result["deleted_files"] == 4
        assert result["floor_hit"] is False
        # exact remaining bytes on disk = the 6 MB cap (avoid GB-rounding artifacts)
        remaining_bytes = sum(
            os.path.getsize(os.path.join(sub, f))
            for sub in (rec._diff_dir, rec._checkpoint_dir)
            for f in os.listdir(sub)
        )
        assert remaining_bytes == 6 * 1024 * 1024
        assert not os.path.exists(os.path.join(rec._diff_dir, "2026-01-01.parquet"))
        assert os.path.exists(os.path.join(rec._diff_dir, "2026-01-05.parquet"))


def test_enforce_size_cap_respects_min_keep_floor() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        os.makedirs(rec._diff_dir, exist_ok=True)
        os.makedirs(rec._checkpoint_dir, exist_ok=True)
        one_mb = 1024 * 1024
        for d in ["2026-01-01", "2026-01-02", "2026-01-03"]:  # 6 MB total
            _write_bytes(os.path.join(rec._diff_dir, f"{d}.parquet"), one_mb)
            _write_bytes(os.path.join(rec._checkpoint_dir, f"{d}.parquet"), one_mb)
        # Cap 1 MB, but the 2-newest floor stops it after dropping only the oldest.
        result = rec.enforce_size_cap_gb(max_gb=1 / 1024, min_keep_days=2)

        assert result["floor_hit"] is True
        assert result["deleted_days"] == ["2026-01-01"]
        assert os.path.exists(os.path.join(rec._diff_dir, "2026-01-02.parquet"))
        assert os.path.exists(os.path.join(rec._diff_dir, "2026-01-03.parquet"))


def test_enforce_size_cap_disabled_when_max_gb_non_positive() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt", max_gb=0.0)
        os.makedirs(rec._diff_dir, exist_ok=True)
        _write_bytes(os.path.join(rec._diff_dir, "2026-01-01.parquet"), 4096)
        assert rec.enforce_size_cap_gb(max_gb=0)["enabled"] is False   # explicit arg
        assert rec.enforce_size_cap_gb()["enabled"] is False           # instance max_gb=0
        assert os.path.exists(os.path.join(rec._diff_dir, "2026-01-01.parquet"))


def test_enforce_size_cap_noop_when_under_budget() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        os.makedirs(rec._diff_dir, exist_ok=True)
        os.makedirs(rec._checkpoint_dir, exist_ok=True)
        _write_bytes(os.path.join(rec._diff_dir, "2026-01-01.parquet"), 4096)
        result = rec.enforce_size_cap_gb(max_gb=1.0)  # 1 GB cap, a few KB of data
        assert result["deleted_files"] == 0
        assert result["floor_hit"] is False


def test_enforce_size_cap_ignores_atomic_write_temp_files() -> None:
    """Regression (JD-001): atomic-write temp files `tmpXXXX.parquet` must NOT be
    counted nor deletable — else they sort after real dates and displace the
    protection floor, exposing the live day to deletion."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        os.makedirs(rec._diff_dir, exist_ok=True)
        os.makedirs(rec._checkpoint_dir, exist_ok=True)
        one_mb = 1024 * 1024
        for d in ["2026-01-01", "2026-01-02", "2026-01-03"]:  # 6 MB total in day files
            _write_bytes(os.path.join(rec._diff_dir, f"{d}.parquet"), one_mb)
            _write_bytes(os.path.join(rec._checkpoint_dir, f"{d}.parquet"), one_mb)
        # two live temp files (as a concurrent flush would leave)
        _write_bytes(os.path.join(rec._diff_dir, "tmp7f3a.parquet"), one_mb)
        _write_bytes(os.path.join(rec._checkpoint_dir, "tmp9b2c.parquet"), one_mb)

        result = rec.enforce_size_cap_gb(max_gb=1 / 1024, min_keep_days=2)

        # temp files never counted (before_gb == 6 MB, not 8) nor deleted
        assert result["before_gb"] == round(6 * 1024 * 1024 / (1024 ** 3), 3)
        assert os.path.exists(os.path.join(rec._diff_dir, "tmp7f3a.parquet"))
        # floor protects the 2 newest REAL days; only the oldest real day is dropped
        assert result["deleted_days"] == ["2026-01-01"]
        assert result["floor_hit"] is True
        assert os.path.exists(os.path.join(rec._diff_dir, "2026-01-03.parquet"))


def test_enforce_size_cap_counts_but_preserves_recovery_sidecars() -> None:
    """W1: los sidecars `<date>.recovery_*.parquet` cuentan para el presupuesto
    (contabilidad honesta) pero NUNCA se borran automáticamente — el
    reconstructor NO los lee (data irrecuperable pendiente de revisión manual)
    y borrarlos bajo un claim falso de cobertura destruía market data."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        os.makedirs(rec._diff_dir, exist_ok=True)
        os.makedirs(rec._checkpoint_dir, exist_ok=True)
        one_mb = 1024 * 1024
        for d in ["2026-01-01", "2026-01-02", "2026-01-03"]:
            _write_bytes(os.path.join(rec._diff_dir, f"{d}.parquet"), one_mb)
            _write_bytes(os.path.join(rec._checkpoint_dir, f"{d}.parquet"), one_mb)
        # a sidecar for the oldest day (from a past corruption event)
        sidecar = os.path.join(rec._diff_dir, "2026-01-01.recovery_123.parquet")
        _write_bytes(sidecar, one_mb)

        result = rec.enforce_size_cap_gb(max_gb=1 / 1024, min_keep_days=2)

        # 7 MB counted (6 day + 1 sidecar) — honest accounting
        assert result["before_gb"] == round(7 * 1024 * 1024 / (1024 ** 3), 3)
        # the day file is purged, but the sidecar SURVIVES and is surfaced
        assert "2026-01-01" in result["deleted_days"]
        assert not os.path.exists(os.path.join(rec._diff_dir, "2026-01-01.parquet"))
        assert os.path.exists(sidecar), "un sidecar sin revisar nunca se borra solo"
        assert result["preserved_sidecars"] == 1


def test_enforce_size_cap_sweeps_stale_tmp_files_in_day_dirs() -> None:
    """W3: un tmp*.parquet huérfano (crash entre mkstemp y os.replace) dentro
    de un day-dir debe barrerse cuando su mtime es viejo — si no, nunca se
    cuenta ni se borra y bloquea el rmdir del día para siempre. Un tmp fresco
    (write en vuelo) NUNCA se toca."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        day_dir = os.path.join(rec._diff_dir, "2026-01-01")
        os.makedirs(day_dir, exist_ok=True)
        os.makedirs(rec._checkpoint_dir, exist_ok=True)
        stale_tmp = os.path.join(day_dir, "tmpdead.parquet")
        fresh_tmp = os.path.join(day_dir, "tmplive.parquet")
        _write_bytes(stale_tmp, 4096)
        _write_bytes(fresh_tmp, 4096)
        two_days_ago = time.time() - 2 * 86400
        os.utime(stale_tmp, (two_days_ago, two_days_ago))

        result = rec.enforce_size_cap_gb(max_gb=90.0)  # under budget — sweep still runs

        assert result["stale_tmp_removed"] == 1
        assert not os.path.exists(stale_tmp), "el tmp huérfano viejo debe barrerse"
        assert os.path.exists(fresh_tmp), "un tmp fresco (write en vuelo) nunca se toca"


def test_enforce_size_cap_sweeps_stale_tmp_files_in_root() -> None:
    """H7: un tmp*.parquet huérfano en la RAÍZ de diff/ o checkpoint/ (residuo
    del layout pre-shard) debe barrerse igual que uno dentro de un day-dir —
    antes el scan solo miraba DENTRO de los day-dirs (`os.listdir(fpath)` con
    `fpath` = day-dir) y un tmp suelto en la raíz nunca se tocaba, sin importar
    su antigüedad. Un tmp fresco en la raíz (write en vuelo) nunca se toca, y
    un tmp viejo dentro de un day-dir sigue barriéndose (no regression)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        os.makedirs(rec._diff_dir, exist_ok=True)
        os.makedirs(rec._checkpoint_dir, exist_ok=True)
        day_dir = os.path.join(rec._diff_dir, "2026-01-01")
        os.makedirs(day_dir, exist_ok=True)

        stale_root_tmp = os.path.join(rec._diff_dir, "tmp109ssw5k.parquet")
        fresh_root_tmp = os.path.join(rec._checkpoint_dir, "tmpfreshroot.parquet")
        stale_day_tmp = os.path.join(day_dir, "tmpdeadinside.parquet")
        _write_bytes(stale_root_tmp, 0)  # el orfano real encontrado era 0 bytes
        _write_bytes(fresh_root_tmp, 4096)
        _write_bytes(stale_day_tmp, 4096)

        two_days_ago = time.time() - 2 * 86400
        os.utime(stale_root_tmp, (two_days_ago, two_days_ago))
        os.utime(stale_day_tmp, (two_days_ago, two_days_ago))

        result = rec.enforce_size_cap_gb(max_gb=90.0)  # under budget — sweep still runs

        assert result["stale_tmp_removed"] == 2  # root + day-dir
        assert not os.path.exists(stale_root_tmp), "el tmp huérfano de la raíz debe barrerse"
        assert os.path.exists(fresh_root_tmp), "un tmp fresco en la raíz nunca se toca"
        assert not os.path.exists(stale_day_tmp), "el sweep dentro de day-dirs sigue funcionando"


def test_enforce_size_cap_purged_day_dir_removed_after_stale_tmp_sweep() -> None:
    """W3: tras el sweep, un day-dir purgado que solo retenía un tmp huérfano
    viejo debe poder eliminarse (antes persistía para siempre)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        one_mb = 1024 * 1024
        os.makedirs(rec._checkpoint_dir, exist_ok=True)
        for d in ["2026-01-01", "2026-01-02", "2026-01-03"]:
            day_dir = os.path.join(rec._diff_dir, d)
            os.makedirs(day_dir, exist_ok=True)
            _write_bytes(os.path.join(day_dir, f"0000000000001-0000000000002.{d[-2:]}.parquet"), one_mb)
        stale_tmp = os.path.join(rec._diff_dir, "2026-01-01", "tmpdead.parquet")
        _write_bytes(stale_tmp, 4096)
        two_days_ago = time.time() - 2 * 86400
        os.utime(stale_tmp, (two_days_ago, two_days_ago))

        result = rec.enforce_size_cap_gb(max_gb=1 / 1024, min_keep_days=2)

        assert result["deleted_days"] == ["2026-01-01"]
        assert not os.path.isdir(os.path.join(rec._diff_dir, "2026-01-01")), (
            "el day-dir purgado no debe quedar retenido por un tmp huérfano viejo"
        )


def test_maybe_enforce_size_cap_skipped_is_not_treated_as_completed(monkeypatch) -> None:
    """W4: {'skipped': 'already_running'} NO es un run completado — no debe
    avanzar el throttle horario ni pisar el último resultado real; el estado
    skipped se surfacea en last_size_cap_error."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt", max_gb=90.0)
        prior_result = {"enabled": True, "deleted_files": 3}
        rec._last_size_cap_result = prior_result
        monkeypatch.setattr(
            rec, "enforce_size_cap_gb",
            lambda: {"enabled": True, "max_gb": 90.0, "skipped": "already_running"},
        )

        asyncio.run(rec._maybe_enforce_size_cap())

        assert rec._last_size_cap_check_s == 0.0, (
            "un skip no debe posponer el enforcement real una hora"
        )
        assert rec._last_size_cap_result == prior_result, (
            "el último resultado REAL no debe pisarse con un skip"
        )
        assert rec._last_size_cap_error is not None
        assert "already_running" in rec._last_size_cap_error


def test_enforce_size_cap_partial_delete_goes_to_failed_days(monkeypatch) -> None:
    """A locked/undeletable file lands the day in failed_days, NOT deleted_days —
    never a false 'purged' claim (R1-002/JD-004)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        os.makedirs(rec._diff_dir, exist_ok=True)
        os.makedirs(rec._checkpoint_dir, exist_ok=True)
        one_mb = 1024 * 1024
        for d in ["2026-01-01", "2026-01-02", "2026-01-03"]:
            _write_bytes(os.path.join(rec._diff_dir, f"{d}.parquet"), one_mb)
            _write_bytes(os.path.join(rec._checkpoint_dir, f"{d}.parquet"), one_mb)
        locked = os.path.join(rec._checkpoint_dir, "2026-01-01.parquet")
        real_remove = os.remove

        def fake_remove(path):
            if path == locked:
                raise PermissionError("archivo bloqueado")
            real_remove(path)

        monkeypatch.setattr(os, "remove", fake_remove)
        result = rec.enforce_size_cap_gb(max_gb=1 / 1024, min_keep_days=2)

        assert result["failed_days"] == ["2026-01-01"]
        assert "2026-01-01" not in result["deleted_days"]
        assert os.path.exists(locked)  # still on disk


def test_enforce_size_cap_skips_when_lock_held() -> None:
    """A concurrent run (lock held) returns skipped instead of purging from a
    stale snapshot (JD-003 concurrency guard)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        os.makedirs(rec._diff_dir, exist_ok=True)
        _write_bytes(os.path.join(rec._diff_dir, "2026-01-01.parquet"), 4096)
        assert rec._size_cap_lock.acquire(blocking=False)
        try:
            result = rec.enforce_size_cap_gb(max_gb=1 / 1024 / 1024)
            assert result.get("skipped") == "already_running"
        finally:
            rec._size_cap_lock.release()


def test_enforce_size_cap_disabled_on_nan_and_inf() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        assert rec.enforce_size_cap_gb(max_gb=float("nan"))["enabled"] is False
        assert rec.enforce_size_cap_gb(max_gb=float("inf"))["enabled"] is False


def test_maybe_enforce_size_cap_throttles_and_records(monkeypatch) -> None:
    """_maybe_enforce_size_cap runs once, advances the throttle, and is a no-op on
    the next call within the interval; the result is recorded for get_status."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt", max_gb=90.0)
        calls = {"n": 0}
        monkeypatch.setattr(rec, "enforce_size_cap_gb",
                            lambda: calls.__setitem__("n", calls["n"] + 1) or {"enabled": True})

        async def run():
            await rec._maybe_enforce_size_cap()   # throttle=0 → runs
            await rec._maybe_enforce_size_cap()   # within interval → skipped

        asyncio.run(run())
        assert calls["n"] == 1
        assert rec._last_size_cap_result == {"enabled": True}
        assert rec._last_size_cap_error is None


def test_maybe_enforce_size_cap_failure_records_error_and_survives(monkeypatch) -> None:
    """A failing enforce must not kill the timer: the exception is caught, the
    error is recorded in status, and the throttle is NOT advanced (retry next tick)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt", max_gb=90.0)

        def boom():
            raise OSError("disk gone")

        monkeypatch.setattr(rec, "enforce_size_cap_gb", boom)
        asyncio.run(rec._maybe_enforce_size_cap())

        assert rec._last_size_cap_error is not None and "disk gone" in rec._last_size_cap_error
        assert rec._last_size_cap_check_s == 0.0  # not advanced → retries next tick


def test_enforce_size_cap_reports_disk_total_in_status() -> None:
    """Even when under budget (no purge), the measured on-disk total is recorded
    and surfaced in get_status (disk_total_gb) for operator visibility."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        os.makedirs(rec._diff_dir, exist_ok=True)
        _write_bytes(os.path.join(rec._diff_dir, "2026-01-01.parquet"), 2 * 1024 * 1024)

        result = rec.enforce_size_cap_gb(max_gb=90.0)  # under budget → no deletion
        assert result["deleted_files"] == 0
        expected_gb = round(2 * 1024 * 1024 / (1024 ** 3), 3)
        assert rec._last_total_gb == expected_gb
        status = rec.get_status()
        assert status["disk_total_gb"] == expected_gb
        assert status["config"]["max_gb"] == 90.0


# ── 6. Integration — book reconstruction fidelity vs DOMProcessor ──────

def test_book_reconstruction_from_checkpoint_plus_diffs_matches_dom_processor() -> None:
    """Reconstruye el book aplicando checkpoint + diffs grabados, y compara
    contra el estado real de un DOMProcessor independiente que procesó la
    MISMA secuencia — verdad independiente, no comparación snapshot-vs-
    snapshot del mismo code path."""
    dom = DOMProcessor()
    dom.initialize_book(
        bids=[[50000.0, 1.0], [49990.0, 2.0], [49980.0, 3.0]],
        asks=[[50010.0, 1.0], [50020.0, 2.0]],
    )

    diffs = [
        _diff_msg(1000, 1, None, bids=[[50000.0, 1.5]], asks=[[50010.0, 0.5]]),
        _diff_msg(1100, 2, 1, bids=[[49990.0, 0.0]], asks=[]),  # elimina nivel
        _diff_msg(1200, 3, 2, bids=[[49970.0, 4.0]], asks=[[50030.0, 1.2]]),  # nivel nuevo
    ]

    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        os.makedirs(rec._diff_dir, exist_ok=True)
        os.makedirs(rec._checkpoint_dir, exist_ok=True)
        rec._running = True

        # Checkpoint inicial ANTES de aplicar diffs (estado seed del book).
        # B4: producción entrega la forma CRUDA (copy_book_raw) al recorder.
        initial_snapshot = dom.copy_book_raw()
        ckpt_row = rec._checkpoint_row(initial_snapshot, event_ts_ms=999)
        recorded_diff_rows = []

        for d in diffs:
            applied = dom.apply_depth_update(d)
            assert applied is True
            recorded_diff_rows.append(rec._diff_row(d))

        rec._write_parquet(recorded_diff_rows, [ckpt_row])

        # Reconstrucción independiente: partir del checkpoint grabado y
        # reaplicar los diffs grabados, SIN reusar el DOMProcessor original.
        diff_df = _read_day_rows(rec._diff_dir, "1970-01-01")
        ckpt_df = _read_day_rows(rec._checkpoint_dir, "1970-01-01")

        recon_bids = {
            p: q for p, q in zip(ckpt_df.iloc[0]["bid_prices"], ckpt_df.iloc[0]["bid_qtys"])
        }
        recon_asks = {
            p: q for p, q in zip(ckpt_df.iloc[0]["ask_prices"], ckpt_df.iloc[0]["ask_qtys"])
        }
        for _, row in diff_df.sort_values("timestamp").iterrows():
            for p, q in zip(row["bid_prices"], row["bid_qtys"]):
                if q == 0:
                    recon_bids.pop(p, None)
                else:
                    recon_bids[p] = q
            for p, q in zip(row["ask_prices"], row["ask_qtys"]):
                if q == 0:
                    recon_asks.pop(p, None)
                else:
                    recon_asks[p] = q

        truth = dom.get_book_snapshot()
        truth_bids = {p: q for p, q in truth["bids"]}
        truth_asks = {p: q for p, q in truth["asks"]}

        assert recon_bids == truth_bids
        assert recon_asks == truth_asks


# ── 8. Post-stop inert (regression guard for the main.py tap gate) ─────

def test_is_running_false_after_stop_and_on_depth_stays_noop() -> None:
    """Regresión: after stop(), `is_running` must gate the main.py tap so
    checkpoint_due()/get_book_snapshot() stop running on every tick. Also
    verifies on_depth() remains a no-op post-stop (buffer stays empty)."""
    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")

            assert rec.is_running is False  # never started

            ok = await rec.start()
            assert ok is True
            assert rec.is_running is True

            await rec.stop()
            assert rec.is_running is False

            # El guard real en backend/main.py es:
            #   if self.depth_l2_raw_recorder and self.depth_l2_raw_recorder.is_running:
            # Con is_running=False, ese guard debe ser falso — el tap queda inerte.
            assert not (rec is not None and rec.is_running)

            rec.on_depth(_diff_msg(5_000, 1, 0, bids=[[50000.0, 1.0]]))
            assert len(rec._diff_buffer) == 0
            assert len(rec._checkpoint_buffer) == 0

    asyncio.run(run())


# ── 9. Periodic flush safety net ────────────────────────────────────────

def test_periodic_flush_persists_buffer_below_buffer_size_threshold() -> None:
    """El flush periódico debe persistir filas bufferizadas aunque el buffer
    esté muy por debajo de `buffer_size` — red de seguridad ante stalls del
    stream (portado de DepthHFRecorder.PERIODIC_FLUSH_INTERVAL_S)."""
    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt", buffer_size=1_000_000)
            os.makedirs(rec._diff_dir, exist_ok=True)
            os.makedirs(rec._checkpoint_dir, exist_ok=True)
            rec._running = True

            # Forzar que el próximo on_depth dispare el flush periódico
            # (housekeeping wall-clock, igual que DepthHFRecorder).
            rec._last_periodic_flush_s = 0

            diff = _diff_msg(1768478400000, 1, 0, bids=[[50000.0, 1.0]])
            rec.on_depth(diff, None)

            assert len(rec._diff_buffer) == 1  # aún no limpiado (buffer_size gigante)
            assert rec._periodic_flush_task is not None

            await rec._periodic_flush_task

            assert len(rec._diff_buffer) == 0  # flush periódico limpió el buffer
            assert len(_read_day_rows(rec._diff_dir, "2026-01-15")) == 1

    asyncio.run(run())


# ── 10. pu=0 preservation (falsy-zero coercion regression) ─────────────

def test_diff_row_preserves_legitimate_pu_zero() -> None:
    """pu=0 es un prev_final_update_id legítimo — no debe reescribirse a -1
    por coerción `or` sobre valores falsy."""
    diff = _diff_msg(1000, 5, 0)  # pu=0 explícito
    row = DepthL2RawRecorder._diff_row(diff)
    assert row["pu"] == 0

    diff_missing = {
        "timestamp": 1000, "first_update_id": 4, "final_update_id": 5,
        "bids": [], "asks": [],
    }  # sin prev_final_update_id -> debe caer a -1
    row_missing = DepthL2RawRecorder._diff_row(diff_missing)
    assert row_missing["pu"] == -1


# ── 7. Regression guard — no interference with DepthHFRecorder ─────────

def test_no_interference_with_depth_hf_recorder_locks_and_dirs() -> None:
    """DepthL2RawRecorder y DepthHFRecorder usan dirs/locks completamente
    separados — pueden correr concurrentemente sin pisarse."""
    from backend.recorder.depth_hf_recorder import DepthHFRecorder

    with tempfile.TemporaryDirectory() as tmpdir:
        l2 = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        hf = DepthHFRecorder(data_dir=tmpdir, symbol="btcusdt")

        assert l2._base_dir != hf._depth_dir
        assert l2._writer_marker_path != hf._writer_marker_path


# ── 9. Env-configurable retention/checkpoint/level_cap (VPS tuning) ────

def test_env_config_absent_returns_empty_dict(monkeypatch) -> None:
    """Sin env vars seteadas, el helper no override-ea nada — se preservan
    los defaults de DepthL2RawRecorder (retention_days=7, checkpoint=1.0,
    level_cap=0)."""
    from backend.api.routes import _depth_l2_raw_recorder_config_from_env

    monkeypatch.delenv("DEPTH_L2_RAW_RETENTION_DAYS", raising=False)
    monkeypatch.delenv("DEPTH_L2_RAW_CHECKPOINT_INTERVAL_S", raising=False)
    monkeypatch.delenv("DEPTH_L2_RAW_LEVEL_CAP", raising=False)
    monkeypatch.delenv("DEPTH_L2_RAW_MAX_GB", raising=False)

    assert _depth_l2_raw_recorder_config_from_env() == {}


def test_env_config_retention_days_honored(monkeypatch) -> None:
    """DEPTH_L2_RAW_RETENTION_DAYS=30 → recorder instanciado con
    retention_days=30 (tuning de VPS sin tocar código)."""
    from backend.api.routes import _depth_l2_raw_recorder_config_from_env

    monkeypatch.setenv("DEPTH_L2_RAW_RETENTION_DAYS", "30")
    monkeypatch.delenv("DEPTH_L2_RAW_CHECKPOINT_INTERVAL_S", raising=False)
    monkeypatch.delenv("DEPTH_L2_RAW_LEVEL_CAP", raising=False)

    config = _depth_l2_raw_recorder_config_from_env()
    assert config == {"retention_days": 30}

    rec = DepthL2RawRecorder(data_dir="data", symbol="btcusdt", **config)
    assert rec._retention_days == 30
    # Defaults preservados para lo que no vino de env
    assert rec._checkpoint_interval_s == 5.0
    assert rec._level_cap == 0


def test_env_config_all_three_honored(monkeypatch) -> None:
    """Las 3 env vars combinadas se propagan al constructor del recorder."""
    from backend.api.routes import _depth_l2_raw_recorder_config_from_env

    monkeypatch.setenv("DEPTH_L2_RAW_RETENTION_DAYS", "90")
    monkeypatch.setenv("DEPTH_L2_RAW_CHECKPOINT_INTERVAL_S", "2.5")
    monkeypatch.setenv("DEPTH_L2_RAW_LEVEL_CAP", "50")
    monkeypatch.delenv("DEPTH_L2_RAW_MAX_GB", raising=False)

    config = _depth_l2_raw_recorder_config_from_env()
    assert config == {
        "retention_days": 90,
        "checkpoint_interval_s": 2.5,
        "level_cap": 50,
    }

    rec = DepthL2RawRecorder(data_dir="data", symbol="btcusdt", **config)
    assert rec._retention_days == 90
    assert rec._checkpoint_interval_s == 2.5
    assert rec._level_cap == 50


def test_env_config_max_gb_honored(monkeypatch) -> None:
    """DEPTH_L2_RAW_MAX_GB=120 → recorder con max_gb=120; 0 desactiva la purga."""
    from backend.api.routes import _depth_l2_raw_recorder_config_from_env

    for var in ("DEPTH_L2_RAW_RETENTION_DAYS", "DEPTH_L2_RAW_CHECKPOINT_INTERVAL_S",
                "DEPTH_L2_RAW_LEVEL_CAP"):
        monkeypatch.delenv(var, raising=False)

    monkeypatch.setenv("DEPTH_L2_RAW_MAX_GB", "120")
    assert _depth_l2_raw_recorder_config_from_env() == {"max_gb": 120.0}
    rec = DepthL2RawRecorder(data_dir="data", symbol="btcusdt", max_gb=120.0)
    assert rec._max_gb == 120.0

    monkeypatch.setenv("DEPTH_L2_RAW_MAX_GB", "0")   # explicit disable
    assert _depth_l2_raw_recorder_config_from_env() == {"max_gb": 0.0}

    monkeypatch.setenv("DEPTH_L2_RAW_MAX_GB", "-5")  # invalid → falls back to default
    assert _depth_l2_raw_recorder_config_from_env() == {}


def test_env_config_invalid_value_falls_back_to_default(monkeypatch, caplog) -> None:
    """Un valor no parseable no crashea — se omite del dict override (default
    del constructor queda vigente) y se loguea un warning."""
    from backend.api.routes import _depth_l2_raw_recorder_config_from_env

    monkeypatch.setenv("DEPTH_L2_RAW_RETENTION_DAYS", "not-a-number")
    monkeypatch.delenv("DEPTH_L2_RAW_CHECKPOINT_INTERVAL_S", raising=False)
    monkeypatch.delenv("DEPTH_L2_RAW_LEVEL_CAP", raising=False)

    config = _depth_l2_raw_recorder_config_from_env()
    assert "retention_days" not in config

    rec = DepthL2RawRecorder(data_dir="data", symbol="btcusdt", **config)
    assert rec._retention_days == 7  # default preservado


def test_env_config_negative_retention_days_falls_back_to_default(monkeypatch) -> None:
    """A negative retention pushes delete_before()'s cutoff into the future,
    which would delete ALL dated files on a later manual /clean call — a
    typo on the VPS must not be able to destroy data. Must warn + fall back."""
    from backend.api.routes import _depth_l2_raw_recorder_config_from_env

    monkeypatch.setenv("DEPTH_L2_RAW_RETENTION_DAYS", "-5")
    monkeypatch.delenv("DEPTH_L2_RAW_CHECKPOINT_INTERVAL_S", raising=False)
    monkeypatch.delenv("DEPTH_L2_RAW_LEVEL_CAP", raising=False)

    config = _depth_l2_raw_recorder_config_from_env()
    assert "retention_days" not in config

    rec = DepthL2RawRecorder(data_dir="data", symbol="btcusdt", **config)
    assert rec._retention_days == 7  # default preservado


def test_env_config_zero_retention_days_falls_back_to_default(monkeypatch) -> None:
    """retention_days=0 is also out of bounds (must be > 0, not >= 0)."""
    from backend.api.routes import _depth_l2_raw_recorder_config_from_env

    monkeypatch.setenv("DEPTH_L2_RAW_RETENTION_DAYS", "0")
    monkeypatch.delenv("DEPTH_L2_RAW_CHECKPOINT_INTERVAL_S", raising=False)
    monkeypatch.delenv("DEPTH_L2_RAW_LEVEL_CAP", raising=False)

    config = _depth_l2_raw_recorder_config_from_env()
    assert "retention_days" not in config


def test_env_config_zero_checkpoint_interval_falls_back_to_default(monkeypatch) -> None:
    """checkpoint_interval_s must be > 0 — zero/negative breaks checkpoint cadence."""
    from backend.api.routes import _depth_l2_raw_recorder_config_from_env

    monkeypatch.delenv("DEPTH_L2_RAW_RETENTION_DAYS", raising=False)
    monkeypatch.setenv("DEPTH_L2_RAW_CHECKPOINT_INTERVAL_S", "0")
    monkeypatch.delenv("DEPTH_L2_RAW_LEVEL_CAP", raising=False)

    config = _depth_l2_raw_recorder_config_from_env()
    assert "checkpoint_interval_s" not in config

    rec = DepthL2RawRecorder(data_dir="data", symbol="btcusdt", **config)
    assert rec._checkpoint_interval_s == 5.0  # default preservado


def test_env_config_negative_checkpoint_interval_falls_back_to_default(monkeypatch) -> None:
    from backend.api.routes import _depth_l2_raw_recorder_config_from_env

    monkeypatch.delenv("DEPTH_L2_RAW_RETENTION_DAYS", raising=False)
    monkeypatch.setenv("DEPTH_L2_RAW_CHECKPOINT_INTERVAL_S", "-1.5")
    monkeypatch.delenv("DEPTH_L2_RAW_LEVEL_CAP", raising=False)

    config = _depth_l2_raw_recorder_config_from_env()
    assert "checkpoint_interval_s" not in config


def test_env_config_negative_level_cap_falls_back_to_default(monkeypatch) -> None:
    """level_cap must be >= 0 (0 = uncapped) — negative has no valid meaning."""
    from backend.api.routes import _depth_l2_raw_recorder_config_from_env

    monkeypatch.delenv("DEPTH_L2_RAW_RETENTION_DAYS", raising=False)
    monkeypatch.delenv("DEPTH_L2_RAW_CHECKPOINT_INTERVAL_S", raising=False)
    monkeypatch.setenv("DEPTH_L2_RAW_LEVEL_CAP", "-10")

    config = _depth_l2_raw_recorder_config_from_env()
    assert "level_cap" not in config

    rec = DepthL2RawRecorder(data_dir="data", symbol="btcusdt", **config)
    assert rec._level_cap == 0  # default preservado


def test_env_config_zero_level_cap_is_valid(monkeypatch) -> None:
    """level_cap=0 is the documented 'uncapped' default — must NOT be rejected
    (bound is >= 0, not > 0)."""
    from backend.api.routes import _depth_l2_raw_recorder_config_from_env

    monkeypatch.delenv("DEPTH_L2_RAW_RETENTION_DAYS", raising=False)
    monkeypatch.delenv("DEPTH_L2_RAW_CHECKPOINT_INTERVAL_S", raising=False)
    monkeypatch.setenv("DEPTH_L2_RAW_LEVEL_CAP", "0")

    config = _depth_l2_raw_recorder_config_from_env()
    assert config == {"level_cap": 0}


# ── PR3 hardening — C1 dedup lossy, C2 writer-marker leak on stop failure ──

def test_write_parquet_retains_both_diffs_sharing_timestamp_but_distinct_sequence(
) -> None:
    """C1 regression: dos diffs @depth@100ms distintos pueden compartir el
    mismo timestamp en ms pero difieren en U/u/pu (secuencia real de
    Binance) — dedup por solo 'timestamp' los colapsaba en uno, rompiendo la
    reconstrucción del book. Ambos deben sobrevivir un ciclo write→read."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        os.makedirs(rec._diff_dir, exist_ok=True)
        os.makedirs(rec._checkpoint_dir, exist_ok=True)

        ts = 1768478400000  # 2026-01-15T12:00:00Z
        rows = [
            {
                "timestamp": ts, "U": 100, "u": 101, "pu": 99,
                "bid_prices": [50000.0], "bid_qtys": [1.0],
                "ask_prices": [], "ask_qtys": [],
            },
            {
                "timestamp": ts, "U": 102, "u": 103, "pu": 101,
                "bid_prices": [50001.0], "bid_qtys": [2.0],
                "ask_prices": [], "ask_qtys": [],
            },
        ]
        rec._write_parquet(rows, [])

        df = _read_day_rows(rec._diff_dir, "2026-01-15")

        assert len(df) == 2, "ambos diffs (mismo timestamp, distinto u) deben sobrevivir"
        assert set(df["u"]) == {101, 103}

        # Re-persisting the SAME exact row (requeue-after-failure scenario)
        # lands in a new shard, but the READER-visible view stays deduped on
        # the full (timestamp, U, u, pu) identity.
        rec._write_parquet([rows[0]], [])
        df2 = _read_day_rows(rec._diff_dir, "2026-01-15")
        assert len(df2) == 2, "an already-persisted identical row must stay reader-invisible"


def test_stop_releases_writer_marker_on_flush_failure() -> None:
    """C2 regression: si el flush final de stop() falla, el writer marker
    debe liberarse igual (antes quedaba huérfano — lock manual a mano,
    buffer sucio perdido al reiniciar). La falla sigue reportada."""
    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
            ok = await rec.start()
            assert ok is True
            assert os.path.exists(rec._writer_marker_path)

            rec._diff_buffer.append({
                "timestamp": 1, "U": 1, "u": 1, "pu": 0,
                "bid_prices": [], "bid_qtys": [], "ask_prices": [], "ask_qtys": [],
            })

            async def _failing_write(*_a, **_k):
                raise RuntimeError("disk full")

            rec._run_write_parquet_in_executor = _failing_write

            result = await rec.stop()

            assert result["status"] == "stop_failed"
            assert result["dirty_buffer"] is True
            assert result["writer_lock_released"] is True
            assert not os.path.exists(rec._writer_marker_path), (
                "writer marker debe liberarse aunque el flush final falle"
            )

    asyncio.run(run())


# ── PR3 hardening — C4 unbounded buffers, C6 flush-timestamp premature ────

def test_buffer_hard_cap_drops_oldest_with_warning_when_persistence_stalls(
    monkeypatch, caplog,
) -> None:
    """C4 regression: si la persistencia se cuelga (executor atascado), el
    buffer NO debe crecer sin límite. Al llegar al hard cap descarta las
    filas más viejas (drop-oldest) y loguea un warning — nunca pierde datos
    en silencio."""
    rec = DepthL2RawRecorder(data_dir="unused", symbol="btcusdt", buffer_size=5)
    rec._running = True
    rec._last_periodic_flush_s = int(time.time())  # evita el flush periódico wall-clock

    def fake_create_task(coro, **_kwargs):
        coro.close()  # nunca se ejecuta -- simula persistencia colgada

        class _DoneTask:
            def done(self) -> bool:
                return True

        return _DoneTask()

    monkeypatch.setattr(asyncio, "create_task", fake_create_task)

    hard_cap = rec._buffer_hard_cap
    assert hard_cap == 20_000  # MIN_BUFFER_HARD_CAP floor (buffer_size(5)*10 < floor)

    caplog.set_level(logging.WARNING)
    for i in range(hard_cap + 10):
        diff = _diff_msg(1000 + i, 100 + i, 99 + i, bids=[[50000.0 + i, 1.0]])
        rec.on_depth(diff, None)

    assert len(rec._diff_buffer) == hard_cap, "el buffer nunca debe superar el hard cap"
    assert rec._dropped_diff_count == 10
    assert any("hard cap" in r.message for r in caplog.records)
    status = rec.get_status()
    assert status["dropped_diff_count"] == 10
    assert status["buffer_hard_cap"] == hard_cap


def test_periodic_flush_timestamp_not_advanced_when_schedule_fails(monkeypatch) -> None:
    """C6 regression: si create_task() falla al programar el flush periódico,
    el timestamp de referencia NO debe avanzar -- si avanzara, el próximo
    intento quedaría pospuesto en silencio hasta completar
    PERIODIC_FLUSH_INTERVAL_S (5 min) en vez de reintentar en el próximo tick."""
    rec = DepthL2RawRecorder(data_dir="unused", symbol="btcusdt", buffer_size=1_000_000)
    rec._running = True
    rec._last_periodic_flush_s = 0  # fuerza que el próximo tick sea elegible

    def failing_create_task(coro, **_kwargs):
        coro.close()
        raise RuntimeError("no running event loop")

    monkeypatch.setattr(asyncio, "create_task", failing_create_task)

    diff = _diff_msg(1_000_000_000, 1, 0, bids=[[50000.0, 1.0]])
    rec.on_depth(diff, None)

    assert rec._last_periodic_flush_s == 0, "timestamp no debe avanzar si el schedule falló"
    assert rec._periodic_flush_task is None


def test_status_surfaces_effective_config(tmp_path) -> None:
    """get_status() ya expone retention_days/checkpoint_interval_s/level_cap
    bajo 'config' — el operador puede verificar en el VPS qué está corriendo
    sin adivinar."""
    rec = DepthL2RawRecorder(
        data_dir=str(tmp_path), symbol="btcusdt",
        retention_days=45, checkpoint_interval_s=3.0, level_cap=20,
    )
    status = rec.get_status()
    assert status["config"]["retention_days"] == 45
    assert status["config"]["checkpoint_interval_s"] == 3.0
    assert status["config"]["level_cap"] == 20


# ── PR3 review R1/R2 — stale stop_failure on restart + loud L2 backpressure ─

def test_start_resets_stop_failure_after_failed_stop_then_restart() -> None:
    """R1 regression: un stop() fallido deja `_stop_failure` poblado. Si
    después se llama start() con éxito (in-process restart), get_status()
    NO debe seguir reportando `stop_failed: True` — era una señal de salud
    stale y contradictoria (running=True y stop_failed=True al mismo
    tiempo) en el mismo endpoint que este PR está endureciendo."""
    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
            ok = await rec.start()
            assert ok is True

            rec._diff_buffer.append({
                "timestamp": 1, "U": 1, "u": 1, "pu": 0,
                "bid_prices": [], "bid_qtys": [], "ask_prices": [], "ask_qtys": [],
            })

            async def _failing_write(*_a, **_k):
                raise RuntimeError("disk full")

            rec._run_write_parquet_in_executor = _failing_write

            result = await rec.stop()
            assert result["status"] == "stop_failed"

            status_after_failed_stop = rec.get_status()
            assert status_after_failed_stop["stop_failed"] is True

            rec._run_write_parquet_in_executor = DepthL2RawRecorder._run_write_parquet_in_executor.__get__(rec)
            restarted = await rec.start()
            assert restarted is True

            status_after_restart = rec.get_status()
            assert status_after_restart["running"] is True
            assert status_after_restart["stop_failed"] is False, (
                "stop_failed stale no debe sobrevivir a un restart exitoso"
            )
            assert status_after_restart["stop_failure_reason"] is None

    asyncio.run(run())


def test_buffer_hard_cap_first_breach_logs_at_error_level(monkeypatch, caplog) -> None:
    """R2: la primera vez que el hard cap se rompe debe loguearse en ERROR
    (no solo WARNING) — un executor atascado o disco lleno tiene que ser
    ruidoso, no solo un contador que nadie poll-ea. Los drops subsiguientes
    siguen en WARNING rate-limited."""
    rec = DepthL2RawRecorder(data_dir="unused", symbol="btcusdt", buffer_size=5)
    rec._running = True
    rec._last_periodic_flush_s = int(time.time())

    def fake_create_task(coro, **_kwargs):
        coro.close()

        class _DoneTask:
            def done(self) -> bool:
                return True

        return _DoneTask()

    monkeypatch.setattr(asyncio, "create_task", fake_create_task)

    hard_cap = rec._buffer_hard_cap

    caplog.set_level(logging.DEBUG)
    for i in range(hard_cap + 10):
        diff = _diff_msg(1000 + i, 100 + i, 99 + i, bids=[[50000.0 + i, 1.0]])
        rec.on_depth(diff, None)

    error_records = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(error_records) == 1, "el primer breach del hard cap debe loguear ERROR exactamente una vez"
    assert "hard cap" in error_records[0].message


def test_hard_cap_breach_alert_rearms_after_recovery(caplog) -> None:
    """R4-1: la alerta ERROR del hard cap debe re-armarse tras un flush que
    recupera el buffer (lo lleva por debajo del cap) -- un SEGUNDO incidente
    independiente de backpressure sostenida debe volver a loguear ERROR, no
    solo WARNING (que nadie poll-ea)."""

    async def run() -> None:
        rec = DepthL2RawRecorder(data_dir="unused", symbol="btcusdt", buffer_size=3)
        rec._running = True
        rec._buffer_hard_cap = 3
        rec._diff_buffer = deque(maxlen=3)
        rec._checkpoint_buffer = deque(maxlen=3)

        async def noop_write(diff_rows, ckpt_rows) -> None:
            return None

        rec._run_write_parquet_in_executor = noop_write

        caplog.set_level(logging.DEBUG)

        # First breach: fill past the hard cap.
        for i in range(5):
            rec.on_depth(_diff_msg(1000 + i, i, i - 1))
        assert rec._hard_cap_breach_logged is True

        # Recovery: flush drains the buffer below the hard cap and must
        # re-arm the alert.
        await rec._flush_async()
        assert rec._hard_cap_breach_logged is False, (
            "un flush que recupera el buffer debe re-armar la alerta del hard cap"
        )

        # Second, independent breach after recovery.
        for i in range(5, 10):
            rec.on_depth(_diff_msg(1000 + i, i, i - 1))
        assert rec._hard_cap_breach_logged is True

        error_records = [r for r in caplog.records if r.levelno == logging.ERROR]
        assert len(error_records) == 2, (
            "cada incidente independiente de hard cap (tras recuperación) debe "
            f"loguear su propio ERROR -- encontrados: {len(error_records)}"
        )

    asyncio.run(run())


def test_start_resets_hard_cap_breach_logged_from_previous_session(monkeypatch) -> None:
    """R4-1: un restart in-process (`start()`) no debe arrastrar el flag
    `_hard_cap_breach_logged=True` de una sesión anterior -- si no se
    resetea, un breach en la sesión nueva solo loguearía WARNING."""

    async def run() -> None:
        rec = DepthL2RawRecorder(data_dir=tempfile.mkdtemp(), symbol="btcusdt", buffer_size=3)
        rec._hard_cap_breach_logged = True

        async def noop_flush_timer(*_a, **_k):
            return None

        monkeypatch.setattr(rec, "_periodic_flush_timer", noop_flush_timer)

        started = await rec.start()
        assert started is True
        assert rec._hard_cap_breach_logged is False

        await rec.stop()

    asyncio.run(run())


# ── PR2 (B1) — flush write→remove race vs. deque(maxlen) eviction ──────────

def test_flush_write_then_remove_does_not_lose_rows_appended_during_await() -> None:
    """B1 regression: `_flush_async` snapshots the buffer, awaits the async
    write, then removed rows BY COUNT (popleft(n_diff) times). Because the
    buffers are `deque(maxlen=hard_cap)`, concurrent `on_depth()` appends
    during the await can evict the very rows being written once the hard
    cap is hit -- the post-await popleft-by-count then removes rows from the
    CURRENT head, which are new, unwritten rows appended during the await,
    not the ones that were actually persisted. Every row appended (before OR
    during the flush) must end up either written to disk or still present in
    the live buffer afterward -- never silently dropped without a trace."""

    async def run() -> None:
        rec = DepthL2RawRecorder(data_dir="unused", symbol="btcusdt", buffer_size=3)
        rec._running = True
        # Force a tiny hard cap so a handful of concurrent appends can
        # actually hit maxlen and trigger the eviction race deterministically
        # (the constructor floors buffer_hard_cap at MIN_BUFFER_HARD_CAP=20_000).
        rec._buffer_hard_cap = 3
        rec._diff_buffer = deque(maxlen=3)
        rec._checkpoint_buffer = deque(maxlen=3)

        for i in range(3):
            rec.on_depth(_diff_msg(1000 + i, i, i - 1))

        written_batches: list[list[dict]] = []

        async def racing_write(diff_rows, ckpt_rows) -> None:
            written_batches.append(list(diff_rows))
            # Simulate concurrent on_depth() appends landing WHILE the real
            # executor write is in flight (in production this await yields
            # to the event loop, where the WS handler keeps calling
            # on_depth() on the same buffer).
            for i in range(3, 6):
                rec.on_depth(_diff_msg(1000 + i, i, i - 1))

        rec._run_write_parquet_in_executor = racing_write

        await rec._flush_async()

        written_u = {row["u"] for row in written_batches[0]}
        remaining_u = {row["u"] for row in rec._diff_buffer}
        accounted_for = written_u | remaining_u

        # Rows appended DURING the await (u=3,4,5) were never part of the
        # pre-await write snapshot -- they must survive in the live buffer.
        # If they vanish (neither written nor still buffered), they were
        # silently lost by the popleft-by-count race.
        assert {3, 4, 5}.issubset(accounted_for), (
            f"rows appended during flush await were silently lost -- "
            f"written={written_u} remaining={remaining_u}"
        )

    asyncio.run(run())


# -- PR4, C3: same-ms diffs must land in (timestamp, U, u, pu) sequence order --

def test_write_parquet_sorts_same_ms_diffs_by_sequence_not_arrival_order() -> None:
    """C3 regression: within a same-ms burst (several @depth@100ms diffs
    sharing one wall-clock millisecond), the on-disk order must reflect
    Binance's real U/u/pu sequence, not the arrival/write order. Sorting by
    `timestamp` alone (the old behavior) leaves same-ms rows in whatever
    order they were appended -- reconstruction (P1.3) needs the real sequence.
    Ordering diffs by (timestamp, U, u, pu) is stable and reconstruction-correct."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        os.makedirs(rec._diff_dir, exist_ok=True)
        os.makedirs(rec._checkpoint_dir, exist_ok=True)

        ts = 1768478400000  # 2026-01-15T12:00:00Z -- all three diffs share this ms
        # Deliberately shuffled -- NOT in U-ascending (real sequence) order.
        rows = [
            {
                "timestamp": ts, "U": 300, "u": 301, "pu": 299,
                "bid_prices": [], "bid_qtys": [], "ask_prices": [], "ask_qtys": [],
            },
            {
                "timestamp": ts, "U": 100, "u": 101, "pu": 99,
                "bid_prices": [], "bid_qtys": [], "ask_prices": [], "ask_qtys": [],
            },
            {
                "timestamp": ts, "U": 200, "u": 201, "pu": 101,
                "bid_prices": [], "bid_qtys": [], "ask_prices": [], "ask_qtys": [],
            },
        ]
        rec._write_parquet(rows, [])

        # A single flush = a single shard; assert the on-disk shard order
        # directly (write-side C3 contract, independent of reader dedup).
        shards = _day_shards(rec._diff_dir, "2026-01-15")
        assert len(shards) == 1
        df = DepthL2RawRecorder._read_parquet_normalized(
            os.path.join(rec._diff_dir, "2026-01-15", shards[0])
        )

        assert list(df["U"]) == [100, 200, 300], (
            f"same-ms diffs must land in sequence (U-ascending) order, got: {list(df['U'])}"
        )
        assert list(df["u"]) == [101, 201, 301]
        assert list(df["pu"]) == [99, 101, 299]


def test_write_parquet_sorts_checkpoints_by_timestamp_when_no_sequence_cols() -> None:
    """checkpoint/ has no U/u/pu columns -- sort falls back to timestamp
    only (semantically correct there, unchanged behavior)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        os.makedirs(rec._diff_dir, exist_ok=True)
        os.makedirs(rec._checkpoint_dir, exist_ok=True)

        rows = [
            {
                "timestamp": 1768478400300,
                "bid_prices": [], "bid_qtys": [], "ask_prices": [], "ask_qtys": [],
            },
            {
                "timestamp": 1768478400100,
                "bid_prices": [], "bid_qtys": [], "ask_prices": [], "ask_qtys": [],
            },
            {
                "timestamp": 1768478400200,
                "bid_prices": [], "bid_qtys": [], "ask_prices": [], "ask_qtys": [],
            },
        ]
        rec._write_parquet([], rows)

        shards = _day_shards(rec._checkpoint_dir, "2026-01-15")
        assert len(shards) == 1
        df = DepthL2RawRecorder._read_parquet_normalized(
            os.path.join(rec._checkpoint_dir, "2026-01-15", shards[0])
        )

        assert list(df["timestamp"]) == [1768478400100, 1768478400200, 1768478400300]


# ── JD Round 3 (PR-A) — G1 sort off hot path, G2 requeue/tap observability, ──
# ── G5 timer-driven periodic flush, G6 checkpoint last_u ────────────────────

def test_requeue_after_failed_write_counts_and_logs_truncated_rows(caplog) -> None:
    """G2 regression: `_requeue_after_failed_write()` re-encola filas
    swapeadas al frente del buffer live. Si esa reconcatenación excede el
    hard cap, el `deque(maxlen=...)` trunca las filas más viejas del frente
    en silencio -- antes eso NO incrementaba dropped_diff_count/
    dropped_checkpoint_count ni logueaba, a diferencia de `_append_bounded`.
    Debe contar y loguear igual que el hot path."""
    rec = DepthL2RawRecorder(data_dir="unused", symbol="btcusdt", buffer_size=5)
    rec._buffer_hard_cap = 5
    rec._diff_buffer = deque(maxlen=5)
    rec._checkpoint_buffer = deque(maxlen=5)

    # Live buffer already has 3 rows accumulated while the write was in
    # flight; requeuing 4 more (the failed write's snapshot) overflows the
    # hard cap (5) by 2.
    for i in range(3):
        rec._diff_buffer.append({
            "timestamp": i, "U": i, "u": i, "pu": i - 1,
            "bid_prices": [], "bid_qtys": [], "ask_prices": [], "ask_qtys": [],
        })

    failed_rows = [
        {
            "timestamp": 100 + i, "U": 100 + i, "u": 100 + i, "pu": 99 + i,
            "bid_prices": [], "bid_qtys": [], "ask_prices": [], "ask_qtys": [],
        }
        for i in range(4)
    ]

    caplog.set_level(logging.WARNING)
    rec._requeue_after_failed_write(failed_rows, [])

    assert len(rec._diff_buffer) == 5, "el buffer requeued nunca debe superar el hard cap"
    assert rec._dropped_diff_count == 2, "las 2 filas truncadas por el overflow deben contarse"
    assert any("requeue" in r.message.lower() for r in caplog.records), (
        "el overflow del requeue debe loguearse, no perderse en silencio"
    )
    status = rec.get_status()
    assert status["dropped_diff_count"] == 2


def test_requeue_after_failed_write_no_overflow_does_not_count_or_log(caplog) -> None:
    """No-overflow requeue (combined rows fit under the hard cap) must NOT
    touch the drop counters -- only actual truncation counts as a drop."""
    rec = DepthL2RawRecorder(data_dir="unused", symbol="btcusdt", buffer_size=10)
    rec._buffer_hard_cap = 10
    rec._diff_buffer = deque(maxlen=10)
    rec._checkpoint_buffer = deque(maxlen=10)

    caplog.set_level(logging.WARNING)
    rec._requeue_after_failed_write([{
        "timestamp": 1, "U": 1, "u": 1, "pu": 0,
        "bid_prices": [], "bid_qtys": [], "ask_prices": [], "ask_qtys": [],
    }], [])

    assert len(rec._diff_buffer) == 1
    assert rec._dropped_diff_count == 0
    assert not any("requeue" in r.message.lower() for r in caplog.records)


def test_record_tap_error_surfaces_in_status() -> None:
    """G2 (C1 tap) regression: N consecutive isolated tap exceptions
    (backend/main.py's except around checkpoint_due/get_book_snapshot/
    on_depth) must surface in get_status() -- before, only a rate-limited
    log line existed and get_status() looked healthy (running=True,
    dropped=0) even with a permanently-broken tap."""
    rec = DepthL2RawRecorder(data_dir="unused", symbol="btcusdt")
    rec._running = True

    status_before = rec.get_status()
    assert status_before["tap_error_count"] == 0
    assert status_before["last_tap_error"] is None

    for _ in range(3):
        rec.record_tap_error(RuntimeError("boom"))

    status = rec.get_status()
    assert status["tap_error_count"] == 3
    assert status["last_tap_error"] == "boom"


def test_checkpoint_last_u_matches_triggering_diffs_final_update_id() -> None:
    """G6 regression: the checkpoint schema now carries `last_u` -- the
    final_update_id (u) of the last-applied diff before the snapshot was
    captured. Without it, reconstruction can't disambiguate same-ms diffs
    already folded into a checkpoint from ones still pending. on_depth()
    must thread the triggering diff's `u` through to the materialized
    checkpoint row (materialized off the hot path, via flush)."""
    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
            os.makedirs(rec._diff_dir, exist_ok=True)
            os.makedirs(rec._checkpoint_dir, exist_ok=True)
            rec._running = True

            diff = _diff_msg(1768478400000, 42, 41, bids=[[50000.0, 1.0]])
            snapshot = {"bids": [[50000.0, 1.0]], "asks": [], "timestamp": diff["timestamp"]}
            rec.on_depth(diff, snapshot)

            await rec._flush_async()

            df = _read_day_rows(rec._checkpoint_dir, "2026-01-15")
            assert "last_u" in list(df.columns)
            assert int(df.iloc[0]["last_u"]) == 42

    asyncio.run(run())


def test_checkpoint_row_default_last_u_is_negative_one_when_unspecified() -> None:
    """Callers (tests, legacy paths) that build a checkpoint row directly
    without an explicit last_u get -1 -- never a real Binance `u` (always
    >= 0), so it stays unambiguous as "no sequence info attached"."""
    rec = DepthL2RawRecorder(data_dir="unused", symbol="btcusdt")
    row = rec._checkpoint_row({"bids": [[1.0, 1.0]], "asks": []}, event_ts_ms=1)
    assert row["last_u"] == -1


def test_checkpoint_write_next_to_pre_migration_file_reads_back_with_last_u_sentinel() -> None:
    """G6 regression, sharded-layout version: a checkpoint Parquet written
    BEFORE `last_u` existed (no `last_u` column at all) now coexists with
    new-schema shards instead of being concat-rewritten. The DUAL-READ path
    must still normalize the legacy rows to the -1 sentinel (never NaN) while
    new rows keep their real `last_u` — and the legacy file stays untouched."""
    from backend.recorder.depth_l2_reconstructor import DepthL2Reconstructor

    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        os.makedirs(rec._checkpoint_dir, exist_ok=True)

        date_str = "2026-01-15"
        ts = 1768478400000
        old_row = {
            "timestamp": ts,
            "bid_prices": [50000.0], "bid_qtys": [1.0],
            "ask_prices": [], "ask_qtys": [],
        }
        old_path = os.path.join(rec._checkpoint_dir, f"{date_str}.parquet")
        # Pre-migration schema: NO `last_u` column at all.
        pd.DataFrame([old_row]).to_parquet(old_path, compression="snappy", index=False)
        legacy_bytes = os.path.getsize(old_path)

        new_row = {
            "timestamp": ts + 100,
            "bid_prices": [50000.0], "bid_qtys": [1.0],
            "ask_prices": [], "ask_qtys": [],
            "last_u": 42,
        }
        rec._write_rows_by_date([new_row], rec._checkpoint_dir, CHECKPOINT_COLS)

        # Legacy file untouched (no read-modify-write anymore).
        assert os.path.getsize(old_path) == legacy_bytes

        # Test-helper merged view: NaN backfilled to the -1 sentinel.
        df = _read_day_rows(rec._checkpoint_dir, date_str)
        assert int(df[df["timestamp"] == ts].iloc[0]["last_u"]) == -1
        assert int(df[df["timestamp"] == ts + 100].iloc[0]["last_u"]) == 42

        # Production reader: same normalization through the real dual-read.
        r = DepthL2Reconstructor(data_dir=tmpdir, symbol="btcusdt")
        r.load(ts, ts + 1_000)
        by_ts = {c["ts"]: c["last_u"] for c in r._checkpoints}
        assert by_ts[ts] == -1
        assert by_ts[ts + 100] == 42


def test_materialize_and_write_parquet_sorts_raw_checkpoint_entries() -> None:
    """G1: `_materialize_and_write_parquet()` (the executor-thread path) must
    take RAW (unsorted) checkpoint entries queued by on_depth() and produce
    a correctly sorted checkpoint row -- the sort that used to run inline in
    on_depth() now runs here instead."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        os.makedirs(rec._diff_dir, exist_ok=True)
        os.makedirs(rec._checkpoint_dir, exist_ok=True)

        raw_snapshot = {
            "bids": [[49990.0, 1.0], [50000.0, 2.0], [49980.0, 3.0]],  # unsorted
            "asks": [[50020.0, 1.0], [50010.0, 2.0]],  # unsorted
        }
        ckpt_entries = [{"snapshot": raw_snapshot, "timestamp": 1768478400000, "last_u": 7}]

        rec._materialize_and_write_parquet([], ckpt_entries)

        df = _read_day_rows(rec._checkpoint_dir, "2026-01-15")
        row = df.iloc[0]
        assert row["bid_prices"] == [50000.0, 49990.0, 49980.0]  # desc
        assert row["ask_prices"] == [50010.0, 50020.0]  # asc
        assert int(row["last_u"]) == 7


# ── G5 — periodic flush must be timer-driven, independent of on_depth() ────

def test_periodic_flush_timer_persists_buffer_without_any_on_depth_calls(monkeypatch) -> None:
    """G5 regression: the 5-min periodic flush must run from a background
    asyncio timer task, not only from inside on_depth(). A WS stall/
    disconnect (Binance reconnects every ~24h) means on_depth() stops being
    called entirely for the duration of the stall -- the on_depth()-driven
    path can't fire under that condition. Simulates the stall by loading the
    buffer directly (bypassing on_depth()) and letting ONLY the standalone
    timer task run."""
    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
            os.makedirs(rec._diff_dir, exist_ok=True)
            os.makedirs(rec._checkpoint_dir, exist_ok=True)

            # Speed up the timer interval for the test instead of waiting
            # the real 5-minute PERIODIC_FLUSH_INTERVAL_S.
            monkeypatch.setattr(
                "backend.recorder.depth_l2_raw_recorder.PERIODIC_FLUSH_INTERVAL_S", 0.02
            )

            rec._running = True
            # Data that arrived BEFORE the stall started -- no further
            # on_depth() calls happen during the stall (WS disconnected).
            rec._diff_buffer.append({
                "timestamp": 1768478400000, "U": 1, "u": 1, "pu": 0,
                "bid_prices": [], "bid_qtys": [], "ask_prices": [], "ask_qtys": [],
            })

            timer_task = asyncio.create_task(rec._periodic_flush_timer())
            try:
                for _ in range(500):
                    if len(rec._diff_buffer) == 0:
                        break
                    await asyncio.sleep(0.01)
            finally:
                rec._running = False
                timer_task.cancel()
                try:
                    await timer_task
                except asyncio.CancelledError:
                    pass

            assert len(rec._diff_buffer) == 0, (
                "the standalone timer must flush the buffer without any on_depth() calls"
            )
            assert len(_read_day_rows(rec._diff_dir, "2026-01-15")) == 1

    asyncio.run(run())


def test_start_creates_periodic_timer_task_and_stop_cancels_it() -> None:
    """G5: the timer task must be started in start() and cancelled/cleared
    in stop() -- no lingering background task after the recorder stops."""
    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
            ok = await rec.start()
            assert ok is True
            assert rec._periodic_timer_task is not None
            assert not rec._periodic_timer_task.done()

            await rec.stop()
            assert rec._periodic_timer_task is None

    asyncio.run(run())


def test_periodic_flush_timer_stops_looping_once_running_is_false(monkeypatch) -> None:
    """G5: once `_running` flips False, the timer's loop must return instead
    of continuing to flush forever in the background."""
    async def run() -> None:
        rec = DepthL2RawRecorder(data_dir="unused", symbol="btcusdt")
        monkeypatch.setattr(
            "backend.recorder.depth_l2_raw_recorder.PERIODIC_FLUSH_INTERVAL_S", 0.01
        )
        rec._running = True

        task = asyncio.create_task(rec._periodic_flush_timer())
        await asyncio.sleep(0.03)
        rec._running = False
        await asyncio.sleep(0.05)

        assert task.done(), "the timer loop must return once _running is False"
        assert task.exception() is None

    asyncio.run(run())


def test_stop_resolves_promptly_when_periodic_timer_flush_is_in_flight(monkeypatch) -> None:
    """G5 hang regression: if `stop()` cancels the periodic timer task WHILE
    the timer's own flush write is in flight in the executor, the
    CancelledError gets consumed by `_run_write_parquet_in_executor()`'s
    shield-retry (protecting the deliberate FINAL flush from external
    cancel). Control then returns to the timer loop, which used to re-enter
    a fresh `asyncio.sleep(PERIODIC_FLUSH_INTERVAL_S)` before re-checking
    `_running` -- `stop()` would block on `await self._periodic_timer_task`
    for up to a full interval instead of resolving promptly once the
    in-flight write finishes."""
    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
            monkeypatch.setattr(
                "backend.recorder.depth_l2_raw_recorder.PERIODIC_FLUSH_INTERVAL_S", 0.5
            )

            original_write = rec._materialize_and_write_parquet

            def slow_write(diff_rows, ckpt_entries):
                time.sleep(0.15)
                original_write(diff_rows, ckpt_entries)

            monkeypatch.setattr(rec, "_materialize_and_write_parquet", slow_write)

            ok = await rec.start()
            assert ok is True

            rec._diff_buffer.append({
                "timestamp": 1768478400000, "U": 1, "u": 1, "pu": 0,
                "bid_prices": [], "bid_qtys": [], "ask_prices": [], "ask_qtys": [],
            })

            # Let the periodic timer fire (interval 0.5s) and enter the slow
            # write (0.15s) in the executor -- wake up mid-write, not after.
            await asyncio.sleep(0.55)

            start = time.monotonic()
            await asyncio.wait_for(rec.stop(), timeout=0.4)
            elapsed = time.monotonic() - start
            assert elapsed < 0.35, (
                f"stop() took {elapsed:.2f}s -- the periodic timer must not "
                "swallow its own cancellation and re-enter a full "
                "PERIODIC_FLUSH_INTERVAL_S sleep before re-checking _running"
            )

    asyncio.run(run())


# ── Sharded per-flush layout (heap-peak fix) ────────────────────────────────

def test_each_flush_writes_one_new_range_named_shard() -> None:
    """Every flush lands as a NEW shard `{first_ts:013d}-{last_ts:013d}.{ns}.parquet`
    inside `{side}/{date}/`; earlier shards are never rewritten."""
    import re as _re

    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        os.makedirs(rec._diff_dir, exist_ok=True)

        ts = 1768478400000  # 2026-01-15T12:00:00Z
        batch1 = [{
            "timestamp": ts + i * 100, "U": 10 + i, "u": 10 + i, "pu": 9 + i,
            "bid_prices": [], "bid_qtys": [], "ask_prices": [], "ask_qtys": [],
        } for i in range(3)]
        batch2 = [{
            "timestamp": ts + 1_000 + i * 100, "U": 20 + i, "u": 20 + i, "pu": 19 + i,
            "bid_prices": [], "bid_qtys": [], "ask_prices": [], "ask_qtys": [],
        } for i in range(2)]

        rec._write_rows_by_date(batch1, rec._diff_dir, DIFF_COLS)
        shards_after_1 = _day_shards(rec._diff_dir, "2026-01-15")
        mtimes_1 = {
            s: os.path.getmtime(os.path.join(rec._diff_dir, "2026-01-15", s))
            for s in shards_after_1
        }
        rec._write_rows_by_date(batch2, rec._diff_dir, DIFF_COLS)
        shards_after_2 = _day_shards(rec._diff_dir, "2026-01-15")

        assert len(shards_after_1) == 1
        assert len(shards_after_2) == 2
        name_re = _re.compile(r"^(\d{13})-(\d{13})\.\d+\.parquet$")
        for shard in shards_after_2:
            m = name_re.fullmatch(shard)
            assert m, f"shard name not range-formatted: {shard}"
            assert int(m.group(1)) <= int(m.group(2))
        # First shard untouched by the second flush (append-only layout).
        first = shards_after_1[0]
        assert os.path.getmtime(os.path.join(rec._diff_dir, "2026-01-15", first)) == mtimes_1[first]
        # Range in the name matches the batch actually written.
        m1 = name_re.fullmatch(first)
        assert int(m1.group(1)) == ts and int(m1.group(2)) == ts + 200

        # No legacy flat day file is created anymore.
        assert not os.path.exists(os.path.join(rec._diff_dir, "2026-01-15.parquet"))


def test_partial_write_failure_duplicates_on_disk_but_reconstruction_is_clean() -> None:
    """Duplicate-injection (approved design, test 2): tras un write parcial
    fallido, W5 re-encola SOLO la fecha fallida (los diffs ya commiteados NO
    se re-encolan). Los duplicados cross-flush siguen siendo posibles por el
    path de falla total (requeue del batch entero) — acá se inyectan
    explícitamente para verificar que el dedup del reader cierra el hazard:
    duplicados en disco, reconstrucción idéntica al run limpio con gap=False."""
    from backend.recorder.depth_l2_reconstructor import DepthL2Reconstructor

    ts = 1768478400000  # 2026-01-15T12:00:00Z

    def _fill(rec: DepthL2RawRecorder) -> None:
        rec._running = True
        rec._last_periodic_flush_s = int(time.time())
        for i in range(4):
            diff = _diff_msg(ts + i * 100, 100 + i, 99 + i, bids=[[50000.0 + i, 1.0]])
            snapshot = (
                {"bids": [[50000.0, 1.0]], "asks": [[50010.0, 2.0]]}
                if i == 0 else None
            )
            rec.on_depth(diff, snapshot)

    def _outputs(data_dir: str) -> dict:
        r = DepthL2Reconstructor(data_dir=data_dir, symbol="btcusdt")
        r.load(ts, ts + 10_000)
        book = r.reconstruct_book_at(ts + 5_000)
        return {"book": book, "diff_count": r.diff_count, "ckpt_count": r.checkpoint_count}

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmp_ok, tempfile.TemporaryDirectory() as tmp_fail:
            # Reference: no-failure run.
            rec_ok = DepthL2RawRecorder(data_dir=tmp_ok, symbol="btcusdt")
            _fill(rec_ok)
            await rec_ok._flush_async()

            # Failure run: checkpoint-dir write throws AFTER diff shards landed.
            rec = DepthL2RawRecorder(data_dir=tmp_fail, symbol="btcusdt")
            _fill(rec)
            real_atomic_write = DepthL2RawRecorder._atomic_write

            def failing_atomic_write(df, path, tmp_dir):
                if os.sep + "checkpoint" + os.sep in path:
                    raise OSError("disk hiccup on checkpoint write")
                real_atomic_write(df, path, tmp_dir)

            rec._atomic_write = failing_atomic_write
            await rec._flush_async()  # diff persisted, checkpoint failed

            # W5: solo la fecha/stream fallida se re-encola — los diffs ya
            # commiteados NO vuelven al buffer.
            assert len(rec._diff_buffer) == 0, "los diffs commiteados no deben re-encolarse (W5)"
            assert len(rec._checkpoint_buffer) == 1

            rec._atomic_write = real_atomic_write
            # Inyectar duplicados cross-flush explícitamente (mismo efecto que
            # un requeue de batch entero por falla total): re-encolar los
            # mismos 4 diffs ya persistidos y re-flushear.
            for i in range(4):
                rec._diff_buffer.append(
                    rec._diff_row(_diff_msg(ts + i * 100, 100 + i, 99 + i, bids=[[50000.0 + i, 1.0]]))
                )
            await rec._flush_async()  # re-flush persists diff duplicates + the pending checkpoint

            # On-disk diff rows ARE duplicated across shards...
            raw_frames = [
                DepthL2RawRecorder._read_parquet_normalized(
                    os.path.join(rec._diff_dir, "2026-01-15", shard)
                )
                for shard in _day_shards(rec._diff_dir, "2026-01-15")
            ]
            raw = pd.concat(raw_frames, ignore_index=True)
            assert len(raw) == 8, "diff rows must be duplicated on disk after the requeue"
            assert raw.duplicated(subset=["timestamp", "U", "u", "pu"]).sum() == 4

            # ...but reconstruction equals the clean run, with gap=False.
            out_fail = _outputs(tmp_fail)
            out_ok = _outputs(tmp_ok)
            assert out_fail == out_ok
            assert out_fail["book"]["gap"] is False
            assert out_fail["diff_count"] == 4  # reader-side dedup

    asyncio.run(run())


def test_enforce_size_cap_counts_and_purges_shard_day_dirs_in_mixed_tree() -> None:
    """Size-cap over a MIXED legacy+shard tree: day dirs count toward the
    budget, oldest-first ordering spans both layouts, the 2-day floor holds,
    tmp files inside day dirs are ignored, and shards purge with their day."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        os.makedirs(rec._diff_dir, exist_ok=True)
        os.makedirs(rec._checkpoint_dir, exist_ok=True)
        one_mb = 1024 * 1024

        # Legacy flat day files (oldest two days).
        for d in ["2026-01-01", "2026-01-02"]:
            _write_bytes(os.path.join(rec._diff_dir, f"{d}.parquet"), one_mb)
            _write_bytes(os.path.join(rec._checkpoint_dir, f"{d}.parquet"), one_mb)
        # Shard day dirs (newest three days), 2 shards + 1 ignored tmp each.
        for d in ["2026-01-03", "2026-01-04", "2026-01-05"]:
            for sub in (rec._diff_dir, rec._checkpoint_dir):
                day_dir = os.path.join(sub, d)
                os.makedirs(day_dir)
                _write_bytes(os.path.join(day_dir, "0000000000001-0000000000002.1.parquet"), one_mb // 2)
                _write_bytes(os.path.join(day_dir, "0000000000003-0000000000004.2.parquet"), one_mb // 2)
                _write_bytes(os.path.join(day_dir, "tmp1234.parquet"), one_mb)

        # 10 MB of real data (2 MB/day x 5 days); tmp files never counted.
        result = rec.enforce_size_cap_gb(max_gb=4 / 1024, min_keep_days=2)

        assert result["before_gb"] == round(10 * 1024 * 1024 / (1024 ** 3), 3)
        # Oldest-first across the mixed tree: both legacy days + 1 shard day.
        assert result["deleted_days"] == ["2026-01-01", "2026-01-02", "2026-01-03"]
        assert result["floor_hit"] is False
        assert not os.path.exists(os.path.join(rec._diff_dir, "2026-01-01.parquet"))
        # The purged shard day dir kept its (ignored) tmp file -> rmdir failed
        # best-effort and the dir may remain; its SHARDS must be gone.
        assert _day_shards(rec._diff_dir, "2026-01-03") == []
        assert _day_shards(rec._checkpoint_dir, "2026-01-03") == []
        # Protected newest days intact (2-day floor).
        assert len(_day_shards(rec._diff_dir, "2026-01-05")) == 2
        assert len(_day_shards(rec._diff_dir, "2026-01-04")) == 2


def test_enforce_size_cap_removes_emptied_day_dirs() -> None:
    """A purged shard day dir with no leftover files is removed entirely."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        os.makedirs(rec._diff_dir, exist_ok=True)
        os.makedirs(rec._checkpoint_dir, exist_ok=True)
        one_mb = 1024 * 1024
        for d in ["2026-01-01", "2026-01-02", "2026-01-03"]:
            day_dir = os.path.join(rec._diff_dir, d)
            os.makedirs(day_dir)
            _write_bytes(os.path.join(day_dir, "0000000000001-0000000000002.1.parquet"), one_mb)

        result = rec.enforce_size_cap_gb(max_gb=1 / 1024, min_keep_days=2)

        assert result["deleted_days"] == ["2026-01-01"]
        assert not os.path.isdir(os.path.join(rec._diff_dir, "2026-01-01")), (
            "an emptied shard day dir must be removed"
        )
        assert os.path.isdir(os.path.join(rec._diff_dir, "2026-01-03"))


def test_delete_before_removes_shard_day_dirs_and_keeps_accounting() -> None:
    """delete_before(): day dirs older than the cutoff are purged per file and
    the dir removed; newer day dirs count their shards in remaining_files."""
    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
            os.makedirs(rec._diff_dir, exist_ok=True)
            os.makedirs(rec._checkpoint_dir, exist_ok=True)

            # Legacy old + new files (existing behavior must keep working).
            _write_bytes(os.path.join(rec._diff_dir, "2026-01-01.parquet"), 4096)
            _write_bytes(os.path.join(rec._diff_dir, "2026-06-01.parquet"), 4096)
            # Shard day dirs: one old, one new (2 shards each).
            for d, sub in (("2026-01-02", rec._diff_dir), ("2026-06-02", rec._checkpoint_dir)):
                day_dir = os.path.join(sub, d)
                os.makedirs(day_dir)
                _write_bytes(os.path.join(day_dir, "0000000000001-0000000000002.1.parquet"), 4096)
                _write_bytes(os.path.join(day_dir, "0000000000003-0000000000004.2.parquet"), 4096)

            result = await rec.delete_before("2026-02-01")

            # 1 legacy file + 2 shards from the old day dir.
            assert result["deleted_files"] == 3
            assert not os.path.exists(os.path.join(rec._diff_dir, "2026-01-01.parquet"))
            assert not os.path.isdir(os.path.join(rec._diff_dir, "2026-01-02"))
            # Remaining: 1 legacy new file + 2 shards in the new day dir.
            assert result["remaining_files"] == 3
            assert os.path.exists(os.path.join(rec._diff_dir, "2026-06-01.parquet"))
            assert len(_day_shards(rec._checkpoint_dir, "2026-06-02")) == 2

    asyncio.run(run())


# ── JD round 1 fixes — W5 / W9 / W10 / W11 ─────────────────────────────────

def test_flush_partial_failure_commits_good_dates_and_requeues_only_failed_date(monkeypatch) -> None:
    """W5: si el shard de UNA fecha falla, las otras fechas del batch deben
    commitear igual y SOLO las filas de la fecha fallida se re-encolan — sin
    esto, una fecha envenenada re-encola el batch entero para siempre."""
    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
            day1_ts = 1735689600000   # 2025-01-01 00:00:00 UTC
            day2_ts = 1735776000000   # 2025-01-02 00:00:00 UTC
            rec._diff_buffer.append(rec._diff_row(_diff_msg(day1_ts, 10, 9)))
            rec._diff_buffer.append(rec._diff_row(_diff_msg(day2_ts, 20, 19)))

            real_atomic = DepthL2RawRecorder._atomic_write

            def failing_atomic(df, path, tmp_dir):
                if os.sep + "2025-01-02" + os.sep in path:
                    raise OSError("fecha envenenada")
                real_atomic(df, path, tmp_dir)

            monkeypatch.setattr(DepthL2RawRecorder, "_atomic_write", staticmethod(failing_atomic))

            await rec._flush_async()

            # day1 committed on disk despite day2 failing
            assert len(_day_shards(rec._diff_dir, "2025-01-01")) == 1
            assert len(_day_shards(rec._diff_dir, "2025-01-02")) == 0
            # ONLY day2's row remains queued
            assert len(rec._diff_buffer) == 1
            assert rec._diff_buffer[0]["timestamp"] == day2_ts

            # once the failure clears, the queued rows drain (no infinite requeue)
            monkeypatch.setattr(DepthL2RawRecorder, "_atomic_write", staticmethod(real_atomic))
            await rec._flush_async()
            assert len(rec._diff_buffer) == 0
            assert len(_day_shards(rec._diff_dir, "2025-01-02")) == 1

    asyncio.run(run())


def test_flush_partial_failure_requeues_raw_checkpoint_entries_of_failed_date(monkeypatch) -> None:
    """W5 (checkpoints): las entradas CRUDAS (snapshot sin materializar) de la
    fecha fallida vuelven al buffer; las de fechas exitosas no se re-encolan."""
    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
            day1_ts = 1735689600000
            day2_ts = 1735776000000
            for ts, last_u in ((day1_ts, 5), (day2_ts, 6)):
                rec._checkpoint_buffer.append({
                    "snapshot": {"bids": [(100.0, 1.0)], "asks": [(101.0, 2.0)]},
                    "timestamp": ts,
                    "last_u": last_u,
                })

            real_atomic = DepthL2RawRecorder._atomic_write

            def failing_atomic(df, path, tmp_dir):
                if os.sep + "2025-01-02" + os.sep in path:
                    raise OSError("fecha envenenada")
                real_atomic(df, path, tmp_dir)

            monkeypatch.setattr(DepthL2RawRecorder, "_atomic_write", staticmethod(failing_atomic))
            await rec._flush_async()

            assert len(_day_shards(rec._checkpoint_dir, "2025-01-01")) == 1
            assert len(rec._checkpoint_buffer) == 1
            requeued = rec._checkpoint_buffer[0]
            assert requeued["timestamp"] == day2_ts
            assert "snapshot" in requeued, (
                "debe re-encolarse la entrada CRUDA, no la fila materializada"
            )

    asyncio.run(run())


def test_shard_filename_collision_never_overwrites_existing_shard(monkeypatch) -> None:
    """W9: con time_ns congelado (colisión de nombre), el writer NO debe pisar
    un shard existente — regenera el nombre hasta encontrar uno libre."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        ts = 1735689600000
        day_dir = os.path.join(rec._diff_dir, "2025-01-01")
        os.makedirs(day_dir, exist_ok=True)

        frozen_ns = 123456789
        monkeypatch.setattr(
            "backend.recorder.depth_l2_raw_recorder.time.time_ns", lambda: frozen_ns
        )
        existing = os.path.join(day_dir, f"{ts:013d}-{ts:013d}.{frozen_ns}.parquet")
        sentinel_df = pd.DataFrame([{"marker": 1}])
        sentinel_df.to_parquet(existing, index=False)

        rec._write_parquet([rec._diff_row(_diff_msg(ts, 10, 9))], [])

        # the pre-existing shard is intact and a NEW distinct shard was written
        assert list(pd.read_parquet(existing).columns) == ["marker"], (
            "el shard preexistente no debe sobreescribirse jamás"
        )
        shards = _day_shards(rec._diff_dir, "2025-01-01")
        assert len(shards) == 2


def test_write_parquet_checkpoint_batch_keeps_same_ms_distinct_last_u() -> None:
    """W10: el dedup in-batch del writer debe usar la MISMA identidad que el
    reader ((timestamp, last_u) para checkpoints) — dos checkpoints same-ms con
    last_u distinto deben sobrevivir al write."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        ts = 1735689600000
        rows = [
            rec._checkpoint_row({"bids": [(100.0, 1.0)], "asks": []}, ts, last_u=5),
            rec._checkpoint_row({"bids": [(100.0, 2.0)], "asks": []}, ts, last_u=6),
        ]
        rec._write_parquet([], rows)
        df = _read_day_rows(rec._checkpoint_dir, "2025-01-01")
        assert len(df) == 2, "checkpoints same-ms con last_u distinto no deben colapsarse"
        assert sorted(df["last_u"].tolist()) == [5, 6]


def test_size_cap_refuses_to_descend_symlinked_day_dirs(monkeypatch) -> None:
    """W11: un day-dir symlink/junction dentro de diff/ no debe enumerarse ni
    borrarse — el os.remove destruiría el contenido del TARGET."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        one_mb = 1024 * 1024
        os.makedirs(rec._checkpoint_dir, exist_ok=True)
        for d in ["2026-01-01", "2026-01-02", "2026-01-03"]:
            day_dir = os.path.join(rec._diff_dir, d)
            os.makedirs(day_dir, exist_ok=True)
            _write_bytes(
                os.path.join(day_dir, f"0000000000001-0000000000002.{d[-2:]}.parquet"),
                one_mb,
            )
        linked = os.path.join(rec._diff_dir, "2026-01-01")
        monkeypatch.setattr(
            "backend.recorder.depth_l2_raw_recorder.os.path.islink",
            lambda p: os.path.abspath(p) == os.path.abspath(linked),
        )

        result = rec.enforce_size_cap_gb(max_gb=1 / 1024, min_keep_days=1)

        # the symlinked day is neither counted nor deleted; its content survives
        assert "2026-01-01" not in result["deleted_days"]
        assert os.path.exists(
            os.path.join(linked, "0000000000001-0000000000002.01.parquet")
        ), "el contenido detrás del symlink no debe tocarse"


def test_delete_before_refuses_symlinked_day_dirs(monkeypatch) -> None:
    """W11 (delete_before): mismo guard para la limpieza manual por fecha."""
    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
            os.makedirs(rec._checkpoint_dir, exist_ok=True)
            day_dir = os.path.join(rec._diff_dir, "2026-01-01")
            os.makedirs(day_dir, exist_ok=True)
            shard = os.path.join(day_dir, "0000000000001-0000000000002.99.parquet")
            _write_bytes(shard, 4096)
            monkeypatch.setattr(
                "backend.recorder.depth_l2_raw_recorder.os.path.islink",
                lambda p: os.path.abspath(p) == os.path.abspath(day_dir),
            )

            result = await rec.delete_before("2026-06-01")

            assert result["deleted_files"] == 0
            assert os.path.exists(shard), "el contenido detrás del symlink no debe tocarse"

    asyncio.run(run())


# ── F3 (JD r2): junctions de Windows en el piso declarado Python 3.11 ────────
# `os.path.isjunction` existe recién en 3.12 y `os.path.islink()` da False
# para una junction — que es EXACTAMENTE lo que un operador sin elevación
# puede crear (`mklink /J` no pide admin; los symlinks sí). Sin detección por
# reparse-point, en 3.11 una junction con nombre de day-dir pasa el guard y
# los paths destructivos borran el contenido del TARGET.
# NOTA: crear una junction real requiere Windows + mklink; acá se SIMULA el
# atributo reparse-point monkeypatcheando os.stat (dicho explícitamente:
# simulación, no junction real) — el bit del atributo es el mismo que setea
# el filesystem en una junction verdadera.

_FILE_ATTRIBUTE_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _patch_stat_reparse(monkeypatch, target_path: str) -> None:
    """Simula que `target_path` tiene el atributo reparse-point (junction)."""
    real_stat = os.stat

    def fake_stat(path, *args, follow_symlinks=True, **kwargs):
        st = real_stat(path, *args, follow_symlinks=follow_symlinks, **kwargs)
        if not follow_symlinks and os.path.abspath(str(path)) == os.path.abspath(target_path):
            return SimpleNamespace(
                st_file_attributes=_FILE_ATTRIBUTE_REPARSE_POINT,
                st_mode=st.st_mode,
                st_size=st.st_size,
                st_mtime=st.st_mtime,
            )
        return st

    monkeypatch.setattr(os, "stat", fake_stat)


@pytest.mark.skipif(
    not hasattr(os.stat_result, "st_file_attributes"),
    reason="las junctions (reparse points) son de Windows",
)
def test_is_real_dir_detects_junction_without_os_path_isjunction(monkeypatch) -> None:
    """F3: sin `os.path.isjunction` (Python 3.11), el guard debe detectar la
    junction vía st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT."""
    from backend.recorder.depth_l2_raw_recorder import _is_real_dir

    with tempfile.TemporaryDirectory() as tmpdir:
        day = os.path.join(tmpdir, "2026-01-01")
        os.makedirs(day)
        # Piso 3.11: no existe os.path.isjunction
        monkeypatch.delattr(os.path, "isjunction", raising=False)
        _patch_stat_reparse(monkeypatch, day)

        assert _is_real_dir(day) is False, (
            "una junction (reparse point) debe rechazarse aun sin os.path.isjunction"
        )


def test_is_real_dir_accepts_plain_dir_without_os_path_isjunction(monkeypatch) -> None:
    """F3: un directorio real común sigue pasando el guard en el path 3.11.

    SIN skipif a propósito: debe correr en TODAS las plataformas. En POSIX+3.11
    (sin `os.path.isjunction`) un gate mal elegido hacía que el fail-closed
    rechazara cualquier directorio real y el size-cap dejara de purgar. Este
    test es la red contra esa regresión.
    """
    from backend.recorder.depth_l2_raw_recorder import _is_real_dir

    with tempfile.TemporaryDirectory() as tmpdir:
        day = os.path.join(tmpdir, "2026-01-01")
        os.makedirs(day)
        monkeypatch.delattr(os.path, "isjunction", raising=False)

        assert _is_real_dir(day) is True


@pytest.mark.skipif(
    not hasattr(os.stat_result, "st_file_attributes"),
    reason="las junctions (reparse points) son de Windows",
)
def test_is_real_dir_fails_closed_when_stat_undeterminable(monkeypatch) -> None:
    """F3: si el atributo no puede determinarse, el guard falla CERRADO
    (tratar como inseguro → jamás borrar)."""
    from backend.recorder.depth_l2_raw_recorder import _is_real_dir

    with tempfile.TemporaryDirectory() as tmpdir:
        day = os.path.join(tmpdir, "2026-01-01")
        os.makedirs(day)
        monkeypatch.delattr(os.path, "isjunction", raising=False)
        real_stat = os.stat

        def fail_stat(path, *args, follow_symlinks=True, **kwargs):
            if not follow_symlinks and os.path.abspath(str(path)) == os.path.abspath(day):
                raise OSError("stat indeterminable")
            return real_stat(path, *args, follow_symlinks=follow_symlinks, **kwargs)

        monkeypatch.setattr(os, "stat", fail_stat)

        assert _is_real_dir(day) is False


@pytest.mark.skipif(
    not hasattr(os.stat_result, "st_file_attributes"),
    reason="las junctions (reparse points) son de Windows",
)
def test_size_cap_refuses_junction_day_dir_on_py311_floor(monkeypatch) -> None:
    """F3 end-to-end: en el piso 3.11 (sin isjunction) el size-cap no debe
    descender ni borrar el contenido detrás de una junction day-dir."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = DepthL2RawRecorder(data_dir=tmpdir, symbol="btcusdt")
        one_mb = 1024 * 1024
        os.makedirs(rec._checkpoint_dir, exist_ok=True)
        for d in ["2026-01-01", "2026-01-02", "2026-01-03"]:
            day_dir = os.path.join(rec._diff_dir, d)
            os.makedirs(day_dir, exist_ok=True)
            _write_bytes(
                os.path.join(day_dir, f"0000000000001-0000000000002.{d[-2:]}.parquet"),
                one_mb,
            )
        junction = os.path.join(rec._diff_dir, "2026-01-01")
        monkeypatch.delattr(os.path, "isjunction", raising=False)
        _patch_stat_reparse(monkeypatch, junction)

        result = rec.enforce_size_cap_gb(max_gb=1 / 1024, min_keep_days=1)

        assert "2026-01-01" not in result["deleted_days"]
        assert os.path.exists(
            os.path.join(junction, "0000000000001-0000000000002.01.parquet")
        ), "el contenido detrás de la junction no debe tocarse"
