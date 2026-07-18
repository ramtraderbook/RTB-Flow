"""Regression tests for AI analysis history persistence."""

from __future__ import annotations

import asyncio

from backend.storage.database import Database


def _make_analysis(direction: str = "LARGOS", overall: str = "MEDIA") -> dict:
    return {
        "generated_at": "2026-06-10T12:00:00+00:00",
        "executive": {
            "direction": direction,
            "trade_signal": "Buscar largos en corrección",
            "sesgo_corto": "Alcista",
            "sesgo_largo": "Neutral",
        },
        "confidence_metadata": {
            "macro_1D": {"status": "READY", "uptime_h": 200.0, "gaps": 0},
            "tactical_4H": {"status": "READY", "uptime_h": 200.0, "gaps": 0},
            "contextual_1H": {"status": "PARTIAL", "uptime_h": 200.0, "gaps": 1},
            "passive_depth": {"status": "READY", "uptime_h": 200.0, "gaps": 0},
            "overall": overall,
        },
        "llm_usage": {
            "model": "claude-sonnet-5",
            "provider": "opencode_zen",
            "input_tokens": 5000,
            "output_tokens": 2000,
            "total_tokens": 7000,
            "estimated_cost_usd": 0.05,
            "latency_ms": 8000.0,
            "temperature": 0.3,
        },
        "sections": {"step1": "macro ok"},
        "tweets": {"a": "tweet1"},
    }


def test_save_ai_analysis_persists_direction_and_confidence() -> None:
    """Denormalized columns must use the actual parser output paths."""

    async def run() -> None:
        db = Database(":memory:")
        await db.connect()

        analysis = _make_analysis(direction="LARGOS", overall="MEDIA")
        await db.save_ai_analysis(analysis)

        rows = await db.load_ai_analysis_history()
        assert len(rows) == 1
        row = rows[0]

        assert row["direction"] == "LARGOS"
        assert row["confidence_overall"] == "MEDIA"
        assert row["analysis"] is not None
        assert row["analysis"]["executive"]["direction"] == "LARGOS"
        assert row["analysis"]["confidence_metadata"]["overall"] == "MEDIA"

        await db.close()

    asyncio.run(run())


def test_save_ai_analysis_handles_missing_keys_gracefully() -> None:
    """Missing optional AI metadata should persist NULL instead of crashing."""

    async def run() -> None:
        db = Database(":memory:")
        await db.connect()

        analysis = {
            "generated_at": "2026-06-10T12:00:00+00:00",
            "llm_usage": {"model": "test", "provider": "test"},
        }
        await db.save_ai_analysis(analysis)

        rows = await db.load_ai_analysis_history()
        assert len(rows) == 1
        assert rows[0]["direction"] is None
        assert rows[0]["confidence_overall"] is None

        await db.close()

    asyncio.run(run())


# ── History-prune rollback regression ─────────────────────────────────────


async def _seed_history(db: Database, count: int = 10) -> list[int]:
    """Insert *count* valid rows and return their IDs in insertion order."""
    ids: list[int] = []
    for i in range(count):
        row_id = await db.save_ai_analysis(
            _make_analysis(direction=f"DIR_{i}", overall="ALTA")
        )
        ids.append(row_id)
    return ids


def test_save_does_not_prune_and_stale_rollback_preserves_valid_rows() -> None:
    """Regression: save_ai_analysis must NOT prune on insert.

    Scenario: 10 valid rows exist → stale row #11 inserted → stale rollback
    deletes only #11 → all 10 valid rows must survive intact.
    """

    async def run() -> None:
        db = Database(":memory:")
        await db.connect()

        # Seed 10 valid rows
        valid_ids = await _seed_history(db, 10)
        assert len(valid_ids) == 10

        # Simulate stale insert (row #11) — save_ai_analysis must NOT prune
        stale_id = await db.save_ai_analysis(
            _make_analysis(direction="STALE", overall="BAJA")
        )

        # Before rollback: 11 rows exist (prune was deferred)
        all_rows = await db.load_ai_analysis_history()
        assert len(all_rows) == 10  # load returns LIMIT 10, but 11 exist in DB

        # Verify 11 rows actually in DB (bypass load LIMIT)
        async with db._conn.execute("SELECT COUNT(*) FROM ai_analysis_history") as cur:
            count_row = await cur.fetchone()
            assert count_row[0] == 11, "save_ai_analysis must not prune on insert"

        # Rollback stale row
        await db.delete_ai_analysis_by_id(stale_id)

        # After rollback: exactly 10 valid rows, no stale row
        remaining = await db.load_ai_analysis_history()
        assert len(remaining) == 10
        directions = [r["direction"] for r in remaining]
        assert "STALE" not in directions, "Stale row was not rolled back"
        for vid in valid_ids:
            assert any(r["id"] == vid for r in remaining), (
                f"Valid row id={vid} was lost during stale rollback"
            )

        await db.close()

    asyncio.run(run())


def test_prune_ai_analysis_history_trims_to_limit() -> None:
    """prune_ai_analysis_history must keep only the latest *limit* rows."""

    async def run() -> None:
        db = Database(":memory:")
        await db.connect()

        # Seed 12 rows (no auto-prune on save)
        ids = await _seed_history(db, 12)

        # All 12 exist before prune
        async with db._conn.execute("SELECT COUNT(*) FROM ai_analysis_history") as cur:
            count_row = await cur.fetchone()
            assert count_row[0] == 12

        # Prune to 10
        deleted = await db.prune_ai_analysis_history(limit=10)
        assert deleted == 2, f"Expected 2 rows deleted, got {deleted}"

        # Exactly 10 remain, and they are the latest
        remaining = await db.load_ai_analysis_history()
        assert len(remaining) == 10
        remaining_ids = {r["id"] for r in remaining}
        # The 2 oldest (ids[0], ids[1]) must be gone
        assert ids[0] not in remaining_ids
        assert ids[1] not in remaining_ids
        # The 10 newest must survive
        for expected_id in ids[2:]:
            assert expected_id in remaining_ids

        await db.close()

    asyncio.run(run())


def test_prune_noop_when_at_or_below_limit() -> None:
    """prune must delete 0 rows when count <= limit."""

    async def run() -> None:
        db = Database(":memory:")
        await db.connect()

        await _seed_history(db, 5)
        deleted = await db.prune_ai_analysis_history(limit=10)
        assert deleted == 0

        async with db._conn.execute("SELECT COUNT(*) FROM ai_analysis_history") as cur:
            count_row = await cur.fetchone()
            assert count_row[0] == 5

        await db.close()

    asyncio.run(run())
