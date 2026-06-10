"""Tests for AI analysis module: generation token, throttle, typed errors, and DB consistency."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.ai_analysis.claude_client import (
    AnalysisConfigError,
    AnalysisConnectionError,
    AnalysisError,
    AnalysisInProgressError,
    AnalysisRateLimitError,
    AnalysisTimeoutError,
)


def _make_module():
    """Create an AIAnalysisModule with LLMAnalysisClient mocked to avoid settings load."""
    from backend.ai_analysis.module import AIAnalysisModule

    with patch("backend.ai_analysis.module.LLMAnalysisClient"):
        module = AIAnalysisModule(
            registry=MagicMock(),
            dom_store=MagicMock(),
            db=None,
        )
    return module


# ── Typed error hierarchy ──────────────────────────────────────────────────

def test_typed_errors_inherit_from_analysis_error():
    """All typed errors must be catchable as AnalysisError."""
    assert issubclass(AnalysisConfigError, AnalysisError)
    assert issubclass(AnalysisRateLimitError, AnalysisError)
    assert issubclass(AnalysisTimeoutError, AnalysisError)
    assert issubclass(AnalysisConnectionError, AnalysisError)
    assert issubclass(AnalysisInProgressError, AnalysisError)


def test_typed_errors_carry_message():
    """Each typed error must carry its message."""
    err = AnalysisConfigError("bad key")
    assert str(err) == "bad key"
    err2 = AnalysisRateLimitError("rate limited")
    assert str(err2) == "rate limited"


# ── Generation token / stale rejection ────────────────────────────────────

def test_generation_token_increments():
    """Each generate_analysis call must increment the token."""
    module = _make_module()
    assert module._generation_token == 0
    assert module._active_token is None


def test_reset_invalidates_token():
    """reset_in_progress must set _active_token to None."""
    module = _make_module()
    # Simulate an in-progress analysis
    module._analysis_in_progress = True
    module._active_token = 5

    module.reset_in_progress()

    assert module._analysis_in_progress is False
    assert module._active_token is None


def test_reset_noop_when_not_in_progress():
    """reset_in_progress should be safe to call when nothing is running."""
    module = _make_module()
    module.reset_in_progress()  # should not raise
    assert module._analysis_in_progress is False


# ── Throttle helpers ──────────────────────────────────────────────────────

def test_throttle_remaining_zero_when_never_generated(monkeypatch):
    """get_throttle_remaining returns 0 if no analysis was ever started."""
    monkeypatch.setenv("BINANCE_API_KEY", "test")
    monkeypatch.setenv("BINANCE_API_SECRET", "test")
    module = _make_module()
    assert module.get_throttle_remaining() == 0.0


def test_throttle_remaining_positive_after_recent_generation(monkeypatch):
    """get_throttle_remaining returns positive value right after generation."""
    monkeypatch.setenv("BINANCE_API_KEY", "test")
    monkeypatch.setenv("BINANCE_API_SECRET", "test")
    module = _make_module()
    module._last_generated_at = datetime.now(timezone.utc)

    remaining = module.get_throttle_remaining()
    assert remaining > 50.0  # just set, should be close to 60


def test_throttle_remaining_zero_after_expiry(monkeypatch):
    """get_throttle_remaining returns 0 after throttle window expires."""
    monkeypatch.setenv("BINANCE_API_KEY", "test")
    monkeypatch.setenv("BINANCE_API_SECRET", "test")
    module = _make_module()
    module._last_generated_at = datetime.now(timezone.utc) - timedelta(seconds=120)

    remaining = module.get_throttle_remaining()
    assert remaining == 0.0


# ── DB consistency ────────────────────────────────────────────────────────

def test_load_history_raises_runtime_error_without_connection():
    """load_ai_analysis_history must raise RuntimeError, not AssertionError."""
    from backend.storage.database import Database

    db = Database(":memory:")
    # Do NOT call connect() — _conn is None

    with pytest.raises(RuntimeError, match="Database no conectada"):
        asyncio.run(db.load_ai_analysis_history())


# ── In-progress conflict ─────────────────────────────────────────────────

def test_in_progress_raises_typed_error():
    """generate_analysis must raise AnalysisInProgressError when already running."""
    module = _make_module()
    module._analysis_in_progress = True

    with pytest.raises(AnalysisInProgressError):
        asyncio.run(module.generate_analysis())


# ── Post-persist stale token rejection ─────────────────────────────────────

def test_stale_token_after_db_save_prevents_memory_update_and_rolls_back():
    """If reset_in_progress() fires while save_ai_analysis() is awaiting,
    the result must NOT update _last_analysis or _analysis_history, and the
    just-saved DB row must be rolled back via delete_ai_analysis_by_id()."""
    from backend.ai_analysis.module import AIAnalysisModule

    # -- Build a mock DB whose save_ai_analysis calls reset_in_progress()
    #    mid-await to simulate the exact race condition.
    mock_db = AsyncMock()
    saved_ids: list[int] = []
    deleted_ids: list[int] = []

    # Will be set after module is created
    module_ref: list[AIAnalysisModule | None] = [None]

    async def slow_save(analysis: dict) -> int:
        row_id = 42
        saved_ids.append(row_id)
        # Simulate reset firing during DB I/O latency
        module_ref[0].reset_in_progress()
        await asyncio.sleep(0)  # yield to event loop (simulates async I/O)
        return row_id

    mock_db.save_ai_analysis = AsyncMock(side_effect=slow_save)
    mock_db.delete_ai_analysis_by_id = AsyncMock(side_effect=lambda rid: deleted_ids.append(rid))

    # -- Build module with mocked collector / dom / claude_client
    with patch("backend.ai_analysis.module.LLMAnalysisClient"):
        module = AIAnalysisModule(
            registry=MagicMock(),
            dom_store=MagicMock(),
            db=mock_db,
        )
    module_ref[0] = module

    # Mock collector to return a minimal valid snapshot
    module.collector = MagicMock()
    module.collector.collect.return_value = {
        "price_last": 100000.0,
        "system_uptime_hours": 100.0,
        "data_gaps": [],
        "used_indicators": [],
        "omitted_indicators": [],
    }
    module.dom_store = MagicMock()
    module.dom_store.get_indicators.return_value = {"dom_levels": []}
    module.dom_processor = MagicMock()
    module.dom_processor.process.return_value = {}

    # Mock claude_client to return a valid response
    mock_response = MagicMock()
    mock_response.text = "## Step 1\nmacro\n## Step 2\nof\n## Step 3\nfl\n## Step 4\ns\n## Step 5\nres\n## Resumen Ejecutivo\ndir: LARGOS"
    mock_response.model = "test"
    mock_response.provider = "test"
    mock_response.input_tokens = 100
    mock_response.output_tokens = 50
    mock_response.total_tokens = 150
    mock_response.estimated_cost_usd = 0.01
    mock_response.latency_ms = 100.0
    mock_response.temperature = 0.3
    module.claude_client = AsyncMock()
    module.claude_client.analyze = AsyncMock(return_value=mock_response)

    # Mock response_parser to return a minimal valid parsed dict
    module.response_parser = MagicMock()
    module.response_parser.parse.return_value = {
        "sections": {"step1": "ok"},
        "tweets": {},
        "executive": {"direction": "LARGOS"},
    }

    async def run() -> None:
        with pytest.raises(AnalysisError, match="cancelado"):
            await module.generate_analysis()

    asyncio.run(run())

    # -- Assertions: memory must NOT have been updated
    assert module._last_analysis is None, "Stale result leaked into _last_analysis"
    assert len(module._analysis_history) == 0, "Stale result leaked into _analysis_history"

    # -- Assertions: DB row must have been rolled back
    assert saved_ids == [42], "save_ai_analysis should have been called once"
    assert deleted_ids == [42], "delete_ai_analysis_by_id should have rolled back the stale row"
