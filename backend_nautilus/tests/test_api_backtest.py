"""Tests for backend_nautilus/api/backtest_routes.py.

Smoke tests using FastAPI TestClient (httpx under the hood).
These tests run without the Nautilus venv — they validate routing,
validation, and in-memory state management, not actual backtest execution.

Run:
    pytest backend_nautilus/tests/test_api_backtest.py -v
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# The API layer requires FastAPI, which lives in the main backend venv — not in
# .venv-nautilus. Skip this module cleanly when FastAPI is unavailable instead of
# erroring at runtime, so the Nautilus venv suite stays green.
pytest.importorskip("fastapi")


# ── Build a minimal FastAPI test app ──────────────────────────────────────────

def _make_test_app():
    from fastapi import FastAPI
    from backend_nautilus.api.backtest_routes import router
    app = FastAPI()
    app.include_router(router)
    return app


@pytest.fixture
def client():
    """FastAPI TestClient for the Nautilus backtest router."""
    from fastapi.testclient import TestClient
    app = _make_test_app()
    with TestClient(app) as c:
        yield c


# ── Strategy listing ──────────────────────────────────────────────────────────

_BASE = "/api/nautilus/backtest"


def test_list_strategies_returns_list(client):
    """GET /strategies should return a dict with a 'strategies' list."""
    resp = client.get(f"{_BASE}/strategies")
    assert resp.status_code == 200
    data = resp.json()
    assert "strategies" in data
    assert isinstance(data["strategies"], list)


# ── Validation: invalid strategy ─────────────────────────────────────────────

def test_run_unknown_strategy_returns_400(client):
    """POST /run with nonexistent strategy returns 400."""
    body = {
        "strategy": "this_strategy_does_not_exist_zzzz",
        "date_from": "2026-03-10",
        "date_to": "2026-03-10",
    }
    resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code == 400
    assert "not found" in resp.json()["detail"].lower()


# ── Validation: bad dates ────────────────────────────────────────────────────

def test_run_invalid_date_format_returns_400(client):
    """POST /run with malformed date returns 400."""
    body = {
        "strategy": "momentum_long",
        "date_from": "10/03/2026",
        "date_to": "2026-03-10",
    }
    resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code == 400


def test_run_date_range_inverted_returns_400(client):
    """POST /run with date_from > date_to returns 400."""
    body = {
        "strategy": "momentum_long",
        "date_from": "2026-03-15",
        "date_to": "2026-03-10",
    }
    resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code == 400
    assert "date_from" in resp.json()["detail"].lower()


# ── Status / result 404 on missing run ───────────────────────────────────────

def test_status_missing_run_returns_404(client):
    """GET /runs/nonexistent/status returns 404."""
    resp = client.get(f"{_BASE}/runs/nonexistent_id_xyz/status")
    assert resp.status_code == 404


def test_result_missing_run_returns_404(client):
    """GET /runs/nonexistent/result returns 404."""
    resp = client.get(f"{_BASE}/runs/nonexistent_id_xyz/result")
    assert resp.status_code == 404


def test_delete_missing_run_returns_404(client):
    """DELETE /runs/nonexistent returns 404."""
    resp = client.delete(f"{_BASE}/runs/nonexistent_id_xyz")
    assert resp.status_code == 404


# ── List runs (empty at start) ────────────────────────────────────────────────

def test_list_runs_returns_list(client):
    """GET /runs returns a list (may be empty)."""
    resp = client.get(f"{_BASE}/runs")
    assert resp.status_code == 200
    assert isinstance(resp.json(), list)


# ── Smoke: launch run with mocked subprocess + data check ────────────────────

def test_run_no_data_returns_400(client, tmp_path):
    """POST /run when no aggTrades data exists returns 400."""
    import backend_nautilus.api.backtest_routes as routes_mod

    # Patch _strategy_exists to return True and _check_data_available to return []
    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=[]),
    ):
        body = {
            "strategy": "momentum_long",
            "date_from": "2026-03-10",
            "date_to": "2026-03-10",
        }
        resp = client.post(f"{_BASE}/run", json=body)
        assert resp.status_code == 400
        assert "no aggtrades" in resp.json()["detail"].lower()


def test_run_launches_subprocess_and_returns_run_id(client, tmp_path):
    """POST /run with valid params returns run_id and status=running."""
    import backend_nautilus.api.backtest_routes as routes_mod
    import subprocess as _sp

    mock_proc = MagicMock()
    mock_proc.pid = 12345
    mock_proc.poll.return_value = None

    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
        patch.object(routes_mod, "_RESULTS_DIR", tmp_path),
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch("subprocess.Popen", return_value=mock_proc),
    ):
        body = {
            "strategy": "momentum_long",
            "date_from": "2026-03-10",
            "date_to": "2026-03-10",
            "capital": 500,
            "leverage": 5,
        }
        resp = client.post(f"{_BASE}/run", json=body)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert "run_id" in data
        assert data["run_id"].startswith("naut_")
        assert data["status"] == "running"
        assert data["strategy"] == "momentum_long"


@pytest.mark.parametrize("maker", [False, True])
@pytest.mark.parametrize(("label", "profile", "levels", "code", "detail"), [
    (None, None, None, 200, None),
    ("live", None, None, 200, None),
    ("cryptohftdata", None, None, 200, None),
    ("other", None, None, 422, "depth_provider"),
    (None, "full", None, 200, None),
    (None, "full", None, 400, "depth_profile is not supported with nautilus_l2_fill"),
    ("cryptohftdata", "live-like", None, 200, None),
    ("live", "live-like", 1, 200, None),
    ("live", "live-like", 100000, 200, None),
    (None, "live-like", None, 400, "depth_profile live-like requires depth_provider"),
    ("live", "full", 2, 400, "depth_levels requires depth_profile live-like"),
    ("live", "live-like", 0, 422, "depth_levels"),
    ("live", "live-like", 100001, 422, "depth_levels"),
    ("live", "live-like", True, 422, "depth_levels"),
    ("live", "other", None, 422, "depth_profile"),
])
def test_depth_provider_projection(client, tmp_path, monkeypatch, label, profile, levels, code, detail, maker):
    from backend.recorder import depth_l2_providers
    import backend_nautilus.api.backtest_routes as routes_mod

    repo = tmp_path / "repo"
    roots = {"live": repo / "data",
             "cryptohftdata": repo / "results/data-recovery/historical/cryptohftdata"}
    for root in roots.values():
        root.mkdir(parents=True)
    output = tmp_path / "output"
    output.mkdir()
    monkeypatch.setattr(depth_l2_providers, "_REPO_ROOT", repo)
    mock_proc = MagicMock(pid=22422)
    mock_proc.poll.return_value = None
    data_dir = tmp_path / "aggTrades-root"
    body = _valid_run_body(**{
        key: value for key, value in dict(depth_provider=label, depth_profile=profile, depth_levels=levels).items()
        if value is not None
    })
    if detail == "depth_profile is not supported with nautilus_l2_fill":
        body["execution_mode"] = "nautilus_l2_fill"
    if maker:
        body.update(limit_fill_rule="touch", maker_fees_pct=0.03)
    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
        patch.object(routes_mod, "_DATA_DIR", data_dir),
        patch.object(routes_mod, "_RESULTS_DIR", output),
        patch.object(routes_mod, "_LOGS_DIR", output),
        patch("subprocess.Popen", return_value=mock_proc) as popen,
    ):
        resp = client.post(f"{_BASE}/run", json=body)

    assert resp.status_code == code, resp.text
    if code != 200:
        if code == 422:
            assert resp.json()["detail"][0]["loc"] == ["body", detail]
        else:
            assert resp.json()["detail"] == detail
        popen.assert_not_called()
        assert list(output.iterdir()) == []
        return
    cmd = popen.call_args.args[0]
    assert cmd[cmd.index("--data-dir") + 1] == str(data_dir)
    launch = resp.json()
    run_id = launch["run_id"]
    status = client.get(f"{_BASE}/runs/{run_id}/status")
    listed = client.get(f"{_BASE}/runs")
    assert status.status_code == listed.status_code == 200
    payloads = (launch, status.json(), next(run for run in listed.json() if run["run_id"] == run_id))
    if maker:
        assert cmd[cmd.index("--limit-fill-rule") + 1] == "touch"
        assert cmd[cmd.index("--maker-fees-pct") + 1] == "0.03"
        assert all(payload["requested_limit_fill_rule"] == "touch" for payload in payloads)
    else:
        assert "--limit-fill-rule" not in cmd
        assert all("requested_limit_fill_rule" not in payload for payload in payloads)
    if label is None:
        assert "--depth-provider" not in cmd
        assert all("depth_provider" not in payload for payload in payloads)
    else:
        assert cmd[cmd.index("--depth-provider") + 1] == label
        expected = {"provider": label, "root": str(roots[label].resolve()),
                    "fidelity": "uncertified" if label == "cryptohftdata" else "native"}
        assert all(payload["depth_provider"] == expected for payload in payloads)

    for flag, value in (("--l2-depth-profile", profile), ("--l2-depth-levels", levels)):
        if value is None:
            assert flag not in cmd
        else:
            assert cmd[cmd.index(flag) + 1] == str(value)
    for payload in payloads:
        if profile is None:
            assert "depth_profile" not in payload and "depth_levels" not in payload
        else:
            assert payload["depth_profile"] == profile
            assert payload["depth_levels"] == ((levels or 2000) if profile == "live-like" else None)
        if profile == "live-like":
            assert payload["depth_profile_label"] == "depth live-like top-N (approximation)"


@pytest.mark.parametrize("lane", [
    {"cache_mode": "nautilus_native", "execution_mode": "compat_fixed_slippage"},
    {"parity_report": True},
    {"expected_binding": {}},
    {"generator_association": {}},
])
@pytest.mark.parametrize(("selector", "detail"), [
    ({"depth_provider": "live"}, "depth_provider requires a standalone raw-L2 Replay without cache or parity report"),
    ({"depth_profile": "full"}, "depth_profile requires a standalone Replay without cache or parity report"),
])
def test_depth_controls_reject_nonstandalone_lanes(client, lane, selector, detail):
    before = client.get(f"{_BASE}/runs").json()
    with patch("subprocess.Popen") as popen:
        resp = client.post(f"{_BASE}/run", json=_valid_run_body(**lane, **selector))
    assert resp.status_code == 400
    assert resp.json() == {"detail": detail}
    assert client.get(f"{_BASE}/runs").json() == before
    popen.assert_not_called()


def test_status_after_launch(client, tmp_path):
    """GET /runs/{run_id}/status returns status dict for a running run."""
    import backend_nautilus.api.backtest_routes as routes_mod

    mock_proc = MagicMock()
    mock_proc.pid = 12346
    mock_proc.poll.return_value = None

    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
        patch.object(routes_mod, "_RESULTS_DIR", tmp_path),
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch("subprocess.Popen", return_value=mock_proc),
    ):
        body = {"strategy": "momentum_long", "date_from": "2026-03-10", "date_to": "2026-03-10"}
        run_resp = client.post(f"{_BASE}/run", json=body)
        run_id = run_resp.json()["run_id"]

    status_resp = client.get(f"{_BASE}/runs/{run_id}/status")
    assert status_resp.status_code == 200
    data = status_resp.json()
    assert data["run_id"] == run_id
    assert "status" in data
    assert "progress_pct" in data


def test_result_409_while_running(client, tmp_path):
    """GET /runs/{run_id}/result returns 409 while run is still running."""
    import backend_nautilus.api.backtest_routes as routes_mod

    mock_proc = MagicMock()
    mock_proc.pid = 12347
    mock_proc.poll.return_value = None

    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
        patch.object(routes_mod, "_RESULTS_DIR", tmp_path),
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch("subprocess.Popen", return_value=mock_proc),
    ):
        body = {"strategy": "momentum_long", "date_from": "2026-03-10", "date_to": "2026-03-10"}
        run_resp = client.post(f"{_BASE}/run", json=body)
        run_id = run_resp.json()["run_id"]

    result_resp = client.get(f"{_BASE}/runs/{run_id}/result")
    assert result_resp.status_code == 409


def _valid_run_body(**overrides):
    body = {
        "strategy": "momentum_long",
        "date_from": "2026-03-10",
        "date_to": "2026-03-10",
    }
    body.update(overrides)
    return body


# ── L2 API admission ────────────────────────────────────────────────────────

def _l2_run_body(tmp_path, **overrides):
    manifest = tmp_path / "replay_bundle.json"
    authority = tmp_path / "replay_authority.json"
    manifest.write_text("{}", encoding="utf-8")
    authority.write_text("{}", encoding="utf-8")
    body = {
        "strategy": "ignored_for_l2",
        "date_from": "2026-03-10",
        "date_to": "2026-03-10",
        "execution_mode": "nautilus_l2_fill",
        "l2_manifest_path": str(manifest),
        "l2_authority_path": str(authority),
        "l2_project_id": "rtb",
    }
    body.update(overrides)
    return body


def _post_l2(client, tmp_path, body):
    import backend_nautilus.api.backtest_routes as routes_mod

    mock_proc = MagicMock(pid=22348)
    mock_proc.poll.return_value = None
    mock_proc.wait.return_value = 0
    with (
        patch.object(routes_mod, "_strategy_exists", side_effect=AssertionError("legacy strategy discovery")),
        patch.object(routes_mod, "_check_data_available", side_effect=AssertionError("legacy aggTrade discovery")),
        patch.object(routes_mod, "_RESULTS_DIR", tmp_path),
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch("subprocess.Popen", return_value=mock_proc) as popen,
    ):
        response = client.post(f"{_BASE}/run", json=body)
    return response, popen


def test_l2_api_passes_only_the_exact_authority_triple_as_argv(client, tmp_path):
    body = _l2_run_body(tmp_path)
    response, popen = _post_l2(client, tmp_path, body)

    assert response.status_code == 200, response.text
    cmd = popen.call_args.args[0]
    kwargs = popen.call_args.kwargs
    assert isinstance(cmd, list)
    assert kwargs.get("shell", False) is False
    assert cmd[cmd.index("--execution-mode") + 1] == "nautilus_l2_fill"
    assert cmd[cmd.index("--l2-manifest-path") + 1] == body["l2_manifest_path"]
    assert cmd[cmd.index("--l2-authority-path") + 1] == body["l2_authority_path"]
    assert cmd[cmd.index("--l2-project-id") + 1] == body["l2_project_id"]
    assert "--strategy" not in cmd
    assert "--strategies-dir" not in cmd
    assert "--data-dir" not in cmd
    assert "--from" not in cmd
    assert "--to" not in cmd


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("l2_manifest_path", "", "l2_manifest_path"),
        ("l2_authority_path", "", "l2_authority_path"),
        ("l2_project_id", "", "l2_project_id"),
        ("l2_manifest_path", "missing.json", "l2_manifest_path"),
    ],
)
def test_l2_api_rejects_missing_or_invalid_binding_before_popen(
    client, tmp_path, field, value, expected
):
    response, popen = _post_l2(client, tmp_path, _l2_run_body(tmp_path, **{field: value}))

    assert response.status_code == 400
    assert expected in response.text
    popen.assert_not_called()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("l2_manifest_path", "bundle.json;whoami"),
        ("l2_authority_path", "authority.json|whoami"),
        ("l2_project_id", "rtb$(whoami)"),
    ],
)
def test_l2_api_rejects_metacharacter_binding_values_before_popen(client, tmp_path, field, value):
    response, popen = _post_l2(client, tmp_path, _l2_run_body(tmp_path, **{field: value}))

    assert response.status_code == 400
    assert "unsafe" in response.text.lower()
    popen.assert_not_called()


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"cache_dir": "cache"}, "cache"),
        ({"cache_mode": "nautilus_native"}, "cache"),
        ({"yaml_content": "name: inline"}, "inline"),
        ({"allow_native_experimental": True}, "removed"),
        ({"limit_fill_rule": "touch"}, "removed"),
    ],
)
def test_l2_api_rejects_cache_inline_and_removed_controls_before_popen(
    client, tmp_path, overrides, expected
):
    response, popen = _post_l2(client, tmp_path, _l2_run_body(tmp_path, **overrides))

    assert response.status_code == 400
    assert expected in response.text.lower()
    popen.assert_not_called()


def test_run_native_mode_without_allow_native_experimental_is_accepted(client, tmp_path):
    """B1: native mode is now default; no experimental flag exists."""
    import backend_nautilus.api.backtest_routes as routes_mod

    mock_proc = MagicMock(pid=22344)
    mock_proc.poll.return_value = None

    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
        patch.object(routes_mod, "_RESULTS_DIR", tmp_path),
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch("subprocess.Popen", return_value=mock_proc) as popen,
    ):
        resp = client.post(
            f"{_BASE}/run",
            json=_valid_run_body(execution_mode="nautilus_trade_fill"),
        )

    assert resp.status_code == 200, resp.text
    data = resp.json()
    cmd = popen.call_args.args[0]
    # allow-native-experimental flag no longer exists in CLI
    assert "--allow-native-experimental" not in cmd
    # native_experimental field no longer emitted in status
    assert "native_experimental" not in data
    assert "native_parity_approved" not in data
    assert "native_parity_status" not in data
    # Experimental headers removed
    assert "X-Native-Experimental" not in resp.headers
    assert "X-Native-Parity-Approved" not in resp.headers
    assert "X-Native-Parity-Status" not in resp.headers


def test_run_invalid_execution_mode_returns_400(client):
    import backend_nautilus.api.backtest_routes as routes_mod

    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
    ):
        resp = client.post(f"{_BASE}/run", json=_valid_run_body(execution_mode="invalid_mode"))

    assert resp.status_code == 400
    assert "execution_mode" in resp.json()["detail"]


def test_run_invalid_planner_mode_returns_400(client):
    import backend_nautilus.api.backtest_routes as routes_mod

    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
    ):
        resp = client.post(f"{_BASE}/run", json=_valid_run_body(planner_mode="invalid_mode"))

    assert resp.status_code == 400
    assert "planner_mode" in resp.json()["detail"]


@pytest.mark.parametrize("max_ticks", [0, -5])
def test_run_invalid_max_ticks_returns_400(client, max_ticks):
    import backend_nautilus.api.backtest_routes as routes_mod

    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
    ):
        resp = client.post(f"{_BASE}/run", json=_valid_run_body(max_ticks=max_ticks))

    assert resp.status_code == 400
    assert "max_ticks" in resp.json()["detail"]


def test_run_negative_slippage_pct_returns_400(client):
    """R3-004: a negative slippage_pct is a negative execution cost -- meaningless
    and would silently INFLATE PnL. Reject at the RunBody validation gate."""
    import backend_nautilus.api.backtest_routes as routes_mod

    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
    ):
        resp = client.post(f"{_BASE}/run", json=_valid_run_body(slippage_pct=-0.01))

    assert resp.status_code == 400
    assert "slippage_pct" in resp.json()["detail"]


def test_run_allow_native_experimental_removed_but_compat_mode_accepted(client, tmp_path):
    """B1: allow_native_experimental field removed; compat mode still works."""
    import backend_nautilus.api.backtest_routes as routes_mod

    mock_proc = MagicMock(pid=22345)
    mock_proc.poll.return_value = None

    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
        patch.object(routes_mod, "_RESULTS_DIR", tmp_path),
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch("subprocess.Popen", return_value=mock_proc),
    ):
        resp = client.post(
            f"{_BASE}/run",
            json=_valid_run_body(
                execution_mode="compat_fixed_slippage",
            ),
        )

    assert resp.status_code == 200, resp.text


def test_run_subprocess_cmd_includes_advanced_flags(client, tmp_path):
    """B1: subprocess cmd includes execution mode flags but not removed experimental flags."""
    import backend_nautilus.api.backtest_routes as routes_mod

    mock_proc = MagicMock(pid=22346)
    mock_proc.poll.return_value = None

    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
        patch.object(routes_mod, "_RESULTS_DIR", tmp_path),
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch("subprocess.Popen", return_value=mock_proc) as popen,
    ):
        resp = client.post(
            f"{_BASE}/run",
            json=_valid_run_body(
                execution_mode="nautilus_trade_fill",
                planner_mode="strict",
                max_ticks=150000,
            ),
        )

    assert resp.status_code == 200, resp.text
    cmd = popen.call_args.args[0]
    assert "--execution-mode" in cmd and "nautilus_trade_fill" in cmd
    assert "--planner-mode" in cmd and "strict" in cmd
    assert "--max-ticks" in cmd and "150000" in cmd
    assert "--use-indicator-cache" not in cmd
    # Removed: --allow-native-experimental and --force-native
    assert "--allow-native-experimental" not in cmd
    assert "--force-native" not in cmd


def test_run_subprocess_cmd_max_ticks_not_appended_when_none(client, tmp_path):
    import backend_nautilus.api.backtest_routes as routes_mod

    mock_proc = MagicMock(pid=22347)
    mock_proc.poll.return_value = None

    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
        patch.object(routes_mod, "_RESULTS_DIR", tmp_path),
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch("subprocess.Popen", return_value=mock_proc) as popen,
    ):
        resp = client.post(f"{_BASE}/run", json=_valid_run_body())

    assert resp.status_code == 200, resp.text
    assert "--max-ticks" not in popen.call_args.args[0]


def test_run_result_includes_metadata_fields(client, tmp_path):
    import backend_nautilus.api.backtest_routes as routes_mod

    run = routes_mod._BacktestRun(
        run_id="done_meta",
        strategy="momentum_long",
        date_from="2026-03-10",
        date_to="2026-03-10",
        capital=500,
        leverage=5,
        slippage_pct=0.01,
        fees_pct=0.055,
        execution_mode="nautilus_trade_fill",
    )
    run.status = "done"
    run.out_dir = tmp_path
    (tmp_path / "metrics.json").write_text(json.dumps({
        "execution_mode": "nautilus_trade_fill",
        "validation_status": "WARNING",
        "result_class": "SCREENING",
        "gate_status": "untested",
        "gate_metadata": {"gate_status": "untested", "warning": "summary_missing_environment_metadata"},
        "cache_source": "nautilus_native",
        "actor_plan": {"warning": "advisory"},
        "cache_stats": {"cache_mode": "nautilus_native", "elapsed_s": 1.2},
    }), encoding="utf-8")

    with patch.dict(routes_mod._RUNS, {"done_meta": run}, clear=False):
        resp = client.get(f"{_BASE}/runs/done_meta/result")

    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["execution_mode"] == "nautilus_trade_fill"
    assert data["validation_status"] == "WARNING"
    assert data["result_class"] == "SCREENING"
    assert data["gate_status"] == "untested"
    assert data["gate_metadata"]["warning"] == "summary_missing_environment_metadata"
    assert data["cache_source"] == "nautilus_native"
    assert data["actor_plan"]["warning"] == "advisory"
    assert data["cache_stats"]["cache_mode"] == "nautilus_native"
    # B1: native_experimental, native_parity_approved, native_parity_status REMOVED
    assert "native_experimental" not in data
    assert "native_parity_approved" not in data
    assert "native_parity_status" not in data
    # Experimental headers removed
    assert "X-Native-Parity-Approved" not in resp.headers


# ── FIX-7: non-finite metrics are sanitized at the HTTP boundary ──────────────


def test_result_sanitizes_non_finite_metrics(client, tmp_path):
    """profit_factor / sortino_ratio written as Infinity must return as valid JSON.

    A zero-loss run writes float('inf'); json.dump emits a bare `Infinity` token
    that the browser's JSON.parse rejects. The endpoint must sanitize it to null.
    """
    import backend_nautilus.api.backtest_routes as routes_mod

    run = routes_mod._BacktestRun(
        run_id="done_inf",
        strategy="momentum_long",
        date_from="2026-03-10",
        date_to="2026-03-10",
        capital=500,
        leverage=5,
        slippage_pct=0.01,
        fees_pct=0.055,
        execution_mode="nautilus_trade_fill",
    )
    run.status = "done"
    run.out_dir = tmp_path
    (tmp_path / "metrics.json").write_text(
        json.dumps({
            "profit_factor": float("inf"),
            "sortino_ratio": float("-inf"),
            "total_pnl": 1.5,
        }),
        encoding="utf-8",
    )

    with patch.dict(routes_mod._RUNS, {"done_inf": run}, clear=False):
        resp = client.get(f"{_BASE}/runs/done_inf/result")

    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["metrics"]["profit_factor"] is None
    assert data["metrics"]["sortino_ratio"] is None
    # Finite values pass through untouched.
    assert data["metrics"]["total_pnl"] == 1.5


# ── FIX-10: /runs carries result_class for the RunHistory badge ───────────────


def test_list_runs_includes_result_class_for_done_run(client, tmp_path):
    """A completed run's /runs entry surfaces result_class (read from metrics.json)."""
    import backend_nautilus.api.backtest_routes as routes_mod

    run = routes_mod._BacktestRun(
        run_id="done_rc",
        strategy="momentum_long",
        date_from="2026-03-10",
        date_to="2026-03-10",
        capital=500,
        leverage=5,
        slippage_pct=0.01,
        fees_pct=0.055,
        execution_mode="nautilus_trade_fill",
    )
    run.status = "done"
    run.out_dir = tmp_path
    (tmp_path / "metrics.json").write_text(
        json.dumps({"result_class": "VALIDATED"}), encoding="utf-8"
    )

    with patch.dict(routes_mod._RUNS, {"done_rc": run}, clear=True):
        resp = client.get(f"{_BASE}/runs")

    assert resp.status_code == 200, resp.text
    entry = next(r for r in resp.json() if r["run_id"] == "done_rc")
    assert entry["result_class"] == "VALIDATED"


# ── Verbose guard ─────────────────────────────────────────────────────────────


def test_backtest_config_verbose_defaults_false():
    """BacktestConfig.verbose defaults to False (quiet by default)."""
    from backend_nautilus.backtest.config import BacktestConfig

    config = BacktestConfig(
        strategy_file="dummy.yaml",
        date_from="2026-01-01",
        date_to="2026-01-01",
    )
    assert config.verbose is False


def test_api_cmd_has_progress_not_verbose(client, tmp_path):
    """API command construction includes --progress, never --verbose."""
    import backend_nautilus.api.backtest_routes as routes_mod

    mock_proc = MagicMock(pid=22349)
    mock_proc.poll.return_value = None

    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
        patch.object(routes_mod, "_RESULTS_DIR", tmp_path),
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch("subprocess.Popen", return_value=mock_proc) as popen,
    ):
        resp = client.post(f"{_BASE}/run", json=_valid_run_body())

    assert resp.status_code == 200, resp.text
    cmd = popen.call_args.args[0]
    assert "--progress" in cmd
    assert "--verbose" not in cmd
    assert "-v" not in cmd


# ── Progress parser tests ──────────────────────────────────────────────────────


def test_parse_progress_single_day_running(tmp_path):
    """Day 1/1 with no summary → small in-day pct (< 99), not 99%."""
    from backend_nautilus.api.backtest_routes import _parse_progress_from_log

    log = tmp_path / "test.log"
    log.write_text("[Nautilus] Day 1/1: 2026-03-10\n", encoding="utf-8")

    pct, msg = _parse_progress_from_log(log, total_days=1)
    assert 0 < pct < 99
    assert "Processing" in msg


def test_parse_progress_single_day_summary_completed(tmp_path):
    """Day 1/1 with a completed summary → parser still never returns 100%."""
    from backend_nautilus.api.backtest_routes import _parse_progress_from_log

    log = tmp_path / "test.log"
    log.write_text(
        "[Nautilus] Day 1/1: 2026-03-10\n"
        "[Nautilus]   2026-03-10: 5 trades | PnL $+12.50 | Capital $512.50\n",
        encoding="utf-8",
    )

    pct, msg = _parse_progress_from_log(log, total_days=1)
    assert 0 <= pct <= 99.0
    assert "Completed" in msg or "Processing" in msg


def test_parse_progress_multi_day_processing_day1(tmp_path):
    """Day 1/3 only → small running pct, well below 33.3%."""
    from backend_nautilus.api.backtest_routes import _parse_progress_from_log

    log = tmp_path / "test.log"
    log.write_text("[Nautilus] Day 1/3: 2026-03-10\n", encoding="utf-8")

    pct, msg = _parse_progress_from_log(log, total_days=3)
    assert 0 < pct < 33.3
    assert "Processing" in msg


def test_parse_progress_multi_day_one_completed(tmp_path):
    """Day 2/3 with one completed summary → ~33.3% plus small running bonus."""
    from backend_nautilus.api.backtest_routes import _parse_progress_from_log

    log = tmp_path / "test.log"
    log.write_text(
        "[Nautilus] Day 1/3: 2026-03-10\n"
        "[Nautilus]   2026-03-10: 3 trades | PnL $-5.20 | Capital $494.80\n"
        "[Nautilus] Day 2/3: 2026-03-11\n",
        encoding="utf-8",
    )

    pct, msg = _parse_progress_from_log(log, total_days=3)
    assert 30.0 <= pct <= 40.0
    assert "Processing" in msg


def test_parse_progress_multi_day_two_completed(tmp_path):
    """Day 3/3 with two completed summaries → ~66.7% plus small running bonus."""
    from backend_nautilus.api.backtest_routes import _parse_progress_from_log

    log = tmp_path / "test.log"
    log.write_text(
        "[Nautilus] Day 1/3: 2026-03-10\n"
        "[Nautilus]   2026-03-10: 3 trades | PnL $-5.20 | Capital $494.80\n"
        "[Nautilus] Day 2/3: 2026-03-11\n"
        "[Nautilus]   2026-03-11: 7 trades | PnL $+23.10 | Capital $517.90\n"
        "[Nautilus] Day 3/3: 2026-03-12\n",
        encoding="utf-8",
    )

    pct, msg = _parse_progress_from_log(log, total_days=3)
    assert 60.0 <= pct <= 75.0
    assert "Processing" in msg


def test_parse_progress_no_day_lines_yet(tmp_path):
    """Existing log without day lines → baseline 5.0%."""
    from backend_nautilus.api.backtest_routes import _parse_progress_from_log

    log = tmp_path / "test.log"
    log.write_text("[Nautilus] Strategy: momentum_long\n", encoding="utf-8")

    pct, msg = _parse_progress_from_log(log, total_days=3)
    assert pct == 5.0
    assert "Starting" in msg


def test_parse_progress_never_returns_100(tmp_path):
    """Parser never returns 100% — watcher owns terminal success state."""
    from backend_nautilus.api.backtest_routes import _parse_progress_from_log

    log = tmp_path / "test.log"
    log.write_text(
        "[Nautilus] Day 1/1: 2026-03-10\n"
        "[Nautilus]   2026-03-10: 5 trades | PnL $+12.50 | Capital $512.50\n",
        encoding="utf-8",
    )

    pct, _msg = _parse_progress_from_log(log, total_days=1)
    assert pct < 100.0


def test_parse_progress_missing_log_file():
    """Missing log file → (0.0, Starting...)."""
    from backend_nautilus.api.backtest_routes import _parse_progress_from_log


    pct, msg = _parse_progress_from_log(Path("/nonexistent/log"), total_days=3)
    assert pct == 0.0
    assert "Starting" in msg


def test_parse_progress_zero_total_days():
    """Zero total days → (0.0, Starting...)."""
    from backend_nautilus.api.backtest_routes import _parse_progress_from_log

    pct, msg = _parse_progress_from_log(Path("/nonexistent/log"), total_days=0)
    assert pct == 0.0
    assert "Starting" in msg


# ── Cache mode tests ──────────────────────────────────────────────────────────


def test_cache_mode_default_none_sends_no_cache_flag(client, tmp_path):
    """When cache_mode is omitted (or explicit 'none'), no cache flags appear in command."""
    import backend_nautilus.api.backtest_routes as routes_mod

    mock_proc = MagicMock(pid=22401)
    mock_proc.poll.return_value = None

    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
        patch.object(routes_mod, "_RESULTS_DIR", tmp_path),
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch("subprocess.Popen", return_value=mock_proc) as popen,
    ):
        resp = client.post(f"{_BASE}/run", json=_valid_run_body())

    assert resp.status_code == 200, resp.text
    cmd = popen.call_args.args[0]
    assert "--use-nautilus-cache" not in cmd
    assert "--use-indicator-cache" not in cmd
    assert "--cache-dir" not in cmd


def test_cache_mode_nautilus_native_sends_flag(client, tmp_path):
    """cache_mode=nautilus_native with compat mode adds --use-nautilus-cache."""
    import backend_nautilus.api.backtest_routes as routes_mod

    mock_proc = MagicMock(pid=22402)
    mock_proc.poll.return_value = None

    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
        patch.object(routes_mod, "_RESULTS_DIR", tmp_path),
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch("subprocess.Popen", return_value=mock_proc) as popen,
    ):
        resp = client.post(
            f"{_BASE}/run",
            json=_valid_run_body(
                cache_mode="nautilus_native",
                execution_mode="compat_fixed_slippage",
            ),
        )

    assert resp.status_code == 200, resp.text
    cmd = popen.call_args.args[0]
    assert "--use-nautilus-cache" in cmd
    assert "--use-indicator-cache" not in cmd
    assert "--cache-dir" not in cmd


def test_cache_mode_nautilus_native_with_dir_sends_both_flags(client, tmp_path):
    """cache_mode=nautilus_native with cache_dir adds both flags."""
    import backend_nautilus.api.backtest_routes as routes_mod

    mock_proc = MagicMock(pid=22403)
    mock_proc.poll.return_value = None

    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
        patch.object(routes_mod, "_RESULTS_DIR", tmp_path),
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch("subprocess.Popen", return_value=mock_proc) as popen,
    ):
        resp = client.post(
            f"{_BASE}/run",
            json=_valid_run_body(
                cache_mode="nautilus_native",
                cache_dir="/custom/path",
                execution_mode="compat_fixed_slippage",
            ),
        )

    assert resp.status_code == 200, resp.text
    cmd = popen.call_args.args[0]
    assert "--use-nautilus-cache" in cmd
    assert "--cache-dir" in cmd
    # --cache-dir and /custom/path should be consecutive
    cache_dir_idx = cmd.index("--cache-dir")
    assert cmd[cache_dir_idx + 1] == "/custom/path"
    assert "--use-indicator-cache" not in cmd


def test_cache_mode_legacy_rejected_with_400(client):
    """cache_mode=legacy is REJECTED with 400 — the legacy bridge was removed entirely."""
    import backend_nautilus.api.backtest_routes as routes_mod

    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
        patch("subprocess.Popen") as popen,
    ):
        resp = client.post(
            f"{_BASE}/run",
            json=_valid_run_body(cache_mode="legacy"),
        )

    assert resp.status_code == 400, resp.text
    popen.assert_not_called()
    detail = resp.json()["detail"]
    assert "removed" in str(detail).lower()
    assert "nautilus_native" in str(detail).lower() or "'none'" in str(detail)


def test_nautilus_native_with_incompatible_execution_mode_returns_400(client):
    """cache_mode=nautilus_native with nautilus_trade_fill returns 400 and does NOT call Popen."""
    import backend_nautilus.api.backtest_routes as routes_mod

    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
        patch("subprocess.Popen") as popen,
    ):
        resp = client.post(
            f"{_BASE}/run",
            json=_valid_run_body(
                cache_mode="nautilus_native",
                execution_mode="nautilus_trade_fill",
            ),
        )

    assert resp.status_code == 400, resp.text
    popen.assert_not_called()
    detail = resp.json()["detail"]
    assert "cache_mode" in str(detail).lower() or "nautilus_native" in str(detail).lower()
    assert "execution_mode" in str(detail).lower()


def test_use_indicator_cache_true_rejected_with_400(client):
    """use_indicator_cache=True with omitted cache_mode is REJECTED with 400 — no legacy shim."""
    import backend_nautilus.api.backtest_routes as routes_mod

    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
        patch("subprocess.Popen") as popen,
    ):
        resp = client.post(
            f"{_BASE}/run",
            json=_valid_run_body(use_indicator_cache=True),
        )

    assert resp.status_code == 400, resp.text
    popen.assert_not_called()
    detail = resp.json()["detail"]
    assert "removed" in str(detail).lower()


def test_use_indicator_cache_true_with_nautilus_native_returns_400(client):
    """use_indicator_cache=True + cache_mode=nautilus_native returns 400 (legacy removed)."""
    import backend_nautilus.api.backtest_routes as routes_mod

    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
        patch("subprocess.Popen") as popen,
    ):
        resp = client.post(
            f"{_BASE}/run",
            json=_valid_run_body(
                use_indicator_cache=True,
                cache_mode="nautilus_native",
                execution_mode="compat_fixed_slippage",
            ),
        )

    assert resp.status_code == 400, resp.text
    popen.assert_not_called()
    detail = resp.json()["detail"]
    assert "removed" in str(detail).lower()


def test_use_indicator_cache_true_with_cache_mode_legacy_rejected(client):
    """use_indicator_cache=True + cache_mode=legacy is REJECTED with 400 (legacy removed)."""
    import backend_nautilus.api.backtest_routes as routes_mod

    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
        patch("subprocess.Popen") as popen,
    ):
        resp = client.post(
            f"{_BASE}/run",
            json=_valid_run_body(
                use_indicator_cache=True,
                cache_mode="legacy",
            ),
        )

    assert resp.status_code == 400, resp.text
    popen.assert_not_called()
    detail = resp.json()["detail"]
    assert "removed" in str(detail).lower()


def test_run_record_persists_resolved_cache_mode_and_dir(client, tmp_path):
    """The run status payload includes the resolved cache_mode and cache_dir."""
    import backend_nautilus.api.backtest_routes as routes_mod

    mock_proc = MagicMock(pid=22410)
    mock_proc.poll.return_value = None

    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
        patch.object(routes_mod, "_RESULTS_DIR", tmp_path),
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch("subprocess.Popen", return_value=mock_proc),
    ):
        resp = client.post(
            f"{_BASE}/run",
            json=_valid_run_body(
                cache_mode="nautilus_native",
                cache_dir="/custom/path",
                execution_mode="compat_fixed_slippage",
            ),
        )

    assert resp.status_code == 200, resp.text
    run_id = resp.json()["run_id"]

    status_resp = client.get(f"{_BASE}/runs/{run_id}/status")
    assert status_resp.status_code == 200
    data = status_resp.json()
    assert data.get("cache_mode") == "nautilus_native"
    assert data.get("cache_dir") == "/custom/path"


def test_result_payload_includes_cache_mode_and_dir(client, tmp_path):
    """GET /runs/{run_id}/result includes top-level cache_mode and cache_dir from run record."""
    import backend_nautilus.api.backtest_routes as routes_mod

    run = routes_mod._BacktestRun(
        run_id="done_cache",
        strategy="momentum_long",
        date_from="2026-03-10",
        date_to="2026-03-10",
        capital=500,
        leverage=5,
        slippage_pct=0.01,
        fees_pct=0.055,
        execution_mode="compat_fixed_slippage",
        cache_mode="nautilus_native",
        cache_dir="/custom/path",
    )
    run.status = "done"
    run.out_dir = tmp_path
    (tmp_path / "metrics.json").write_text(json.dumps({
        "execution_mode": "compat_fixed_slippage",
        "cache_source": "nautilus_native",
    }), encoding="utf-8")

    with patch.dict(routes_mod._RUNS, {"done_cache": run}, clear=False):
        resp = client.get(f"{_BASE}/runs/done_cache/result")

    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data.get("cache_mode") == "nautilus_native"
    assert data.get("cache_dir") == "/custom/path"
    # cache_source still passed through from metrics
    assert data.get("cache_source") == "nautilus_native"


# ── ADR-0008 escape hatch: legacy_bar_exits ──────────────────────────────────


def test_legacy_bar_exits_false_omits_flag(client, tmp_path):
    """legacy_bar_exits omitted (default False) — no --legacy-bar-exits in cmd (tick default kept)."""
    import backend_nautilus.api.backtest_routes as routes_mod

    mock_proc = MagicMock(pid=22420)
    mock_proc.poll.return_value = None

    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
        patch.object(routes_mod, "_RESULTS_DIR", tmp_path),
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch("subprocess.Popen", return_value=mock_proc) as popen,
    ):
        resp = client.post(f"{_BASE}/run", json=_valid_run_body())

    assert resp.status_code == 200, resp.text
    cmd = popen.call_args.args[0]
    assert "--legacy-bar-exits" not in cmd


def test_legacy_bar_exits_true_appends_flag(client, tmp_path):
    """legacy_bar_exits=True appends --legacy-bar-exits to the subprocess cmd."""
    import backend_nautilus.api.backtest_routes as routes_mod

    mock_proc = MagicMock(pid=22421)
    mock_proc.poll.return_value = None

    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
        patch.object(routes_mod, "_RESULTS_DIR", tmp_path),
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch("subprocess.Popen", return_value=mock_proc) as popen,
    ):
        resp = client.post(f"{_BASE}/run", json=_valid_run_body(legacy_bar_exits=True))

    assert resp.status_code == 200, resp.text
    cmd = popen.call_args.args[0]
    assert "--legacy-bar-exits" in cmd


def test_status_includes_status_message_field(client, tmp_path):
    """GET /runs/{run_id}/status includes status_message in response."""
    import backend_nautilus.api.backtest_routes as routes_mod

    mock_proc = MagicMock(pid=12348)
    mock_proc.poll.return_value = None

    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
        patch.object(routes_mod, "_RESULTS_DIR", tmp_path),
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch("subprocess.Popen", return_value=mock_proc),
    ):
        run_resp = client.post(f"{_BASE}/run", json=_valid_run_body())
        run_id = run_resp.json()["run_id"]

    status_resp = client.get(f"{_BASE}/runs/{run_id}/status")
    assert status_resp.status_code == 200
    data = status_resp.json()
    assert "status_message" in data
    assert isinstance(data["status_message"], str)
    assert len(data["status_message"]) > 0


def test_l2_api_reports_the_persisted_metrics_artifact_identity(client, tmp_path):
    body = _l2_run_body(tmp_path)
    response, _ = _post_l2(client, tmp_path, body)

    assert response.status_code == 200, response.text
    artifact = response.json()["l2_audit_artifact"]
    assert artifact["path"].endswith("metrics.json")
    assert artifact["execution_mode"] == "nautilus_l2_fill"
    assert artifact["nested_key"] == "l2_experimental_audit"
