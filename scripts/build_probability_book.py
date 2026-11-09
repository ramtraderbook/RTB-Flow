#!/usr/bin/env python3
"""Offline Probability Book miner CLI (Setup Probability Engine, Phase 1).

Mines the Cribado Nautilus cache (read-only — never rebuilds/locks it) into
a versioned, deterministic Probability Book JSON artifact
(``backend/probability/runner.py::build_book``, design.md §4).

Usage:
    python scripts/build_probability_book.py \\
        --study B --from 2026-01-01 --to 2026-06-30 --seed 1

    python scripts/build_probability_book.py \\
        --study B --from 2026-03-01 --to 2026-03-31 --min-n 30 --verbose

Notes:
  - DEFAULT data source is ``klines_1m`` (Batch 8 owner-approved pivot —
    ``--source klines``, the default): runs fine on EITHER venv, no
    ``.venv-nautilus``/Cribado cache required at all. Pass ``--enrich-flow``
    (or ``--source klines+flow``) to OPTIONALLY layer tick-exact Cribado
    order-flow/VP onto the klines spine where a day is also cached — that
    mode benefits from ``.venv-nautilus`` (the lazy ``backend_nautilus``
    cache import, see ``backend/probability/features/volume_profile.py``)
    but still degrades honestly (klines-only) when the cache/nautilus is
    unavailable. ``--source cache`` restores the legacy pre-pivot
    cache-only path.
  - Read-only over the cache: never writes/locks cache paths, so it is safe
    to run alongside an in-flight cache build in another process
    (design.md §7 Threat Matrix).
  - Idempotent per ``book_id``: a re-run with the SAME range/config/code
    produces byte-identical output (Decision D) and is a no-op write
    (``book_store.save_book``); previous books are NEVER overwritten with
    different content (Decision F).
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

# ── Path setup (mirrors scripts/build_cache_nautilus.py — derived from the
# repo root, never a hardcoded dev-machine path) ────────────────────────────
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

_log = logging.getLogger("build_probability_book")


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Build a Setup Probability Engine (SPE) Probability Book",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument(
        "--study",
        dest="study_id",
        default="B",
        help='Registered study_id to mine (default: "B"; "G", "H" and "I" opt into session VA, live states and their null baseline).',
    )
    p.add_argument("--from", dest="date_from", required=True, help="Start date YYYY-MM-DD")
    p.add_argument("--to", dest="date_to", required=True, help="End date YYYY-MM-DD")
    p.add_argument("--seed", type=int, default=1, help="Deterministic RNG seed (Decision D). Default: 1")
    p.add_argument("--symbol", default="btcusdt")
    p.add_argument("--min-n", type=int, default=50, help="Minimum cell sample size. Default: 50")
    p.add_argument(
        "--cache-dir",
        default=None,
        help="Override the Cribado cache directory (default: CACHE_DIR_DEFAULT).",
    )
    p.add_argument("--data-dir", default=os.path.join(PROJECT_ROOT, "data"))
    p.add_argument(
        "--books-root",
        default=os.path.join(PROJECT_ROOT, "data", "probability_books"),
        help="Root directory for JSON book artifacts (default: data/probability_books/).",
    )
    p.add_argument(
        "--source",
        choices=["klines", "cache", "klines+flow"],
        default=None,
        help=(
            "Data source (Batch 8 pivot — design.md Decision B REVISED): "
            "'klines' (default) mines from klines_1m alone, no Cribado cache "
            "needed; 'klines+flow' optionally enriches with tick-exact "
            "Cribado order-flow/VP where a day is cached (equivalent to "
            "--enrich-flow); 'cache' restores the legacy pre-pivot "
            "cache-only path. Default: klines."
        ),
    )
    p.add_argument(
        "--enrich-flow",
        action="store_true",
        help="Shorthand for --source klines+flow (ignored if --source is explicit).",
    )
    p.add_argument("--null-variant", choices=("M1", "M2", "M3", "M4"), default="M4",
                   help="Study I only: M1/M2 draw each bar from a random earlier day, M3/M4 follow one earlier day's remainder or its mirror; M2/M4 scale by recent volatility. Default: M4 (chosen by the placebo control)")
    p.add_argument("--null-k", type=int, default=200, help="Study I only: simulated paths per sample. Default: 200")
    p.add_argument("--null-placebo-seed", type=int, default=None,
                   help="Study I only: shift the levels by a seeded placebo offset (calibration control).")
    p.add_argument("--verbose", "-v", action="store_true")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    from backend.probability import book_store
    from backend.probability.runner import build_book

    cache_dir = Path(args.cache_dir) if args.cache_dir else None
    books_root = Path(args.books_root)
    source = args.source or ("klines+flow" if args.enrich_flow else "klines")

    _log.info(
        "Building Probability Book: study_id=%s range=%s..%s symbol=%s seed=%d min_n=%d source=%s",
        args.study_id, args.date_from, args.date_to, args.symbol, args.seed, args.min_n, source,
    )

    try:
        book = build_book(
            study_id=args.study_id,
            date_from=args.date_from,
            date_to=args.date_to,
            seed=args.seed,
            symbol=args.symbol,
            min_n=args.min_n,
            cache_dir=cache_dir,
            data_dir=args.data_dir,
            source=source,
            null_variant=args.null_variant,
            null_k=args.null_k,
            null_placebo_seed=args.null_placebo_seed,
        )
    except ValueError as exc:
        _log.error("Build failed: %s", exc)
        return 1

    path = book_store.save_book(book, root=books_root)

    ok_cells = sum(1 for c in book.cells if c.status == "OK")
    insufficient_cells = sum(1 for c in book.cells if c.status == "INSUFFICIENT_DATA")
    _log.info(
        "Book written: book_id=%s path=%s cells=%d (OK=%d INSUFFICIENT_DATA=%d)",
        book.book_id, path, len(book.cells), ok_cells, insufficient_cells,
    )
    for note in book.global_notes:
        _log.info("Note: %s", note)

    print(json.dumps({"book_id": book.book_id, "path": str(path)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
