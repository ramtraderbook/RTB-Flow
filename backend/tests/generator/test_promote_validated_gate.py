"""
Tests for the SCREENING -> VALIDATED promotion gate (POST /strategies/{id}/promote).

Covers backend/api/generator_routes.py::record_fresh_promotion — the hard gate
that must verify a fresh Nautilus replay run genuinely validated (status=done,
cache_mode=none, execution_mode=nautilus_trade_fill, result_class=VALIDATED)
before recording promotion lineage into fitness_json. Without this gate, a
still-running / errored / cache-based / non-canonical / non-validated run could
unlock production for a SCREENING strategy result.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any
from unittest.mock import patch

import pytest
import aiosqlite
from fastapi.testclient import TestClient
from fastapi import FastAPI

from backend.api.generator_routes import router, set_generator_components
from backend.generator.storage import GeneratorStorage


# ── Helpers ───────────────────────────────────────────────────────────────────


class _FakeDB:
    def __init__(self, conn: Any) -> None:
        self._conn = conn


async def _make_storage(conn: Any) -> GeneratorStorage:
    db = _FakeDB(conn)
    storage = GeneratorStorage(db)  # type: ignore[arg-type]
    await storage.initialize()
    return storage


async def _open_memory_db() -> aiosqlite.Connection:
    conn = await aiosqlite.connect(":memory:")
    await conn.execute("PRAGMA journal_mode=WAL;")
    await conn.execute("PRAGMA foreign_keys=ON;")
    conn.row_factory = aiosqlite.Row
    return conn


async def _insert_run(conn: Any, run_id: str) -> None:
    # config_json carries the screening date window; the promotion window gate compares
    # it against the fresh run's window (must match).
    await conn.execute(
        """
        INSERT INTO generator_runs (run_id, status, mode, config_json, created_at)
        VALUES (?, 'completed', 'auto', ?, '2026-01-01T00:00:00+00:00')
        """,
        # The owning run also stores the operator filters: the promote gate
        # re-applies them on the Replay metrics (replay approval).
        (run_id, '{"date_from": "2026-01-01", "date_to": "2026-03-10", '
                 '"min_profit_factor": 1.0, "max_drawdown_pct": 15.0, "min_trades": 10, '
                 '"min_win_rate": 0.0, "max_consecutive_losses": 15, '
                 '"min_avg_trade_pnl": 0.0, "max_stagnation_pct": 100.0}'),
    )
    await conn.commit()


async def _insert_strategy(conn: Any, run_id: str, name: str = "test_strat") -> int:
    cur = await conn.execute(
        """
        INSERT INTO generator_strategies (
            run_id, strategy_name, direction, yaml_content,
            passes_filters, created_at
        ) VALUES (?, ?, 'LONG', 'name: test\n', 1, '2026-01-01T00:00:00+00:00')
        """,
        (run_id, name),
    )
    await conn.commit()
    return int(cur.lastrowid or 0)


async def _setup_storage_with_strategy() -> tuple[GeneratorStorage, Any, int]:
    conn = await _open_memory_db()
    storage = await _make_storage(conn)
    await _insert_run(conn, "run_test_001")
    strat_id = await _insert_strategy(conn, "run_test_001", "strat_test")
    return storage, conn, strat_id


def _make_app(storage: Any) -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    set_generator_components(engine=None, storage=storage, ws_manager=None)
    return app


# The strategy rows inserted by _insert_strategy use this exact yaml_content; the
# identity gate fingerprints it on both sides, so a VALID run state must carry the
# matching fingerprint to pass (a legitimate "Validate fresh" run launches the row's
# own YAML, so they match).
_ROW_YAML = "name: test\n"


def _fp(yaml_text: str):
    from backend_nautilus.api.backtest_routes import yaml_identity_fingerprint
    return yaml_identity_fingerprint(yaml_text)


_VALID_STATE = {
    "status": "done",
    "cache_mode": "none",
    "execution_mode": "nautilus_trade_fill",
    "result_class": "VALIDATED",
    "strategy": "strat_test",
    "yaml_fingerprint": _fp(_ROW_YAML),
    # Fresh run window — must match the screening run's config window (see _insert_run).
    "date_from": "2026-01-01",
    "date_to": "2026-03-10",
    "capital": 500, "leverage": 5, "fees_pct": 0.055,
    "maker_fees_pct": 0.02, "slippage_pct": 0.01,
}


def _patched_accessor(return_value):
    """Patch the accessor at the import site used inside record_fresh_promotion."""
    return patch(
        "backend_nautilus.api.backtest_routes.get_run_validation_state",
        return_value=return_value,
    )


def _synthetic_snapshot(state, strat_id, run_id):
    """Consumer-boundary input, not a real receipt or proof of artifact verification.

    Deliberately inconsistent fields exercise defense in depth even where the
    upstream evidence producer would refuse to return such a snapshot.
    """
    start, end = date(2026, 1, 1), date(2026, 3, 10)
    return {
        "run_id": run_id, "strategy": "strat_test", "artifact_key": "strat_test",
        "status": state["status"], "result_class": state["result_class"],
        "context": {**state, "strategy_id": strat_id, "generator_run_id": "run_test_001"},
        "metrics": {
            "total_trades": 40, "profit_factor": 1.6, "max_drawdown_pct": 8.0,
            "win_rate": 55.0, "max_consecutive_losses": 4, "avg_trade": 1.2,
            "avg_win": 4.0, "avg_loss": -2.0, "total_pnl": 48.0,
            "result_class": "VALIDATED", "date_from": start.isoformat(), "date_to": end.isoformat(),
            "processed_aggtrade_days_utc": [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)],
        },
        "equity_curve": [{"timestamp": i, "equity": 500.0 + i} for i in range(20)],
        "trades": [],
    }


def _patched_snapshot(state, strat_id, run_id):
    return patch("backend_nautilus.api.backtest_routes.get_run_replay_evidence",
                 return_value=_synthetic_snapshot(state, strat_id, run_id))


async def _assert_no_promotion(storage, strat_id):
    row = await storage.get_strategy_by_id(strat_id)
    assert not row["fitness_json"]


# ── Tests: rejection cases ───────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize('field,missing', [('fees_pct', False), ('maker_fees_pct', True)])
async def test_promote_rejects_wrong_or_missing_economics(field, missing):
    storage, conn, strat_id = await _setup_storage_with_strategy()
    state = dict(_VALID_STATE)
    if missing:
        del state[field]
    else:
        state[field] = 0.5
    with _patched_snapshot(state, strat_id, 'run_abc'), TestClient(_make_app(storage)) as client:
        response = client.post(f'/api/generator/strategies/{strat_id}/promote', json={'nautilus_run_id': 'run_abc'})
    assert response.status_code == 422
    assert response.json()['detail']['error'] == 'PROMOTION_ECONOMICS_MISMATCH'
    assert field in response.json()['detail']['reason']
    await _assert_no_promotion(storage, strat_id)
    await conn.close()


@pytest.mark.asyncio
async def test_promote_rejected_when_status_not_done():
    storage, conn, strat_id = await _setup_storage_with_strategy()
    app = _make_app(storage)
    client = TestClient(app)

    state = dict(_VALID_STATE, status="running")
    with _patched_accessor(state):
        resp = client.post(
            f"/api/generator/strategies/{strat_id}/promote",
            json={"nautilus_run_id": "run_abc"},
        )

    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["error"] == "PROMOTION_RUN_NOT_VALIDATED"
    assert "status" in detail["failed_condition"]

    await conn.close()


@pytest.mark.asyncio
async def test_promote_rejected_when_cache_mode_not_none():
    storage, conn, strat_id = await _setup_storage_with_strategy()
    app = _make_app(storage)
    client = TestClient(app)

    state = dict(_VALID_STATE, cache_mode="nautilus_native")
    with _patched_snapshot(state, strat_id, "run_abc"):
        resp = client.post(
            f"/api/generator/strategies/{strat_id}/promote",
            json={"nautilus_run_id": "run_abc"},
        )

    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["error"] == "PROMOTION_RUN_NOT_VALIDATED"
    assert "cache_mode" in detail["failed_condition"]

    await _assert_no_promotion(storage, strat_id)
    await conn.close()


@pytest.mark.asyncio
async def test_promote_rejected_when_execution_mode_not_canonical():
    storage, conn, strat_id = await _setup_storage_with_strategy()
    app = _make_app(storage)
    client = TestClient(app)

    state = dict(_VALID_STATE, execution_mode="compat_fixed_slippage")
    with _patched_snapshot(state, strat_id, "run_abc"):
        resp = client.post(
            f"/api/generator/strategies/{strat_id}/promote",
            json={"nautilus_run_id": "run_abc"},
        )

    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["error"] == "PROMOTION_RUN_NOT_VALIDATED"
    assert "execution_mode" in detail["failed_condition"]

    await _assert_no_promotion(storage, strat_id)
    await conn.close()


@pytest.mark.asyncio
async def test_promote_rejected_when_result_class_not_validated():
    storage, conn, strat_id = await _setup_storage_with_strategy()
    app = _make_app(storage)
    client = TestClient(app)

    for bad_result_class in ("SCREENING", "EXPERIMENTAL", "BLOCKED", None):
        state = dict(_VALID_STATE, result_class=bad_result_class)
        with _patched_snapshot(state, strat_id, "run_abc"):
            resp = client.post(
                f"/api/generator/strategies/{strat_id}/promote",
                json={"nautilus_run_id": "run_abc"},
            )

        assert resp.status_code == 422, f"expected 422 for result_class={bad_result_class!r}"
        detail = resp.json()["detail"]
        assert detail["error"] == "PROMOTION_RUN_NOT_VALIDATED"
        assert "result_class" in detail["failed_condition"]
        await _assert_no_promotion(storage, strat_id)

    await conn.close()


@pytest.mark.asyncio
async def test_promote_rejected_when_run_id_not_found():
    storage, conn, strat_id = await _setup_storage_with_strategy()
    app = _make_app(storage)
    client = TestClient(app)

    with _patched_accessor(None):
        resp = client.post(
            f"/api/generator/strategies/{strat_id}/promote",
            json={"nautilus_run_id": "run_nonexistent"},
        )

    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["error"] == "PROMOTION_RUN_NOT_FOUND"

    await conn.close()


@pytest.mark.asyncio
async def test_promote_rejected_when_engine_unavailable():
    storage, conn, strat_id = await _setup_storage_with_strategy()
    app = _make_app(storage)
    client = TestClient(app)

    # Force the inline `from backend_nautilus.api.backtest_routes import
    # get_run_validation_state` inside record_fresh_promotion to raise
    # ImportError, simulating the engine not being installed/importable.
    import sys

    original = sys.modules.pop("backend_nautilus.api.backtest_routes", None)
    try:
        with patch.dict(sys.modules, {"backend_nautilus.api.backtest_routes": None}):
            resp = client.post(
                f"/api/generator/strategies/{strat_id}/promote",
                json={"nautilus_run_id": "run_abc"},
            )
        assert resp.status_code == 422
        detail = resp.json()["detail"]
        assert detail["error"] == "NAUTILUS_ENGINE_UNAVAILABLE"
    finally:
        if original is not None:
            sys.modules["backend_nautilus.api.backtest_routes"] = original

    await conn.close()


# ── Tests: allowed case ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_promote_allowed_when_all_conditions_hold():
    storage, conn, strat_id = await _setup_storage_with_strategy()
    app = _make_app(storage)
    client = TestClient(app)

    start, end = date(2026, 1, 1), date(2026, 3, 10)
    evidence = {
        "run_id": "run_validated_001", "strategy": "strat_test", "artifact_key": "strat_test",
        "status": "done", "result_class": "VALIDATED",
        "context": {**_VALID_STATE, "strategy_id": strat_id, "generator_run_id": "run_test_001"},
        "metrics": {
            "total_trades": 40, "profit_factor": 1.6, "max_drawdown_pct": 8.0,
            "win_rate": 55.0, "max_consecutive_losses": 4, "avg_trade": 1.2,
            "avg_win": 4.0, "avg_loss": -2.0, "total_pnl": 48.0,
            "result_class": "VALIDATED", "date_from": start.isoformat(), "date_to": end.isoformat(),
            "processed_aggtrade_days_utc": [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)],
        },
        "equity_curve": [{"timestamp": i, "equity": 500.0 + i} for i in range(20)],
        "trades": [],
    }
    with _patched_accessor(dict(_VALID_STATE)), patch(
        "backend_nautilus.api.backtest_routes.get_run_replay_evidence",
        return_value=evidence,
    ):
        resp = client.post(
            f"/api/generator/strategies/{strat_id}/promote",
            json={"nautilus_run_id": "run_validated_001"},
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "recorded"
    assert body["promoted_to"] == "run_validated_001"
    assert body["replay_approval"]["verdict"] == "APPROVED"

    # Verify lineage was actually persisted into fitness_json.
    row = await storage.get_strategy_by_id(strat_id)
    import json as _json

    fitness = _json.loads(row["fitness_json"] or "{}")
    assert fitness.get("promoted_to_nautilus_run_id") == "run_validated_001"
    # Lineage and filter verdict are persisted together in the real SQLite row.
    assert fitness["replay_approval"] == body["replay_approval"]

    await conn.close()


# ── Tests: identity gate (validate A, promote B) ─────────────────────────────


@pytest.mark.asyncio
async def test_promote_rejected_when_yaml_identity_mismatches():
    """A VALIDATED run for a DIFFERENT strategy (different YAML) must be rejected."""
    storage, conn, strat_id = await _setup_storage_with_strategy()
    app = _make_app(storage)
    client = TestClient(app)

    # Run is fully VALIDATED but ran a different YAML → fingerprint mismatch.
    state = dict(_VALID_STATE, yaml_fingerprint=_fp("name: a_DIFFERENT_strategy\n"))
    with _patched_snapshot(state, strat_id, "run_for_other_strategy"):
        resp = client.post(
            f"/api/generator/strategies/{strat_id}/promote",
            json={"nautilus_run_id": "run_for_other_strategy"},
        )

    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["error"] == "PROMOTION_IDENTITY_MISMATCH"
    assert detail["reason"] == "yaml_fingerprint_mismatch"

    # Lineage must NOT have been recorded.
    row = await storage.get_strategy_by_id(strat_id)
    import json as _json
    fitness = _json.loads(row["fitness_json"] or "{}")
    assert fitness.get("promoted_to_nautilus_run_id") is None

    await conn.close()


@pytest.mark.asyncio
async def test_promote_rejected_when_window_mismatches():
    """A VALIDATED run of THIS strategy but over a different date window is rejected."""
    storage, conn, strat_id = await _setup_storage_with_strategy()
    app = _make_app(storage)
    client = TestClient(app)

    # Identity matches, but the run validated a different period than the screening.
    state = dict(_VALID_STATE, date_from="2026-04-01", date_to="2026-04-30")
    with _patched_snapshot(state, strat_id, "run_wrong_window"):
        resp = client.post(
            f"/api/generator/strategies/{strat_id}/promote",
            json={"nautilus_run_id": "run_wrong_window"},
        )

    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["error"] == "PROMOTION_WINDOW_MISMATCH"
    assert detail["run_window"] == ["2026-04-01", "2026-04-30"]
    assert detail["screening_window"] == ["2026-01-01", "2026-03-10"]

    # Lineage must NOT have been recorded.
    row = await storage.get_strategy_by_id(strat_id)
    import json as _json
    fitness = _json.loads(row["fitness_json"] or "{}")
    assert fitness.get("promoted_to_nautilus_run_id") is None

    await conn.close()


@pytest.mark.asyncio
async def test_promote_rejected_when_run_yaml_unavailable():
    """A VALIDATED run with no recorded YAML (named-strategy run) fails closed."""
    storage, conn, strat_id = await _setup_storage_with_strategy()
    app = _make_app(storage)
    client = TestClient(app)

    state = dict(_VALID_STATE, yaml_fingerprint=None)
    with _patched_snapshot(state, strat_id, "run_no_yaml"):
        resp = client.post(
            f"/api/generator/strategies/{strat_id}/promote",
            json={"nautilus_run_id": "run_no_yaml"},
        )

    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["error"] == "PROMOTION_IDENTITY_MISMATCH"
    assert detail["reason"] == "run_yaml_unavailable"

    await _assert_no_promotion(storage, strat_id)
    await conn.close()
