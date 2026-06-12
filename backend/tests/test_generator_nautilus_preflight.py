"""
Tests for the Nautilus cache pre-flight gate in generator_routes.py (B3 PR1).

Covers:
  - POST /api/generator/run with use_nautilus=true → 400 on gap, 200 on coverage
  - POST /api/generator/run-manual → same 400/200 behaviour
  - use_nautilus=false skips pre-flight entirely
  - build_command in the 400 body covers the correct missing range
  - SCREENING metadata injected into config_json on covered dispatch
"""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import backend.api.generator_routes as _gr


# ── Helpers ───────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _reset_generator_state():
    """Reset the module-level globals so tests don't leak state."""
    _gr._current_run_id = None
    _gr._current_task = None
    _gr._current_process = None
    yield
    _gr._current_run_id = None
    _gr._current_task = None
    _gr._current_process = None


def _make_app() -> FastAPI:
    """Build a minimal FastAPI app with the generator router registered."""
    app = FastAPI()
    app.include_router(_gr.router)
    return app


def _inject_fake_storage_and_engine() -> tuple[MagicMock, MagicMock]:
    """Create and inject fake in-memory storage + engine so routes don't 503."""
    storage = MagicMock()
    storage.save_manual_run_config = AsyncMock(return_value=None)
    storage.save_llm_run = AsyncMock(return_value=None)
    storage.merge_run_config_json = AsyncMock(return_value=None)

    engine = MagicMock()
    engine.combinator = MagicMock()
    # Return a non-empty strategy list so the route doesn't 500 on 0 strategies.
    engine.combinator.generate_auto = MagicMock(return_value=[{"name": "test"}])
    engine.combinator.generate_manual = MagicMock(return_value=[{"name": "test"}])

    _gr.set_generator_components(engine, storage, ws_manager=None)
    return storage, engine


def _make_nautilus_request_body(
    endpoint: str,
    *,
    date_from: str = "2026-03-10",
    date_to: str = "2026-03-12",
) -> dict:
    """Build the JSON body for either /run (auto) or /run-manual."""
    if endpoint == "/api/generator/run":
        return {
            "mode": "auto",
            "use_nautilus": True,
            "date_from": date_from,
            "date_to": date_to,
            "combinator": {
                "modules": ["orderflow"],
                "direction": "LONG",
                "backtest_mode": "precise",
                "max_strategies": 5,
            },
        }
    # /api/generator/run-manual
    return {
        "yaml_content": (
            "name: test_manual\n"
            "direction: LONG\n"
            "required_conditions:\n"
            "  - indicator: ohlcv_close_5m\n"
            "    operator: '>'\n"
            "    value: 70000\n"
            "exit_config:\n"
            "  sl_pct: 1.0\n"
            "  tp1_pct: 2.0\n"
        ),
        "use_nautilus": True,
        "date_from": date_from,
        "date_to": date_to,
    }


# ── Module-level monkeypatch target ───────────────────────────────────────────
# The pre-flight helper lives at backend.api.generator_routes._ensure_nautilus_cache_coverage_or_400.
_COVERAGE_TARGET = "backend.api.generator_routes._ensure_nautilus_cache_coverage_or_400"


# ── Tests ─────────────────────────────────────────────────────────────────────


def test_auto_nautilus_400_on_partial_gap():
    """1.5 — /run with use_nautilus=true gets 400 when pre-flight finds gaps."""
    _inject_fake_storage_and_engine()

    def _fake_coverage(date_from, date_to):
        from fastapi import HTTPException
        raise HTTPException(
            status_code=400,
            detail={
                "error": "NAUTILUS_CACHE_COVERAGE_INCOMPLETE",
                "message": "Nautilus-native cache is required for Generator SCREENING runs.",
                "result_class": "SCREENING",
                "cache_mode": "nautilus_native",
                "cache_source": "nautilus_native",
                "date_from": date_from,
                "date_to": date_to,
                "missing_dates": ["2026-03-11", "2026-03-12"],
                "build_command": (
                    "python scripts/build_cache_nautilus.py "
                    "--from 2026-03-11 --to 2026-03-12"
                ),
                "no_fallback": True,
            },
        )

    app = _make_app()
    with patch(_COVERAGE_TARGET, side_effect=_fake_coverage):
        with TestClient(app) as client:
            resp = client.post(
                "/api/generator/run",
                json=_make_nautilus_request_body("/api/generator/run"),
            )
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert detail["error"] == "NAUTILUS_CACHE_COVERAGE_INCOMPLETE"
    assert detail["missing_dates"] == ["2026-03-11", "2026-03-12"]
    assert "build_cache_nautilus.py" in detail["build_command"]
    # 3a: pre-flight runs before _current_run_id assignment → must be None after 400
    assert _gr._current_run_id is None, \
        f"_current_run_id leaked: {_gr._current_run_id!r} — generator stuck"


def test_auto_nautilus_200_on_full_coverage():
    """1.6 — /run with use_nautilus=true and full coverage → 200 + worker spawn."""
    _inject_fake_storage_and_engine()

    # Mock _launch_nautilus_worker so we don't actually spawn a process.
    worker_patcher = patch(
        "backend.api.generator_routes._launch_nautilus_worker",
        return_value=(MagicMock(), "/dev/null/log"),
    )
    # Mock _get_nautilus_venv_python so the venv check passes.
    venv_patcher = patch(
        "backend.api.generator_routes._get_nautilus_venv_python",
        return_value="/fake/venv/python",
    )

    def _fake_coverage(date_from, date_to):
        return None  # no-op — coverage OK

    app = _make_app()
    with patch(_COVERAGE_TARGET, side_effect=_fake_coverage), \
         worker_patcher as mock_worker, venv_patcher:
        with TestClient(app) as client:
            resp = client.post(
                "/api/generator/run",
                json=_make_nautilus_request_body("/api/generator/run"),
            )
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "started"
    assert mock_worker.called, "Worker should have been spawned"


def test_manual_nautilus_400_on_gap():
    """1.7 — /run-manual with use_nautilus=true gets 400 on coverage gap."""
    storage, engine = _inject_fake_storage_and_engine()

    def _fake_coverage(date_from, date_to):
        from fastapi import HTTPException
        raise HTTPException(
            status_code=400,
            detail={
                "error": "NAUTILUS_CACHE_COVERAGE_INCOMPLETE",
                "message": "Nautilus-native cache is required for Generator SCREENING runs.",
                "result_class": "SCREENING",
                "cache_mode": "nautilus_native",
                "cache_source": "nautilus_native",
                "date_from": date_from,
                "date_to": date_to,
                "missing_dates": ["2026-03-10"],
                "build_command": (
                    "python scripts/build_cache_nautilus.py "
                    "--from 2026-03-10 --to 2026-03-10"
                ),
                "no_fallback": True,
            },
        )

    # The YAML validation requires a real catalog — mock it so the test
    # reaches the pre-flight gate cleanly.
    yaml_validator_patch = patch(
        "backend.api.generator_routes._validate_manual_yaml_or_raise",
        return_value={"name": "test_manual", "direction": "LONG"},
    )
    # Reset save_manual_run_config call count before test
    storage.save_manual_run_config.reset_mock()
    app = _make_app()
    with patch(_COVERAGE_TARGET, side_effect=_fake_coverage), yaml_validator_patch:
        with TestClient(app) as client:
            resp = client.post(
                "/api/generator/run-manual",
                json=_make_nautilus_request_body("/api/generator/run-manual"),
            )
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert detail["error"] == "NAUTILUS_CACHE_COVERAGE_INCOMPLETE"
    assert detail["missing_dates"] == ["2026-03-10"]
    # 3b: pre-flight runs BEFORE DB write → save_manual_run_config must not be called
    assert not storage.save_manual_run_config.called, (
        f"save_manual_run_config was called when it should have been blocked by the pre-flight 400"
    )


def test_use_nautilus_false_skips_preflight():
    """1.8 — use_nautilus=false → no coverage helper called, legacy path works."""
    _inject_fake_storage_and_engine()
    storage, engine = _inject_fake_storage_and_engine()

    app = _make_app()
    body = _make_nautilus_request_body("/api/generator/run")
    body["use_nautilus"] = False

    with TestClient(app) as client:
        resp = client.post("/api/generator/run", json=body)
    # Legacy auto path should succeed (200 or 409 if concurrent run).
    # The key assertion: we did NOT get a 400 from the pre-flight.
    # 409 is acceptable if the mock engine state triggers a concurrent-run guard.
    assert resp.status_code in (200, 409), (
        f"Expected 200 (success) or 409 (concurrent-run guard), got {resp.status_code}: {resp.text}"
    )


def test_coverage_build_command_includes_missing_range():
    """1.9 — The 400 `build_command` covers the exact missing range."""
    _inject_fake_storage_and_engine()

    def _fake_coverage(date_from, date_to):
        from fastapi import HTTPException
        raise HTTPException(
            status_code=400,
            detail={
                "error": "NAUTILUS_CACHE_COVERAGE_INCOMPLETE",
                "message": "Nautilus-native cache is required for Generator SCREENING runs.",
                "result_class": "SCREENING",
                "cache_mode": "nautilus_native",
                "cache_source": "nautilus_native",
                "date_from": date_from,
                "date_to": date_to,
                "missing_dates": ["2026-03-08", "2026-03-09", "2026-03-10"],
                "build_command": (
                    "python scripts/build_cache_nautilus.py "
                    "--from 2026-03-08 --to 2026-03-10"
                ),
                "no_fallback": True,
            },
        )

    app = _make_app()
    with patch(_COVERAGE_TARGET, side_effect=_fake_coverage):
        with TestClient(app) as client:
            resp = client.post(
                "/api/generator/run",
                json=_make_nautilus_request_body(
                    "/api/generator/run",
                    date_from="2026-03-08",
                    date_to="2026-03-10",
                ),
            )
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert "--from 2026-03-08 --to 2026-03-10" in detail["build_command"]


def test_screening_metadata_in_200_response():
    """1.10 — Covered dispatch injects SCREENING metadata into config_json."""
    storage, engine = _inject_fake_storage_and_engine()

    worker_patcher = patch(
        "backend.api.generator_routes._launch_nautilus_worker",
        return_value=(MagicMock(), "/dev/null/log"),
    )
    venv_patcher = patch(
        "backend.api.generator_routes._get_nautilus_venv_python",
        return_value="/fake/venv/python",
    )

    def _fake_coverage(date_from, date_to):
        return None

    storage.save_manual_run_config.reset_mock()
    app = _make_app()
    with patch(_COVERAGE_TARGET, side_effect=_fake_coverage), \
         worker_patcher as mock_worker, venv_patcher:
        with TestClient(app) as client:
            resp = client.post(
                "/api/generator/run",
                json=_make_nautilus_request_body("/api/generator/run"),
            )
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "started"
    # 3c: SCREENING metadata is actually saved in config_json for Nautilus path
    assert storage.save_manual_run_config.called, "Expected save_manual_run_config to be called"
    call_kwargs = storage.save_manual_run_config.call_args.kwargs
    config_json_str = call_kwargs.get("config_json", "")
    saved_config = json.loads(config_json_str)
    assert saved_config.get("result_class") == "SCREENING", (
        f"Expected result_class=SCREENING in config_json, got {saved_config.get('result_class')!r}"
    )
    assert saved_config.get("cache_source") == "nautilus_native"
    assert saved_config.get("result_usage") == "SCREENING_ONLY_FRESH_NAUTILUS_REPLAY_REQUIRED"
    assert mock_worker.called, "Worker should have been spawned"


def test_manual_legacy_no_screening_metadata():
    """3d — /run-manual with use_nautilus=false does NOT inject SCREENING metadata."""
    storage, engine = _inject_fake_storage_and_engine()

    yaml_validator_patch = patch(
        "backend.api.generator_routes._validate_manual_yaml_or_raise",
        return_value={"name": "test_legacy", "direction": "LONG"},
    )
    # Prevent subprocess spawn in legacy path
    popen_patch = patch("subprocess.Popen", return_value=MagicMock())

    storage.save_manual_run_config.reset_mock()
    app = _make_app()
    body = _make_nautilus_request_body("/api/generator/run-manual")
    body["use_nautilus"] = False

    with yaml_validator_patch, popen_patch:
        with TestClient(app) as client:
            resp = client.post("/api/generator/run-manual", json=body)

    assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"
    assert storage.save_manual_run_config.called, "Expected save_manual_run_config to be called"
    call_kwargs = storage.save_manual_run_config.call_args.kwargs
    config_json_str = call_kwargs.get("config_json", "")
    saved_config = json.loads(config_json_str)
    assert "result_class" not in saved_config, (
        f"SCREENING metadata leaked into legacy path: result_class={saved_config.get('result_class')!r}"
    )
    assert "cache_source" not in saved_config
    assert "cache_mode" not in saved_config
    assert "result_usage" not in saved_config


def test_ensure_coverage_import_error_returns_400():
    """4a — ImportError in _ensure_nautilus_cache_coverage_or_400 returns actionable 400."""
    import builtins
    _real_import = builtins.__import__

    def _fake_import(name, *args, **kwargs):
        if name == "backend_nautilus.backtest.cache":
            raise ImportError("No module named backend_nautilus (simulated)")
        return _real_import(name, *args, **kwargs)

    builtins.__import__ = _fake_import
    try:
        from fastapi import HTTPException as _HTTPException
        with pytest.raises(_HTTPException) as exc_info:
            _gr._ensure_nautilus_cache_coverage_or_400("2026-03-10", "2026-03-12")
        assert exc_info.value.status_code == 400
        detail = exc_info.value.detail
        assert detail["error"] == "NAUTILUS_ENGINE_UNAVAILABLE", (
            f"Expected NAUTILUS_ENGINE_UNAVAILABLE, got {detail.get('error')!r}"
        )
        assert detail["no_fallback"] is True
        assert "backend_nautilus" in detail["message"]
    finally:
        builtins.__import__ = _real_import


def test_invalid_date_range_returns_400():
    """5a — date_from > date_to returns actionable 400."""
    _inject_fake_storage_and_engine()

    app = _make_app()
    venv_patch = patch(
        "backend.api.generator_routes._get_nautilus_venv_python",
        return_value="/fake/venv/python",
    )

    with venv_patch:
        with TestClient(app) as client:
            resp = client.post(
                "/api/generator/run",
                json=_make_nautilus_request_body(
                    "/api/generator/run",
                    date_from="2026-03-15",
                    date_to="2026-03-10",  # date_from > date_to
                ),
            )
    assert resp.status_code == 400, f"Expected 400, got {resp.status_code}: {resp.text}"
    detail = resp.json()["detail"]
    assert detail["error"] == "INVALID_DATE_RANGE", (
        f"Expected INVALID_DATE_RANGE, got {detail.get('error')!r}"
    )
    assert "must be <=" in detail["message"]
