"""JD Round 2 FIX R2-6 (both judges, WARNING) — `backend/storage/
database.py`'s `load_probability_books_index`/`get_probability_book_index`
SELECT lists omitted the four `live_prior_day_vp_*` columns that
`save_probability_book_index` already writes, so the DB-index path of
`GET /api/research/books` silently dropped `live_prior_day_vp` — the
filesystem-scan fallback (`research_routes._list_books_for_study` ->
`_index_entry_from_book`) carried it fine, so the two paths disagreed.

Real in-memory SQLite (`Database(":memory:")`, mirrors
`test_ai_analysis_persistence.py`'s established pattern) — no mocks, exact
column-level regression coverage.
"""
from __future__ import annotations

import asyncio

from backend.storage.database import Database


def _make_index_entry(
    book_id: str = "B__2026-01-01_2026-01-02__aaaaaaaa__bbbbbbbb",
    *,
    live_prior_day_vp: dict | None = None,
) -> dict:
    return {
        "book_id": book_id,
        "study_id": "B",
        "study_version": "1.0.0",
        "symbol": "BTCUSDT",
        "built_at": "2026-01-02T23:59:59+00:00",
        "data_range": "2026-01-01_2026-01-02",
        "code_hash": "aaaaaaaa11111111",
        "feature_hash": "feedfacefeedface",
        "min_n": 50,
        "book_path": f"data/probability_books/B/{book_id}.json",
        "live_prior_day_vp": live_prior_day_vp,
    }


def test_load_probability_books_index_carries_live_prior_day_vp() -> None:
    async def run() -> None:
        db = Database(":memory:")
        await db.connect()

        entry = _make_index_entry(
            live_prior_day_vp={"vah": 100.0, "val": 90.0, "vpoc": 95.0, "source_date": "2026-01-01"}
        )
        await db.save_probability_book_index(entry)

        rows = await db.load_probability_books_index("B")
        assert len(rows) == 1
        row = rows[0]
        assert row["book_id"] == entry["book_id"]
        assert row["live_prior_day_vp"] == {
            "vah": 100.0, "val": 90.0, "vpoc": 95.0, "source_date": "2026-01-01",
        }
        # The 4 flat columns must never leak into the returned dict —
        # `live_prior_day_vp` is the sole reconstructed nested key.
        assert "live_prior_day_vp_vah" not in row
        assert "live_prior_day_vp_val" not in row
        assert "live_prior_day_vp_vpoc" not in row
        assert "live_prior_day_vp_source_date" not in row

        await db.close()

    asyncio.run(run())


def test_load_probability_books_index_none_when_book_predates_the_field() -> None:
    """A book indexed BEFORE `live_prior_day_vp` existed (JD Round 1 FIX 1)
    has NULL in all 4 columns — must reconstruct to `None`, never a
    partially-fabricated `{"vah": None, ...}` dict."""
    async def run() -> None:
        db = Database(":memory:")
        await db.connect()

        entry = _make_index_entry(
            book_id="B__2026-01-01_2026-01-02__cccccccc__dddddddd",
            live_prior_day_vp=None,
        )
        await db.save_probability_book_index(entry)

        rows = await db.load_probability_books_index("B")
        assert len(rows) == 1
        assert rows[0]["live_prior_day_vp"] is None

        await db.close()

    asyncio.run(run())


def test_get_probability_book_index_carries_live_prior_day_vp() -> None:
    async def run() -> None:
        db = Database(":memory:")
        await db.connect()

        entry = _make_index_entry(
            book_id="B__2026-01-01_2026-01-02__eeeeeeee__ffffffff",
            live_prior_day_vp={"vah": 200.0, "val": 180.0, "vpoc": 190.0, "source_date": "2026-01-01"},
        )
        await db.save_probability_book_index(entry)

        row = await db.get_probability_book_index(entry["book_id"])
        assert row is not None
        assert row["live_prior_day_vp"] == {
            "vah": 200.0, "val": 180.0, "vpoc": 190.0, "source_date": "2026-01-01",
        }

        await db.close()

    asyncio.run(run())


def test_get_probability_book_index_returns_none_for_unknown_book_id() -> None:
    async def run() -> None:
        db = Database(":memory:")
        await db.connect()

        row = await db.get_probability_book_index("does-not-exist")
        assert row is None

        await db.close()

    asyncio.run(run())
