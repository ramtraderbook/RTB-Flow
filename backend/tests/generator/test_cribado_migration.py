"""
Tests for SDD change nautilus-generator-cribado-migration.

Covers:
  - Change 1: default use_nautilus=True in Pydantic models
  - Change 2: depth/liq pre-flight gate (nautilus_indicator_gate module)
  - Change 3: SCREENING production-save hard gate (POST /strategies/{id}/save)
"""
from __future__ import annotations

import json
import pytest
import aiosqlite
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.generator_routes import router, set_generator_components
from backend.generator.storage import GeneratorStorage
from backend.generator.nautilus_indicator_gate import (
    find_unsupported_nautilus_indicators,
    build_unsupported_error_message,
)


# ── Helpers ───────────────────────────────────────────────────────────────────

_YAML_CLEAN = """\
name: clean_strategy
version: "2.0"
direction: LONG
required_conditions:
  - module: orderflow
    indicator: delta_current
    timeframe: 5m
    operator: ">"
    value: 100
optional_conditions:
  min_required: 1
  conditions:
    - module: general
      indicator: price_above_vwap_session
      operator: "=="
      value: true
"""

# Unported depth family (pulling_* — "Requiere BookTracker Nautilus",
# coverage_matrix.py). dom_/walls_/stacking_/exhaustion_ ARE ported now, so an
# unported family is needed to test that unsupported depth is still detected.
_YAML_WITH_DEPTH = """\
name: depth_strategy
version: "2.0"
direction: LONG
required_conditions:
  - module: depth
    indicator: pulling_dominant
    operator: "=="
    value: true
  - module: orderflow
    indicator: delta_current
    timeframe: 5m
    operator: ">"
    value: 100
"""

# Ported depth families (dom_/walls_) — SCREENING-only, MUST pass the gate now.
_YAML_WITH_PORTED_DEPTH = """\
name: ported_depth_strategy
version: "2.0"
direction: LONG
required_conditions:
  - module: depth
    indicator: dom_imbalance_pct
    operator: ">"
    value: 40
  - module: depth
    indicator: walls_bid_nearest
    operator: ">"
    value: 0
  - module: orderflow
    indicator: delta_current
    timeframe: 5m
    operator: ">"
    value: 100
"""

# Module-mislabel bypass: an unported depth key tagged module="general" must
# STILL be caught (the gate is key-name based, not module-only).
_YAML_MISLABELED_DEPTH = """\
name: mislabeled_strategy
version: "2.0"
direction: LONG
required_conditions:
  - module: general
    indicator: spoofing_detected
    operator: "=="
    value: true
"""

_YAML_WITH_LIQ = """\
name: liq_strategy
version: "2.0"
direction: LONG
required_conditions:
  - module: orderflow
    indicator: liq_cascade_active
    operator: "=="
    value: true
  - module: orderflow
    indicator: delta_current
    timeframe: 5m
    operator: ">"
    value: 50
"""

_YAML_WITH_DEPTH_AND_LIQ = """\
name: mixed_strategy
version: "2.0"
direction: LONG
required_conditions:
  - module: depth
    indicator: spoofing_detected
    operator: "=="
    value: true
  - module: orderflow
    indicator: liq_signal_5m
    operator: "=="
    value: true
  - module: orderflow
    indicator: delta_current
    timeframe: 5m
    operator: ">"
    value: 50
"""

_YAML_DEPTH_IN_STOP_LOSS = """\
name: sl_depth_strategy
version: "2.0"
direction: LONG
required_conditions:
  - module: orderflow
    indicator: delta_current
    timeframe: 5m
    operator: ">"
    value: 50
stop_loss:
  type: below_indicator
  module: depth
  indicator: pulling_near_price
  value: 0.1
  offset_pct: 0.1
"""


# ── Change 1: Default use_nautilus=True ───────────────────────────────────────

class TestDefaultUseNautilus:
    def test_run_body_default_true(self):
        from backend.api.generator_routes import RunBody
        body = RunBody(mode="auto")
        assert body.use_nautilus is True, "RunBody.use_nautilus must default to True"

    def test_run_manual_body_default_true(self):
        from backend.api.generator_routes import RunManualBody
        body = RunManualBody(yaml_content="name: x\n")
        assert body.use_nautilus is True, "RunManualBody.use_nautilus must default to True"

    def test_llm_run_body_default_true(self):
        from backend.api.generator_routes import LLMRunBody
        body = LLMRunBody(strategy_brief="Test the default Nautilus route.")
        assert body.use_nautilus is True, "LLMRunBody.use_nautilus must default to True"

    def test_field_still_parses_false(self):
        """The Pydantic field still accepts use_nautilus=False (backward-compat field
        parsing for saved configs) — but this does NOT mean routing is reachable.
        See test_route_rejects_use_nautilus_false below (retire-legacy-use-nautilus-flag)."""
        from backend.api.generator_routes import RunBody
        body = RunBody(mode="auto", use_nautilus=False)
        assert body.use_nautilus is False, "Field parsing must still accept False"

    def test_route_rejects_use_nautilus_false(self):
        """Legacy engine retired: use_nautilus=False is accepted by the Pydantic
        model but the route rejects it with HTTP 400 — it MUST NOT route to the
        legacy engine (retire-legacy-use-nautilus-flag)."""
        from unittest.mock import AsyncMock, MagicMock
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import backend.api.generator_routes as R

        R._current_run_id = None
        R._current_task = None
        R._current_process = None
        R._engine = MagicMock()
        R._storage = MagicMock()
        R._storage.get_recoverable_classic_runs = AsyncMock(return_value=[])
        R._storage.get_running_batch_run = AsyncMock(return_value=None)
        R._ws_manager = None

        app = FastAPI()
        app.include_router(R.router)
        client = TestClient(app)
        try:
            resp = client.post("/api/generator/run", json={"mode": "auto", "use_nautilus": False})
        finally:
            R._current_run_id = None
            R._current_task = None
            R._current_process = None
            R._engine = None
            R._storage = None

        assert resp.status_code == 400
        assert "retired" in resp.text.lower()


# ── Change 2: Depth/liq gate (nautilus_indicator_gate) ───────────────────────

class TestNautilusIndicatorGate:
    """Unit tests for the find_unsupported_nautilus_indicators() utility."""

    def test_clean_yaml_returns_empty(self):
        result = find_unsupported_nautilus_indicators(_YAML_CLEAN)
        assert result == [], f"Expected no unsupported indicators, got: {result}"

    def test_depth_in_required_conditions_is_detected(self):
        """Unported depth family (pulling_*) must still be flagged unsupported."""
        result = find_unsupported_nautilus_indicators(_YAML_WITH_DEPTH)
        assert any("pulling_dominant" in r for r in result), (
            f"depth.pulling_dominant (unported) should be detected; got: {result}"
        )

    def test_ported_depth_families_are_rejected_in_cribado(self):
        """Ported depth actors are SCREENING-only via fresh Replay: Cribado has no depth
        feed and fails closed, so the gate flags them too (CLAUDE.md, T4/S13)."""
        result = find_unsupported_nautilus_indicators(_YAML_WITH_PORTED_DEPTH)
        assert any("dom_imbalance_pct" in r for r in result), (
            f"Cribado has no depth feed; dom_imbalance_pct must be flagged; got: {result}"
        )

    def test_mislabeled_dead_depth_key_still_caught(self):
        """A dead depth key tagged module='general' must STILL be caught (key-name gate)."""
        result = find_unsupported_nautilus_indicators(_YAML_MISLABELED_DEPTH)
        assert any("spoofing_detected" in r for r in result), (
            f"spoofing_detected mislabeled module=general must still be flagged; got: {result}"
        )

    def test_always_none_keys_inside_ported_families_are_blocked(self):
        """Keys that are always-None inside an otherwise-ported depth family must be
        flagged even though dom_/sat_on/wall families are allowed — module-agnostic."""
        from backend.generator.nautilus_indicator_gate import is_cribado_supported
        # depth-module dead-within-family keys
        assert is_cribado_supported("depth", "dom_best_bid") is False
        assert is_cribado_supported("depth", "dom_spread") is False
        assert is_cribado_supported("depth", "dom_spread_ticks") is False
        assert is_cribado_supported("depth", "sat_on_bid_price") is False
        assert is_cribado_supported("depth", "sat_on_offer_price") is False
        assert is_cribado_supported("depth", "persistent_bid_walls_count") is False
        # mislabeled as general: still caught
        assert is_cribado_supported("general", "dom_best_bid") is False
        # Live ported depth keys are rejected in Cribado as well: no depth feed (T4/S13).
        for key in ("dom_imbalance_pct", "sat_on_bid", "dom_best_ask", "nearest_bid_wall"):
            assert is_cribado_supported("depth", key) is False
        # Non-depth keys are unaffected.
        assert is_cribado_supported("orderflow", "delta_5m") is True

    def test_liq_in_required_conditions_is_now_supported(self):
        """liq_cascade_active is now supported (LiquidationActor ported) — returns empty."""
        result = find_unsupported_nautilus_indicators(_YAML_WITH_LIQ)
        assert result == [], (
            f"liq_cascade_active should NOT be unsupported after LiquidationActor port. Got: {result}"
        )

    def test_mixed_depth_and_liq_only_depth_detected(self):
        """Only depth indicators are flagged — liq_* is now supported (LiquidationActor ported)."""
        result = find_unsupported_nautilus_indicators(_YAML_WITH_DEPTH_AND_LIQ)
        assert len(result) >= 1, (
            f"depth indicators should still be detected; got: {result}"
        )
        # Verify no liq_* entries remain
        liq_entries = [r for r in result if "liq_" in r]
        assert len(liq_entries) == 0, (
            f"liq_* indicators should NOT be unsupported after LiquidationActor port. Got: {result}"
        )

    def test_depth_in_stop_loss_is_detected(self):
        result = find_unsupported_nautilus_indicators(_YAML_DEPTH_IN_STOP_LOSS)
        assert any("depth" in r for r in result), (
            f"depth indicator in stop_loss should be detected; got: {result}"
        )

    def test_malformed_yaml_returns_empty_not_raises(self):
        result = find_unsupported_nautilus_indicators(":::not yaml:::")
        assert result == [], "Malformed YAML should return empty list, not raise"

    def test_empty_string_returns_empty(self):
        result = find_unsupported_nautilus_indicators("")
        assert result == []

    def test_error_message_names_offenders_depth_only(self):
        """Error message for depth-only offenders — liq_* no longer appears."""
        offenders = ["depth.dom_imbalance_pct"]
        msg = build_unsupported_error_message(offenders)
        assert "depth.dom_imbalance_pct" in msg
        # liq_* should NOT appear in the error message
        assert "liq_" not in msg, f"liq_* should not appear in unsupported message after port"
        # Nautilus is the only engine (legacy toggle removed); the message must not
        # advise toggling it off, only removing the offending conditions.
        assert "Remove" in msg
        assert "unsupported" in msg.lower()
        assert "toggle" not in msg.lower()

    def test_orderflow_non_liq_not_detected(self):
        yaml_ok = """\
name: ok_strat
required_conditions:
  - module: orderflow
    indicator: absorption_active_5m
    operator: "=="
    value: true
"""
        result = find_unsupported_nautilus_indicators(yaml_ok)
        assert result == [], f"Non-liq orderflow indicators should pass; got: {result}"

    def test_general_indicators_not_detected(self):
        yaml_ok = """\
name: general_strat
required_conditions:
  - module: general
    indicator: vwap_session_above
    operator: "=="
    value: true
"""
        result = find_unsupported_nautilus_indicators(yaml_ok)
        assert result == []


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome,layer', [
    ('fail_validate', 'config'), ('fail_validate', 'archetype'), ('fail_validate', 'fire_rate'),
    ('fail_validate', 'schema'), ('fail_validate', 'semantic'), ('fail_validate', 'critic'),
    ('fail_parse', 'parse'), ('fail_provider', 'provider'), ('skipped', None),
])
async def test_rejected_llm_iteration_cannot_be_saved(tmp_path, outcome, layer):
    storage, conn = await _make_test_storage_with_strategies()
    await conn.execute("INSERT INTO generator_runs (run_id, status, mode, config_json, created_at) VALUES ('llm_test', 'completed', 'llm', '{}', '2026-01-01')")
    strategy_id = await storage.save_llm_iteration('llm_test', 1, '', 'name: rejected\n', {'outcome': outcome}, {'strategy_name': 'rejected'})
    await conn.execute("UPDATE llm_iterations SET rejection_layer=? WHERE run_id='llm_test'", (layer,))
    await conn.commit()
    dest = tmp_path / 'strategies'
    dest.mkdir()
    (dest / 'rejected.yaml').write_text('original', encoding='utf-8')
    class Engine:
        strategies_dir = str(dest)
    app = FastAPI()
    app.include_router(router)
    set_generator_components(Engine(), storage, None)
    try:
        response = TestClient(app).post(f'/api/generator/strategies/{strategy_id}/save')
        assert response.status_code == 422
        assert 'rechazad' in str(response.json()['detail']).lower()
        assert (dest / 'rejected.yaml').read_text(encoding='utf-8') == 'original'
    finally:
        await conn.close()
        set_generator_components(None, None, None)


# ── Change 3: SCREENING production-save gate ─────────────────────────────────
# Uses inline async DB setup (matching the existing test_storage_trades.py pattern).


class _FakeDB:
    def __init__(self, conn) -> None:
        self._conn = conn


async def _open_memory_db():
    conn = await aiosqlite.connect(":memory:")
    await conn.execute("PRAGMA journal_mode=WAL;")
    await conn.execute("PRAGMA foreign_keys=ON;")
    conn.row_factory = aiosqlite.Row
    return conn


async def _make_test_storage_with_strategies():
    """Create in-memory storage with three strategies for Change 3 tests."""
    conn = await _open_memory_db()
    storage = GeneratorStorage(_FakeDB(conn))
    await storage.initialize()

    # Run row required by FK
    await conn.execute(
        "INSERT INTO generator_runs (run_id, status, mode, config_json, created_at) "
        "VALUES ('run_c3', 'completed', 'auto', '{}', '2026-01-01T00:00:00')"
    )
    # id=1: SCREENING without lineage
    await conn.execute(
        "INSERT INTO generator_strategies "
        "(run_id, strategy_name, direction, yaml_content, passes_filters, fitness_json, "
        "result_class, created_at) "
        "VALUES ('run_c3', 'strat_screen', 'LONG', 'name: strat_screen\n', 1, "
        "'{\"fitness_score\": 0.8}', 'SCREENING', '2026-01-01T00:00:00')"
    )
    # id=2: LEGACY (no lineage required)
    await conn.execute(
        "INSERT INTO generator_strategies "
        "(run_id, strategy_name, direction, yaml_content, passes_filters, fitness_json, "
        "result_class, created_at) "
        "VALUES ('run_c3', 'strat_legacy', 'LONG', 'name: strat_legacy\n', 1, "
        "'{\"fitness_score\": 0.7}', 'LEGACY', '2026-01-01T00:00:00')"
    )
    # id=3: SCREENING WITH validated lineage
    await conn.execute(
        "INSERT INTO generator_strategies "
        "(run_id, strategy_name, direction, yaml_content, passes_filters, fitness_json, "
        "result_class, created_at) "
        "VALUES ('run_c3', 'strat_validated', 'LONG', 'name: strat_validated\n', 1, "
        "'{\"fitness_score\": 0.9, \"promoted_to_nautilus_run_id\": \"nautilus_fresh_123\"}', "
        "'SCREENING', '2026-01-01T00:00:00')"
    )
    await conn.commit()
    return storage, conn


@pytest.mark.asyncio
async def test_get_strategy_by_id_returns_result_class():
    """get_strategy_by_id returns a dict with result_class and fitness_json."""
    storage, conn = await _make_test_storage_with_strategies()
    try:
        row = await storage.get_strategy_by_id(1)
        assert row is not None, "Strategy id=1 should exist"
        assert "result_class" in row, f"result_class missing from row: {row.keys()}"
        assert "fitness_json" in row, f"fitness_json missing from row: {row.keys()}"
        assert row["result_class"] == "SCREENING"
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_screening_save_blocked_without_lineage(tmp_path):
    """SCREENING strategy without promoted_to_nautilus_run_id → HTTP 422."""
    import os
    storage, conn = await _make_test_storage_with_strategies()

    class _FakeEngine:
        strategies_dir = str(tmp_path / "strategies")

    app = FastAPI()
    app.include_router(router)
    set_generator_components(_FakeEngine(), storage, None)

    try:
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post("/api/generator/strategies/1/save")
        assert resp.status_code == 422, (
            f"Expected 422 for SCREENING without lineage, got {resp.status_code}: {resp.text}"
        )
        body = resp.json()
        detail = body.get("detail", {})
        if isinstance(detail, dict):
            assert detail.get("error") == "SCREENING_PRODUCTION_GATE", (
                f"Expected SCREENING_PRODUCTION_GATE error; got: {detail}"
            )
        else:
            assert "SCREENING" in str(detail)
    finally:
        await conn.close()
        set_generator_components(None, None, None)


@pytest.mark.asyncio
async def test_legacy_save_not_blocked(tmp_path):
    """LEGACY strategy can be saved without any lineage requirement → HTTP 200."""
    import os
    storage, conn = await _make_test_storage_with_strategies()

    _dir = str(tmp_path / "strategies_legacy")
    os.makedirs(_dir, exist_ok=True)

    class _FakeEngine:
        pass
    _FakeEngine.strategies_dir = _dir

    app = FastAPI()
    app.include_router(router)
    set_generator_components(_FakeEngine(), storage, None)

    try:
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post("/api/generator/strategies/2/save")
        assert resp.status_code == 200, (
            f"LEGACY strategy save should succeed; got {resp.status_code}: {resp.text}"
        )
    finally:
        await conn.close()
        set_generator_components(None, None, None)


@pytest.mark.asyncio
async def test_screening_with_lineage_save_allowed(tmp_path):
    """SCREENING strategy WITH promoted_to_nautilus_run_id → HTTP 200 (save allowed)."""
    import os
    storage, conn = await _make_test_storage_with_strategies()

    _dir = str(tmp_path / "strategies_validated")
    os.makedirs(_dir, exist_ok=True)

    class _FakeEngine:
        pass
    _FakeEngine.strategies_dir = _dir

    app = FastAPI()
    app.include_router(router)
    set_generator_components(_FakeEngine(), storage, None)

    try:
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post("/api/generator/strategies/3/save")
        assert resp.status_code == 200, (
            f"SCREENING with lineage should save; got {resp.status_code}: {resp.text}"
        )
    finally:
        await conn.close()
        set_generator_components(None, None, None)
