#!/usr/bin/env python3
"""Build indicator stream cache for Nautilus backtester.

Replays aggTrades through the Nautilus engine once, capturing registry
snapshots at 5m bar intervals. Subsequent strategy evaluations can load
the cache and skip tick-by-tick actor dispatch — ~50-200x faster.

Architecture:
  Replay ticks through all needed actors ONCE
    → Capture registry snapshots at each 5m bar close
    → Save as compressed day files (YYYY-MM-DD.pkl.gz)

Usage:
  python scripts/build_cache_nautilus.py --from 2026-01-01 --to 2026-06-30
  python scripts/build_cache_nautilus.py --from 2026-03-01 --to 2026-03-15 --strategy momentum_long

The strategy argument is optional metadata for operator traceability. Slice A
always builds with the full canonical actor plan so the cache key and payload do
not falsely validate a strategy-specific partial actor set as reusable cache.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

_log = logging.getLogger(__name__)

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(_SCRIPT_DIR)
# Derived from the repo root (not hardcoded to a single developer's clone
# path) — NAUTILUS_ROOT and PROJECT_ROOT are the same checkout here; kept as
# a separate name for parity with other entrypoints' sys.path wiring.
NAUTILUS_ROOT = PROJECT_ROOT

for _p in [NAUTILUS_ROOT, PROJECT_ROOT]:
    if _p in sys.path:
        sys.path.remove(_p)
sys.path.insert(0, NAUTILUS_ROOT)
sys.path.insert(0, PROJECT_ROOT)

# Windows consoles default to cp1252 and crash on the Unicode glyphs this script
# prints (→, ✓, etc.). Force UTF-8 so the operator can build the cache on Windows.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Build Nautilus indicator stream cache",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--from", dest="date_from", required=True, help="Start date YYYY-MM-DD")
    p.add_argument("--to", dest="date_to", required=True, help="End date YYYY-MM-DD")
    p.add_argument("--strategy", default=None, help="Strategy name (optional, for targeted actor set)")
    p.add_argument("--symbol", default="btcusdt")
    p.add_argument("--data-dir", default=os.path.join(PROJECT_ROOT, "data"))
    p.add_argument("--strategies-dir", default=os.path.join(PROJECT_ROOT, "backend", "signals", "strategies"))
    p.add_argument("--cache-dir", default=os.path.join(PROJECT_ROOT, "data", "nautilus_indicator_cache", "btcusdt_precise"))
    p.add_argument("--chunk-days", type=int, default=30, help="Days per continuous chunk. Default: 30")
    p.add_argument(
        "--warmup-days",
        type=int,
        default=60,
        help=(
            "Warmup days before each chunk. Default: 60 (ADR-0012 — rescues "
            "atr/rsi/dmi_1D, sma_1D_50, ema_1D_20/keltner_1D_*, changepoint_*_4h, "
            "ema_4h_50, ema_1h_200, adx_4h, macd*_4h. Does NOT rescue "
            "ema_4h_200/ema_1D_200/ema_1D_50/macd*_1D/adx_1D/changepoint_*_1D — "
            "those stay masked (None) regardless per the ADR-0012 convergence "
            "gate; see docs/ADR/ADR-0012-highTF-cache-convergence-mask.md). "
            "NOTE: chunk boundaries should stay warmup+chunk aligned — see the "
            "range-driver warning below if you override this."
        ),
    )
    p.add_argument(
        "--warmup-before-from",
        type=int,
        default=0,
        help=(
            "Inject N warmup days BEFORE --from into chunk 0. Used by the range "
            "driver so a continuation sub-range's first chunk seeds WARM, "
            "matching a direct contiguous CLI build. Default 0 = cold chunk 0 "
            "(true range edge)."
        ),
    )
    p.add_argument(
        "--imbalance-warmup-days",
        type=int,
        default=0,
        help=(
            "Opt-in Imbalance aggTrades pre-start warmup lookback in UTC days. "
            "Default 0 keeps cold behavior."
        ),
    )
    p.add_argument(
        "--workers",
        type=int,
        default=min(8, os.cpu_count() or 4),
        help=(
            "Parallel worker processes (default: min(8, cpu_count)). "
            "Each worker builds one independent chunk in its own process — "
            "Windows spawn-safe. At --workers 1 behavior is identical to the "
            "previous sequential implementation."
        ),
    )
    p.add_argument("--verbose", "-v", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="Show plan without executing")
    p.add_argument("--force", action="store_true", help="Re-convert already cached days")
    p.add_argument(
        "--no-checkpoint", action="store_true",
        help=(
            "Disable per-day state checkpoints. By default, after every replayed day "
            "(warmup included) the actors' state is written atomically to "
            "<cache-dir>/_checkpoints/<chunk_start>__<chunk_end>.ckpt and a later run of "
            "the same chunk resumes from the next day instead of replaying the whole "
            "chunk + warmup. A checkpoint from a different code/plan/chunk/cache-dir is "
            "refused, renamed *.stale and the chunk starts fresh. Deleted when the chunk completes."
        ),
    )
    p.add_argument("--checkpoint-dir", default=None, help="Directory for state checkpoints (default: <cache-dir>/_checkpoints)")
    p.add_argument(
        "--memory-pause-gib", type=float, default=0.0,
        help=(
            "Memory backpressure: before loading each day, if available RAM is below this many "
            "GiB, PAUSE (do not allocate) instead of aborting. 0 = disabled (default)."
        ),
    )
    p.add_argument(
        "--memory-resume-gib", type=float, default=0.0,
        help="Resume only once available RAM is >= this many GiB (must be >= --memory-pause-gib; hysteresis).",
    )
    p.add_argument("--memory-poll-s", type=float, default=15.0, help="Seconds between memory checks while paused. Default: 15")
    p.add_argument(
        "--memory-pause-max-s", type=float, default=3600.0,
        help="Abort the chunk if paused longer than this (the checkpoint already on disk is complete). Default: 3600",
    )
    p.add_argument(
        "--allow-partial",
        action="store_true",
        help=(
            "Exit 0 even when some days were skipped (missing parquet) or failed "
            "(replay exception) during this run. Without this flag, any gap makes "
            "the CLI exit non-zero so a partial build is never mistaken for a "
            "complete one."
        ),
    )
    p.add_argument(
        "--verify-parity",
        action="store_true",
        help=(
            "JD-A-R5 M1b: after building, run the REAL signal-parity gate "
            "(backend_nautilus.backtest.cache_verify.compare_entry_times) on a "
            "small set of canary strategies over ONE built day (the last "
            "requested date that ACTUALLY has a cached artifact -- not "
            "necessarily the last requested date; with --allow-partial and a "
            "trailing gap, the canary falls back to the last day that was "
            "really cached, and is skipped with a warning only if no "
            "requested day has an artifact at all), and FAIL the build "
            "(non-zero exit) if any canary's entry timestamps diverge between "
            "the cache-eval path and a fresh compat replay. Default OFF -- "
            "and this script runs NO other verification by default either (a "
            "loud warning prints at build start when this flag is absent). "
            "spot_check_day_against_fresh (snapshot-vs-snapshot, itself blind "
            "to evaluator-lane bugs -- see cache_verify.py's module "
            "docstring) is NOT always-on anywhere: it is a SEPARATE opt-in "
            "--spot-check flag on scripts/build_cache_range_driver.py, also "
            "default OFF. compare_entry_times drives a real fresh engine "
            "replay per canary strategy and is comparatively slow, so this "
            "stays opt-in rather than on-by-default. See "
            "docs/NAUTILUS_BACKTESTER_USAGE.md."
        ),
    )
    p.add_argument(
        "--verify-parity-strategy",
        dest="verify_parity_strategies",
        action="append",
        default=None,
        help=(
            "Canary strategy name for --verify-parity (repeatable). Defaults to "
            "a small built-in canary set when --verify-parity is passed without "
            "this flag."
        ),
    )
    p.add_argument(
        "--allow-vacuous",
        action="store_true",
        help=(
            "C1 (cribado-r2-sibling-paths): acknowledge a --verify-parity "
            "canary that books ZERO entries in BOTH lanes (cache-eval and "
            "fresh compat replay) on the selected canary day/strategy(ies) "
            "-- an empty-vs-empty comparison is trivially 'matching' but "
            "certifies nothing. Default OFF, so a genuinely vacuous canary "
            "day still fails loud (SignalParityError) unless the operator "
            "explicitly passes this flag to proceed (e.g. a deliberately "
            "quiet canary day where no other day is available). No effect "
            "without --verify-parity."
        ),
    )
    return p.parse_args()


# JD-A-R5 M1b: default canary strategy set used by --verify-parity when the
# operator does not pass --verify-parity-strategy explicitly. Kept small (real
# fresh-engine replays per canary — see the flag's help text) but non-trivial
# (a strategy that actually books trades, not a 0-signal no-op) so a genuine
# evaluator-lane divergence has a chance to surface.
DEFAULT_PARITY_CANARY_STRATEGIES = ["05152026_diagnostic_vwap_tap_fidelity"]


def _run_parity_canary(
    *,
    canary_strategies: list[str],
    date: str,
    cache_dir: str,
    data_dir: str,
    strategies_dir: str,
    symbol: str = "btcusdt",
    imbalance_warmup_enabled: bool = False,
    imbalance_warmup_lookback_days: int = 0,
    allow_vacuous: bool = False,
) -> None:
    """Run the REAL signal-parity gate (JD-A-R5 M1b) on each canary strategy
    over a single built day, raising ``SignalParityError`` if ANY canary's
    entry timestamps diverge between the cache-eval path and a fresh compat
    replay.

    ``spot_check`` (snapshot-vs-snapshot, blind to evaluator-lane bugs — see
    ``cache_verify.py``'s module docstring) is a SEPARATE opt-in flag
    (``--spot-check`` on ``scripts/build_cache_range_driver.py``, default
    OFF) — it is NOT always-on anywhere, and this function has no relation
    to it. ``compare_entry_times`` drives a real fresh ``BacktestEngine``
    replay per canary strategy, so this is deliberately opt-in
    (``--verify-parity``), never run on every build.

    WU6 (cribado-cache-hardening): *imbalance_warmup_enabled* /
    *imbalance_warmup_lookback_days* MUST mirror THIS build's own
    ``--imbalance-warmup-days`` config (see ``main()``'s call site) — otherwise
    ``compare_entry_times``'s internal ``chunk_start_day`` resolution resolves
    a ``CacheContext`` that never matches the artifact this build just wrote,
    and the canary spuriously falls back to the legacy fail-closed path (see
    ``cache_verify.py::_resolve_chunk_start_day`` docstring and
    ``test_cache_r5_suspect_imbalance_warmup_hardcode.py``).

    C1 (cribado-r2-sibling-paths): a canary day/strategy combo that books
    ZERO entries in BOTH lanes makes ``EntryTimesParityResult.matches``
    trivially ``True`` (``[] == []``) — the gate "passes" while comparing
    nothing. After the per-canary mismatch check, this also fails loudly
    (``allow_vacuous=False`` default) when EVERY canary produced zero entries
    across BOTH lanes on *date* — an empty-vs-empty certification is not a
    real parity pass. Pass ``allow_vacuous=True`` to acknowledge and proceed
    anyway (e.g. a deliberately quiet canary day).
    """
    from backend_nautilus.backtest.cache_verify import SignalParityError, compare_entry_times

    mismatches: list[str] = []
    total_entries = 0
    for strategy_name in canary_strategies:
        result = compare_entry_times(
            strategy_name,
            date_from=date,
            date_to=date,
            cache_dir=Path(cache_dir),
            data_dir=Path(data_dir),
            strategies_dir=strategies_dir,
            symbol=symbol,
            imbalance_warmup_enabled=imbalance_warmup_enabled,
            imbalance_warmup_lookback_days=imbalance_warmup_lookback_days,
        )
        total_entries += len(result.cache_entry_records) + len(result.fresh_entry_records)
        if not result.matches:
            # JD-A-004: only_in_cache/only_in_fresh are TIMESTAMP diffs — a
            # same-ts direction (LONG<->SHORT) or entry_price swap (exactly
            # the class M2's .matches was widened to catch) leaves BOTH of
            # those empty, so surfacing only them makes the exact failure
            # class this gate exists for undiagnosable. Also print
            # direction_mismatches/price_mismatches so a same-ts swap is
            # visible in the failure message.
            detail = (
                f"{strategy_name}: only_in_cache={result.only_in_cache} "
                f"only_in_fresh={result.only_in_fresh}"
            )
            if result.direction_mismatches:
                detail += f" direction_mismatches={result.direction_mismatches}"
            if result.price_mismatches:
                detail += f" price_mismatches={result.price_mismatches}"
            if result.count_mismatches:
                # JD-A-B1/JD-B-001: a same-ts UNEQUAL-COUNT divergence (e.g.
                # cache=2/fresh=1 trades at the same entry_time) leaves
                # only_in_cache, only_in_fresh, direction_mismatches AND
                # price_mismatches all empty (the timestamp sets match, and
                # there's no same-position pair to diff) -- without this, that
                # failure class prints as a blank/undiagnosable message.
                detail += f" count_mismatches={result.count_mismatches}"
            mismatches.append(detail)

    if mismatches:
        raise SignalParityError(
            "JD-A-R5 M1b --verify-parity: signal-parity gate FAILED for "
            f"{len(mismatches)}/{len(canary_strategies)} canary strategy/ies "
            f"on {date}:\n  " + "\n  ".join(mismatches)
        )

    # C1 (cribado-r2-sibling-paths): 0 entries in BOTH lanes across EVERY
    # canary is not a real parity pass — [] == [] certifies nothing.
    if total_entries == 0 and not allow_vacuous:
        raise SignalParityError(
            "parity canary VACUOUS: 0 entries in both lanes across all "
            f"{len(canary_strategies)} canary strategy/ies on {date} — "
            "empty-vs-empty is not a parity pass. Pick a canary that books "
            "trades on this day, or pass allow_vacuous=True to acknowledge."
        )


def _select_canary_date(days: list[tuple[str, int]], cache_dir: str, cache_context) -> str | None:
    """Return the last (by requested order) day among ``days`` that actually
    has a cached, READABLE, and ALIVE artifact for ``cache_context``, or
    ``None`` if none do.

    JD-A-R5/JD-B-R5 M1b fix: replaces the old ``days[-1][0]`` (last REQUESTED
    day, which may be unbuilt under ``--allow-partial``) — see the call site
    in ``main()`` for the full rationale.

    G4 (cribado-r2-sibling-paths): a candidate day must ALSO pass readability
    (``not storage._is_corrupt(...)``) and aliveness (``not
    is_dead_day(day.snapshots)``) — a corrupt-but-present or dead-but-
    readable artifact was previously selected as the parity canary target,
    producing either a confusing load failure or a trivially-vacuous
    comparison instead of a real fidelity signal. Reuses the same aliveness
    predicate the skip-guard already relies on (``is_dead_day``), no drift.
    """
    from backend_nautilus.backtest.cache import CacheKey, CacheStorage, is_dead_day

    storage = CacheStorage(Path(cache_dir))
    for day_str, _ in reversed(days):
        key = CacheKey.from_context(cache_context, date=day_str)
        if not storage.exists(key):
            continue
        path = storage._read_path_for(key)
        if storage._is_corrupt(path):
            continue
        day = storage.load(key)
        if day is None:
            continue
        if is_dead_day(day.snapshots):
            continue
        return day_str
    return None


from backend_nautilus.backtest.cache_build_core import chunk_with_warmup, enumerate_days, finalize_engine, replay_one_day

# Thin re-exports (PR1 — design D1/CORE extraction). Kept as module-level
# names because test_chunk_warmup_boundary.py imports these names directly
# from scripts.build_cache_nautilus; the actual implementation now lives in
# backend_nautilus.backtest.cache_build_core (shared with the facade) and
# must stay module-level + picklable for multiprocessing.Pool spawn workers.
_parse_dates = enumerate_days
_chunk_days = chunk_with_warmup


@dataclass(eq=False)
class BuildChunkResult:
    """Honest outcome of one ``_build_chunk()`` call (PR2.5 — Item B CLI gap).

    Subscriptable/iterable as a 3-tuple ``(days_cached, total_ticks, elapsed_seconds)``
    for backward compatibility with existing callers (``_build_chunk_worker`` and
    any direct unpacking), while also exposing named honesty counters so missing
    parquet days and per-day replay exceptions are countable instead of silently
    vanishing via a bare ``continue``.

    Field name ``days_skipped_missing_parquet`` is the PR2-unified canonical name,
    matching ``CacheBuildReport`` (the facade's equivalent dataclass in
    ``backend_nautilus/backtest/nautilus_cache.py``) and the ``cache-resilience``
    spec. The old name ``days_skipped_missing_data`` is kept as a read-only
    back-compat property alias in case any out-of-repo tooling reads it directly.
    """

    days_cached: int = 0
    total_ticks: int = 0
    elapsed_seconds: float = 0.0
    days_skipped_missing_parquet: int = 0
    days_failed: int = 0
    errors: list[str] = field(default_factory=list)
    # WU4 (cribado-cache-hardening, CR-8): dates INSIDE this chunk's WARMUP
    # window (not requested save days) whose aggTrades parquet was missing.
    # Same "family" as days_skipped_missing_parquet (structured disclosure,
    # not silently dropped) but deliberately a SEPARATE field — warmup-day
    # gaps must not inflate days_skipped_missing_parquet/is_partial/exit-code
    # (those only count REQUESTED days, per the R4 fix above), yet a
    # discontinuous warmup window is still a real fidelity-relevant fact that
    # must be disclosed on the build result rather than console-log-only.
    warmup_days_missing_parquet: list[str] = field(default_factory=list)

    @property
    def days_skipped_missing_data(self) -> int:
        """Back-compat read-only alias for ``days_skipped_missing_parquet`` (PR2 rename)."""
        return self.days_skipped_missing_parquet

    @property
    def warmup_days_skipped_missing_parquet(self) -> int:
        """Count form of ``warmup_days_missing_parquet`` (CR-8 counter family)."""
        return len(self.warmup_days_missing_parquet)

    @property
    def is_complete(self) -> bool:
        """True when this chunk had no missing-data skips and no replay failures."""
        return self.days_skipped_missing_parquet == 0 and self.days_failed == 0 and not self.errors

    def __iter__(self):
        return iter((self.days_cached, self.total_ticks, self.elapsed_seconds))

    def __getitem__(self, index):
        return (self.days_cached, self.total_ticks, self.elapsed_seconds)[index]

    def __len__(self) -> int:
        return 3

    def __eq__(self, other):
        if isinstance(other, tuple):
            return (self.days_cached, self.total_ticks, self.elapsed_seconds) == other
        return NotImplemented if not isinstance(other, BuildChunkResult) else (
            self.days_cached == other.days_cached
            and self.total_ticks == other.total_ticks
            and self.elapsed_seconds == other.elapsed_seconds
            and self.days_skipped_missing_parquet == other.days_skipped_missing_parquet
            and self.days_failed == other.days_failed
        )


def _day_cached_with_matching_warmup(
    storage: "CacheStorage",  # noqa: F821 — imported lazily inside _build_chunk
    key: "CacheKey",  # noqa: F821 — imported lazily inside _build_chunk
    *,
    expected_warmup_days: int,
    expected_chunk_start_day: str,
) -> bool:
    """WU11 (cribado-r2-sibling-paths, A2) — re-export delgado del predicado canónico.

    El cuerpo real vive en ``backend_nautilus.backtest.cache.day_cached_with_matching_warmup``
    (design.md Decisión 1, A2) — HOME ÚNICO compartido por el CLI, el facade
    (``nautilus_cache.py``) y el marker del range-driver, para que no puedan
    divergir sobre "¿este día cacheado sigue siendo válido?". Se mantiene este
    nombre a nivel de módulo (mismo patrón que ``_parse_dates = enumerate_days``
    más abajo) porque los tests de RONDA-1 importan
    ``scripts.build_cache_nautilus._day_cached_with_matching_warmup``
    directamente — comportamiento del CLI byte-idéntico al de antes de la
    extracción. Ver el docstring completo (semántica exacta, casos DEFERRED)
    en la implementación canónica.

    Pure function, sin import del engine — se sigue pudiendo llamar desde
    ``_build_chunk`` ANTES de cualquier import pesado del engine, así el
    skip-guard entero se mantiene sys-py testable.
    """
    from backend_nautilus.backtest.cache import day_cached_with_matching_warmup  # noqa: PLC0415 — kept lazy for parity with the rest of this module's engine-free imports

    return day_cached_with_matching_warmup(
        storage,
        key,
        expected_warmup_days=expected_warmup_days,
        expected_chunk_start_day=expected_chunk_start_day,
    )


def _chunk_fully_cached_with_matching_warmup(
    storage: "CacheStorage",  # noqa: F821 — imported lazily inside _build_chunk
    cached_keys: list,
    *,
    expected_warmup_days: int,
    expected_chunk_start_day: str,
) -> bool:
    """WU3 (cribado-cache-hardening) chunk-level skip-guard predicate.

    Returns True only when EVERY key in *cached_keys* satisfies
    ``_day_cached_with_matching_warmup`` (FIX 1, JD round-1: extracted so the
    chunk-level guard and the per-day save-skip guard share ONE predicate —
    see that function's docstring).
    """
    for key in cached_keys:
        if not _day_cached_with_matching_warmup(
            storage,
            key,
            expected_warmup_days=expected_warmup_days,
            expected_chunk_start_day=expected_chunk_start_day,
        ):
            return False
    return True


_GIB = 1024 ** 3


class MemoryPauseExceeded(RuntimeError):
    """Raised when the memory backpressure wait exceeds --memory-pause-max-s."""


def _available_ram_bytes() -> int:
    """Available physical memory (OS view). Windows: GlobalMemoryStatusEx."""
    if sys.platform == "win32":
        import ctypes

        class _MemoryStatus(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                (n, ctypes.c_ulonglong)
                for n in ("total", "available", "page_total", "page_available",
                          "virtual_total", "virtual_available", "extended")
            ]

        status = _MemoryStatus()
        status.length = ctypes.sizeof(status)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            raise RuntimeError("GlobalMemoryStatusEx failed; cannot measure available RAM")
        return int(status.available)
    import psutil  # non-Windows fallback (installed in .venv-nautilus)

    return int(psutil.virtual_memory().available)


def _validate_memory_args(args: argparse.Namespace) -> None:
    pause = float(getattr(args, "memory_pause_gib", 0.0) or 0.0)
    resume = float(getattr(args, "memory_resume_gib", 0.0) or 0.0)
    if pause > 0 and resume < pause:
        sys.exit("error: --memory-resume-gib must be >= --memory-pause-gib (hysteresis)")


def _wait_for_memory(
    args: argparse.Namespace,
    day_str: str,
    *,
    probe=None,
    sleep=None,
    monotonic=None,
) -> None:
    """S4 memory backpressure, called BEFORE the day's parquet is read.

    Pause (do not allocate the next day) while available RAM < pause threshold;
    resume only once it is >= the resume threshold (hysteresis, so a value
    hovering around one number does not flap). Exceeding the maximum wait
    aborts the chunk with MemoryPauseExceeded — at that point the checkpoint
    written at the start of this iteration is already complete on disk, so the
    loss is bounded by one day, not the whole chunk. Disabled when
    --memory-pause-gib is 0 (default): the probe is never even called.
    """
    pause_gib = float(getattr(args, "memory_pause_gib", 0.0) or 0.0)
    if pause_gib <= 0:
        return
    resume_gib = max(float(getattr(args, "memory_resume_gib", 0.0) or 0.0), pause_gib)
    poll_s = float(getattr(args, "memory_poll_s", 15.0) or 15.0)
    max_s = float(getattr(args, "memory_pause_max_s", 3600.0) or 3600.0)
    probe = probe or _available_ram_bytes
    sleep = sleep or time.sleep
    monotonic = monotonic or time.monotonic

    available = probe()
    if available >= pause_gib * _GIB:
        return
    print(
        f"  [memory] PAUSED before {day_str}: available {available / _GIB:.2f} GiB "
        f"< pause {pause_gib:.2f} GiB (resume at >= {resume_gib:.2f} GiB, "
        f"poll {poll_s:g}s, max {max_s:g}s)",
        flush=True,
    )
    started = monotonic()
    while True:
        waited = monotonic() - started
        if waited > max_s:
            raise MemoryPauseExceeded(
                f"[{day_str}] memory pause exceeded {max_s:g}s: available "
                f"{available / _GIB:.2f} GiB still < resume {resume_gib:.2f} GiB "
                "— chunk aborted BEFORE loading the day; the last checkpoint on disk is complete."
            )
        sleep(poll_s)
        available = probe()
        if available >= resume_gib * _GIB:
            print(
                f"  [memory] RESUMED before {day_str}: available {available / _GIB:.2f} GiB "
                f"after {monotonic() - started:g}s",
                flush=True,
            )
            return


def _checkpoint_path(args: argparse.Namespace, chunk_days: list[tuple[str, int]]) -> Path | None:
    """Where this chunk's state checkpoint lives, or None when disabled.

    Default: ``<cache_dir>/_checkpoints/<chunk_start>__<chunk_end>.ckpt``.
    ``--checkpoint-dir`` overrides the directory; ``--no-checkpoint`` disables.
    Both are read with ``getattr`` so older callers (tests building a bare
    ``argparse.Namespace``) keep their previous behaviour.
    """
    if getattr(args, "no_checkpoint", False) or not chunk_days:
        return None
    base = getattr(args, "checkpoint_dir", None)
    directory = Path(base) if base else Path(args.cache_dir) / "_checkpoints"
    return directory / f"{chunk_days[0][0]}__{chunk_days[-1][0]}.ckpt"


def _checkpoint_context(cache_context, args: argparse.Namespace, chunk_days, chunk_warmup_count: int, save_from_day: str):
    """Exact identity a checkpoint must match to be resumed (S3)."""
    from backend_nautilus.backtest.state_checkpoint import CheckpointContext

    return CheckpointContext(
        code_hash=cache_context.code_hash,
        actor_plan_hash=cache_context.actor_plan_hash,
        execution_mode=cache_context.execution_mode,
        engine_order_hash=cache_context.engine_order_hash,
        symbol=str(args.symbol),
        chunk_start_day=chunk_days[0][0],
        chunk_end_day=chunk_days[-1][0],
        chunk_days=tuple(d for d, _ in chunk_days),
        chunk_warmup_count=int(chunk_warmup_count),
        save_from=str(save_from_day or ""),
        cache_dir=str(Path(args.cache_dir).resolve()),
        data_dir=str(Path(args.data_dir).resolve()),  # JD-A-002
    )


def _input_fingerprint(args: argparse.Namespace, chunk_days, upto_index: int) -> str:
    """JD-A-002: identity of the aggTrades parquets already replayed (indices < upto_index).

    sha256 over one 'relative_path:size:mtime_ns' line per existing parquet; a
    replaced/corrected input file changes it and the checkpoint is refused.
    """
    import hashlib

    root = Path(args.data_dir)
    digest = hashlib.sha256()
    for day_str, _ in chunk_days[:max(0, int(upto_index))]:
        rel = Path(args.symbol) / "aggTrades" / f"{day_str}.parquet"
        p = root / rel
        if p.exists():
            st = p.stat()
            digest.update(f"{rel.as_posix()}:{st.st_size}:{st.st_mtime_ns}\n".encode("utf-8"))
    return digest.hexdigest()


def _build_chunk(
    chunk_days: list[tuple[str, int]],
    save_from_day: str,
    args: argparse.Namespace,
) -> BuildChunkResult:
    """Replay a chunk of days through the Nautilus engine and capture snapshots.

    Returns a ``BuildChunkResult`` — unpacks as the legacy 3-tuple
    ``(days_cached, total_ticks, elapsed_seconds)`` for existing callers, and also
    exposes ``days_skipped_missing_parquet`` / ``days_failed`` / ``errors`` so the CLI
    can report and exit honestly on a partial build instead of silently returning
    a result indistinguishable from a complete one.

    The chunk-level skip guard (WS-A.1) resolves save_dates and the canonical
    cache context BEFORE importing or building the engine.  If all save-days
    already exist under the current canonical key and --force is not set, the
    function returns a clean (no skips/failures) result immediately without
    spawning actors or replaying any ticks.  --force bypasses the guard
    unconditionally.
    """
    from backend_nautilus.backtest.cache import (
        CacheDeadDayError,
        CacheStorage,
        CacheKey,
        DayCache,
        RegistrySnapshot,
        actor_plan_with_imbalance_warmup,
        is_dead_day,
        resolve_nautilus_cache_context,
    )
    from backend_nautilus.backtest.actor_planner import full_actor_plan
    from backend_nautilus.backtest.cache_build_core import assert_full_canonical_plan

    # ── Chunk-level skip guard (WS-A.1) ──────────────────────────────────────
    # Compute save_dates and resolve the canonical cache context ABOVE the engine
    # build so we can skip tick-by-tick replay when all days are already cached.
    save_dates: set[str] = set()
    first_save_ms = 0
    if save_from_day:
        save_dt = datetime.strptime(save_from_day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        first_save_ms = int(save_dt.timestamp() * 1000)
    for d, _ in chunk_days:
        d_ms = int(datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)
        if first_save_ms == 0 or d_ms >= first_save_ms:
            save_dates.add(d)

    # F1 fix: the TRUE per-chunk injected warmup count (leading days in
    # chunk_days that are NOT part of the requested save_dates range) — NOT
    # the raw configured args.warmup_days parameter. This is data-driven
    # (never index-based): chunk 0 is cold (count 0) for a direct/facade build
    # and for the range driver's FIRST sub-range, but a CONTINUATION sub-range
    # (R1-001, --warmup-before-from > 0) legitimately gives chunk 0 a warmup
    # prefix, so save_dates excludes those leading days and the count is
    # warmup_before_first, not 0. Do NOT reintroduce an `i == 0 → assume cold`
    # shortcut. Derived locally from data already present — no signature change
    # across the multiprocessing.Pool pickling boundary.
    chunk_warmup_count = len(chunk_days) - len(save_dates)

    plan = full_actor_plan()
    assert_full_canonical_plan(plan)  # guard (A2): raises CacheBuildPlanError si el plan no es full-canonical
    # cache_verify.py también llama full_actor_plan() pero es read-only (no escribe cache)
    # — el guard se omite deliberadamente allí (ver design §4 / spec escenario read-only).
    actor_plan_metadata = actor_plan_with_imbalance_warmup(
        {
            "runtime_plan": "full_canonical",
            "plan_source": "actor_planner.full_actor_plan",
            "plan": plan.to_metadata(),
        },
        enabled=args.imbalance_warmup_days > 0,
        lookback_days=args.imbalance_warmup_days,
    )
    cache_context = resolve_nautilus_cache_context(
        symbol=args.symbol,
        execution_mode="compat_fixed_slippage",
        actor_plan=actor_plan_metadata,
    )
    storage = CacheStorage(Path(args.cache_dir))

    if not args.force and save_dates:
        cached_keys = [CacheKey.from_context(cache_context, date=d) for d in save_dates]
        # R3: a save-day only counts as "already cached" when its canonical
        # file exists AND is readable. A corrupt-but-present artifact (e.g. a
        # truncated write) must fall through to a full rebuild instead of being
        # silently mistaken for complete coverage. This reuses the same
        # readability primitive as check_integrity() (DRY) and does NOT impose
        # any warmup/schema minimum — readability only.
        #
        # WU3 (cribado-cache-hardening): readability alone is not enough —
        # the stored artifact's warmup_days/chunk_start_day metadata must
        # also match THIS chunk's requested values, or a differently-warmed
        # artifact (e.g. an operator re-running with --warmup-days 30
        # without any code change) would be silently reused as "current".
        all_cached = _chunk_fully_cached_with_matching_warmup(
            storage,
            cached_keys,
            expected_warmup_days=chunk_warmup_count,
            expected_chunk_start_day=chunk_days[0][0],
        )
        if all_cached:
            if args.verbose:
                print(f"  [skip] All {len(save_dates)} save-day(s) already cached (matching warmup) — skipping engine build")
            return BuildChunkResult()
    # ── end skip guard ────────────────────────────────────────────────────────

    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.registry.adapter import RegistryAdapter

    from nautilus_trader.backtest.config import BacktestEngineConfig
    from nautilus_trader.backtest.engine import BacktestEngine
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.enums import AccountType, OmsType
    from nautilus_trader.model.identifiers import InstrumentId, TraderId, Venue
    from nautilus_trader.model.objects import Money
    from decimal import Decimal

    import pandas as pd

    from backend_nautilus.data.catalog_helpers import BarCarry, make_instrument, trade_ticks_from_df, bars_from_df
    from backend_nautilus.backtest.bar_snapshot_actor import BarSnapshotActor
    from backend_nautilus.backtest.cache_verify import _pin_log_guard

    DATA_DIR = Path(args.data_dir)
    INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    STRATEGIES_DIR = args.strategies_dir

    registry = RegistryAdapter()
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)

    config = BacktestConfig(
        strategy_file=STRATEGIES_DIR,
        strategy_name=args.strategy or "",
        date_from=chunk_days[0][0],
        date_to=chunk_days[-1][0],
        mode="precise",
        execution_mode="compat_fixed_slippage",
        initial_capital=500.0,
        leverage=5,
        slippage_pct=0.01,
        taker_fee=0.00055,
        data_dir=str(DATA_DIR),
        imbalance_warmup_enabled=args.imbalance_warmup_days > 0,
        imbalance_warmup_lookback_days=args.imbalance_warmup_days,
    )

    actors, strat = build_raw_actors_and_strategy(
        registry=registry, data_dir=DATA_DIR, instrument_id=INSTRUMENT_ID,
        replay_start_ms=chunk_days[0][1], strategies_dir=STRATEGIES_DIR,
        backtest_config=config, live_mode=False, verbose=args.verbose,
        actor_plan=plan, cache_build=True,
    )

    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId("RTB-CACHE-001"),
        logging=LoggingConfig(log_level="ERROR"),
    ))
    # JD-A-R5 FIX M1a / R1-008: pin this engine's LogGuard for the process
    # lifetime, mirroring nautilus_cache.py::build_nautilus_cache's FIX 1b (R4).
    # This CLI builds ONE BacktestEngine PER CHUNK, and multi-chunk single-process
    # builds (sequential workers==1, or a multiprocessing.Pool worker process
    # reused across more than one chunk when n_chunks>workers) construct a SECOND
    # engine in the same process. Without the pin, disposing this engine can leave
    # is_logging_initialized() False for the rest of the process, reopening a
    # Rust-side logging panic for any LATER BacktestEngine (subsequent chunk, or
    # cache_verify's spot-check engine). No fidelity impact — crash-hygiene only.
    # Pinning here makes the FIRST engine built in this process the one that pins
    # process-wide, independent of that engine's own dispose/GC timing. The shared
    # helper (imported above at function top) is idempotent — first call wins — so
    # calling it here AND in the facade is safe. See
    # backend_nautilus/tests/test_cache_r5_m1a_cli_build_chunk_log_guard_pin.py.
    _pin_log_guard(engine)
    engine.add_venue(
        venue=Venue("BINANCE"), oms_type=OmsType.NETTING, account_type=AccountType.MARGIN,
        base_currency=USDT, starting_balances=[Money(500.0, USDT)],
        default_leverage=Decimal("5"),
    )
    snapper = BarSnapshotActor(registry, INSTRUMENT_ID)
    engine.add_instrument(instrument)
    for actor in actors:
        engine.add_actor(actor)
    engine.add_actor(snapper)

    result = BuildChunkResult()

    # G6 fix: track ACHIEVED warmup (days whose parquet existed AND replayed
    # successfully), not the INTENDED count (chunk_warmup_count). A chunk with
    # a missing/failed warmup-day parquet was previously stamped with the full
    # intended warmup_days in cache metadata even though it seeded cold for
    # that day — downstream consumers had no way to tell. Incremented only
    # AFTER a warmup day's replay_one_day() succeeds (below).
    warmup_days_achieved = 0
    bar_carry = BarCarry()

    # ── Durable state checkpoint (odd/tasks/cache-state-checkpoint.md S1-S3) ──
    # After every replayed day (warmup included) the Python state of actors +
    # snapper + registry is written atomically next to the cache. On a later
    # run of the SAME chunk/context the build resumes from the next day instead
    # of replaying the whole chunk and its warmup. Restore happens inside
    # RestoreActor.on_start — registered LAST so every canonical actor has
    # already run its own on_start (bar types, subscriptions, seeding) before
    # its state is overwritten. RestoreActor is additive (like the snapper):
    # NOT part of FULL_ACTOR_ORDER, so the cache key is unchanged.
    from backend_nautilus.backtest.state_checkpoint import (
        CheckpointRefused,
        RestoreActor,
        actor_names,
        capture_state,
        quarantine_checkpoint,
        read_checkpoint,
        restore_bar_carry,
        restore_state,
        write_checkpoint,
    )

    ckpt_path = _checkpoint_path(args, chunk_days)
    ckpt_context = _checkpoint_context(
        cache_context, args, chunk_days, chunk_warmup_count, save_from_day,
    )
    start_index = 0
    restore_fn = None
    if ckpt_path is not None and ckpt_path.exists() and args.force:
        # --force means "re-convert already cached days": resuming from a
        # checkpoint would skip exactly those days and keep their old artifacts
        # while reporting cumulative success. Never resume under --force.
        stale = quarantine_checkpoint(ckpt_path)
        msg = (
            f"[checkpoint] IGNORED {ckpt_path.name}: --force requested, resume disabled — "
            f"renamed to {stale.name}; chunk starts fresh and re-converts every day."
        )
        _log.warning(msg)
        print(f"  {msg}")
    elif ckpt_path is not None and ckpt_path.exists():
        try:
            ckpt = read_checkpoint(ckpt_path, expected_context=ckpt_context)
            # JD-A-002: the inputs replayed so far must be the same files.
            current_fp = _input_fingerprint(args, chunk_days, ckpt.next_day_index)
            if current_fp != ckpt.input_fingerprint:
                raise CheckpointRefused(
                    "input fingerprint mismatch — the aggTrades parquets replayed before "
                    f"day {ckpt.next_day_index} differ from the checkpointed inputs"
                )
            # JD-A-001: every already-saved day must still have a valid artifact;
            # resume cannot rebuild one day (its actor state is gone), so refuse.
            for day_str, _ in chunk_days[: ckpt.next_day_index]:
                if day_str in save_dates and not _day_cached_with_matching_warmup(
                    storage, CacheKey.from_context(cache_context, date=day_str),
                    expected_warmup_days=chunk_warmup_count,
                    expected_chunk_start_day=chunk_days[0][0],
                ):
                    raise CheckpointRefused(
                        f"earlier saved day {day_str} has no valid cache artifact"
                    )
            restore_bar_carry(ckpt.state, actors, registry, snapper, bar_carry=bar_carry)
        except CheckpointRefused as exc:
            stale = quarantine_checkpoint(ckpt_path)
            msg = (
                f"[checkpoint] REFUSED {ckpt_path.name}: {exc.reason} — "
                f"renamed to {stale.name}; chunk starts fresh."
            )
            _log.warning(msg)
            print(f"  {msg}")
        else:
            start_index = ckpt.next_day_index
            warmup_days_achieved = int(ckpt.counters.get("warmup_days_achieved", 0))
            result.days_cached = int(ckpt.counters.get("days_cached", 0))
            result.total_ticks = int(ckpt.counters.get("total_ticks", 0))
            result.days_skipped_missing_parquet = int(ckpt.counters.get("days_skipped_missing_parquet", 0))
            result.days_failed = int(ckpt.counters.get("days_failed", 0))
            result.errors = list(ckpt.counters.get("errors", []))
            result.warmup_days_missing_parquet = list(ckpt.counters.get("warmup_days_missing_parquet", []))
            _state = ckpt.state
            _names = ckpt.actor_names

            def restore_fn(_state=_state, _names=_names) -> None:
                restore_state(_state, actors, registry, snapper, expected_actor_names=_names)

            msg = (
                f"[checkpoint] RESUME {ckpt_path.name} (written {ckpt.created_utc}): "
                f"{start_index}/{len(chunk_days)} day(s) already replayed, "
                f"next day {chunk_days[start_index][0] if start_index < len(chunk_days) else 'none'}"
            )
            _log.info(msg)
            print(f"  {msg}")

    restore_actor = RestoreActor(restore_fn)
    engine.add_actor(restore_actor)
    engine.add_strategy(strat)

    days_replayed_this_process = 0
    chunk_aborted = False

    def _write_chunk_checkpoint(next_index: int) -> None:
        write_checkpoint(
            ckpt_path,
            context=ckpt_context,
            next_day_index=next_index,
            counters={
                "warmup_days_achieved": warmup_days_achieved,
                "days_cached": result.days_cached,
                "total_ticks": result.total_ticks,
                "days_skipped_missing_parquet": result.days_skipped_missing_parquet,
                "days_failed": result.days_failed,
                "errors": list(result.errors),
                "warmup_days_missing_parquet": list(result.warmup_days_missing_parquet),
            },
            state=capture_state(actors, registry, snapper, bar_carry=bar_carry),
            actor_names_=actor_names(actors),
            input_fingerprint=_input_fingerprint(args, chunk_days, next_index),
        )

    try:
        for day_index, (day_str, _) in enumerate(chunk_days):
            if day_index < start_index:
                continue  # already replayed before the interruption (checkpoint resume)
            # State after the previous day is only capturable once the engine has
            # run in THIS process (RestoreActor/seeding happen inside the first run).
            if ckpt_path is not None and days_replayed_this_process > 0:
                _write_chunk_checkpoint(day_index)
            is_warmup_day = day_str not in save_dates
            agg_path = DATA_DIR / args.symbol / "aggTrades" / f"{day_str}.parquet"
            if not agg_path.exists():
                # R4: a missing parquet for an injected WARMUP day (outside the
                # requested save_dates range) must not inflate the report's
                # honesty counters — mirrors the is_warmup_day gate in
                # backend_nautilus/backtest/nautilus_cache.py:403-419. Only days
                # the operator actually requested count toward is_partial/exit code.
                if is_warmup_day:
                    # WU4 (CR-8): structured disclosure — this used to be
                    # console-log/print-only (no signal on the returned
                    # result object), so a caller inspecting only
                    # BuildChunkResult had no way to know the warmup window
                    # was discontinuous for this chunk.
                    result.warmup_days_missing_parquet.append(day_str)
                    _log.warning(
                        "[%s] No aggTrades parquet at %s — warmup day skipped, "
                        "NOT counted in report (outside requested range).",
                        day_str, agg_path,
                    )
                    if args.verbose:
                        print(f"  [skip-missing-warmup] [{day_str}] no parquet — not counted (warmup day)")
                    continue
                result.days_skipped_missing_parquet += 1
                msg = f"[{day_str}] No aggTrades parquet at {agg_path} — day skipped (gap in cache coverage)."
                _log.warning(msg)
                if args.verbose:
                    print(f"  [skip-missing] {msg}")
                continue

            # S4: backpressure BEFORE allocating the day (DataFrame + sort + ticks).
            _wait_for_memory(args, day_str)
            df = pd.read_parquet(str(agg_path))
            # kind="mergesort" (stable) — uniform sort stability across the
            # tick data path (see backend_nautilus/backtest/data_loader.py).
            df = df.sort_values("timestamp", kind="mergesort").reset_index(drop=True)

            # PR3 (design D5/D6): shared replay_one_day() — clear_data() now runs
            # in `finally` on BOTH builders, fixing the CLI's old divergence
            # (clear_data was inside try, skipped on a mid-chunk run() exception,
            # leaking stale engine state into the next day's replay).
            outcome = replay_one_day(
                engine=engine,
                snapper=snapper,
                instrument=instrument,
                df=df,
                trade_ticks_from_df=trade_ticks_from_df,
                bars_from_df=bars_from_df,
                bar_carry=bar_carry,
                window_end_ms=int((pd.Timestamp(day_str, tz="UTC") + pd.Timedelta(days=1)).value // 1_000_000),
            )
            if not outcome.ok:
                err_msg = f"[{day_str}] Replay failed: {outcome.error}"
                # R4: same warmup-day exclusion as the missing-parquet branch above
                # — a replay exception on an injected warmup day must not inflate
                # days_failed when every requested (save_dates) day succeeds.
                if is_warmup_day:
                    _log.error(
                        "%s — warmup day, NOT counted in report (outside requested range).",
                        err_msg, exc_info=args.verbose,
                    )
                else:
                    result.days_failed += 1
                    result.errors.append(err_msg)
                    _log.error(err_msg, exc_info=args.verbose)
                if args.verbose:
                    import traceback
                    traceback.print_exc()
                # ACTOR-STATE CONTAMINATION GUARD: engine + actors are built ONCE
                # per chunk and replayed continuously day-by-day. replay_one_day's
                # finally only clears the DATA QUEUE (engine.clear_data()); it does
                # NOT reset actor accumulators/bar boundaries. So a mid-chunk replay
                # exception leaves every subsequent day running on PARTIALLY-updated
                # actor state — those snapshots would be cached as if valid, a silent
                # fidelity break. ABORT the chunk: days already saved (before this
                # failure) stay valid; the remaining requested days are left uncached
                # and rebuilt on the next idempotent run with a fresh engine.
                _day_kind = "warmup" if is_warmup_day else "requested"
                result.errors.append(
                    f"[{day_str}] chunk aborted after {_day_kind}-day replay failure — "
                    "remaining days left uncached to avoid contaminated actor state."
                )
                chunk_aborted = True
                break

            if is_warmup_day:
                # G6: only count as achieved warmup once the day's parquet
                # existed AND replayed successfully (this line is unreachable
                # above when outcome.ok is False, since that branch breaks).
                warmup_days_achieved += 1

            # WU4 (F4): count ticks only AFTER the replay succeeded — a failed day
            # must not inflate total_ticks (reporting honesty; mirrors the facade).
            result.total_ticks += len(df)
            days_replayed_this_process += 1

            if day_str in save_dates:
                snapshots_list = [
                    RegistrySnapshot(
                        timestamp_ms=int(snap["ts_event_ms"]),
                        values=dict(snap.get("values") or {}),
                        metadata={
                            "boundary": "5m_bar_close",
                            "day": day_str,
                            "ts_event_ns": snap.get("ts_event_ns"),
                            # JD-R3 FIX A: POST-boundary HTF keys captured by
                            # BarSnapshotActor._capture_post_htf_keys, used
                            # ONLY by the cache evaluator's position-open
                            # deferred context refresh — never merged into
                            # `values` (see bar_snapshot_actor.py).
                            "values_post_htf": dict(snap.get("values_post_htf") or {}),
                        },
                    )
                    for snap in snapper.snapshots
                ]

                key = CacheKey.from_context(cache_context, date=day_str)

                day_cache = DayCache(
                    key=key,
                    snapshots=snapshots_list,
                    total_ticks=len(df),
                    metadata={
                        "builder": "scripts/build_cache_nautilus.py",
                        "mode": "precise",
                        "snapshot_boundary": "5m_bar_close",
                        # warmup_days is a STABLE source-contract key consumed
                        # by cache_verify.py's spot-check window math: it MUST
                        # stay the per-chunk REQUESTED warmup count
                        # (chunk_warmup_count), same as before the G6 change.
                        # warmup_days_achieved/_requested/_degraded are
                        # ADDITIVE keys that distinguish a chunk seeded cold by
                        # a missing warmup-day parquet.
                        "warmup_days": chunk_warmup_count,
                        "warmup_days_achieved": warmup_days_achieved,
                        "warmup_days_requested": chunk_warmup_count,
                        "warmup_degraded": warmup_days_achieved < chunk_warmup_count,
                        "chunk_days": args.chunk_days,
                        # First day of the chunk (incl. injected warmup prefix).
                        # The build seeds + replays continuously from here, so the
                        # spot-check must replay the SAME [chunk_start_day .. day]
                        # window. See cache_verify.spot_check_day_against_fresh.
                        "chunk_start_day": chunk_days[0][0],
                        "actor_plan": cache_context.actor_plan,
                        "cache_dir": str(args.cache_dir),
                        "target_strategy": args.strategy,
                    },
                )

                # Check if already cached and skip unless forced. An already-cached
                # (and readable) day still counts toward days_cached so the CLI
                # report matches the facade (build_nautilus_cache) and never
                # under-reports coverage on a re-run over a partially-cached range.
                # A corrupt-but-present file falls through to a rebuild.
                #
                # FIX 1 (JD round-1, CRITICAL, both judges, confirmed): this
                # used to be a bare exists()/not-corrupt check that ignored
                # warmup metadata entirely — a day the chunk-level guard
                # (_chunk_fully_cached_with_matching_warmup, above) correctly
                # decided to rebuild because its stored warmup_days/
                # chunk_start_day did NOT match this chunk's request would
                # still be silently RE-SKIPPED here after being freshly
                # replayed, discarding the fresh result and keeping the stale
                # artifact (false "Done" + non-convergent replay loop). Now
                # uses the SAME shared per-day predicate as the chunk-level
                # guard (also folds in FIX 5's dead-day check — a
                # dead-but-readable artifact must not be skipped either).
                if not args.force and _day_cached_with_matching_warmup(
                    storage,
                    key,
                    expected_warmup_days=chunk_warmup_count,
                    expected_chunk_start_day=chunk_days[0][0],
                ):
                    if args.verbose:
                        print(f"  [{day_str}] Already cached, skipping")
                    result.days_cached += 1
                else:
                    # WU5 (CR-7): semantic non-emptiness / aliveness gate —
                    # BEFORE persisting, reject a day whose bars closed but
                    # every published value is empty/None (total actor
                    # failure or wiring bug). Mirrors CacheStorage.load_strict's
                    # symmetric load-time gate (shared is_dead_day predicate,
                    # DRY, no drift). Raising here aborts the chunk the same
                    # way a replay failure does — the artifact is never
                    # written, days already saved before this stay valid.
                    if is_dead_day(day_cache.snapshots):
                        raise CacheDeadDayError(
                            "Dead nautilus_native cache day detected at build "
                            f"time: date={day_str} cache_dir={args.cache_dir} "
                            f"snapshot_count={len(day_cache.snapshots)} — bars "
                            "closed but every published value is empty/None. "
                            "Build aborted for this chunk; artifact NOT persisted."
                        )
                    storage.save(day_cache)
                    result.days_cached += 1

        # Chunk complete: the checkpoint has served its purpose. An aborted
        # chunk KEEPS it (state after the last good day) for the next run.
        if ckpt_path is not None and not chunk_aborted and ckpt_path.exists():
            ckpt_path.unlink()

    finally:
        # WU2 (F2): the CLI never called engine.end() before — now the
        # shared finalize_engine seam always runs (even on early error) and
        # routes shutdown failures into result.errors.
        finalize_engine(
            engine,
            on_error=lambda exc: result.errors.append(
                f"engine.end(): {type(exc).__name__}({exc})"
            ),
        )
    return result


def _build_chunk_worker(
    args_tuple: tuple,
) -> tuple[str, float, str | None, int, int, int, int, list[str], list[str]]:
    """Top-level worker for multiprocessing.Pool — Windows spawn-safe.

    Must be a module-level function so that ``multiprocessing`` (spawn mode on
    Windows) can pickle it. ``argparse.Namespace`` is picklable, so the full
    ``args`` object is safe to pass.

    Args:
        args_tuple: (chunk_days, save_from_day, args) where args is the parsed
                    argparse.Namespace from parse_args().

    Returns:
        (label, elapsed_seconds, error_or_None, days_cached, total_ticks,
         days_skipped_missing_parquet, days_failed, chunk_errors,
         warmup_days_missing_parquet)

    ``warmup_days_missing_parquet`` (WU4/CR-8) is ``result.warmup_days_missing_parquet``
    — dates inside this chunk's warmup window whose aggTrades parquet was
    missing (structured discontinuous-warmup disclosure; distinct from
    ``days_skipped_missing_parquet``, which only counts REQUESTED days).

    ``chunk_errors`` is ``result.errors`` (per-day replay failures AND
    engine.end() shutdown failures recorded via ``finalize_engine``). Without
    propagating it, the parallel path silently dropped those errors — a build
    whose only failure was a broken shutdown would report a clean ``Done.`` and
    exit 0, hiding the problem (the sequential path already collected them).

    WU1 hardening: the destructuring unpack (``chunk_days_list, save_from_day,
    args = args_tuple``) used to happen BEFORE the ``try/except`` — a
    malformed ``args_tuple`` (wrong arity, or a non-tuple entirely, e.g. a
    future refactor of the ``worker_args`` construction that drifts out of
    sync with this signature) would raise an unpacking exception straight out
    of the ``multiprocessing.Pool`` worker, with no chunk label/context and no
    graceful per-chunk error reporting — a single malformed entry could crash
    the whole pool. The unpack now lives INSIDE the try/except, so any
    unpack failure is reported as an ordinary per-chunk failure tuple (clear
    message, zero counts) instead of propagating raw.
    """
    import time as _time
    t0 = _time.monotonic()
    label = "<unresolved-chunk>"
    try:
        chunk_days_list, save_from_day, args = args_tuple
        label = f"{chunk_days_list[0][0]} -> {chunk_days_list[-1][0]} (save from {save_from_day})"
        result = _build_chunk(chunk_days_list, save_from_day, args)
        return (
            label, _time.monotonic() - t0, None,
            result.days_cached, result.total_ticks,
            result.days_skipped_missing_parquet, result.days_failed,
            list(result.errors),
            list(result.warmup_days_missing_parquet),
        )
    except Exception as exc:
        import traceback as _tb
        return (label, _time.monotonic() - t0, f"{exc}\n{_tb.format_exc()}", 0, 0, 0, 0, [], [])


def _get_registry_keys(registry: Any) -> list[str]:
    """Extract known keys from the registry adapter."""
    keys = []
    if hasattr(registry, '_values'):
        keys = list(registry._values.keys())
    return keys


def _write_build_report(
    cache_dir: str,
    date_from: str,
    date_to: str,
    symbol: str,
    days_attempted: int,
    days_cached: int,
    days_skipped_missing_parquet: int,
    days_failed: int,
    total_ticks: int,
    elapsed_seconds: float,
    errors: list,
    warmup_days_missing_parquet: list | None = None,
) -> None:
    """Write cache_build_report.json atomically to <cache_dir>.

    Uses the same mkstemp + json.dump + os.replace primitive as
    build_cache_range_driver.py::_write_status to guarantee the file is never
    partially written — a reader always sees a complete JSON or nothing at all.

    Written ONLY by CLI main().  The test-only facade build_nautilus_cache()
    must never call this function (R2 spec invariant: no FS writes in facade).

    Schema v1 (WU4/CR-8 adds ``warmup_days_missing_parquet`` — additive,
    backward-compatible; readers that ignore unknown keys are unaffected):
        {
          "schema_version": 1,
          "generated_at": "<ISO-8601 UTC>",
          "range": {"from": "YYYY-MM-DD", "to": "YYYY-MM-DD"},
          "symbol": "btcusdt",
          "counters": {
              "days_attempted": N,
              "days_cached": N,
              "days_skipped_missing_parquet": N,
              "days_failed": N,
              "total_ticks": N,
              "warmup_days_skipped_missing_parquet": N
          },
          "warmup_days_missing_parquet": ["YYYY-MM-DD", ...],
          "elapsed_seconds": 0.0,
          "errors": []
        }
    """
    warmup_days_missing_parquet = warmup_days_missing_parquet or []
    report = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "range": {"from": date_from, "to": date_to},
        "symbol": symbol,
        "counters": {
            "days_attempted": days_attempted,
            "days_cached": days_cached,
            "days_skipped_missing_parquet": days_skipped_missing_parquet,
            "days_failed": days_failed,
            "total_ticks": total_ticks,
            # WU4 (CR-8): counter-family sibling of days_skipped_missing_parquet,
            # deliberately SEPARATE — warmup-window gaps never inflate the
            # requested-day counters/exit-code honesty above.
            "warmup_days_skipped_missing_parquet": len(warmup_days_missing_parquet),
        },
        "warmup_days_missing_parquet": list(warmup_days_missing_parquet),
        "elapsed_seconds": round(elapsed_seconds, 3),
        "errors": errors,
    }

    cache_path = Path(cache_dir)
    cache_path.mkdir(parents=True, exist_ok=True)
    report_path = cache_path / "cache_build_report.json"
    tmp_fd, tmp_name = tempfile.mkstemp(dir=str(cache_path), prefix=".tmp_report_", suffix=".json")
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2)
        os.replace(tmp_name, report_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    _log.info("Build report written to %s", report_path)


def main() -> None:
    from backend_nautilus.backtest.actor_planner import full_actor_plan
    from backend_nautilus.backtest.cache import (
        actor_plan_with_imbalance_warmup,
        resolve_nautilus_cache_context,
    )

    args = parse_args()
    _validate_memory_args(args)
    log_level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(level=log_level, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")

    days = _parse_dates(args.date_from, args.date_to)
    plan = full_actor_plan()
    actor_plan_metadata = actor_plan_with_imbalance_warmup(
        {
            "runtime_plan": "full_canonical",
            "plan_source": "actor_planner.full_actor_plan",
            "plan": plan.to_metadata(),
        },
        enabled=args.imbalance_warmup_days > 0,
        lookback_days=args.imbalance_warmup_days,
    )
    cache_context = resolve_nautilus_cache_context(
        symbol=args.symbol,
        execution_mode="compat_fixed_slippage",
        actor_plan=actor_plan_metadata,
    )

    print(f"\nIndicator Cache Builder — Nautilus")
    print(f"  Range:   {args.date_from} → {args.date_to} ({len(days)} days)")
    print(f"  Cache:   {args.cache_dir}")
    print(f"  Symbol:  {cache_context.symbol}")
    print(f"  Mode:    {cache_context.execution_mode}")
    print(f"  Code:    {cache_context.code_hash}")
    print(f"  Plan:    {cache_context.actor_plan_hash} (full canonical)")
    if args.imbalance_warmup_days > 0:
        print(f"  Imbalance warmup: aggTrades {args.imbalance_warmup_days}d, boundary timestamp<replay_start_ms")
    if args.strategy:
        print(f"  Strategy hint: {args.strategy} (metadata only; cache remains full canonical)")

    # FIX-9 (meta-audit): the documented default invocation of this script
    # (CLAUDE.md, docs/NAUTILUS_BACKTESTER_USAGE.md §3) builds a cache with NO
    # structural spot-check (that lives in scripts/build_cache_range_driver.py's
    # --spot-check, only reachable via the range driver) AND no G2 signal-parity
    # verification (--verify-parity, this script, default OFF). Silently shipping
    # an unverified cache is worse than a slow one -- make the gap impossible to
    # miss instead of flipping either default (both existing opt-in flags were
    # deliberately kept default-OFF by prior fixes to keep ordinary builds fast --
    # see test_cache_r5_m1b_verify_parity_flag.py's own docstring -- so a loud
    # warning is the lower-risk fix here, not a silent default change).
    if not args.verify_parity:
        print(
            "\n[WARNING] NO FIDELITY VERIFICATION for this build: --verify-parity "
            "is OFF (default). This cache will be written with no real signal-"
            "parity check (compare_entry_times, the G2 evaluator-lane guard). "
            "This script also does not run any snapshot-vs-snapshot spot-check "
            "on its own -- that is a separate opt-in --spot-check flag on "
            "scripts/build_cache_range_driver.py, also OFF by default there. "
            "Pass --verify-parity to certify this build against the real "
            "signal-parity gate before trusting it for screening."
        )

    chunks, chunk_warmup_counts = _chunk_days(
        days,
        args.chunk_days,
        args.warmup_days,
        return_warmup_counts=True,
        warmup_before_first=args.warmup_before_from,
    )
    workers = max(1, args.workers)
    print(f"  Chunks:  {len(chunks)} (chunk={args.chunk_days}d, warmup={args.warmup_days}d)")
    if args.warmup_before_from > 0:
        print(f"  Chunk-0 warmup: {args.warmup_before_from}d injected before --from (continuation range)")
    print(f"  Workers: {workers}")

    if args.dry_run:
        print("\n[Dry-run] Would process:")
        print(f"  Validation key: symbol={cache_context.symbol} execution_mode={cache_context.execution_mode} code_hash={cache_context.code_hash} actor_plan_hash={cache_context.actor_plan_hash}")
        for i, (chunk, w_count) in enumerate(zip(chunks, chunk_warmup_counts)):
            warmup_days = chunk[:w_count]
            save_days = chunk[w_count:]
            print(f"  Chunk {i+1}: warmup {len(warmup_days)}d {warmup_days[0][0] if warmup_days else 'none'} → {warmup_days[-1][0] if warmup_days else 'none'} | save {len(save_days)}d {save_days[0][0]} → {save_days[-1][0]}")
        return

    total_cached = 0
    total_ticks = 0
    total_skipped_missing = 0
    total_failed_days = 0
    all_errors: list[str] = []
    # WU4 (CR-8): dates inside ANY chunk's warmup window whose aggTrades
    # parquet was missing — aggregated across sequential/parallel chunks so
    # the build report/CLI summary discloses discontinuous warmup instead of
    # console-log-only visibility.
    all_warmup_days_missing_parquet: list[str] = []
    t0 = time.monotonic()

    # Build a list of (chunk_days, save_from_day) tuples for dispatch — uses the
    # explicit per-chunk warmup count (chunk_warmup_counts) returned by
    # _chunk_days, NOT an inferred `len(chunk) > warmup_days` check, since that
    # inference misclassifies real requested days as warmup whenever a chunk's
    # own slice happens to be longer than warmup_days (e.g. chunk 0, which never
    # gets warmup injected since i == 0).
    chunk_tasks = []
    for chunk, w_count in zip(chunks, chunk_warmup_counts):
        save_from = chunk[w_count][0]
        chunk_tasks.append((chunk, save_from))

    chunk_failed = False  # WS-B.4: track sequential failures for exit-code honesty

    if workers == 1 or len(chunks) == 1:
        # Sequential path — exits 1 on any chunk failure (WS-B.4).
        for i, (chunk, save_from) in enumerate(chunk_tasks):
            range_str = f"{chunk[0][0]} -> {chunk[-1][0]}"
            print(f"\n[Chunk {i+1}/{len(chunks)}] {range_str} (save from {save_from})")
            try:
                result = _build_chunk(chunk, save_from, args)
                total_cached += result.days_cached
                total_ticks += result.total_ticks
                total_skipped_missing += result.days_skipped_missing_parquet
                total_failed_days += result.days_failed
                all_errors.extend(result.errors)
                all_warmup_days_missing_parquet.extend(result.warmup_days_missing_parquet)
                print(f"  Cached: {result.days_cached}d | Ticks: {result.total_ticks:,}")
                if not result.is_complete:
                    print(
                        f"  [PARTIAL] skipped(missing-data)={result.days_skipped_missing_parquet} "
                        f"failed={result.days_failed}"
                    )
                if result.warmup_days_missing_parquet:
                    print(
                        f"  [WARMUP-GAP] discontinuous warmup window — "
                        f"{len(result.warmup_days_missing_parquet)} day(s) missing parquet: "
                        f"{result.warmup_days_missing_parquet}"
                    )
            except Exception as exc:
                chunk_failed = True
                all_errors.append(f"[chunk {i + 1}] Fatal: {exc}")
                print(f"  ERROR: {exc}")
                if args.verbose:
                    import traceback
                    traceback.print_exc()
    else:
        # Parallel path — independent chunks dispatched via multiprocessing.Pool.
        # _build_chunk_worker is module-level (picklable) for Windows spawn safety.
        import multiprocessing as _mp

        worker_args = [(chunk, save_from, args) for chunk, save_from in chunk_tasks]
        n_total = len(chunks)
        completed = 0
        failed = 0

        print(f"\n[Parallel] Dispatching {n_total} chunks to {workers} worker(s)...")
        with _mp.Pool(processes=workers) as pool:
            for (
                label, elapsed, err, cached, ticks, skipped_missing, failed_days,
                chunk_errors, warmup_missing,
            ) in pool.imap_unordered(_build_chunk_worker, worker_args):
                completed += 1
                progress = f"[{completed}/{n_total}]"
                if err:
                    failed += 1
                    first_line = err.splitlines()[0] if err else "unknown error"
                    all_errors.append(f"[{label}] {first_line}")
                    print(f"  {progress} {label} FAILED ({elapsed:.1f}s): {first_line}")
                    if args.verbose:
                        print(err)
                else:
                    total_cached += cached
                    total_ticks += ticks
                    total_skipped_missing += skipped_missing
                    total_failed_days += failed_days
                    # Propagate per-chunk errors (per-day failures + engine.end()
                    # shutdown failures) so the durable report and the exit code
                    # reflect them — previously dropped in the parallel path.
                    all_errors.extend(chunk_errors)
                    # WU4 (CR-8): same disclosure as the sequential path above.
                    all_warmup_days_missing_parquet.extend(warmup_missing)
                    partial_note = ""
                    if skipped_missing or failed_days or chunk_errors:
                        partial_note = (
                            f" [PARTIAL skipped={skipped_missing} failed={failed_days}"
                            f" errors={len(chunk_errors)}]"
                        )
                    if warmup_missing:
                        partial_note += f" [WARMUP-GAP missing={len(warmup_missing)}]"
                    print(f"  {progress} {label} ok ({elapsed:.1f}s) cached={cached}d ticks={ticks:,}{partial_note}")

        if failed:
            print(f"\n[WARNING] {failed}/{n_total} chunk(s) failed — re-run to retry those days.")
            chunk_failed = True

    # Write the durable build report before any exit — the file must survive even
    # when the build is partial or a chunk failed (R2: CLI persistence invariant).
    elapsed = time.monotonic() - t0
    days_requested = len(days)
    _write_build_report(
        cache_dir=args.cache_dir,
        date_from=args.date_from,
        date_to=args.date_to,
        symbol=args.symbol,
        days_attempted=days_requested,
        days_cached=total_cached,
        days_skipped_missing_parquet=total_skipped_missing,
        days_failed=total_failed_days,
        total_ticks=total_ticks,
        elapsed_seconds=elapsed,
        errors=all_errors,
        warmup_days_missing_parquet=all_warmup_days_missing_parquet,
    )

    # WS-B.4: exit 1 on any chunk failure (sequential or parallel) so CI
    # pipelines detect the error instead of seeing a misleading exit code 0.
    if chunk_failed:
        print(f"\n{'='*60}")
        print(f"FAILED. {total_cached} day(s) cached before failure. Elapsed: {elapsed:.1f}s")
        print(f"{'='*60}")
        sys.exit(1)
    # A build is partial/unclean if any requested day was skipped or failed, OR
    # if any error was recorded (e.g. an engine.end() shutdown failure that did
    # not fail a day). Without the bool(all_errors) term a broken shutdown would
    # print a clean "Done." and exit 0, hiding it (C4).
    is_partial = total_skipped_missing > 0 or total_failed_days > 0 or bool(all_errors)

    print(f"\n{'='*60}")
    if is_partial:
        print(f"PARTIAL BUILD. {total_cached} day(s) cached in {elapsed:.1f}s")
        print(
            f"  Requested: {days_requested}  Cached: {total_cached}  "
            f"Skipped (missing data): {total_skipped_missing}  Failed: {total_failed_days}  "
            f"Errors: {len(all_errors)}"
        )
    else:
        print(f"Done. {total_cached} day(s) in {elapsed:.1f}s")
    print(f"Total ticks: {total_ticks:,}")
    print(f"Cache: {args.cache_dir}")
    print(f"Validation key: symbol={cache_context.symbol} execution_mode={cache_context.execution_mode} code_hash={cache_context.code_hash} actor_plan_hash={cache_context.actor_plan_hash}")
    print(f"{'='*60}")

    # Item B (CLI gap, PR2.5): a partial build (missing-parquet skips and/or
    # per-day replay failures) must exit non-zero unless the operator explicitly
    # opted in via --allow-partial. A clean full build always exits 0.
    if is_partial and not args.allow_partial:
        print(
            "\n[WARNING] This build is PARTIAL — not all requested days were cached. "
            "Re-run after filling the data gap, or pass --allow-partial to accept "
            "this result and exit 0 anyway."
        )
        sys.exit(1)

    # JD-A-R5/JD-B-R5 M1b FIX (canary date): the canary must target a day that
    # is ACTUALLY in the cache, not just the last REQUESTED day (days[-1]).
    # With --allow-partial and the last requested day missing (skipped or
    # failed), days[-1] is unbuilt — the canary would run against a day with
    # no cache artifact, producing a confusing cache-miss failure instead of
    # a real parity signal. On an all-cached idempotent re-run (total_cached
    # == 0, every day already had a valid artifact from a prior run)
    # verification must NOT be silently skipped just because nothing new was
    # cached THIS run — a cached day from a prior run is still verifiable.
    # So: query the cache directly for the last day (by requested order) that
    # actually has a stored artifact, independent of what this run's tallies
    # say, and target that. Only warn+skip if truly no requested day is
    # cached at all.
    if args.verify_parity:
        canary_date = _select_canary_date(days, args.cache_dir, cache_context)

        if canary_date is None:
            print(
                "\n[WARNING] --verify-parity requested but no requested day has a "
                "cached artifact (0 day(s) cached this run and none pre-existing) — "
                "nothing to verify. Skipping the parity canary."
            )
        else:
            canary_strategies = args.verify_parity_strategies or DEFAULT_PARITY_CANARY_STRATEGIES
            print(
                f"\n[verify-parity] Running signal-parity gate for "
                f"{len(canary_strategies)} canary strategy/ies on {canary_date}..."
            )
            try:
                _run_parity_canary(
                    canary_strategies=canary_strategies,
                    date=canary_date,
                    cache_dir=args.cache_dir,
                    data_dir=args.data_dir,
                    strategies_dir=args.strategies_dir,
                    symbol=args.symbol,
                    imbalance_warmup_enabled=args.imbalance_warmup_days > 0,
                    imbalance_warmup_lookback_days=args.imbalance_warmup_days,
                    allow_vacuous=args.allow_vacuous,
                )
            except Exception as exc:
                print(f"\n[FAILED] --verify-parity: {exc}")
                sys.exit(1)
            print("[verify-parity] OK — all canary strategies match.")


if __name__ == "__main__":
    main()
