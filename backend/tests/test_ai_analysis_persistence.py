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
            "model": "claude-sonnet-4-6",
            "provider": "anthropic",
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
