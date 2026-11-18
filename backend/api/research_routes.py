"""Research API — Setup Probability Engine (SPE) presenter path.

Prefix: /api/research

Endpoints:
  GET  /studies                       -> registered StudyDefinitions
  GET  /books?study_id=                -> book index (DB, filesystem fallback)
  GET  /books/{book_id}?page&page_size -> full/paginated book
  GET  /books/latest?study_id=         -> most recent book for a study
  POST /books/build                    -> LONG-RUNNING build job (subprocess
                                           on .venv-nautilus)
  GET  /jobs, /jobs/{job_id}, POST /jobs/{job_id}/cancel -> build-job polling
  GET  /live/context                   -> today's opening context
  GET  /live/scenarios                 -> matched cells + P_hat for the
                                           current live context
  GET  /cells/{study_id}/{cell_key}    -> single-cell full disclosure

Requirement "Signal Engine Isolation" (Merge-Blocking, spec.md): this module
and everything it imports MUST NOT transitively import `nautilus_trader` —
enforced by `backend/tests/test_research_routes_import_guard.py`, which
imports this module and asserts no `nautilus_trader*` key lands in
`sys.modules`. The ONLY Nautilus contact anywhere in SPE is
`.venv-nautilus`-side, inside `scripts/build_probability_book.py`, spawned
here as a SUBPROCESS (never imported in-process) — design.md Decision G.

Requirement "Research API Contract" (spec.md): every probability-bearing
response carries `p_hat, n, ci, status, study_version, data_range,
disclaimer` (cell-level: `/cells/{study_id}/{cell_key}` and each entry of
`/live/scenarios`); every response from this router carries a top-level
`disclaimer` regardless (SPE never feeds the Signal Engine/bots/AI->signals
— the disclaimer is a standing reminder, not just a per-cell field).
"""
from __future__ import annotations

import asyncio
import logging
import ipaddress
import math
import os
import re
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import backend.config as backend_config
from backend.probability import book_store
from backend.probability.live_market_inputs import capture_live_market_inputs
from backend.probability.live_context import (
    LIVE_BOOK_MAX_STALE_DAYS,
    book_recency_staleness,
    classify_live_context,
    match_conditional_scenarios,
    match_scenarios,
    select_freshest_data_book,
    select_freshest_data_book_by_recency,
)
from backend.probability.studies import registry as studies_registry
from backend.probability.types import ProbabilityBook

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/research", tags=["research"])
read_only_router = APIRouter(prefix="/api/research", tags=["research"])

DISCLAIMER = (
    "Setup Probability Engine (SPE) output is a read-only historical-frequency "
    "research tool. It never feeds the Signal Engine, bots, or AI-to-signals, "
    "and MUST NOT be treated as a trading recommendation."
)

# JD Round 1 FIX 2 — path traversal: `book_id`/`study_id`/`cell_key` are
# interpolated into filesystem paths (`book_store.book_path`). This backend
# has no auth by default (see CLAUDE.md RTB_LIVE_API_TOKEN — opt-in, unset by
# default) and MUST stay bound to loopback in that mode, but path params are
# still attacker-reachable from anything that can hit the loopback port. A
# strict allowlist BEFORE any Path is built closes both `../..` traversal and
# absolute-path/`\\`-drive-letter escapes on Windows.
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _reject_unsafe_id(value: str, *, param_name: str) -> None:
    if not value or not _SAFE_ID_RE.match(value) or ".." in value or "/" in value or "\\" in value:
        raise HTTPException(
            status_code=400,
            detail=f"{param_name}={value!r} contains characters outside the allowed "
            "[A-Za-z0-9._-] set (path traversal guard)",
        )


# ── Singleton reference (injected from main.py) ─────────────────────────────
# Named `_app_state` (mirrors backend/api/routes.py's `set_app_state`
# convention) and injected via `set_research_components()` (mirrors
# backend/api/generator_routes.py:154's `set_*_components()` naming
# convention) — design.md Decision G.

_app_state: Any | None = None


def set_research_components(app_state: Any) -> None:
    """Inject the runtime State (`indicator_registry`, `signal_engine`,
    `last_price`, `db`) from `main.py`'s lifespan. A single object injection
    (like `routes.set_app_state`) rather than N separate globals, because
    `/live/*` genuinely needs several of State's attributes together."""
    global _app_state
    _app_state = app_state


def _get_db() -> Any | None:
    """The SQLite `Database` (Probability Books index) — optional. Book/study
    listing endpoints degrade to a filesystem scan when unavailable, they
    never 503 (spec.md "Honest Data-Absence Handling" — a missing DB is not
    "no data", it's "no fast index")."""
    return getattr(_app_state, "db", None) if _app_state is not None else None


def _require_app_state() -> Any:
    if _app_state is None:
        raise HTTPException(
            status_code=503,
            detail="Research live components not initialized (set_research_components not called yet)",
        )
    return _app_state


# Private additive Data contract; never mount on a public ingress.
_data_inputs_router = APIRouter()


def _wire_number(value: Any) -> Any:
    if value is None:
        return None
    if type(value) not in (int, float) or (type(value) is float and not math.isfinite(value)):
        raise ValueError("unsupported market value")
    return value


@_data_inputs_router.get("/api/data/v1/research/live-inputs", include_in_schema=False)
async def get_data_research_live_inputs(request: Request) -> JSONResponse:
    headers = {"Cache-Control": "no-store"}
    try:
        client = request.client
        loopback = client is not None and ipaddress.ip_address(client.host).is_loopback
    except ValueError:
        loopback = False
    if not loopback:
        return JSONResponse({"detail": "Direct loopback access required"}, status_code=403, headers=headers)
    try:
        captured_at = time.time()
        inputs = capture_live_market_inputs(_require_app_state(), clock=lambda: captured_at, strict=True)
        general = inputs.general_values
        if general is not None:
            general = {key: _wire_number(value) for key, value in general.items()}
        orderflow = inputs.orderflow_values
        if orderflow is not None and "delta_history_5m" in orderflow:
            history = orderflow["delta_history_5m"]
            if history is not None:
                if type(history) is not list or any(type(bar) is not dict or "delta" not in bar for bar in history):
                    raise ValueError("unsupported delta history")
                history = [{"delta": _wire_number(bar["delta"])} for bar in history]
            orderflow = {"delta_history_5m": history}
        payload = {
            "symbol": inputs.symbol, "is_stale": inputs.is_stale,
            "captured_at_ms": int(captured_at * 1000), "price": _wire_number(inputs.price),
            "general_values": general, "orderflow_values": orderflow,
        }
        return JSONResponse(payload, headers=headers)
    except (HTTPException, ValueError, TypeError, OverflowError):
        return JSONResponse({"detail": "Research market inputs unavailable"}, status_code=503, headers=headers)


def mount_data_research_inputs(app: FastAPI) -> None:
    """Mount only when the Data process explicitly opts in at startup."""
    if os.environ.get("RTB_DATA_RESEARCH_INPUTS") == "1":
        app.include_router(_data_inputs_router)


# ── Studies ──────────────────────────────────────────────────────────────

@router.get("/studies")
@read_only_router.get("/studies")
async def list_studies() -> dict:
    studies = studies_registry.list_studies()
    return {
        "studies": [
            {
                "id": s.id,
                "family": s.family,
                "version": s.version,
                "description": s.description,
                "min_n": s.min_n,
                "strata": list(s.strata),
                "required_features": list(s.required_features),
                "lookback_policy": s.lookback_policy,
            }
            for s in studies
        ],
        "disclaimer": DISCLAIMER,
    }


# ── Books ────────────────────────────────────────────────────────────────

def _index_entry_from_book(book: ProbabilityBook, root: Path = book_store.DEFAULT_BOOKS_DIR) -> dict:
    return {
        "book_id": book.book_id,
        "study_id": book.study_id,
        "study_version": book.study_version,
        "symbol": book.symbol,
        "built_at": book.built_at,
        "data_range": book.data_range,
        "code_hash": book.code_hash,
        "feature_hash": book.feature_hash,
        "min_n": book.min_n,
        "book_path": str(book_store.book_path(book.study_id, book.book_id, root)),
        "created_at": None,
        # JD Round 1 FIX 1 — mirrors `ProbabilityBook.live_prior_day_vp` into
        # the DB index row (`Database.save_probability_book_index`); `None`
        # for books built before this field existed.
        "live_prior_day_vp": (
            book.live_prior_day_vp.to_dict() if book.live_prior_day_vp is not None else None
        ),
    }


_LOAD_WARN_LAST_TS: dict[str, float] = {}
_LOAD_WARN_INTERVAL_S = 60.0


def _rate_limited_load_warning(study_id: str, book_id: str, exc: Exception) -> None:
    """JD B4 (spe-ui-explainers Judgment Day) — a single corrupt/malformed
    book file must never 500 the whole live board / `/books` listing. Log at
    most once per `study_id` per `_LOAD_WARN_INTERVAL_S` (a study with many
    corrupt files on a busy 15s-polled endpoint would otherwise spam the
    log)."""
    now = time.time()
    last = _LOAD_WARN_LAST_TS.get(study_id, 0.0)
    if now - last >= _LOAD_WARN_INTERVAL_S:
        _LOAD_WARN_LAST_TS[study_id] = now
        logger.warning(
            "Skipping unreadable/corrupt Probability Book study_id=%s book_id=%s: %s "
            "(further warnings for this study rate-limited to 1 per %ss)",
            study_id, book_id, exc, _LOAD_WARN_INTERVAL_S,
        )


def _safe_load_book(study_id: str, book_id: str) -> ProbabilityBook | None:
    """`book_store.load_book`, but a corrupt/malformed/undeserializable book
    file is skipped (rate-limited log) instead of raising and taking down
    the whole live board / `/books` listing with it (JD B4)."""
    try:
        return book_store.load_book(study_id, book_id)
    except Exception as exc:
        _rate_limited_load_warning(study_id, book_id, exc)
        return None


async def _list_books_for_study(study_id: str) -> list[dict]:
    """Book index entries for `study_id`, most recent first.

    UNIONS the DB index (cheap/queryable, design.md Decision F) with a
    filesystem scan and dedupes by `book_id` — deliberately NEVER DB-only.

    JD (spe-ui-explainers, "freshest-data book" fix): the CLI miner
    (`scripts/build_probability_book.py`) and the daily
    `scripts/refresh_probability_books.py` refresh write books straight to
    disk WITHOUT touching the DB index — only the API's `POST /books/build`
    job does (`_run_build_job` -> `db.save_probability_book_index`). A
    DB-only listing (the old behavior: return DB rows verbatim whenever ANY
    row exists, filesystem scan only as an all-or-nothing fallback) silently
    SHADOWED on-disk-only books behind whatever the DB happened to have
    indexed — a fresh full-range book built via the CLI/daily refresh was
    simply invisible to `/books`, `/books/latest`, and (most importantly)
    the live Scenario Board's anchor selection
    (`_freshest_data_book_for_study`). Unioning at read time fixes all three
    without adding a DB dependency to the offline CLI (an aiosqlite import +
    concurrent-write coordination with the live backend process was
    considered and rejected as the noisier fix for a script that otherwise
    has zero DB coupling).

    JD B4/B5 (spe-ui-explainers Judgment Day): the filesystem scan and every
    per-book load now run via `asyncio.to_thread` (this is called on every
    ~15s live-board poll — synchronous disk I/O + JSON parsing directly on
    the event loop would block the same loop serving live WS/indicators),
    and a corrupt book file is skipped (rate-limited log) rather than
    raising."""
    db = _get_db()
    merged: dict[str, dict] = {}
    if db is not None:
        try:
            rows = await db.load_probability_books_index(study_id)
        except Exception as exc:
            logger.warning("probability_books index read failed for study_id=%s: %s", study_id, exc)
            rows = []
        merged = {row["book_id"]: row for row in rows}

    book_ids = await asyncio.to_thread(book_store.list_books, study_id)
    for book_id in book_ids:
        if book_id in merged:
            continue  # already covered by the DB index
        book = await asyncio.to_thread(_safe_load_book, study_id, book_id)
        if book is None:
            continue
        merged[book_id] = _index_entry_from_book(book)

    out = list(merged.values())
    out.sort(key=lambda e: e["built_at"], reverse=True)
    return out


async def _latest_book_for_study(study_id: str) -> ProbabilityBook | None:
    """The most recently BUILT book for `study_id` (`/books/latest`,
    `/cells/{study_id}/{cell_key}` semantics — NOT the live anchor). See
    `_freshest_data_book_for_study` for the DIFFERENT selection the live
    board (`/live/context`, `/live/scenarios`) uses instead."""
    entries = await _list_books_for_study(study_id)
    if not entries:
        return None
    book_id = entries[0]["book_id"]
    return await asyncio.to_thread(_safe_load_book, study_id, book_id)


# JD B5 (spe-ui-explainers Judgment Day, perf) — the live board is polled
# every ~15s; without a cache, EVERY poll re-scans the filesystem AND
# JSON-parses EVERY book on disk for EVERY study just to re-derive the SAME
# selection as the previous poll. Keyed by `(study_id, mode)` — "prior_day"
# (`select_freshest_data_book`, B-only) and "recency"
# (`select_freshest_data_book_by_recency`, non-B) never share a cache slot
# because they can legitimately pick DIFFERENT books for the SAME study_id.
# Invalidation is CHEAP and correct: a (book_id, mtime_ns) fingerprint of the
# study's on-disk book files, the DB index row count, and today's UTC
# calendar date (so a selection made just before UTC midnight is never
# served stale after the true D-1 rolls over) — ANY of those changing busts
# the cache immediately.
_SELECTION_CACHE: dict[tuple[str, str], tuple[tuple, ProbabilityBook | None]] = {}


def _scan_study_book_fingerprint(study_id: str) -> tuple:
    """Stat-only `(resolved_dir, (book_id, mtime_ns)*)` fingerprint of every
    on-disk book file for `study_id` — NEVER parses JSON, so it stays cheap
    even when run on every poll. The resolved directory path is included
    (not just the mtime entries) so a change of `DEFAULT_BOOKS_DIR`/CWD
    between two selections (e.g. isolated per-test tmp dirs) always busts
    the cache on its own, rather than relying solely on filesystem mtime
    granularity to disambiguate two otherwise-identical-looking book sets in
    different directories."""
    d = book_store.book_dir(study_id)
    resolved_dir = str(d.resolve())
    if not d.exists():
        return (resolved_dir, ())
    try:
        entries = tuple(sorted((p.stem, p.stat().st_mtime_ns) for p in d.glob("*.json")))
    except OSError:
        return (resolved_dir, ())
    return (resolved_dir, entries)


async def _study_selection_fingerprint(study_id: str) -> tuple:
    fs_fp = await asyncio.to_thread(_scan_study_book_fingerprint, study_id)
    db = _get_db()
    db_count = -1
    if db is not None:
        try:
            rows = await db.load_probability_books_index(study_id)
            db_count = len(rows)
        except Exception:
            db_count = -1
    cache_epoch = datetime.now(timezone.utc).date().isoformat()
    return (fs_fp, db_count, cache_epoch)


async def _select_book_cached(study_id: str, mode: str, selector: Any) -> ProbabilityBook | None:
    """Shared cache/reload plumbing for the two live-anchor selectors below."""
    fingerprint = await _study_selection_fingerprint(study_id)
    cache_key = (study_id, mode)
    cached = _SELECTION_CACHE.get(cache_key)
    if cached is not None and cached[0] == fingerprint:
        return cached[1]

    entries = await _list_books_for_study(study_id)
    books: list[ProbabilityBook] = []
    for entry in entries:
        book = await asyncio.to_thread(_safe_load_book, study_id, entry["book_id"])
        if book is not None:
            books.append(book)
    result = selector(books)
    _SELECTION_CACHE[cache_key] = (fingerprint, result)
    return result


async def _freshest_data_book_for_study(study_id: str) -> ProbabilityBook | None:
    """The B-oriented LIVE anchor selector — the book for `study_id` whose
    DATA is most CURRENT, never merely the most recently built/indexed one
    (see `live_context.select_freshest_data_book`'s full rationale). Used
    ONLY for `_LIVE_PRIOR_DAY_STUDY_ID` ("B", JD B1 — the only study whose
    `live_prior_day_vp` `classify_live_context` actually consumes); every
    other study's live selection goes through
    `_freshest_data_book_by_recency_for_study` instead. Every other consumer
    of "the latest book" (`/books/latest`, `/cells/...`) keeps the
    build-recency semantics of `_latest_book_for_study` unchanged.

    Reuses `_list_books_for_study`'s DB+filesystem union so a CLI/daily-
    refresh-built book that was never indexed in the DB is still a
    candidate — that gap is exactly what let a stale demo book shadow a
    fresh full-range book (spe-ui-explainers)."""
    return await _select_book_cached(study_id, "prior_day", select_freshest_data_book)


async def _freshest_data_book_by_recency_for_study(study_id: str) -> ProbabilityBook | None:
    """The non-B LIVE anchor selector (JD B1, spe-ui-explainers Judgment
    Day) — picks by DATA RECENCY only, never requiring a resolvable
    `live_prior_day_vp` (that field is only ever CONSUMED for
    `_LIVE_PRIOR_DAY_STUDY_ID`). Gating every study on the B-only field used
    to silently drop valid, cell-rich A/C/D/E/F books whenever their own
    `date_to`'s D-1 Value Area simply didn't resolve. Callers MUST pair the
    returned book with `live_context.book_recency_staleness()` before
    rendering it, so a stale non-B book is warned or hidden — never shown as
    fresh."""
    return await _select_book_cached(study_id, "recency", select_freshest_data_book_by_recency)


def _load_book_or_404(book_id: str) -> ProbabilityBook:
    """`book_id = f"{study_id}__{data_range}__{code_hash[:8]}__{data_fingerprint}"`
    (design.md Decision F; R2-3 added the trailing `data_fingerprint`
    segment) — `study_id` never contains `"__"`, so the first `"__"`-split
    segment always recovers it without a second lookup table."""
    study_id = book_id.split("__", 1)[0]
    book = book_store.load_book(study_id, book_id)
    if book is None:
        raise HTTPException(status_code=404, detail=f"book_id={book_id!r} not found")
    return book


@router.get("/books")
@read_only_router.get("/books")
async def list_books(study_id: str | None = None) -> dict:
    if study_id is not None:
        _reject_unsafe_id(study_id, param_name="study_id")
        entries = await _list_books_for_study(study_id)
    else:
        entries = []
        for study in studies_registry.list_studies():
            entries.extend(await _list_books_for_study(study.id))
    return {"books": entries, "disclaimer": DISCLAIMER}


@router.get("/books/latest")
@read_only_router.get("/books/latest")
async def get_latest_book(study_id: str) -> dict:
    _reject_unsafe_id(study_id, param_name="study_id")
    book = await _latest_book_for_study(study_id)
    if book is None:
        raise HTTPException(
            status_code=404,
            detail=f"No book found for study_id={study_id!r} — run POST /books/build first",
        )
    payload = book.to_dict()
    payload["disclaimer"] = DISCLAIMER
    return payload


@router.get("/books/{book_id}")
@read_only_router.get("/books/{book_id}")
async def get_book(book_id: str, page: int = 1, page_size: int = 50) -> dict:
    _reject_unsafe_id(book_id, param_name="book_id")
    if page < 1 or page_size < 1:
        raise HTTPException(status_code=400, detail="page and page_size must be >= 1")
    book = _load_book_or_404(book_id)
    total = len(book.cells)
    start = (page - 1) * page_size
    end = start + page_size
    payload = book.to_dict()
    payload["cells"] = [c.to_dict() for c in book.cells[start:end]]
    payload["pagination"] = {"page": page, "page_size": page_size, "total_cells": total}
    payload["disclaimer"] = DISCLAIMER
    return payload


# ── Cells ────────────────────────────────────────────────────────────────

def _reject_path_traversal(value: str, *, param_name: str) -> None:
    """Lighter guard than `_reject_unsafe_id` — `cell_key` legitimately
    contains `:`/`=` (e.g. `"ABOVE_PRIOR_VAH::break_both::volume_z=high"`)
    and is NEVER interpolated into a filesystem path (`get_cell` only does
    an in-memory `cell_key ==` comparison against `book.cells`), so the
    strict `[A-Za-z0-9._-]` allowlist would reject legitimate values. Still
    reject the traversal/separator primitives defensively (JD Round 1
    FIX 2)."""
    if not value or ".." in value or "/" in value or "\\" in value:
        raise HTTPException(
            status_code=400,
            detail=f"{param_name}={value!r} contains disallowed path characters "
            "('..', '/', '\\\\')",
        )


@router.get("/cells/{study_id}/{cell_key}")
@read_only_router.get("/cells/{study_id}/{cell_key}")
async def get_cell(study_id: str, cell_key: str) -> dict:
    """Single-cell full disclosure envelope (spec.md "Cell endpoint returns
    the full disclosure envelope") — resolved against the LATEST book for
    `study_id`."""
    _reject_unsafe_id(study_id, param_name="study_id")
    _reject_path_traversal(cell_key, param_name="cell_key")
    book = await _latest_book_for_study(study_id)
    if book is None:
        raise HTTPException(
            status_code=404,
            detail=f"No book found for study_id={study_id!r} — run POST /books/build first",
        )
    cell = next((c for c in book.cells if c.cell_key == cell_key), None)
    if cell is None:
        raise HTTPException(
            status_code=404,
            detail=f"cell_key={cell_key!r} not found in latest book for study_id={study_id!r}",
        )
    return {
        "study_id": study_id,
        "book_id": book.book_id,
        "cell_key": cell.cell_key,
        "filters": cell.filters,
        "p_hat": cell.outcomes.p_hat,
        "n": cell.n,
        # JD (spe-ui-upgrade) FIX U3 — the "179 de 538" breakdown never
        # rendered live because this flat shape omitted n_success (only the
        # book `outcomes{...}` wire shape carried it); the frontend's
        # normalizeCell() reads it as a top-level fallback for this shape.
        "n_success": cell.outcomes.n_success,
        "ci": {
            "low": cell.outcomes.ci_low,
            "high": cell.outcomes.ci_high,
            "method": cell.outcomes.method,
        },
        "status": cell.status,
        "study_version": book.study_version,
        "data_range": book.data_range,
        "descriptives": cell.descriptives.to_dict(),
        # Probability Books are aggregate-only artifacts (design.md Decision
        # F) — no raw per-event sample is persisted, so this is always None
        # rather than a partially-fabricated sample.
        "event_sample": None,
        "event_sample_note": (
            "Probability Books are aggregate-only artifacts; raw per-event "
            "samples are not persisted."
        ),
        "disclaimer": DISCLAIMER,
    }


# ── Live context / scenarios ────────────────────────────────────────────

# JD Round 1 FIX 1 — the live board classifies against Study B's (vp_prior_day)
# own recorded `live_prior_day_vp`, never the Legacy registry's forming
# `vah_1D`/`val_1D`/`vpoc_1D` (see live_context.py module docstring).
_LIVE_PRIOR_DAY_STUDY_ID = "B"


async def _build_live_context() -> tuple[Any, ProbabilityBook | None]:
    """Returns `(context, prior_day_book)` — JD B6 (spe-ui-explainers
    Judgment Day) hands the SAME `prior_day_book` object back to the caller
    so `GET /live/scenarios` can REUSE it for study B instead of
    re-selecting (see that handler): re-selecting independently risked a
    mixed-basis race where the on-disk book set changes BETWEEN the two
    selections (e.g. a build job completing mid-request), so `context` would
    be built from book X while study B's scenarios matched against a
    DIFFERENT book Y."""
    inputs = capture_live_market_inputs(_require_app_state(), clock=time.time)

    # JD (spe-ui-explainers) — the FRESHEST-DATA book, not the most recently
    # BUILT one (see `_freshest_data_book_for_study`/`live_context.
    # select_freshest_data_book`): a stale demo book indexed later must never
    # shadow a fresh full-range book that only exists on disk.
    prior_day_book = await _freshest_data_book_for_study(_LIVE_PRIOR_DAY_STUDY_ID)

    context = classify_live_context(
        symbol=inputs.symbol,
        is_stale=inputs.is_stale,
        price=inputs.price,
        general_values=inputs.general_values,
        orderflow_values=inputs.orderflow_values,
        prior_day_book=prior_day_book,
    )
    return context, prior_day_book


@router.get("/live/context")
@read_only_router.get("/live/context")
async def get_live_context() -> dict:
    context, _prior_day_book = await _build_live_context()
    payload = context.to_dict()
    payload["disclaimer"] = DISCLAIMER
    return payload


@router.get("/live/scenarios")
@read_only_router.get("/live/scenarios")
async def get_live_scenarios() -> dict:
    context, prior_day_book = await _build_live_context()
    return await _assemble_live_scenarios(context, prior_day_book, _freshest_data_book_by_recency_for_study)


async def _assemble_live_scenarios(context: Any, prior_day_book: ProbabilityBook | None,
                                   select_other_book: Any) -> dict:
    """Assemble the shared live board using the caller's read-only selector."""
    scenarios: list[dict] = []
    for study in studies_registry.list_studies():
        book_stale = False
        book_stale_days: int | None = None
        book_source_date: str | None = None

        if study.id == _LIVE_PRIOR_DAY_STUDY_ID:
            # JD B6 (spe-ui-explainers Judgment Day) — REUSE the exact book
            # object `_build_live_context` already selected/classified
            # against, never re-select (see that function's docstring for
            # the mixed-basis race this avoids). Its own staleness
            # disclosure already lives on `context` (`book_stale*` fields).
            book = prior_day_book
            book_stale = context.book_stale
            book_stale_days = context.book_stale_days
            book_source_date = context.book_source_date
        else:
            # JD B1 (spe-ui-explainers Judgment Day, CRITICAL fix) — every
            # study OTHER than `_LIVE_PRIOR_DAY_STUDY_ID` never had its OWN
            # `live_prior_day_vp` consumed by `classify_live_context` in the
            # first place, so gating its selection on that B-only field
            # (the old `_freshest_data_book_for_study` call here) silently
            # dropped valid, cell-rich books whenever THEIR `date_to`'s D-1
            # VA simply didn't resolve — and, had one slipped through, its
            # staleness was never disclosed (B-only disclosure). Select by
            # DATA RECENCY instead (no `live_prior_day_vp` requirement) and
            # attach THIS book's own staleness so a stale non-B book is
            # warned or hidden — never silently shown as fresh.
            book = await select_other_book(study.id)
            if book is not None:
                source_date, stale_days = book_recency_staleness(book)
                book_source_date = source_date
                if stale_days is None or stale_days < 0 or stale_days > LIVE_BOOK_MAX_STALE_DAYS:
                    # Unparseable, future/not-yet-finalized, or beyond the
                    # same mild-staleness tolerance the B path honors — hide
                    # rather than render an untrustworthy anchor as fresh.
                    book = None
                elif stale_days > 0:
                    book_stale = True
                    book_stale_days = stale_days

        if book is None:
            continue

        matched_any = False
        for matched in match_scenarios(context, book):
            matched_any = True
            entry = matched.to_dict()
            entry["study_id"] = study.id
            entry["study_version"] = book.study_version
            entry["data_range"] = book.data_range
            entry["book_id"] = book.book_id
            entry["book_stale"] = book_stale
            entry["book_stale_days"] = book_stale_days
            entry["book_source_date"] = book_source_date
            entry["disclaimer"] = DISCLAIMER
            scenarios.append(entry)

        # spe-dynamic-conditional-probabilities — a book may hold a
        # dynamic/sequential (conditional) cell for TODAY's already-realized
        # precondition even when the UNCONDITIONAL opening-context matcher
        # above found NOTHING for this book's own family (e.g. Study A/C
        # books: their base filter key isn't `opening_context`, so
        # `match_scenarios` structurally never matches them — see its own
        # docstring). Surface those conditional cells directly, tagged
        # `confirmation="conditional-only"` so a consumer never confuses
        # them with an unconditional opening-context match.
        if not matched_any:
            for cond in match_conditional_scenarios(context, book):
                scenarios.append({
                    "cell_key": cond["cell_key"],
                    "filters": {},
                    "n": cond["n"],
                    "p_hat": cond["p_hat"],
                    "ci": cond["ci"],
                    "status": cond["status"],
                    "confirmation": "conditional-only",
                    "conditional": [cond],
                    "study_id": study.id,
                    "study_version": book.study_version,
                    "data_range": book.data_range,
                    "book_id": book.book_id,
                    "book_stale": book_stale,
                    "book_stale_days": book_stale_days,
                    "book_source_date": book_source_date,
                    "disclaimer": DISCLAIMER,
                })
    return {
        "context": context.to_dict(),
        "scenarios": scenarios,
        "disclaimer": DISCLAIMER,
    }


# ── Build job (subprocess on .venv-nautilus — Decision G) ──────────────────

_VALID_BUILD_SOURCES = frozenset({"klines", "cache", "klines+flow"})


class BookBuildBody(BaseModel):
    study_id: str = "B"
    date_from: str
    date_to: str
    seed: int = 1
    symbol: str = "btcusdt"
    min_n: int = 50
    # R2-7: reachable via POST /books/build (previously CLI-only) — mirrors
    # `scripts/build_probability_book.py --source` (Batch 8 pivot). Default
    # "klines" matches `runner.build_book`'s own default.
    source: str = "klines"


class _BookBuildJob:
    """Lifecycle: queued -> running -> completed/failed/cancelled. Mirrors
    `backend/api/cache_routes.py`'s `_CacheJob` shape/lifecycle
    (`cache_routes.py:42-113`), field set adapted to a Probability Book
    build (design.md Decision G)."""

    def __init__(
        self, job_id: str, study_id: str, date_from: str, date_to: str,
        seed: int, symbol: str, min_n: int, source: str = "klines",
    ) -> None:
        self.job_id = job_id
        self.study_id = study_id
        self.date_from = date_from
        self.date_to = date_to
        self.seed = seed
        self.symbol = symbol
        self.min_n = min_n
        self.source = source
        self.status = "queued"
        self.proc: subprocess.Popen | None = None
        self.log_path: Path | None = None
        self.started_at: float = 0.0
        self.finished_at: float = 0.0
        self.return_code: int | None = None
        self.error: str | None = None
        self.book_id: str | None = None

    def to_dict(self) -> dict:
        elapsed = None
        if self.started_at > 0:
            end = self.finished_at if self.finished_at > 0 else time.time()
            elapsed = round(end - self.started_at, 1)
        return {
            "job_id": self.job_id,
            "status": self.status,
            "study_id": self.study_id,
            "date_from": self.date_from,
            "date_to": self.date_to,
            "seed": self.seed,
            "symbol": self.symbol,
            "min_n": self.min_n,
            "source": self.source,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed_seconds": elapsed,
            "return_code": self.return_code,
            "error": self.error,
            "book_id": self.book_id,
            "log_path": str(self.log_path) if self.log_path else None,
        }


_JOBS: dict[str, _BookBuildJob] = {}
_JOBS_MAX_KEEP = 20

# JD Round 1 FIX 6 (build-job robustness):
# (a) `_watch()` is scheduled with `asyncio.create_task` but nothing keeps a
#     strong reference to it — per the asyncio docs, the event loop only
#     holds a WEAK reference, so the task can be garbage-collected mid-run.
#     A module-level set holds the strong reference; `add_done_callback`
#     discards it once the task finishes (never grows unbounded).
_BACKGROUND_TASKS: set[asyncio.Task] = set()

# (b) cap on concurrently RUNNING build jobs — each one spawns a real
#     `.venv-nautilus` subprocess; unbounded concurrent spawns is an
#     uncontrolled resource-exhaustion vector on an unauthenticated-by-default
#     backend (CLAUDE.md RTB_LIVE_API_TOKEN is opt-in).
_MAX_CONCURRENT_BUILD_JOBS = 3


def _running_job_count() -> int:
    return sum(1 for j in _JOBS.values() if j.status in ("queued", "running"))


def _prune_jobs() -> None:
    if len(_JOBS) <= _JOBS_MAX_KEEP:
        return
    completed = [j for j in _JOBS.values() if j.status in ("completed", "failed", "cancelled")]
    completed.sort(key=lambda j: j.started_at)
    excess = len(_JOBS) - _JOBS_MAX_KEEP
    for j in completed[:excess]:
        _JOBS.pop(j.job_id, None)


def _resolve_nautilus_python() -> str:
    """Resolve `.venv-nautilus`'s Python from `backend/config.py`
    (`NAUTILUS_VENV_PATH`) — never a hardcoded dev-machine path (Threat
    Matrix §7). Same contract as `cache_routes._get_nautilus_venv_python`."""
    venv_path = backend_config.NAUTILUS_VENV_PATH
    if not venv_path or not os.path.isfile(venv_path):
        raise HTTPException(
            status_code=400,
            detail=(
                "Nautilus venv unavailable: backend.config.NAUTILUS_VENV_PATH does not "
                "resolve to an existing python executable. Configure NAUTILUS_VENV_PATH "
                "in .env or install .venv-nautilus at the repo root "
                "(see docs/NAUTILUS_BACKTESTER_USAGE.md)."
            ),
        )
    return venv_path


def _parse_book_result_from_log(log_path: Path | None) -> dict | None:
    """The CLI's final `print(json.dumps({"book_id": ..., "path": ...}))`
    is the LAST `{...}` block in the (INFO-log + stdout, merged via
    `stderr=subprocess.STDOUT`) log file — never guesses if it's missing or
    malformed."""
    if log_path is None:
        return None
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    idx = text.rfind("{")
    if idx == -1:
        return None
    import json as _json

    try:
        return _json.loads(text[idx:])
    except (ValueError, TypeError):
        return None


async def _index_built_book(study_id: str, book_id: str) -> None:
    book = book_store.load_book(study_id, book_id)
    if book is None:
        logger.warning("Build job reported book_id=%s but it is not readable from disk", book_id)
        return
    db = _get_db()
    if db is None:
        # Lab has no Data database; the canonical file remains discoverable.
        return
    try:
        await db.save_probability_book_index(_index_entry_from_book(book))
    except Exception as exc:
        logger.warning("Failed to index built book_id=%s: %s", book_id, exc)


@router.post("/books/build")
async def build_book(body: BookBuildBody) -> dict:
    """Trigger a Probability Book build as a `.venv-nautilus` subprocess
    (design.md Decision G) — never blocks the event loop. Returns the job
    dict immediately; poll `GET /jobs/{job_id}`."""
    try:
        datetime.strptime(body.date_from, "%Y-%m-%d")
        datetime.strptime(body.date_to, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=400, detail="date_from/date_to must be YYYY-MM-DD")
    if body.date_from > body.date_to:
        raise HTTPException(status_code=400, detail="date_from > date_to")
    if studies_registry.get_study(body.study_id) is None:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown study_id={body.study_id!r} — see GET /api/research/studies",
        )
    if body.min_n < 1:
        raise HTTPException(status_code=400, detail="min_n must be >= 1")
    if body.source not in _VALID_BUILD_SOURCES:
        raise HTTPException(
            status_code=400,
            detail=f"source={body.source!r} must be one of {sorted(_VALID_BUILD_SOURCES)}",
        )
    if _running_job_count() >= _MAX_CONCURRENT_BUILD_JOBS:
        raise HTTPException(
            status_code=429,
            detail=f"Too many concurrent build jobs ({_running_job_count()}/"
            f"{_MAX_CONCURRENT_BUILD_JOBS} running) — wait for one to finish or cancel it first",
        )

    venv_python = _resolve_nautilus_python()

    job_id = f"probbook_{int(time.time())}_{uuid.uuid4().hex[:6]}"
    job = _BookBuildJob(
        job_id, body.study_id, body.date_from, body.date_to, body.seed, body.symbol, body.min_n,
        body.source,
    )
    _JOBS[job_id] = job
    _prune_jobs()

    logs_dir = Path("logs")
    logs_dir.mkdir(exist_ok=True)
    job.log_path = logs_dir / f"probability_book_build_{job_id}.log"

    # Subprocess as an argument LIST — no shell, so no user-controlled string
    # ever reaches a shell (design.md §7 Threat Matrix).
    cmd = [
        venv_python,
        "scripts/build_probability_book.py",
        "--study", body.study_id,
        "--from", body.date_from,
        "--to", body.date_to,
        "--seed", str(body.seed),
        "--symbol", body.symbol,
        "--min-n", str(body.min_n),
        "--source", body.source,
    ]
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}

    fh = None
    try:
        fh = open(job.log_path, "w", encoding="utf-8", buffering=1)
        proc = subprocess.Popen(cmd, cwd=os.getcwd(), stdout=fh, stderr=subprocess.STDOUT, env=env)
    except Exception as exc:
        # JD Round 1 FIX 6(a): if `open()` succeeded but `Popen` raised, `fh`
        # would otherwise leak (never closed) — close it here on ANY launch
        # failure before propagating.
        if fh is not None:
            try:
                fh.close()
            except Exception:
                pass
        job.status = "failed"
        job.error = f"Failed to launch subprocess: {exc}"
        job.finished_at = time.time()
        raise HTTPException(status_code=500, detail=str(exc))

    job.proc = proc
    job.started_at = time.time()
    job.status = "running"

    async def _watch() -> None:
        try:
            rc = await asyncio.to_thread(proc.wait)
            job.return_code = rc
            job.finished_at = time.time()
            if job.status == "cancelled":
                pass
            elif rc == 0:
                job.status = "completed"
                result = _parse_book_result_from_log(job.log_path)
                if result and result.get("book_id"):
                    job.book_id = result["book_id"]
                    await _index_built_book(job.study_id, job.book_id)
            else:
                job.status = "failed"
                job.error = f"Subprocess exited with code {rc}"
        except Exception as exc:
            job.status = "failed"
            job.error = str(exc)
            job.finished_at = time.time()
        finally:
            try:
                fh.close()
            except Exception:
                pass

    # JD Round 1 FIX 6(b): the event loop only holds a WEAK reference to a
    # task created via `asyncio.create_task` (asyncio docs) — without a
    # strong reference elsewhere, the task object can be garbage-collected
    # mid-run, silently abandoning the watch. `_BACKGROUND_TASKS` holds the
    # strong reference; `add_done_callback` discards it once done so the set
    # never grows unbounded.
    watch_task = asyncio.create_task(_watch(), name=f"probability-book-watch-{job_id}")
    _BACKGROUND_TASKS.add(watch_task)
    watch_task.add_done_callback(_BACKGROUND_TASKS.discard)

    logger.info(
        "Probability book build job %s started: study=%s %s..%s (pid=%s, venv=%s)",
        job_id, body.study_id, body.date_from, body.date_to, proc.pid, venv_python,
    )

    return job.to_dict()


@router.get("/jobs")
async def list_jobs() -> list[dict]:
    jobs = sorted(_JOBS.values(), key=lambda j: j.started_at or 0, reverse=True)
    return [j.to_dict() for j in jobs]


@router.get("/jobs/{job_id}")
async def get_job(job_id: str) -> dict:
    job = _JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job {job_id!r} not found")
    out = job.to_dict()
    if job.log_path and job.log_path.exists():
        try:
            with open(job.log_path, "r", encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()
            out["log_tail"] = "".join(lines[-40:])
        except Exception as exc:
            out["log_tail"] = f"[error reading log: {exc}]"
    else:
        out["log_tail"] = ""
    return out


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(job_id: str) -> dict:
    job = _JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job {job_id!r} not found")
    if job.proc is None or job.status not in ("running", "queued"):
        return {"status": "already_terminal", "job_status": job.status}
    try:
        if job.proc.poll() is None:
            job.proc.terminate()
            job.status = "cancelled"
            logger.info("Probability book build job %s cancelled (SIGTERM)", job_id)
    except Exception as exc:
        logger.warning("Error cancelling job %s: %s", job_id, exc)
        raise HTTPException(status_code=500, detail=str(exc))
    return job.to_dict()
