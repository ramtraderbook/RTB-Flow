"""
Tests: worker.py D5 legacy-engine guard ordering (fix-auto-subprocess-control FIX #5).

Before this fix, worker.py marked the run 'in_progress' BEFORE evaluating the
D5 legacy-engine guard (a `generator_runs` row persisted before the legacy
retirement could still carry use_nautilus=false in config_json). The guard
then rejected via `storage.mark_run_failed`, which writes status='failed' —
a status stop_run's terminal check does NOT recognize (only 'completed',
'stopped', 'error'), leaving the run permanently "non-terminal" from
stop_run's point of view and invisible to the frontend's error rendering.

This file locks two things:
  1. The guard rejects BEFORE the in_progress UPDATE runs (ordering).
  2. MUST-CARRY: the final status the guard writes is 'error' (recognized as
     terminal by stop_run's `db_status in ("completed", "stopped", "error")`
     check), NOT 'failed'.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.generator.engine_policy import LEGACY_ENGINE_RETIRED_MSG


FAKE_ROW = {
    "run_id": "gen_legacy_saved",
    "run_type": "combinator",
    "backtest_mode": "fast",
    "config_json": '{"use_nautilus": false}',
}


def _run_worker_with_fake_conn():
    """Runs worker_mod._run against a fake conn and returns the list of SQL
    statements executed on it (in order), so ordering can be asserted."""
    import backend.generator.worker as worker_mod

    executed_sql: list[str] = []
    fake_conn = MagicMock()

    async def _execute(sql, params=None):
        executed_sql.append(sql)
        cursor = MagicMock()
        cursor.fetchone = AsyncMock(return_value=None)
        return cursor

    fake_conn.execute = AsyncMock(side_effect=_execute)
    fake_conn.commit = AsyncMock()

    mock_storage = MagicMock()
    mock_storage.mark_run_failed = AsyncMock(return_value=None)

    engine_run_llm = AsyncMock()

    with patch.object(worker_mod, "_open_db", AsyncMock(return_value=fake_conn)), \
         patch.object(worker_mod, "_fetch_run_row", AsyncMock(return_value=FAKE_ROW)), \
         patch("backend.generator.storage.GeneratorStorage", return_value=mock_storage), \
         patch("backend.storage.database.Database"), \
         patch("backend.generator.engine.GeneratorEngine") as mock_engine_cls:
        mock_engine_cls.return_value.run_llm = engine_run_llm

        import asyncio
        asyncio.run(worker_mod._run("gen_legacy_saved", "fake.db", "data"))

    return executed_sql, mock_storage, engine_run_llm, mock_engine_cls


def test_guard_reject_runs_before_in_progress_update():
    """The guard must reject (and return) before any 'in_progress' UPDATE is
    ever issued — no window where the DB shows in_progress for a run that
    will be rejected."""
    executed_sql, mock_storage, engine_run_llm, mock_engine_cls = _run_worker_with_fake_conn()

    in_progress_statements = [s for s in executed_sql if "'in_progress'" in s]
    assert in_progress_statements == [], (
        "worker.py must reject the D5 guard BEFORE marking the run "
        "in_progress — found in_progress UPDATE(s): "
        f"{in_progress_statements}"
    )
    engine_run_llm.assert_not_called()
    mock_engine_cls.assert_not_called()


def test_guard_reject_writes_error_not_failed_must_carry():
    """MUST-CARRY: stop_run's terminal check is
    `db_status in ("completed", "stopped", "error")` — 'failed' is NOT in
    that set. If the guard writes 'failed' (via storage.mark_run_failed),
    the run becomes permanently stuck as "non-terminal" from stop_run's
    perspective. The guard must write 'error' via the conn-based
    _mark_run_failed helper instead."""
    executed_sql, mock_storage, engine_run_llm, mock_engine_cls = _run_worker_with_fake_conn()

    error_statements = [s for s in executed_sql if "status = 'error'" in s]
    failed_statements = [s for s in executed_sql if "'failed'" in s]

    assert error_statements, "Expected a UPDATE ... SET status = 'error' statement"
    assert not failed_statements, (
        f"Guard must NOT write status='failed' — found: {failed_statements}"
    )
    # storage.mark_run_failed (writes 'failed') must not have been used for
    # this guard path — it stays reserved for the LLM completion path.
    mock_storage.mark_run_failed.assert_not_called()


def test_error_status_recognized_as_terminal_by_stop_run():
    """MUST-CARRY (direct check against the real terminal-status set used by
    stop_run): 'error' must be a member, 'failed' deliberately is not (that
    asymmetry is the actual bug fixed by FIX #5 — kept honest here so a
    future edit to the terminal-check tuple doesn't silently regress it)."""
    # Import the REAL terminal-status set stop_run uses, so a future edit to it in
    # the source is caught here instead of drifting from a hardcoded copy.
    from backend.api.generator_routes import TERMINAL_RUN_STATUSES
    assert "error" in TERMINAL_RUN_STATUSES
    assert "failed" not in TERMINAL_RUN_STATUSES


def test_guard_reject_message_reaches_error_message_column():
    executed_sql, mock_storage, engine_run_llm, mock_engine_cls = _run_worker_with_fake_conn()
    # Re-run to inspect call args directly (params) rather than just SQL text.
    import backend.generator.worker as worker_mod

    fake_conn = MagicMock()
    calls = []

    async def _execute(sql, params=None):
        calls.append((sql, params))
        cursor = MagicMock()
        cursor.fetchone = AsyncMock(return_value=None)
        return cursor

    fake_conn.execute = AsyncMock(side_effect=_execute)
    fake_conn.commit = AsyncMock()
    mock_storage2 = MagicMock()
    mock_storage2.mark_run_failed = AsyncMock(return_value=None)

    with patch.object(worker_mod, "_open_db", AsyncMock(return_value=fake_conn)), \
         patch.object(worker_mod, "_fetch_run_row", AsyncMock(return_value=FAKE_ROW)), \
         patch("backend.generator.storage.GeneratorStorage", return_value=mock_storage2), \
         patch("backend.storage.database.Database"), \
         patch("backend.generator.engine.GeneratorEngine"):
        import asyncio
        asyncio.run(worker_mod._run("gen_legacy_saved", "fake.db", "data"))

    guard_call = next(c for c in calls if "status = 'error'" in c[0])
    sql, params = guard_call
    assert LEGACY_ENGINE_RETIRED_MSG in params[0]
    assert params[-1] == "gen_legacy_saved"
