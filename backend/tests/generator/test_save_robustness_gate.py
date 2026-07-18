"""
Tests for Gate 6C server-side wiring: POST /strategies/{id}/save
(backend/api/generator_routes.py::save_strategy_to_production).

Covers the "strict-on-evidence, defer-on-absence" policy (see
openspec/changes/2026-07-17-robustness-gate-6c-generator-wiring/design.md):
  - A FRESH, content-bound Fase C stress-scenario receipt with a known-bad
    verdict (REJECT/INCONCLUSIVE always; CAUTION unless opted in) hard-blocks
    the save with 422 PROMOTION_ROBUSTNESS_REJECTED.
  - Absence of a receipt is the NORMAL pre-sweep state (a Generator strategy's
    YAML only exists on disk AFTER this save, so run_scenarios_nautilus.py
    cannot have produced a receipt for it yet) -> the save PROCEEDS with
    `robustness: "unvalidated"` in the response.
  - A ROBUST (or accepted CAUTION) receipt -> the save proceeds with
    `robustness: "validated"`.
  - The route content-binds against BOTH the raw DB `yaml_content` and its
    os.linesep-normalized form, because `save_strategy_to_production` writes
    the file in TEXT MODE (CRLF on Windows) while a receipt is earned against
    the ON-DISK bytes.
  - Gate-module ImportError -> the save proceeds (same "absence" class),
    never hard-fails the route.
  - The existing Change-3 SCREENING_PRODUCTION_GATE still fires FIRST and
    short-circuits before Gate 6C is ever evaluated.
"""
from __future__ import annotations

import hashlib
import os
from datetime import datetime, timezone
from typing import Any
from unittest.mock import patch

import aiosqlite
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import backend.api.generator_routes as generator_routes_module
from backend.api.generator_routes import router, set_generator_components
from backend.generator.storage import GeneratorStorage


# ── Helpers ───────────────────────────────────────────────────────────────────


class _FakeDB:
    def __init__(self, conn: Any) -> None:
        self._conn = conn


async def _open_memory_db() -> Any:
    conn = await aiosqlite.connect(":memory:")
    await conn.execute("PRAGMA journal_mode=WAL;")
    await conn.execute("PRAGMA foreign_keys=ON;")
    conn.row_factory = aiosqlite.Row
    return conn


async def _make_storage_with_strategy(
    yaml_content: str,
    *,
    strategy_name: str = "robustness_gate_test_strat",
    result_class: str = "LEGACY",
    fitness_json: str = "{}",
) -> tuple[GeneratorStorage, Any, int]:
    """LEGACY bypasses the pre-existing Change-3 SCREENING_PRODUCTION_GATE
    (mirrors test_promote_validated_gate.py / test_cribado_migration.py's
    fixtures) so these tests isolate Gate 6C behavior."""
    conn = await _open_memory_db()
    storage = GeneratorStorage(_FakeDB(conn))
    await storage.initialize()

    await conn.execute(
        "INSERT INTO generator_runs (run_id, status, mode, config_json, created_at) "
        "VALUES ('run_r6c', 'completed', 'auto', '{}', '2026-01-01T00:00:00')"
    )
    cur = await conn.execute(
        "INSERT INTO generator_strategies "
        "(run_id, strategy_name, direction, yaml_content, passes_filters, fitness_json, "
        "result_class, created_at) VALUES (?, ?, 'LONG', ?, 1, ?, ?, '2026-01-01T00:00:00')",
        ("run_r6c", strategy_name, yaml_content, fitness_json, result_class),
    )
    await conn.commit()
    strat_id = cur.lastrowid
    return storage, conn, int(strat_id or 0)


def _make_app(storage: Any, strategies_dir: str) -> FastAPI:
    class _FakeEngine:
        pass

    _FakeEngine.strategies_dir = strategies_dir  # type: ignore[attr-defined]

    app = FastAPI()
    app.include_router(router)
    set_generator_components(_FakeEngine(), storage, None)
    return app


def _lf_hash(yaml_content: str) -> str:
    return hashlib.sha256(yaml_content.encode("utf-8")).hexdigest()


def _crlf_hash(yaml_content: str) -> str:
    """Matches the route's own os.linesep-normalized hash exactly."""
    normalized = yaml_content.replace("\r\n", "\n").replace("\n", os.linesep)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _write_receipt(
    results_dir,
    stem: str,
    *,
    verdict: str = "ROBUST",
    yaml_sha256: str | None = None,
    generated_at: str | None = None,
    run_window: str = "2026-01-01_2026-01-31",
) -> None:
    import json

    run_dir = results_dir / f"scenarios_{stem}_{run_window}"
    run_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "strategy": stem,
        "generated_at": generated_at or datetime.now(timezone.utc).isoformat(),
    }
    if yaml_sha256 is not None:
        meta["strategy_yaml_sha256"] = yaml_sha256
    data = {"promotion_gate": verdict, "run": {"strategy": stem}, "meta": meta}
    (run_dir / "scenarios.json").write_text(json.dumps(data), encoding="utf-8")


_YAML = "name: robustness_gate_test_strat\nentry: original\n"


@pytest.fixture(autouse=True)
def _cleanup_generator_components():
    yield
    set_generator_components(None, None, None)


@pytest.fixture()
def _isolated_results_dir(tmp_path, monkeypatch):
    """Point the route's `_RESULTS_DIR` at a throwaway directory so these
    tests never read/write the real `results/` tree."""
    results_dir = tmp_path / "results"
    monkeypatch.setattr(generator_routes_module, "_RESULTS_DIR", results_dir)
    return results_dir


# ── Absence -> defer, save proceeds with robustness:"unvalidated" ───────────


@pytest.mark.asyncio
async def test_save_proceeds_unvalidated_when_no_receipt_exists(tmp_path, _isolated_results_dir):
    storage, conn, strat_id = await _make_storage_with_strategy(_YAML)
    app = _make_app(storage, str(tmp_path / "strategies"))
    try:
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post(f"/api/generator/strategies/{strat_id}/save")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "saved"
        assert body["robustness"] == "unvalidated"
    finally:
        await conn.close()


# ── Fresh, content-bound, known-bad verdicts -> 422 ──────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("verdict", ["REJECT", "INCONCLUSIVE"])
async def test_save_rejected_422_on_fresh_bound_bad_verdict(
    tmp_path, _isolated_results_dir, verdict
):
    storage, conn, strat_id = await _make_storage_with_strategy(_YAML)
    stem = "robustness_gate_test_strat"  # already filename-safe -> stem == strategy_name
    _write_receipt(_isolated_results_dir, stem, verdict=verdict, yaml_sha256=_lf_hash(_YAML))
    app = _make_app(storage, str(tmp_path / "strategies"))
    try:
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post(f"/api/generator/strategies/{strat_id}/save")
        assert resp.status_code == 422, resp.text
        detail = resp.json()["detail"]
        assert detail["error"] == "PROMOTION_ROBUSTNESS_REJECTED"
        assert detail["strategy_id"] == strat_id
        assert verdict in detail["bound_verdicts"]
        assert "run_scenarios_nautilus.py" in detail["action_required"]
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_save_rejected_422_body_matches_promotion_error_shape(tmp_path, _isolated_results_dir):
    """Structural shape parity with the existing PROMOTION_* 422 errors
    (error/message/strategy_id keys)."""
    storage, conn, strat_id = await _make_storage_with_strategy(_YAML)
    stem = "robustness_gate_test_strat"
    _write_receipt(_isolated_results_dir, stem, verdict="REJECT", yaml_sha256=_lf_hash(_YAML))
    app = _make_app(storage, str(tmp_path / "strategies"))
    try:
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post(f"/api/generator/strategies/{strat_id}/save")
        detail = resp.json()["detail"]
        assert set(detail.keys()) >= {
            "error", "message", "strategy_id", "best_verdict",
            "bound_verdicts", "action_required",
        }
        assert isinstance(detail["message"], str) and detail["message"]
    finally:
        await conn.close()


# ── CAUTION: blocked by default, passes with env opt-in ─────────────────────


@pytest.mark.asyncio
async def test_save_rejected_422_on_caution_by_default(tmp_path, _isolated_results_dir, monkeypatch):
    monkeypatch.delenv("ROBUSTNESS_GATE_ACCEPT_CAUTION", raising=False)
    storage, conn, strat_id = await _make_storage_with_strategy(_YAML)
    stem = "robustness_gate_test_strat"
    _write_receipt(_isolated_results_dir, stem, verdict="CAUTION", yaml_sha256=_lf_hash(_YAML))
    app = _make_app(storage, str(tmp_path / "strategies"))
    try:
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post(f"/api/generator/strategies/{strat_id}/save")
        assert resp.status_code == 422, resp.text
        assert resp.json()["detail"]["error"] == "PROMOTION_ROBUSTNESS_REJECTED"
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_save_allowed_on_caution_with_env_opt_in(tmp_path, _isolated_results_dir, monkeypatch):
    monkeypatch.setenv("ROBUSTNESS_GATE_ACCEPT_CAUTION", "1")
    storage, conn, strat_id = await _make_storage_with_strategy(_YAML)
    stem = "robustness_gate_test_strat"
    _write_receipt(_isolated_results_dir, stem, verdict="CAUTION", yaml_sha256=_lf_hash(_YAML))
    app = _make_app(storage, str(tmp_path / "strategies"))
    try:
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post(f"/api/generator/strategies/{strat_id}/save")
        assert resp.status_code == 200, resp.text
        assert resp.json()["robustness"] == "validated"
    finally:
        await conn.close()


# ── ROBUST -> validated ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_save_allowed_and_validated_on_robust_verdict(tmp_path, _isolated_results_dir):
    storage, conn, strat_id = await _make_storage_with_strategy(_YAML)
    stem = "robustness_gate_test_strat"
    _write_receipt(_isolated_results_dir, stem, verdict="ROBUST", yaml_sha256=_lf_hash(_YAML))
    app = _make_app(storage, str(tmp_path / "strategies"))
    try:
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post(f"/api/generator/strategies/{strat_id}/save")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "saved"
        assert body["robustness"] == "validated"
    finally:
        await conn.close()


# ── CRLF (on-disk, Windows text-mode-written) hash match ────────────────────


@pytest.mark.asyncio
async def test_save_matches_receipt_earned_against_crlf_written_yaml(tmp_path, _isolated_results_dir):
    """save_strategy_to_production writes yaml_content in TEXT MODE (CRLF on
    Windows). A receipt earned by hashing the ON-DISK (CRLF) bytes must still
    match against the DB's raw (LF) yaml_content via the route's dual hash set."""
    storage, conn, strat_id = await _make_storage_with_strategy(_YAML)
    stem = "robustness_gate_test_strat"
    _write_receipt(_isolated_results_dir, stem, verdict="ROBUST", yaml_sha256=_crlf_hash(_YAML))
    app = _make_app(storage, str(tmp_path / "strategies"))
    try:
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post(f"/api/generator/strategies/{strat_id}/save")
        assert resp.status_code == 200, resp.text
        assert resp.json()["robustness"] == "validated"
    finally:
        await conn.close()


# ── Gate-module ImportError -> graceful pass ─────────────────────────────────


@pytest.mark.asyncio
async def test_save_proceeds_unvalidated_when_gate_module_unimportable(tmp_path, _isolated_results_dir):
    """Even with a fresh receipt that WOULD otherwise 422-reject, an
    unimportable gate module must never hard-fail the route -- it is treated
    as the same 'no evidence available' class as absence."""
    storage, conn, strat_id = await _make_storage_with_strategy(_YAML)
    stem = "robustness_gate_test_strat"
    _write_receipt(_isolated_results_dir, stem, verdict="REJECT", yaml_sha256=_lf_hash(_YAML))
    app = _make_app(storage, str(tmp_path / "strategies"))

    import sys

    original = sys.modules.pop("backend_nautilus.live.robustness_gate", None)
    try:
        with patch.dict(sys.modules, {"backend_nautilus.live.robustness_gate": None}):
            client = TestClient(app, raise_server_exceptions=False)
            resp = client.post(f"/api/generator/strategies/{strat_id}/save")
        assert resp.status_code == 200, resp.text
        assert resp.json()["robustness"] == "unvalidated"
    finally:
        if original is not None:
            sys.modules["backend_nautilus.live.robustness_gate"] = original
        await conn.close()


# ── Change-3 gate ordering: SCREENING_PRODUCTION_GATE fires FIRST ───────────


@pytest.mark.asyncio
async def test_change3_screening_gate_fires_before_robustness_gate(tmp_path, _isolated_results_dir):
    """A SCREENING strategy without a validated lineage must be blocked by
    the PRE-EXISTING Change-3 gate, never reaching Gate 6C at all -- even
    when a fresh bound REJECT receipt is on disk (proving ordering, not just
    that BOTH gates independently 422)."""
    storage, conn, strat_id = await _make_storage_with_strategy(
        _YAML, result_class="SCREENING", fitness_json='{"fitness_score": 0.8}',
    )
    stem = "robustness_gate_test_strat"
    _write_receipt(_isolated_results_dir, stem, verdict="REJECT", yaml_sha256=_lf_hash(_YAML))
    app = _make_app(storage, str(tmp_path / "strategies"))
    try:
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post(f"/api/generator/strategies/{strat_id}/save")
        assert resp.status_code == 422, resp.text
        assert resp.json()["detail"]["error"] == "SCREENING_PRODUCTION_GATE"
    finally:
        await conn.close()
