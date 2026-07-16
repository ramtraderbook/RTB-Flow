"""Tests for Nautilus-native cache benchmark harness (SDD-2, phase 5.1).

Verifies report STRUCTURE using a stubbed batch evaluator — no real cache or
aggTrades data required.  The kernel-heavy matrix cells are exercised by
running scripts/benchmark_nautilus_cache.py directly.

Run with:
  C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
      -m pytest backend_nautilus/tests/test_benchmark_nautilus_cache.py -v

Default system python lacks nautilus_trader and will collect 0 tests.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = PROJECT_ROOT / "scripts"

# Ensure scripts/ is importable before the import below.
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


# ---------------------------------------------------------------------------
# Import under test (RED: ImportError before script exists)
# ---------------------------------------------------------------------------

import benchmark_nautilus_cache as bm  # noqa: E402  (after sys.path setup)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _fake_batch_eval(strategy_names, date_from, date_to, **kwargs):
    """Stub that returns a minimal valid batch result instantly."""
    return {
        name: (
            [],  # trades
            {"total_pnl": 0.0, "win_rate": 50.0, "n_trades": 0, "result_class": "SCREENING"},
            None,  # strategy obj
        )
        for name in strategy_names
    }


def _make_fake_cache(tmp_path: Path, dates: list[str]) -> Path:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    for d in dates:
        (cache_dir / f"{d}.pkl.gz").write_bytes(b"fake-placeholder")
    return cache_dir


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_benchmark_minimal_cell_report_structure(tmp_path):
    """run_matrix() with a 1-day stub cache returns a well-formed report."""
    cache_dir = _make_fake_cache(tmp_path, ["2026-01-01"])
    json_out = tmp_path / "report.json"

    report = bm.run_matrix(
        cache_dir=cache_dir,
        strategies=["momentum_long"],
        json_out=json_out,
        skip_fresh_replay=True,
        _batch_eval_fn=_fake_batch_eval,
    )

    # Top-level keys
    assert "cells" in report, "report must contain 'cells'"
    assert "machine_metadata" in report, "report must contain 'machine_metadata'"
    assert isinstance(report["cells"], list)
    assert len(report["cells"]) >= 1, "at least one cell must be present"

    # Cell fields
    cell = report["cells"][0]
    required_cell_fields = (
        "cell_name",
        "n_strategies",
        "n_days",
        "wall_time_s",
        "amortized_s_per_strat_day",
    )
    for field in required_cell_fields:
        assert field in cell, f"cell missing required field: {field!r}"

    # Amortized computed correctly: wall / (n_strat * n_days)
    n_sd = cell["n_strategies"] * cell["n_days"]
    expected_amortized = cell["wall_time_s"] / n_sd if n_sd > 0 else 0.0
    assert abs(cell["amortized_s_per_strat_day"] - expected_amortized) < 1e-9, (
        f"amortized_s_per_strat_day mismatch: "
        f"got {cell['amortized_s_per_strat_day']}, expected {expected_amortized}"
    )

    # Machine metadata fields
    meta = report["machine_metadata"]
    for field in ("python_version", "cpu_count", "timestamp_utc"):
        assert field in meta, f"machine_metadata missing: {field!r}"

    # JSON output written and loadable
    assert json_out.exists(), "JSON output file must be written when json_out is provided"
    loaded = json.loads(json_out.read_text())
    assert "cells" in loaded
    assert "machine_metadata" in loaded


def test_benchmark_multiday_stub_amortized_formula(tmp_path):
    """Amortized formula holds across multi-day, multi-strategy stubs."""
    cache_dir = _make_fake_cache(tmp_path, ["2026-01-01", "2026-01-02", "2026-01-03"])

    report = bm.run_matrix(
        cache_dir=cache_dir,
        strategies=["momentum_long", "absorption_fade_long"],
        skip_fresh_replay=True,
        _batch_eval_fn=_fake_batch_eval,
    )

    for cell in report["cells"]:
        n_sd = cell["n_strategies"] * cell["n_days"]
        if n_sd > 0:
            expected = cell["wall_time_s"] / n_sd
            assert abs(cell["amortized_s_per_strat_day"] - expected) < 1e-9, (
                f"amortized formula broken for cell {cell['cell_name']!r}"
            )


def test_benchmark_skip_fresh_replay_omits_speedup(tmp_path):
    """When skip_fresh_replay=True, 'speedup' key is None or absent."""
    cache_dir = _make_fake_cache(tmp_path, ["2026-01-01"])

    report = bm.run_matrix(
        cache_dir=cache_dir,
        strategies=["momentum_long"],
        skip_fresh_replay=True,
        _batch_eval_fn=_fake_batch_eval,
    )

    speedup = report.get("speedup")
    assert speedup is None, f"expected speedup=None when skip_fresh_replay=True, got {speedup!r}"


def test_benchmark_determinism_stub_passes(tmp_path):
    """Determinism check passes when the stub always returns identical metrics."""
    cache_dir = _make_fake_cache(tmp_path, ["2026-01-01"])

    report = bm.run_matrix(
        cache_dir=cache_dir,
        strategies=["momentum_long"],
        skip_fresh_replay=True,
        _batch_eval_fn=_fake_batch_eval,
    )

    det = report.get("determinism")
    assert det is not None, "determinism block must be present"
    assert det.get("passed") is True, f"determinism must pass with stub: {det}"


# ---------------------------------------------------------------------------
# B2 (cribado-r3-residual-seams) — _discover_cache_dates drops dead-but-
# readable days that are otherwise hash-valid.
# ---------------------------------------------------------------------------


def _save_real_day(cache_dir: Path, date: str, *, dead: bool):
    """Save a hash-VALID (real code_hash/actor_plan_hash/engine_order_hash)
    day artifact via the canonical CacheStorage — either genuinely alive
    (one real value) or dead-but-readable (bars closed, every value empty)."""
    from backend_nautilus.backtest.cache import (
        CacheKey,
        CacheStorage,
        DayCache,
        RegistrySnapshot,
        resolve_nautilus_cache_context,
    )

    ctx = resolve_nautilus_cache_context(symbol="btcusdt", execution_mode="compat_fixed_slippage")
    key = CacheKey.from_context(ctx, date=date)
    storage = CacheStorage(cache_dir)
    if dead:
        snapshots = [
            RegistrySnapshot(timestamp_ms=1000, values={}, metadata={}),
            RegistrySnapshot(timestamp_ms=2000, values={"vwap_daily": None}, metadata={}),
        ]
    else:
        snapshots = [
            RegistrySnapshot(timestamp_ms=1000, values={"vwap_daily": 95000.0}, metadata={}),
        ]
    storage.save(DayCache(key=key, snapshots=snapshots, total_ticks=10))
    return storage, ctx


def test_discover_cache_dates_excludes_dead_but_readable_day(tmp_path):
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    _save_real_day(cache_dir, "2026-05-01", dead=False)
    _save_real_day(cache_dir, "2026-05-02", dead=True)

    dates = bm._discover_cache_dates(cache_dir)

    assert dates == ["2026-05-01"], (
        f"Dead-but-readable day 2026-05-02 must be excluded from discovery, got: {dates}"
    )


def test_discover_cache_dates_includes_healthy_day(tmp_path):
    """Regression: a genuinely alive, hash-valid day must still be discovered."""
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    _save_real_day(cache_dir, "2026-05-03", dead=False)

    dates = bm._discover_cache_dates(cache_dir)

    assert dates == ["2026-05-03"]


# ---------------------------------------------------------------------------
# JD-R3 FIX 2 (cribado-r3-residual-seams) — the B2 dead-day filter must NOT
# be silently bypassed by the broad except: Exception: pass around it. A
# load()/is_dead_day() error on one date must drop only that date, never
# fall through to the dead-including filename-glob fallback.
# ---------------------------------------------------------------------------


def test_discover_cache_dates_load_error_drops_date_without_dead_fallback(tmp_path, monkeypatch):
    """If storage.load() raises for one hash-valid date, that date must be
    DROPPED — not silently re-included (along with unrelated fallback-only
    filenames) via the dead-including filename-glob fallback path."""
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    _save_real_day(cache_dir, "2026-05-01", dead=False)
    _save_real_day(cache_dir, "2026-05-02", dead=False)
    # Fallback trap: a plain-filename artifact that only the glob fallback
    # would surface. If the broad except silently swallows the load() error
    # below and falls through to the glob, this date leaks back in.
    (cache_dir / "2026-05-09.pkl.gz").write_bytes(b"fallback-trap-not-hash-keyed")

    from backend_nautilus.backtest.cache import CacheStorage

    orig_load = CacheStorage.load

    def _flaky_load(self, key):
        if key.date == "2026-05-02":
            raise RuntimeError("simulated corrupt read")
        return orig_load(self, key)

    monkeypatch.setattr(CacheStorage, "load", _flaky_load)

    dates = bm._discover_cache_dates(cache_dir)

    assert dates == ["2026-05-01"], (
        f"A load() error on one date must drop only that date, not fall "
        f"back to the dead-including filename-glob path: {dates}"
    )


def test_discover_cache_dates_all_dead_returns_empty_not_fallback(tmp_path):
    """When every hash-valid date is dead, discovery must return [] — NOT
    fall through to the plain filename-glob fallback (which would silently
    re-include the dead dates the B2 gate exists to exclude, plus any
    unrelated fallback-only filenames)."""
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    _save_real_day(cache_dir, "2026-05-01", dead=True)
    _save_real_day(cache_dir, "2026-05-02", dead=True)
    (cache_dir / "2026-05-09.pkl.gz").write_bytes(b"fallback-trap-not-hash-keyed")

    dates = bm._discover_cache_dates(cache_dir)

    assert dates == [], f"all-dead case must return [] not fallback: {dates}"
