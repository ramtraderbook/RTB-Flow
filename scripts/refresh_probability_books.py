#!/usr/bin/env python3
"""Daily-close refresh orchestrator for Setup Probability Engine (SPE) books.

Implements the "daily-close refresh" freshness decision (see
`docs/SETUP_PROBABILITY_ENGINE.md` and the Engram decision
"SPE book freshness: daily-close refresh, cache+klines two-tier, not
cache-dependent"): the book shown today is computed off YESTERDAY's (UTC)
close, refreshed once per day rather than live.

Batch 8 (owner-approved design pivot — `design.md` §2 Decision B REVISED):
klines is now the PRIMARY data spine (mirrors the reference author's
OHLC-only method); the Cribado tick cache is OPTIONAL order-flow
enrichment, opt-in via `--enrich-flow`, NOT the default.

  B0 (NEW DEFAULT primary): refresh yesterday's `klines_1m` tail via the
      EXISTING `scripts/download_history.py --mode fast` — seconds, not the
      ~20h tick backfill. `refresh_klines()` mirrors `extend_cache()`'s
      never-raises contract exactly.
  B1 (OPTIONAL enrichment, `--enrich-flow` only): extend the Cribado cache
      tail via the EXISTING `scripts/build_cache_nautilus.py
      --allow-partial` — idempotent, read-only for already-cached days, so
      it never locks or deletes cache files and is safe alongside a
      concurrently running cache build. Only attempted when `--enrich-flow`
      is passed; books mine with `source="klines+flow"` in that case,
      `source="klines"` otherwise.
  B2 (fallback, unchanged — `runner.build_book()`'s existing
      responsibility): a day without klines coverage is honestly skipped
      (INSUFFICIENT_DATA), never fabricated; with `--enrich-flow`, a day
      without cache coverage falls back to the klines-derived
      approximation, also never fabricated.

Guard (design intent): if EITHER the B0 klines-refresh subprocess or the
B1 cache-extend subprocess (when attempted) fails for ANY reason (non-zero
exit, timeout, OS error, or a race against a concurrently running
build/download elsewhere) this script logs a WARNING and continues straight
to building books off whatever klines/cache can honestly provide — it NEVER
aborts the refresh because of a download/cache-build hiccup, and NEVER
treats either failure as fatal.

Idempotent end-to-end: `runner.build_book()` is deterministic (Decision D)
and `book_store.save_book()` is a no-op re-save when the same `book_id`
already exists with identical bytes (Decision F) — running this script
twice in a row for the same window produces the SAME books, never a
duplicate or a `BookImmutabilityError` for identical content.

Usage:
    python scripts/refresh_probability_books.py
    python scripts/refresh_probability_books.py --studies B --window-days 90
    python scripts/refresh_probability_books.py --studies A,C,D --enrich-flow
    python scripts/refresh_probability_books.py --no-klines-refresh --dry-run
    python scripts/refresh_probability_books.py --dry-run

Runs on EITHER venv for the DEFAULT klines-only path (no `.venv-nautilus`,
no Cribado cache needed at all). `--enrich-flow` benefits from
`.venv-nautilus` for a real cache extend + real order-flow mining; also
degrades honestly (klines-only) on the default venv or against a
missing/partial cache, same guarantee as `scripts/build_probability_book.py`.
"""
from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import os
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

# ── Path setup (mirrors scripts/build_probability_book.py /
# scripts/build_cache_nautilus.py — derived from the repo root, never a
# hardcoded dev-machine path) ────────────────────────────────────────────────
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(_SCRIPT_DIR)

for _p in (PROJECT_ROOT,):
    if _p in sys.path:
        sys.path.remove(_p)
sys.path.insert(0, PROJECT_ROOT)

# Windows consoles default to cp1252 and crash on non-ASCII glyphs.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

_log = logging.getLogger("refresh_probability_books")

_BUILD_CACHE_SCRIPT = Path(PROJECT_ROOT) / "scripts" / "build_cache_nautilus.py"
_DOWNLOAD_HISTORY_SCRIPT = Path(PROJECT_ROOT) / "scripts" / "download_history.py"


# ── Window math (B1+B2 freshness decision) ──────────────────────────────────


def compute_window(
    today: date, *, window_days: int, date_from: str | None = None
) -> tuple[str, str]:
    """Resolve the rolling refresh window `(date_from, date_to)`.

    `date_to` is always YESTERDAY (UTC) — the daily-close freshness decision
    (books are computed off the last FULLY CLOSED UTC day, never today's
    in-progress session). `date_from` defaults to `window_days` back from
    yesterday (inclusive), or the explicit `--from` override.
    """
    if window_days <= 0:
        raise ValueError(f"compute_window: window_days must be > 0, got {window_days}")

    yesterday = today - timedelta(days=1)

    if date_from:
        start = date.fromisoformat(date_from)
    else:
        start = yesterday - timedelta(days=window_days - 1)

    if start > yesterday:
        raise ValueError(
            f"compute_window: --from {start.isoformat()} is after the window end "
            f"{yesterday.isoformat()} (yesterday UTC) — nothing to refresh"
        )

    return start.isoformat(), yesterday.isoformat()


def parse_studies_arg(value: str) -> list[str]:
    """`"all"` (default, case-insensitive) -> every registered `study_id`,
    stable-sorted. Otherwise a comma-separated list, whitespace-stripped and
    upper-cased (`"a, c,d"` -> `["A", "C", "D"]`)."""
    value = (value or "").strip()
    if not value or value.lower() == "all":
        # Side-effect import registers every shipped study (mirrors
        # runner.py's own top-level `import backend.probability.studies`).
        import backend.probability.studies  # noqa: F401
        from backend.probability.studies import registry as studies_registry

        return [s.id for s in studies_registry.list_studies()]
    return [s.strip().upper() for s in value.split(",") if s.strip()]


# ── B0: klines tail refresh (Batch 8 NEW DEFAULT primary) ───────────────────


def refresh_klines(
    date_from: str,
    date_to: str,
    *,
    script_path: Path = _DOWNLOAD_HISTORY_SCRIPT,
    python_exe: str | None = None,
    symbol: str = "BTCUSDT",
    data_dir: str | None = None,
    timeout_s: float = 1800.0,
) -> tuple[bool, str]:
    """B0 (Batch 8 NEW DEFAULT primary): refresh `[date_from, date_to]`'s
    `klines_1m` tail by invoking the EXISTING `scripts/download_history.py
    --mode fast` — seconds for a 1-2 day tail, not the ~20h aggTrades
    backfill. This is now the PRIMARY data-freshness step (klines is the
    primary spine, design.md Decision B REVISED) — `extend_cache()` below
    is the OPTIONAL enrichment step instead.

    NEVER raises: any failure (non-zero exit, subprocess timeout, OS error)
    is caught and returned as `(False, reason)` so the caller can degrade
    to B2 (the runner's existing per-day honest skip) without aborting the
    refresh — same never-raises contract as `extend_cache()`.
    """
    cmd = [
        python_exe or sys.executable,
        str(script_path),
        "--from", date_from,
        "--to", date_to,
        "--mode", "fast",
        "--symbol", symbol,
    ]
    if data_dir:
        cmd += ["--data-dir", data_dir]
    try:
        result = subprocess.run(
            cmd, cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=timeout_s
        )
    except Exception as exc:  # noqa: BLE001 — a klines-refresh failure must never abort the run
        return False, f"klines refresh raised {type(exc).__name__}: {exc}"

    if result.returncode != 0:
        tail = (result.stderr or result.stdout or "")[-500:]
        return False, f"klines refresh exited {result.returncode}: {tail}"

    return True, "klines refresh OK"


# ── B1: Cribado cache tail extend (OPTIONAL enrichment, --enrich-flow only,
# read/idempotent, never locks/deletes) ──────────────────────────────────────


def extend_cache(
    date_from: str,
    date_to: str,
    *,
    script_path: Path = _BUILD_CACHE_SCRIPT,
    python_exe: str | None = None,
    timeout_s: float = 3600.0,
) -> tuple[bool, str]:
    """B1 (Batch 8: OPTIONAL enrichment, `--enrich-flow` only — no longer
    the default/primary step, see module docstring): extend the Cribado
    cache tail by invoking the EXISTING `scripts/build_cache_nautilus.py
    --allow-partial` over `[date_from, date_to]`. That script's own
    skip-guard makes this idempotent (only missing/mismatched days are
    (re)built) and read-only for everything else — safe to run alongside
    another in-flight cache build.

    NEVER raises: any failure (non-zero exit, subprocess timeout, OS error,
    or a race against a concurrently running build) is caught and returned
    as `(False, reason)` so the caller can degrade to B2 without aborting
    the refresh.
    """
    cmd = [
        python_exe or sys.executable,
        str(script_path),
        "--from", date_from,
        "--to", date_to,
        "--allow-partial",
    ]
    try:
        result = subprocess.run(
            cmd, cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=timeout_s
        )
    except Exception as exc:  # noqa: BLE001 — a cache-extend failure must never abort B2
        return False, f"cache extend raised {type(exc).__name__}: {exc}"

    if result.returncode != 0:
        tail = (result.stderr or result.stdout or "")[-500:]
        return False, f"cache extend exited {result.returncode}: {tail}"

    return True, "cache extend OK (idempotent — only missing days were (re)built)"


def _probe_cache_coverage(
    dates: list[str], *, symbol: str, cache_dir: Path | None
) -> tuple[int, int]:
    """Best-effort READ-ONLY diagnostic for the build summary: how many of
    `dates` already have a Cribado cache day available. Reuses the exact
    same `runner._load_day_snapshots` every cache-based study miner already
    calls in its own day-loop (no separate cache-reading code path, no
    mutation)."""
    from backend.probability import runner as _runner

    cached = 0
    for d in dates:
        if _runner._load_day_snapshots(d, symbol=symbol, cache_dir=cache_dir):
            cached += 1
    return cached, len(dates) - cached


# ── Per-study rebuild (full deterministic rebuild, never an append-merge) ───


@dataclass
class StudyRefreshResult:
    study_id: str
    data_range: str
    total_days: int
    book_id: str | None = None
    built_at: str | None = None
    n_cells: int = 0
    n_ok_cells: int = 0
    n_insufficient_cells: int = 0
    cache_days: int | None = None
    non_cache_days: int | None = None
    path: str | None = None
    error: str | None = None


def refresh_study(
    study_id: str,
    *,
    date_from: str,
    date_to: str,
    seed: int,
    symbol: str,
    min_n: int,
    cache_dir: Path | None,
    data_dir: str,
    books_root: Path,
    source: str = "klines",
) -> StudyRefreshResult:
    """Rebuild ONE study's book, full deterministic rebuild over
    `[date_from, date_to]` (design.md Decision D — reading klines/cache
    pickles is fast; a full rebuild is simpler and strictly safer than an
    incremental append-merge, so that's what this does, NOT a merge).
    Previous books are kept — `book_store.save_book` never overwrites a
    different-content `book_id` (Decision F, immutable).

    `source` (Batch 8 pivot) defaults to `"klines"` (the primary spine) —
    the caller passes `"klines+flow"` when `--enrich-flow` was requested.
    The `cache_days`/`non_cache_days` diagnostic below is UNCHANGED and
    remains a read-only "is this day ALSO Cribado-cached?" probe,
    independent of `source` — informative regardless of which source the
    book actually mined from."""
    dates: list[str] = []
    cache_days: int | None = None
    non_cache_days: int | None = None

    # R2-3: `build_book` can raise `ValueError` (bad input); `book_store.
    # save_book` can raise `BookImmutabilityError` (a RuntimeError subclass
    # — `code_hash` doesn't cover the underlying DATA, so re-running the
    # daily refresh after klines were backfilled the SAME UTC day used to
    # collide against yesterday's now-stale book). `book_id` now folds in a
    # data fingerprint (`runner._compute_data_fingerprint`) so a legitimate
    # re-run over the SAME window against NEW data no longer collides in
    # the first place — but ANY per-study failure (this one included) must
    # still never abort the whole multi-study refresh loop: log it and let
    # the caller move on to the next study, exactly like the pre-existing
    # `ValueError` path already did.
    try:
        # The engine import lives INSIDE the guard on purpose: the nightly task
        # once died silently here (ValidationError from backend.config when the
        # process started outside the project root). An import failure is a
        # per-study error to report, never an uncaught exit.
        from backend.probability import book_store
        from backend.probability.runner import _date_range, build_book

        dates = _date_range(date_from, date_to)
        if study_id != "F":  # Study F reads klines directly — never touches the cache.
            cache_days, non_cache_days = _probe_cache_coverage(
                dates, symbol=symbol, cache_dir=cache_dir
            )
        book = build_book(
            study_id=study_id,
            date_from=date_from,
            date_to=date_to,
            seed=seed,
            symbol=symbol,
            min_n=min_n,
            cache_dir=cache_dir,
            data_dir=data_dir,
            source=source,
        )
        path = book_store.save_book(book, root=books_root)
    except Exception as exc:  # noqa: BLE001 — R2-3: never abort the multi-study loop
        return StudyRefreshResult(
            study_id=study_id,
            data_range=f"{date_from}_{date_to}",
            total_days=len(dates),
            cache_days=cache_days,
            non_cache_days=non_cache_days,
            error=f"{type(exc).__name__}: {exc}",
        )
    n_ok = sum(1 for c in book.cells if c.status == "OK")
    n_insufficient = sum(1 for c in book.cells if c.status == "INSUFFICIENT_DATA")

    return StudyRefreshResult(
        study_id=study_id,
        data_range=book.data_range,
        total_days=len(dates),
        book_id=book.book_id,
        built_at=book.built_at,
        n_cells=len(book.cells),
        n_ok_cells=n_ok,
        n_insufficient_cells=n_insufficient,
        cache_days=cache_days,
        non_cache_days=non_cache_days,
        path=str(path),
    )


# ── CLI ───────────────────────────────────────────────────────────────────


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=(
            "Daily-close refresh for Setup Probability Engine books "
            "(B0 klines refresh [default] + optional B1 cache-flow enrichment "
            "+ B2 honest per-study rebuild — Batch 8 klines-primary pivot)."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument(
        "--studies",
        default="all",
        help='"all" (default) or a comma-separated list of study_ids, e.g. "B" or "A,C,D".',
    )
    p.add_argument(
        "--window-days",
        type=int,
        default=180,
        help="Rolling window size ending at yesterday (UTC), inclusive. Default: 180.",
    )
    p.add_argument(
        "--from",
        dest="date_from",
        default=None,
        help="Override window start YYYY-MM-DD (default: window-days back from yesterday UTC).",
    )
    p.add_argument(
        "--klines-tail-days",
        type=int,
        default=7,
        help="B0 downloads only the last N days ending at yesterday (UTC), clamped to "
        "the mining window start; the book itself still covers the full window. "
        "Binance only serves OI/net-position history for ~30 days, so a 2020 start "
        "made B0 time out nightly. Default: 7.",
    )
    p.add_argument(
        "--no-klines-refresh",
        action="store_true",
        help="Skip B0 (klines_1m tail download via download_history.py --mode fast) — "
        "mine off whatever klines are already on disk.",
    )
    p.add_argument(
        "--enrich-flow",
        action="store_true",
        help="Opt-in order-flow enrichment (Batch 8 pivot, default OFF): extend the "
        "Cribado cache tail (B1) and mine every study with source=\"klines+flow\" "
        "instead of the default source=\"klines\" (klines-only, no cache).",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the resolved plan (window, studies, klines-refresh/enrich-flow "
        "decision) without building or writing anything.",
    )
    p.add_argument("--seed", type=int, default=1, help="Deterministic RNG seed (Decision D). Default: 1")
    p.add_argument("--symbol", default="btcusdt")
    p.add_argument("--min-n", type=int, default=50, help="Minimum cell sample size. Default: 50")
    p.add_argument("--cache-dir", default=None, help="Override the Cribado cache directory.")
    p.add_argument("--data-dir", default=os.path.join(PROJECT_ROOT, "data"))
    p.add_argument(
        "--books-root",
        default=os.path.join(PROJECT_ROOT, "data", "probability_books"),
        help="Root directory for JSON book artifacts (default: data/probability_books/).",
    )
    p.add_argument("--verbose", "-v", action="store_true")
    args = p.parse_args(argv)
    if args.klines_tail_days <= 0:
        p.error(f"--klines-tail-days must be > 0, got {args.klines_tail_days}")
    return args


# Same rotation budget as scripts/supervisor.py (5 MB x 5 backups). This job is
# launched by a Windows scheduled task, not by the supervisor, so it never
# inherited the project's rotating handler: the task appended raw stdout/stderr
# with ">>" and the file grew without any ceiling (75 MB and climbing when this
# was added). Owning the handler here keeps the cap regardless of how the job is
# launched.
_LOG_MAX_BYTES = 5 * 1024 * 1024
_LOG_BACKUP_COUNT = 5
_LOG_PATH = Path(__file__).resolve().parent.parent / "logs" / "spe_daily_refresh.log"


def _configure_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(level)

    stream = logging.StreamHandler()
    stream.setFormatter(fmt)
    root.addHandler(stream)

    try:
        _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        rotating = logging.handlers.RotatingFileHandler(
            _LOG_PATH,
            maxBytes=_LOG_MAX_BYTES,
            backupCount=_LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
        rotating.setFormatter(fmt)
        root.addHandler(rotating)
    except OSError as exc:
        # A refresh that cannot open its log must still run: the stream handler
        # above already carries the output to whatever the caller redirects.
        root.warning("No se pudo abrir el log rotativo %s: %s", _LOG_PATH, exc)


def _klines_tail_window(date_from: str, date_to: str, tail_days: int) -> tuple[str, str]:
    """B0 download window: the last `tail_days` ending at `date_to`, never
    earlier than the mining window start `date_from`."""
    end = date.fromisoformat(date_to)
    tail_start = end - timedelta(days=tail_days - 1)
    start = max(tail_start, date.fromisoformat(date_from))
    return start.isoformat(), date_to


def main(argv: list[str] | None = None) -> int:
    """Entry point. Never dies silently: the scheduled task has no console,
    so an uncaught exception used to vanish (exit 1, nothing in the log)."""
    args = parse_args(argv)
    _configure_logging(args.verbose)
    # Start-in independence: the Windows task may launch us from System32;
    # relative paths (backend.config's .env, data/, logs/) must resolve here.
    os.chdir(PROJECT_ROOT)
    try:
        return _run(args)
    except Exception as exc:  # noqa: BLE001 — log it, exit 1, never a silent death
        _log.exception("Refresh aborted by an uncaught exception: %s: %s", type(exc).__name__, exc)
        return 1


def _run(args: argparse.Namespace) -> int:

    today = datetime.now(timezone.utc).date()
    date_from, date_to = compute_window(
        today, window_days=args.window_days, date_from=args.date_from
    )
    studies = parse_studies_arg(args.studies)
    source = "klines+flow" if args.enrich_flow else "klines"

    _log.info(
        "Daily-close refresh window: %s..%s (yesterday UTC) studies=%s source=%s "
        "klines_refresh=%s enrich_flow=%s",
        date_from, date_to, studies, source, not args.no_klines_refresh, args.enrich_flow,
    )

    if args.dry_run:
        plan = {
            "dry_run": True,
            "date_from": date_from,
            "date_to": date_to,
            "studies": studies,
            "source": source,
            "klines_refresh_planned": not args.no_klines_refresh,
            "enrich_flow_planned": args.enrich_flow,
        }
        print(json.dumps(plan, indent=2))
        return 0

    cache_dir = Path(args.cache_dir) if args.cache_dir else None
    books_root = Path(args.books_root)

    klines_refresh_ok: bool | None = None
    klines_refresh_msg = ""
    klines_window: dict[str, str] | None = None
    if not args.no_klines_refresh:
        b0_from, b0_to = _klines_tail_window(date_from, date_to, args.klines_tail_days)
        klines_window = {"date_from": b0_from, "date_to": b0_to}
        _log.info("B0 klines download window: %s..%s (tail of %d day(s))", b0_from, b0_to, args.klines_tail_days)
        klines_refresh_ok, klines_refresh_msg = refresh_klines(
            b0_from, b0_to, symbol=args.symbol.upper(), data_dir=args.data_dir
        )
        if klines_refresh_ok:
            _log.info("B0 klines refresh: %s", klines_refresh_msg)
        else:
            _log.warning(
                "B0 klines refresh degraded — continuing to mine off whatever klines "
                "are already on disk (B2 honest per-day skip): %s", klines_refresh_msg,
            )
    else:
        _log.info("B0 klines refresh skipped (--no-klines-refresh)")

    cache_extend_ok: bool | None = None
    cache_extend_msg = ""
    if args.enrich_flow:
        cache_extend_ok, cache_extend_msg = extend_cache(date_from, date_to)
        if cache_extend_ok:
            _log.info("B1 cache extend (enrichment): %s", cache_extend_msg)
        else:
            _log.warning(
                "B1 cache extend degraded — continuing with klines-only fallback for "
                "uncached days (B2): %s", cache_extend_msg,
            )
    else:
        _log.info("B1 cache extend skipped (opt-in only, pass --enrich-flow to enable)")

    results: list[StudyRefreshResult] = []
    for study_id in studies:
        result = refresh_study(
            study_id,
            date_from=date_from,
            date_to=date_to,
            seed=args.seed,
            symbol=args.symbol,
            min_n=args.min_n,
            cache_dir=cache_dir,
            data_dir=args.data_dir,
            books_root=books_root,
            source=source,
        )
        results.append(result)
        if result.error:
            _log.error("Study %s: FAILED — %s", study_id, result.error)
        else:
            _log.info(
                "Study %s: book_id=%s data_range=%s built_at=%s cells=%d "
                "(OK=%d INSUFFICIENT_DATA=%d) cache_days=%s/%s non_cache_days=%s",
                result.study_id, result.book_id, result.data_range, result.built_at,
                result.n_cells, result.n_ok_cells, result.n_insufficient_cells,
                result.cache_days, result.total_days, result.non_cache_days,
            )

    summary = {
        "date_from": date_from,
        "date_to": date_to,
        "source": source,
        "klines_refresh": {
            "attempted": not args.no_klines_refresh,
            "ok": klines_refresh_ok,
            "message": klines_refresh_msg,
            "window": klines_window,
        },
        "cache_extend": {
            "attempted": args.enrich_flow,
            "ok": cache_extend_ok,
            "message": cache_extend_msg,
        },
        "studies": [asdict(r) for r in results],
    }
    print(json.dumps(summary, indent=2, default=str))

    return 1 if any(r.error for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
