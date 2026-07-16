"""Tests for the enriched GET /api/cache/nautilus-status response.

Validates that the nautilus_cache_status handler now surfaces the legacy-shaped
rich coverage fields (cached_days_list, total_size_mb, data_days_list,
missing_days, code_hash_warning) computed against the NAUTILUS cache dir, and
that VALID cached dates are distinguished from STALE ones (a file whose embedded
code_hash != current code_hash must NOT count as covered and must flip the
code_hash_warning flag).

The valid-vs-stale detection is filename-based (parses the exact
CacheKey.file_name() shape — never gzip+unpickle-eas artifact content, since
this endpoint is polled every 2-8s and shares the event loop with the live
trading WS), so this test builds real cache artifacts via CacheStorage.save()
to get realistic filenames rather than hand-rolling strings.
"""
from __future__ import annotations

import asyncio
import secrets

import pytest

from backend.api import cache_routes

# The whole suite depends on the Nautilus cache contract importing under the
# system Python. It does (the coverage check is designed to be venv-free), but
# skip gracefully if that ever regresses instead of failing the whole backend run.
nautilus_cache = pytest.importorskip("backend_nautilus.backtest.cache")


def _bulky_snapshot():
    # Incompressible blob so the gzipped artifact is comfortably > a few KB and
    # total_size_mb rounds above zero (validates real byte accounting, not just
    # file presence). token_hex → high-entropy, resists gzip.
    blob = secrets.token_hex(40_000)  # ~80 KB of hex
    return (1_700_000_000_000, {"blob": blob}, {})


def _write_valid_day(storage, ctx, date: str) -> None:
    key = nautilus_cache.CacheKey.from_context(ctx, date=date)
    snap = nautilus_cache.RegistrySnapshot(*_bulky_snapshot()) \
        if hasattr(nautilus_cache, "RegistrySnapshot") else None
    snapshots = [snap] if snap is not None else []
    storage.save(nautilus_cache.DayCache(key=key, snapshots=snapshots, total_ticks=0))


def _write_stale_day(storage, ctx, date: str) -> None:
    # Same date/symbol/context but a DIFFERENT code_hash → embedded hash won't
    # match the current source hash → check_integrity classifies it as stale.
    stale_key = nautilus_cache.CacheKey(
        date=date,
        symbol=ctx.symbol,
        code_hash="deadbeefdeadbeef",
        actor_plan_hash=ctx.actor_plan_hash,
        execution_mode=ctx.execution_mode,
        engine_order_hash=ctx.engine_order_hash,
    )
    storage.save(nautilus_cache.DayCache(key=stale_key, snapshots=[], total_ticks=0))


@pytest.fixture()
def rich_env(tmp_path, monkeypatch):
    """Build a fake nautilus cache dir (2 valid + 1 stale) + aggTrades stubs."""
    # Isolate `data/` (aggTrades source read by _data_days_for) under tmp cwd.
    monkeypatch.chdir(tmp_path)

    agg_dir = tmp_path / "data" / "btcusdt" / "aggTrades"
    agg_dir.mkdir(parents=True)
    data_days = ["2026-01-01", "2026-01-02", "2026-01-03"]
    for d in data_days:
        (agg_dir / f"{d}.parquet").write_bytes(b"stub")  # content irrelevant

    cache_dir = tmp_path / "nautilus_cache"
    monkeypatch.setenv("NAUTILUS_CACHE_DIR", str(cache_dir))

    ctx = nautilus_cache.resolve_nautilus_cache_context(
        symbol="btcusdt",
        execution_mode="compat_fixed_slippage",
        actor_plan=nautilus_cache.default_actor_plan_metadata(),
    )
    storage = nautilus_cache.CacheStorage(cache_dir)
    _write_valid_day(storage, ctx, "2026-01-01")
    _write_valid_day(storage, ctx, "2026-01-02")
    _write_stale_day(storage, ctx, "2026-01-03")  # stale — must be excluded

    return {"data_days": data_days}


def _call(**kwargs) -> dict:
    return asyncio.run(cache_routes.nautilus_cache_status(**kwargs))


def test_valid_dates_only_stale_excluded(rich_env):
    out = _call(symbol="btcusdt", date_from="2026-01-01", date_to="2026-01-03")

    assert out["cached_days_list"] == ["2026-01-01", "2026-01-02"]
    assert "2026-01-03" not in out["cached_days_list"]  # stale file not counted
    assert out["cached_days"] == 2
    assert out["cached_first_day"] == "2026-01-01"
    assert out["cached_last_day"] == "2026-01-02"


def test_total_size_positive(rich_env):
    out = _call(symbol="btcusdt", date_from="2026-01-01", date_to="2026-01-03")
    # 3 files written (2 valid + 1 stale) → size sums all *.pkl.gz on disk.
    assert out["total_size_mb"] > 0


def test_data_days_list_reflects_parquet_stubs(rich_env):
    out = _call(symbol="btcusdt", date_from="2026-01-01", date_to="2026-01-03")
    assert out["data_days_list"] == rich_env["data_days"]
    assert out["data_days"] == 3
    assert out["data_first_day"] == "2026-01-01"
    assert out["data_last_day"] == "2026-01-03"


def test_missing_is_data_minus_valid_cached(rich_env):
    out = _call(symbol="btcusdt", date_from="2026-01-01", date_to="2026-01-03")
    # data = {01,02,03}, valid cached = {01,02} → missing = {03} (the stale one).
    assert out["missing_days"] == 1
    assert out["missing_examples"] == ["2026-01-03"]


def test_code_hash_warning_true_when_stale_present(rich_env):
    out = _call(symbol="btcusdt", date_from="2026-01-01", date_to="2026-01-03")
    assert out["code_hash_warning"] is True


def test_no_warning_when_all_valid(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    agg_dir = tmp_path / "data" / "btcusdt" / "aggTrades"
    agg_dir.mkdir(parents=True)
    (agg_dir / "2026-01-01.parquet").write_bytes(b"stub")

    cache_dir = tmp_path / "nautilus_cache"
    monkeypatch.setenv("NAUTILUS_CACHE_DIR", str(cache_dir))
    ctx = nautilus_cache.resolve_nautilus_cache_context(
        symbol="btcusdt",
        execution_mode="compat_fixed_slippage",
        actor_plan=nautilus_cache.default_actor_plan_metadata(),
    )
    storage = nautilus_cache.CacheStorage(cache_dir)
    _write_valid_day(storage, ctx, "2026-01-01")

    out = _call(symbol="btcusdt", date_from="2026-01-01", date_to="2026-01-01")
    assert out["code_hash_warning"] is False
    assert out["cached_days_list"] == ["2026-01-01"]
    assert out["missing_days"] == 0


def test_coverage_fields_preserved(rich_env):
    """Existing coverage contract fields must remain intact (backward-compat)."""
    out = _call(symbol="btcusdt", date_from="2026-01-01", date_to="2026-01-03")
    for key in ("uncovered_dates", "build_command", "has_full_coverage", "cache_dir", "symbol"):
        assert key in out
    assert out["nautilus_available"] is True


def test_rich_scan_error_null_on_healthy_cache(rich_env):
    out = _call(symbol="btcusdt", date_from="2026-01-01", date_to="2026-01-03")
    assert out["rich_scan_error"] is None


# ── C2 regression guard: partial-key mismatch must NOT be classified valid ──


def _write_partial_mismatch_day(storage, ctx, date: str) -> None:
    """Same code_hash as ctx (current code) but a DIFFERENT actor_plan_hash.

    Must be excluded from cached_days_list (NOT valid — different build
    context, not "stale code") AND must NOT flip code_hash_warning (its
    code_hash matches current code, it's not "old code"). Regression guard
    for the filename-classification rewrite: with only ONE context in the
    old fixtures, a same-code-hash/different-other-field file could slip
    through as valid because nothing distinguished the fields.
    """
    key = nautilus_cache.CacheKey(
        date=date,
        symbol=ctx.symbol,
        code_hash=ctx.code_hash,
        actor_plan_hash="deadbeefdeadbeef",  # differs from ctx.actor_plan_hash
        execution_mode=ctx.execution_mode,
        engine_order_hash=ctx.engine_order_hash,
    )
    storage.save(nautilus_cache.DayCache(key=key, snapshots=[], total_ticks=0))


def test_actor_plan_hash_mismatch_excluded_from_valid_and_not_stale(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    agg_dir = tmp_path / "data" / "btcusdt" / "aggTrades"
    agg_dir.mkdir(parents=True)
    (agg_dir / "2026-02-01.parquet").write_bytes(b"stub")

    cache_dir = tmp_path / "nautilus_cache"
    monkeypatch.setenv("NAUTILUS_CACHE_DIR", str(cache_dir))
    ctx = nautilus_cache.resolve_nautilus_cache_context(
        symbol="btcusdt",
        execution_mode="compat_fixed_slippage",
        actor_plan=nautilus_cache.default_actor_plan_metadata(),
    )
    storage = nautilus_cache.CacheStorage(cache_dir)
    _write_partial_mismatch_day(storage, ctx, "2026-02-01")

    out = _call(symbol="btcusdt", date_from="2026-02-01", date_to="2026-02-01")
    assert out["cached_days_list"] == []
    assert out["cached_days"] == 0
    # Same code_hash as current → NOT "old code" → warning must stay False.
    assert out["code_hash_warning"] is False
    assert out["missing_days"] == 1


def test_engine_order_hash_mismatch_excluded_from_valid(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    agg_dir = tmp_path / "data" / "btcusdt" / "aggTrades"
    agg_dir.mkdir(parents=True)
    (agg_dir / "2026-02-02.parquet").write_bytes(b"stub")

    cache_dir = tmp_path / "nautilus_cache"
    monkeypatch.setenv("NAUTILUS_CACHE_DIR", str(cache_dir))
    ctx = nautilus_cache.resolve_nautilus_cache_context(
        symbol="btcusdt",
        execution_mode="compat_fixed_slippage",
        actor_plan=nautilus_cache.default_actor_plan_metadata(),
    )
    storage = nautilus_cache.CacheStorage(cache_dir)
    key = nautilus_cache.CacheKey(
        date="2026-02-02",
        symbol=ctx.symbol,
        code_hash=ctx.code_hash,
        actor_plan_hash=ctx.actor_plan_hash,
        execution_mode=ctx.execution_mode,
        engine_order_hash="0ldh4sh0ldh4sh00",  # differs from ctx.engine_order_hash
    )
    storage.save(nautilus_cache.DayCache(key=key, snapshots=[], total_ticks=0))

    out = _call(symbol="btcusdt", date_from="2026-02-02", date_to="2026-02-02")
    assert out["cached_days_list"] == []
    assert out["code_hash_warning"] is False


# ── Empty / missing cache dir ────────────────────────────────────────────


def test_empty_cache_dir_no_crash(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    agg_dir = tmp_path / "data" / "btcusdt" / "aggTrades"
    agg_dir.mkdir(parents=True)
    (agg_dir / "2026-03-01.parquet").write_bytes(b"stub")

    cache_dir = tmp_path / "nautilus_cache"  # never created — CacheStorage not touched here
    monkeypatch.setenv("NAUTILUS_CACHE_DIR", str(cache_dir))

    out = _call(symbol="btcusdt", date_from="2026-03-01", date_to="2026-03-01")
    assert out["cached_days"] == 0
    assert out["cached_days_list"] == []
    assert out["rich_scan_error"] is None
    assert out["missing_days"] == 1


def test_missing_cache_dir_entirely_no_crash(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    # No data/ dir at all either — fully empty cwd.
    cache_dir = tmp_path / "does_not_exist" / "nautilus_cache"
    monkeypatch.setenv("NAUTILUS_CACHE_DIR", str(cache_dir))

    out = _call(symbol="btcusdt", date_from="2026-03-01", date_to="2026-03-01")
    assert out["cached_days"] == 0
    assert out["rich_scan_error"] is None
    assert out["total_size_mb"] == 0


# ── Corrupt / garbage filename present ───────────────────────────────────


def test_garbage_filename_excluded_no_crash(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    agg_dir = tmp_path / "data" / "btcusdt" / "aggTrades"
    agg_dir.mkdir(parents=True)
    (agg_dir / "2026-04-01.parquet").write_bytes(b"stub")

    cache_dir = tmp_path / "nautilus_cache"
    cache_dir.mkdir(parents=True)
    monkeypatch.setenv("NAUTILUS_CACHE_DIR", str(cache_dir))

    # Garbage: doesn't match the 6-segment CacheKey.file_name() shape at all.
    (cache_dir / "totally_not_a_cache_key.pkl.gz").write_bytes(b"garbage")
    # Also a name with the right segment count but non-date first segment —
    # still must not crash the (filename-only) classifier.
    (cache_dir / "not-a-date__BTCUSDT__aaa__bbb__ccc__ddd.pkl.gz").write_bytes(b"garbage")

    out = _call(symbol="btcusdt", date_from="2026-04-01", date_to="2026-04-01")
    assert out["cached_days"] == 0
    assert out["cached_days_list"] == []
    assert out["rich_scan_error"] is None  # filename parse failures don't raise
    assert out["missing_days"] == 1
    # A 6-segment name whose first segment is NOT a real date must be excluded
    # from BOTH lists — not misclassified as stale (which would raise a false
    # "artefactos stale en disco" warning). Regression guard for the classifier.
    assert out["code_hash_warning"] is False


def test_invalid_date_range_returns_degraded_not_500(rich_env):
    # Malformed date_from from the UI free-text field must degrade to a 200-shape
    # error payload, never raise (which FastAPI would surface as a 500 on the
    # 2-8s-polled endpoint).
    out = _call(symbol="btcusdt", date_from="not-a-date", date_to="2026-04-01")
    assert "error" in out and out["error"]
    assert out["has_full_coverage"] is False
    assert out["uncovered_dates"] == []
    # Rich fields still present (never 500).
    assert "cached_days_list" in out and "data_days_list" in out


# ── Degraded branch: classification raises a non-import exception ────────


def test_classify_raises_generic_exception_returns_degraded(rich_env, monkeypatch):
    def _boom(cache_dir, symbol):
        raise OSError("simulated unwritable NAUTILUS_CACHE_DIR")

    # nautilus_cache_status calls the module-level _classify_nautilus_cache —
    # patch it directly in cache_routes' own namespace (it is called as a
    # plain module-level function, not via a lazy in-body import).
    monkeypatch.setattr(cache_routes, "_classify_nautilus_cache", _boom)

    out = _call(symbol="btcusdt", date_from="2026-01-01", date_to="2026-01-03")
    assert out["error"] == "simulated unwritable NAUTILUS_CACHE_DIR"
    assert out["has_full_coverage"] is False
    assert out["nautilus_available"] is True
    assert "cached_days_list" in out  # rich fields still present, never raises


# ── B4 (cribado-r3-residual-seams) — coverage_method honesty label ─────────
# Label-only: every response branch must carry "coverage_method":
# "filename_estimate" — an explicit honesty flag (zero behavior/perf change)
# so callers can never mistake this filename-only classification for
# content-verified coverage.


def test_nautilus_status_payload_carries_coverage_method_label(rich_env):
    """Success branch."""
    out = _call(symbol="btcusdt", date_from="2026-01-01", date_to="2026-01-03")
    assert out["coverage_method"] == "filename_estimate"


def test_nautilus_status_coverage_method_present_on_import_error_branch(rich_env, monkeypatch):
    def _boom_import(cache_dir, symbol):
        raise ImportError("simulated nautilus_trader unavailable")

    monkeypatch.setattr(cache_routes, "_classify_nautilus_cache", _boom_import)

    out = _call(symbol="btcusdt", date_from="2026-01-01", date_to="2026-01-03")
    assert out["nautilus_available"] is False
    assert out["coverage_method"] == "filename_estimate"


def test_nautilus_status_coverage_method_present_on_generic_exception_branch(rich_env, monkeypatch):
    def _boom(cache_dir, symbol):
        raise OSError("simulated unwritable NAUTILUS_CACHE_DIR")

    monkeypatch.setattr(cache_routes, "_classify_nautilus_cache", _boom)

    out = _call(symbol="btcusdt", date_from="2026-01-01", date_to="2026-01-03")
    assert out["coverage_method"] == "filename_estimate"


def test_nautilus_status_coverage_method_present_on_bad_date_range_branch(rich_env):
    out = _call(symbol="btcusdt", date_from="not-a-date", date_to="2026-04-01")
    assert out["coverage_method"] == "filename_estimate"


# ── FIX A: uncovered_dates/build_command now filename-derived (no storage.load) ──


def test_uncovered_dates_filename_derived_and_build_command_matches_canonical(rich_env):
    # rich_env writes valid days 2026-01-01 and 2026-01-02, and a stale
    # 2026-01-03. Requesting a range that extends past the stale day makes
    # 2026-01-03 AND 2026-01-04 uncovered (stale never counts as covered).
    out = _call(symbol="btcusdt", date_from="2026-01-01", date_to="2026-01-04")

    assert out["uncovered_dates"] == ["2026-01-03", "2026-01-04"]
    assert out["has_full_coverage"] is False
    # Canonical format mirrors CacheCoverageReport.build_command in
    # backend_nautilus/backtest/cache.py for the uncovered sub-range, no
    # imbalance-warmup flag (status route never enables it).
    assert out["build_command"] == (
        "python scripts/build_cache_nautilus.py --from 2026-01-03 --to 2026-01-04"
    )


def test_full_coverage_build_command_uses_requested_range(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    agg_dir = tmp_path / "data" / "btcusdt" / "aggTrades"
    agg_dir.mkdir(parents=True)
    (agg_dir / "2026-05-01.parquet").write_bytes(b"stub")

    cache_dir = tmp_path / "nautilus_cache"
    monkeypatch.setenv("NAUTILUS_CACHE_DIR", str(cache_dir))
    ctx = nautilus_cache.resolve_nautilus_cache_context(
        symbol="btcusdt",
        execution_mode="compat_fixed_slippage",
        actor_plan=nautilus_cache.default_actor_plan_metadata(),
    )
    storage = nautilus_cache.CacheStorage(cache_dir)
    _write_valid_day(storage, ctx, "2026-05-01")

    out = _call(symbol="btcusdt", date_from="2026-05-01", date_to="2026-05-01")
    assert out["uncovered_dates"] == []
    assert out["has_full_coverage"] is True
    assert out["build_command"] == (
        "python scripts/build_cache_nautilus.py --from 2026-05-01 --to 2026-05-01"
    )


# ── FIX B: _data_days_for failure must degrade, never 500 ────────────────


def test_data_days_for_failure_degrades_gracefully(rich_env, monkeypatch):
    def _boom(symbol):
        raise OSError("simulated data/ dir unreadable (removable volume gone)")

    monkeypatch.setattr(cache_routes, "_data_days_for", _boom)

    out = _call(symbol="btcusdt", date_from="2026-01-01", date_to="2026-01-03")
    # Route itself must not raise — 200-shape response with rich_scan_error set.
    assert out["rich_scan_error"] is not None
    assert "simulated data/ dir unreadable" in out["rich_scan_error"]
    assert out["data_days"] == 0
    assert out["data_days_list"] == []
    # Cache-side classification is independent of data/ — still populated.
    assert out["cached_days_list"] == ["2026-01-01", "2026-01-02"]
