"""Immutable JSON Probability Book store — round-trip + immutability.

Requirement "Manual On-Demand Book Builds" (spec.md): "Building a new book
preserves prior books" — a prior `book_id` MUST remain unchanged and
fetchable. Design.md Decision F.
"""
from __future__ import annotations

import pytest

from backend.probability.book_store import (
    BookImmutabilityError,
    list_books,
    load_book,
    save_book,
)
from backend.probability.stats.descriptives import Descriptives
from backend.probability.types import Cell, CellDescriptives, OutcomeStats, ProbabilityBook


def _make_book(book_id: str = "B__2026-01-01_2026-01-02__abcd1234", n: int = 60) -> ProbabilityBook:
    cell = Cell(
        cell_key="ABOVE_PRIOR_VAH",
        filters={"opening_context": "ABOVE_PRIOR_VAH"},
        n=n,
        outcomes=OutcomeStats(
            p_hat=0.6, ci_low=0.4618, ci_high=0.7239, method="wilson", n_success=36
        ),
        descriptives=CellDescriptives(
            mfe_bps=Descriptives(mean=10.0, std=2.0, p50=9.5, p90=15.0),
            mae_bps=Descriptives(mean=-5.0, std=1.5, p50=-4.5, p90=-1.0),
            time_to_touch_min=Descriptives(mean=30.0, std=10.0, p50=25.0, p90=55.0),
        ),
        status="OK",
    )
    return ProbabilityBook(
        book_id=book_id,
        study_id="B",
        study_version="1.0.0",
        symbol="BTCUSDT",
        built_at="2026-01-02T00:00:00+00:00",
        data_range="2026-01-01_2026-01-02",
        code_hash="abcd1234ef",
        feature_hash="feat1234",
        calendar_config={"ib_minutes": 60, "overnight_minutes": 480, "gap_reference": "prior_utc_close"},
        min_n=50,
        cells=[cell],
        global_notes=["synthetic fixture"],
    )


def test_round_trip_write_read(tmp_path) -> None:
    book = _make_book()
    path = save_book(book, root=tmp_path)
    assert path.exists()
    assert path.name == f"{book.book_id}.json"

    loaded = load_book("B", book.book_id, root=tmp_path)
    assert loaded is not None
    assert loaded.to_dict() == book.to_dict()


def test_load_missing_book_returns_none(tmp_path) -> None:
    assert load_book("B", "does-not-exist", root=tmp_path) is None


def test_prior_book_id_is_immutable(tmp_path) -> None:
    book = _make_book()
    save_book(book, root=tmp_path)

    mutated = _make_book(book_id=book.book_id, n=999)
    with pytest.raises(BookImmutabilityError):
        save_book(mutated, root=tmp_path)

    # The original on-disk book must remain unchanged (spec.md "Building a
    # new book preserves prior books").
    reloaded = load_book("B", book.book_id, root=tmp_path)
    assert reloaded is not None
    assert reloaded.cells[0].n == 60


def test_resaving_an_identical_book_is_a_noop(tmp_path) -> None:
    book = _make_book()
    save_book(book, root=tmp_path)
    save_book(book, root=tmp_path)  # must not raise — idempotent re-save

    assert list_books("B", root=tmp_path) == [book.book_id]


def test_a_new_book_id_does_not_disturb_a_prior_one(tmp_path) -> None:
    book_1 = _make_book(book_id="B__2026-01-01_2026-01-02__aaaaaaaa")
    book_2 = _make_book(book_id="B__2026-02-01_2026-02-02__bbbbbbbb")

    save_book(book_1, root=tmp_path)
    save_book(book_2, root=tmp_path)

    assert load_book("B", book_1.book_id, root=tmp_path).to_dict() == book_1.to_dict()
    assert load_book("B", book_2.book_id, root=tmp_path).to_dict() == book_2.to_dict()
    assert sorted(list_books("B", root=tmp_path)) == sorted([book_1.book_id, book_2.book_id])


# ── JD B4 (spe-ui-explainers Judgment Day): atomic write ────────────────

def test_save_book_never_leaves_a_temp_file_behind(tmp_path) -> None:
    """`save_book` writes to a temp file then renames into place — after a
    successful save, no stray `.tmp` file should remain in the book
    directory."""
    book = _make_book()
    path = save_book(book, root=tmp_path)
    assert path.exists()

    leftovers = list(path.parent.glob("*.tmp"))
    assert leftovers == [], f"atomic write left stray temp file(s): {leftovers}"


def test_save_book_final_file_is_never_partially_written(tmp_path) -> None:
    """The book directory must only ever contain the final, fully-written
    JSON file for a given book_id — never an intermediate/partial one a
    concurrent reader could observe (the atomicity `os.replace` guarantees)."""
    book = _make_book()
    path = save_book(book, root=tmp_path)

    # A reader must always see EITHER the complete file or nothing — never a
    # truncated fragment. Round-tripping through `load_book` (full JSON
    # parse + dataclass reconstruction) is the strongest available proof
    # the bytes on disk are exactly what `_serialize` produced.
    assert load_book("B", book.book_id, root=tmp_path).to_dict() == book.to_dict()
    assert path.read_text(encoding="utf-8").endswith("\n")
