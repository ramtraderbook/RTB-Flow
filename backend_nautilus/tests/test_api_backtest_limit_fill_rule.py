"""Lab fill-rule admission, argv and result metadata without a real replay."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend_nautilus.api import backtest_routes as routes

BASE = "/api/nautilus/backtest"
BODY = {"strategy": "momentum_long", "date_from": "2026-03-10", "date_to": "2026-03-10"}


@pytest.fixture
def launch(monkeypatch, tmp_path):
    app = FastAPI()
    app.include_router(routes.router)
    started = Mock()
    popen = Mock(return_value=Mock(pid=31337))
    for key, value in {
        "_RESULTS_DIR": tmp_path, "_LOGS_DIR": tmp_path, "_RUNS": {},
        "_STRATEGIES_DIR": tmp_path, "_DATA_DIR": tmp_path, "_REPLAY_TRACKING_DIR": tmp_path / "tracking",
        "_resolve_nautilus_python": lambda: "nautilus-python",
        "_check_data_available": lambda *_: [BODY["date_from"]],
        "_start_process_watcher": started,
    }.items():
        monkeypatch.setattr(routes, key, value)
    (tmp_path / "momentum_long.yaml").write_text("name: momentum_long\n", encoding="utf-8")
    monkeypatch.setattr(routes.subprocess, "Popen", popen)
    with TestClient(app) as client:
        yield client, popen, started
    for call in popen.call_args_list:
        call.kwargs["stdout"].close()


def normalized_argv(popen):
    cmd = popen.call_args.args[0].copy()
    cmd[cmd.index("--output") + 1] = "<output>"
    return cmd


@pytest.mark.parametrize("override", [{}, {"limit_fill_rule": None}])
def test_omitted_and_null_preserve_argv_and_metadata(launch, tmp_path, override):
    client, popen, _ = launch
    resp = client.post(f"{BASE}/run", json=BODY | override)
    assert resp.status_code == 200, resp.text
    assert "requested_limit_fill_rule" not in resp.json()
    assert normalized_argv(popen) == [
        "nautilus-python", str(routes._CLI_SCRIPT),
        "--strategy", "momentum_long", "--strategies-dir", str(tmp_path),
        "--from", "2026-03-10", "--to", "2026-03-10",
        "--capital", "500.0", "--leverage", "5", "--slippage-pct", "0.01",
        "--fees-pct", "0.055", "--maker-fees-pct", "0.02",
        "--execution-mode", "nautilus_trade_fill", "--planner-mode", "warn",
        "--data-dir", str(tmp_path), "--output", "<output>", "--progress",
    ]


@pytest.mark.parametrize("value", ["invalid", "CROSS", "", 1, True])
def test_invalid_rule_does_not_spawn_or_create_run(launch, tmp_path, value):
    client, popen, started = launch
    before = client.get(f"{BASE}/runs").json()
    resp = client.post(f"{BASE}/run", json=BODY | {"limit_fill_rule": value})
    assert resp.status_code == 422, resp.text
    error, = resp.json()["detail"]
    assert error["loc"] == ["body", "limit_fill_rule"]
    assert error["type"] == "literal_error"
    assert client.get(f"{BASE}/runs").json() == before
    popen.assert_not_called()
    started.assert_not_called()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["momentum_long.yaml"]


@pytest.mark.parametrize(("rule", "metrics"), [
    ("cross", {}), ("touch", {}), ("touch", {"limit_fill_rule": "touch", "limit_entry": {"filled": 1}}),
])
def test_explicit_rule_is_forwarded_and_recorded_separately_from_metrics(launch, rule, metrics):
    client, popen, started = launch
    resp = client.post(f"{BASE}/run", json=BODY | {"limit_fill_rule": rule})
    assert resp.status_code == 200, resp.text
    launch_status = resp.json()
    assert launch_status["requested_limit_fill_rule"] == rule
    assert normalized_argv(popen)[-2:] == ["--limit-fill-rule", rule]
    result_url = f"{BASE}/runs/{launch_status['run_id']}"
    assert client.get(f"{result_url}/status").json()["requested_limit_fill_rule"] == rule
    (Path(launch_status["out_dir"]) / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
    started.call_args.args[1](0)
    result = client.get(f"{result_url}/result")
    assert result.status_code == 200, result.text
    assert result.json()["requested_limit_fill_rule"] == rule
    assert result.json()["metrics"] == metrics


@pytest.mark.parametrize("binding", ["expected_binding", "generator_association"])
def test_rule_override_cannot_change_sealed_replay(launch, binding):
    client, popen, started = launch
    resp = client.post(f"{BASE}/run", json=BODY | {binding: {}, "limit_fill_rule": "touch"})
    assert resp.status_code == 409, resp.text
    assert resp.json() == {"detail": "limit_fill_rule is not supported on bound Replay requests"}
    popen.assert_not_called()
    started.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("maker", [True, False])
async def test_milestone_launch_seals_cross_only_for_maker(launch, maker):
    from backend.generator.milestone_runtime import launch_fresh
    from backend.generator.screening_priority import canonical_yaml_sha256
    from backend.tests.generator.test_associated_replay_launch_e2e import YAML

    _, popen, _ = launch
    strategy_yaml = YAML + ("execution:\n  entry_order: limit\n  entry_timeout_seconds: 300\n" if maker else "")
    binding = {
        "date_from": "2026-03-10", "date_to": "2026-03-11",
        "window_semantics": "exclusive_end", "purpose": "BOUNDED_EXECUTABILITY_FIDELITY",
        "generation_id": "test_gen",
        "economics": {"capital_e8": 50_000_000_000, "leverage": 5,
                      "slippage_rate_ppb": 0, "taker_fee_rate_ppb": 0,
                      "maker_fee_rate_ppb": 0},
        "yaml_sha256": canonical_yaml_sha256(strategy_yaml),
        "cache_mode": "none", "execution_mode": "nautilus_trade_fill", "planner_mode": "strict",
    }
    result = await launch_fresh(binding, strategy_yaml)
    manifest = json.loads((Path(result["artifact_dir"]) / "run-manifest.json").read_text(encoding="utf-8"))
    argv = popen.call_args.args[0]
    assert manifest["argv"] == argv
    assert "--use-nautilus-cache" not in argv
    if maker:
        assert argv[-2:] == ["--limit-fill-rule", "cross"]
    else:
        assert "--limit-fill-rule" not in argv
