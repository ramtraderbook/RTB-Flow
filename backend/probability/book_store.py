"""Immutable JSON artifact store for Probability Books (design.md Decision F).

Pure stdlib/pathlib/json — this module (like `stats/` and `calendar.py`) MUST
NEVER import `nautilus_trader`, directly or transitively. It is read by the
default-venv presenter path (`research_routes.py`) and only ever WRITTEN from
the offline `.venv-nautilus` miner path (`runner.py`/CLI) — see design.md §3.

Books are keyed by
``book_id = f"{study_id}__{data_range}__{code_hash[:8]}__{data_fingerprint}"``
(design.md Decision F; the trailing ``data_fingerprint`` segment was added
by JD Round 2 FIX R2-3 — ``runner._compute_data_fingerprint``, so a
legitimate re-run over the SAME window against NEW underlying data never
collides with `BookImmutabilityError`) and stored at
``data/probability_books/{study_id}/{book_id}.json`` (gitignored). They are
immutable once written: re-saving the same `book_id` with DIFFERENT bytes
raises `BookImmutabilityError` — a code/data bug, never a legitimate
overwrite, since determinism (Decision D) guarantees identical inputs
produce identical bytes. A re-save with IDENTICAL bytes is a no-op (keeps
rebuild idempotent without ever mutating a published book).
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

from backend.probability.types import ProbabilityBook

DEFAULT_BOOKS_DIR = Path("data/probability_books")

# JD Round 1 FIX 2 (defense-in-depth) — `research_routes.py` already
# sanitizes `study_id`/`book_id` at the API boundary before they ever reach
# this module, but this module is ALSO callable directly (CLI scripts,
# tests) — never trust a caller's input implicitly when it becomes part of
# a filesystem path. Same allowlist as the API-layer guard.
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


class BookImmutabilityError(RuntimeError):
    """Raised when a save would silently overwrite an existing `book_id`
    with different content."""


class UnsafeIdError(ValueError):
    """Raised when `study_id`/`book_id` contains characters outside the
    filesystem-path-safe allowlist (path traversal guard, JD Round 1 FIX 2)."""


def _check_safe_id(value: str, *, param_name: str) -> None:
    if not value or not _SAFE_ID_RE.match(value) or ".." in value or "/" in value or "\\" in value:
        raise UnsafeIdError(
            f"{param_name}={value!r} contains characters outside the allowed "
            "[A-Za-z0-9._-] set (path traversal guard)"
        )


def book_dir(study_id: str, root: Path = DEFAULT_BOOKS_DIR) -> Path:
    _check_safe_id(study_id, param_name="study_id")
    return root / study_id


def book_path(study_id: str, book_id: str, root: Path = DEFAULT_BOOKS_DIR) -> Path:
    _check_safe_id(book_id, param_name="book_id")
    return book_dir(study_id, root) / f"{book_id}.json"


def _serialize(book: ProbabilityBook) -> str:
    """Deterministic JSON serialization — sorted keys, stable indent, so a
    byte-identical rebuild (Decision D) survives round-tripping through
    disk."""
    return json.dumps(book.to_dict(), sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def save_book(book: ProbabilityBook, root: Path = DEFAULT_BOOKS_DIR) -> Path:
    """Write `book` to its immutable path. Idempotent for an identical
    re-save; raises `BookImmutabilityError` if the same `book_id` already
    exists on disk with DIFFERENT content."""
    path = book_path(book.study_id, book.book_id, root)
    payload = _serialize(book)

    if path.exists():
        existing = path.read_text(encoding="utf-8")
        if existing == payload:
            return path  # identical re-save — no-op, keeps rebuild idempotent
        raise BookImmutabilityError(
            f"book_id={book.book_id!r} already exists at {path} with "
            "different content — Probability Books are immutable once "
            "written (design.md Decision F)."
        )

    path.parent.mkdir(parents=True, exist_ok=True)
    # JD B4 (spe-ui-explainers Judgment Day) — ATOMIC write: `Path.write_text`
    # is NOT atomic, so a process killed mid-write could leave a truncated/
    # corrupt JSON file on disk for a later `load_book`/`_list_books_for_
    # study` scan to trip over. Write to a temp file in the SAME directory
    # (guarantees the same filesystem, so the following rename is atomic on
    # both POSIX and Windows) then `os.replace` into place — a reader either
    # sees the old file (not yet replaced) or the fully-written new one,
    # never a partial write.
    fd, tmp_path = tempfile.mkstemp(dir=str(path.parent), prefix=f".{book.book_id}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise
    return path


def load_book(
    study_id: str, book_id: str, root: Path = DEFAULT_BOOKS_DIR
) -> ProbabilityBook | None:
    """Read a book by `(study_id, book_id)`. Returns `None` when missing —
    never raises for a not-found book (callers decide 404 vs fallback;
    mirrors spec.md "Unknown book_id returns 404" at the API layer)."""
    path = book_path(study_id, book_id, root)
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return ProbabilityBook.from_dict(data)


def list_books(study_id: str, root: Path = DEFAULT_BOOKS_DIR) -> list[str]:
    """Stable-sorted `book_id`s on disk for a study — no DB dependency (the
    SQLite index in `backend/storage/database.py` is the fast/queryable
    path; this is the filesystem-truth fallback)."""
    d = book_dir(study_id, root)
    if not d.exists():
        return []
    return sorted(p.stem for p in d.glob("*.json"))
