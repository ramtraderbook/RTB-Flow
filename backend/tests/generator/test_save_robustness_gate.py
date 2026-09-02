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
    exact on-disk form (only "\n" translated to os.linesep -- any existing
    "\r" is left untouched, replicating Python text-mode write byte-for-byte,
    NOT a "\r\n"-collapse-then-translate normalization), because
    `save_strategy_to_production` writes the file in TEXT MODE (CRLF on
    Windows) while a receipt is earned against the ON-DISK bytes.
  - Gate-module ImportError -> the save proceeds (same "absence" class),
    never hard-fails the route.
  - The existing Change-3 SCREENING_PRODUCTION_GATE still fires FIRST and
    short-circuits before Gate 6C is ever evaluated.
"""
from __future__ import annotations

import hashlib
import logging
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


def _disk_bytes_hash(yaml_content: str) -> str:
    """Hashes the ACTUAL on-disk bytes `save_strategy_to_production` writes:
    it opens the file in Python TEXT MODE ("w") and calls
    `f.write(yaml_content)`, which translates every "\\n" -> os.linesep and
    leaves any existing "\\r" untouched (text mode does NOT pre-collapse
    "\\r\\n" first). For content that already contains CRLF, this yields
    "\\r\\r\\n" on Windows -- the OLD (buggy) formula pre-collapsed "\\r\\n"
    to "\\n" first, which never matches those real disk bytes."""
    disk_form = yaml_content.replace("\n", os.linesep)
    return hashlib.sha256(disk_form.encode("utf-8")).hexdigest()


def _write_via_text_mode(path, yaml_content: str) -> None:
    """Faithfully replicates save_strategy_to_production's write path so a
    test can bind a receipt against the REAL on-disk bytes rather than a
    hand-rolled reimplementation of the translation."""
    with open(path, "w", encoding="utf-8") as f:
        f.write(yaml_content)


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
        assert body["robustness_reason"] == "no_receipt"
    finally:
        await conn.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("generated_at", "yaml_sha256"),
    [
        ("2020-01-01T00:00:00+00:00", _lf_hash(_YAML)),
        (None, _lf_hash("name: robustness_gate_test_strat\nentry: changed\n")),
    ],
    ids=["stale_receipt", "yaml_hash_mismatch"],
)
async def test_save_proceeds_unvalidated_when_receipt_is_stale_or_unbound(
    tmp_path, _isolated_results_dir, generated_at, yaml_sha256
):
    storage, conn, strat_id = await _make_storage_with_strategy(_YAML)
    _write_receipt(
        _isolated_results_dir,
        "robustness_gate_test_strat",
        verdict="REJECT",
        generated_at=generated_at,
        yaml_sha256=yaml_sha256,
    )
    app = _make_app(storage, str(tmp_path / "strategies"))
    try:
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post(f"/api/generator/strategies/{strat_id}/save")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "saved"
        assert body["robustness"] == "unvalidated"
        assert body["robustness_reason"] == "stale_or_unbound"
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
        assert "robustness_reason" not in body
    finally:
        await conn.close()


# ── CRLF (on-disk, Windows text-mode-written) hash match ────────────────────


@pytest.mark.asyncio
async def test_save_matches_receipt_earned_against_real_disk_bytes_of_lf_content(
    tmp_path, _isolated_results_dir
):
    """save_strategy_to_production writes yaml_content in TEXT MODE (CRLF on
    Windows). A receipt earned by hashing the ACTUAL on-disk bytes produced
    by that text-mode write (not a hand-rolled reimplementation) must still
    match against the DB's raw yaml_content via the route's dual hash set.

    This genuinely fails against the OLD formula
    (`yaml_content.replace("\\r\\n","\\n").replace("\\n", os.linesep)`) only
    when the disk write itself diverges from that pre-collapsed form -- for
    pure-LF DB content the old and new formulas agree, so this case alone is
    a regression guard, not a discriminator; see the CRLF-in-DB case below
    for the case that actually distinguishes old vs. new."""
    storage, conn, strat_id = await _make_storage_with_strategy(_YAML)
    stem = "robustness_gate_test_strat"

    disk_path = tmp_path / "on_disk_probe.yaml"
    _write_via_text_mode(disk_path, _YAML)
    real_disk_hash = hashlib.sha256(disk_path.read_bytes()).hexdigest()
    assert real_disk_hash == _disk_bytes_hash(_YAML)

    _write_receipt(_isolated_results_dir, stem, verdict="ROBUST", yaml_sha256=real_disk_hash)
    app = _make_app(storage, str(tmp_path / "strategies"))
    try:
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post(f"/api/generator/strategies/{strat_id}/save")
        assert resp.status_code == 200, resp.text
        assert resp.json()["robustness"] == "validated"
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_save_rejected_422_when_db_yaml_content_itself_contains_crlf(
    tmp_path, _isolated_results_dir
):
    """DB `yaml_content` already containing CRLF ("\\r\\n") is the case that
    actually discriminates the OLD (buggy) formula from the fixed one:

      - OLD: `yaml_content.replace("\\r\\n","\\n").replace("\\n", os.linesep)`
        pre-collapses "\\r\\n" -> "\\n" BEFORE translating -> produces a
        single CRLF, which is NOT what Python text-mode write actually
        produces for content that already has "\\r\\n" (text mode leaves
        existing "\\r" untouched and only translates "\\n", yielding
        "\\r\\r\\n" on Windows). The old hash therefore never matches the
        real on-disk bytes -> the gate silently DEFERS (false negative) even
        though a fresh, content-bound REJECT receipt exists.
      - FIXED: `yaml_content.replace("\\n", os.linesep)` replicates the
        text-mode translation exactly and matches the real disk bytes ->
        the REJECT receipt is correctly bound and matched -> 422.

    This test binds the receipt against the REAL on-disk bytes (via the
    actual text-mode write helper) and asserts the save is REJECTED, which
    fails against the old formula and passes against the fixed one.
    """
    crlf_yaml = "name: robustness_gate_test_strat\r\nentry: original\r\n"
    storage, conn, strat_id = await _make_storage_with_strategy(crlf_yaml)
    stem = "robustness_gate_test_strat"

    disk_path = tmp_path / "on_disk_probe_crlf.yaml"
    _write_via_text_mode(disk_path, crlf_yaml)
    real_disk_hash = hashlib.sha256(disk_path.read_bytes()).hexdigest()
    assert real_disk_hash == _disk_bytes_hash(crlf_yaml)

    # Sanity: on Windows (os.linesep == "\r\n"), the real on-disk bytes for
    # CRLF-in-DB content are "\r\r\n", strictly longer than a single-CRLF
    # normalization -- proving the OLD pre-collapse formula could never have
    # matched them.
    if os.linesep == "\r\n":
        old_formula_bytes = crlf_yaml.replace("\r\n", "\n").replace("\n", os.linesep).encode("utf-8")
        assert old_formula_bytes != disk_path.read_bytes()

    _write_receipt(_isolated_results_dir, stem, verdict="REJECT", yaml_sha256=real_disk_hash)
    app = _make_app(storage, str(tmp_path / "strategies"))
    try:
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post(f"/api/generator/strategies/{strat_id}/save")
        assert resp.status_code == 422, resp.text
        detail = resp.json()["detail"]
        assert detail["error"] == "PROMOTION_ROBUSTNESS_REJECTED"
        assert "REJECT" in detail["bound_verdicts"]
    finally:
        await conn.close()


# ── Gate-module ImportError -> graceful pass ─────────────────────────────────


@pytest.mark.asyncio
async def test_save_proceeds_unvalidated_when_gate_module_unimportable(
    tmp_path, _isolated_results_dir, caplog
):
    """Even with a fresh receipt that WOULD otherwise 422-reject, an
    unimportable gate module must never hard-fail the route -- it is treated
    as the same 'no evidence available' class as absence."""
    storage, conn, strat_id = await _make_storage_with_strategy(_YAML)
    stem = "robustness_gate_test_strat"
    _write_receipt(_isolated_results_dir, stem, verdict="REJECT", yaml_sha256=_lf_hash(_YAML))
    app = _make_app(storage, str(tmp_path / "strategies"))
    caplog.clear()

    import sys

    original = sys.modules.pop("backend_nautilus.live.robustness_gate", None)
    try:
        with patch.dict(sys.modules, {"backend_nautilus.live.robustness_gate": None}):
            client = TestClient(app, raise_server_exceptions=False)
            resp = client.post(f"/api/generator/strategies/{strat_id}/save")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["robustness"] == "unvalidated"
        assert body["robustness_reason"] == "gate_unavailable"
        assert any(record.levelno == logging.ERROR for record in caplog.records), caplog.text
        assert not any(record.levelno == logging.WARNING for record in caplog.records), caplog.text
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
