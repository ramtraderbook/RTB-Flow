from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import Response

from backend.generator.screening_priority import canonical_yaml_sha256
from backend_nautilus.api.backtest_routes import (
    _start_process_watcher,
    _wait_for_process_exit,
)
from backend_nautilus.api.fresh_run_artifacts import (
    ArtifactVerificationError,
    FreshDispatchOrphaned,
    FreshFidelityAuthorityUnavailable,
    FreshReplayInterrupted,
    append_fresh_daily_checkpoint,
    bind_fresh_process_identity,
    canonical_fresh_economics,
    finalize_fresh_artifacts,
    publish_fresh_completion_from_output,
    mark_fresh_launch_failed,
    prepare_fresh_artifacts,
    recover_fresh_dispatch,
    request_fresh_interruption,
    safe_run_directory,
    self_bind_fresh_process_identity,
    validate_fresh_launch_binding,
    verify_fresh_artifacts,
)

YAML = "name: alpha\ndirection: LONG\nentry: {all: [{indicator: cvd}]}\n"


def test_child_output_publishes_content_bound_completion_atomically(tmp_path):
    binding = _binding() | {"yaml_sha256": canonical_yaml_sha256(YAML)}
    run_dir = prepare_fresh_artifacts(
        result_root=tmp_path / "fresh", nautilus_run_id="naut_child_output",
        expected_binding=binding, yaml_content=YAML, argv=["python", "runner"],
        process_identity={"pid": 901, "started_at_ns": 902},
    )
    bind_fresh_process_identity(run_dir, pid=901, started_at_ns=902)
    output = tmp_path / "output"; output.mkdir()
    (output / "metrics.json").write_text(json.dumps({
        "result_class": "VALIDATED", "date_from": binding["date_from"],
        "date_to": binding["date_to"], "execution_mode": "nautilus_trade_fill",
        "total_trades": 1,
    }), encoding="utf-8")

    publish_fresh_completion_from_output(
        run_dir, output, fidelity_gate={"sha256": binding["fidelity_gate_sha256"], "status": "passed"},
    )

    assert (run_dir / "completion.json").is_file()
    assert verify_fresh_artifacts(run_dir, binding)["accepted"] is True


def _binding() -> dict:
    return {
        "schema_version": "1.0",
        "intent_id": "req_1",
        "run_id": "milestone_1",
        "strategy_id": 7,
        "yaml_sha256": "placeholder",
        "date_from": "2026-01-01",
        "date_to": "2026-01-10",
        "economics": canonical_fresh_economics(
            capital=1000.0,
            leverage=2,
            slippage_pct=0.01,
            fees_pct=0.055,
            maker_fees_pct=0.02,
        ),
        "cache_mode": "none",
        "execution_mode": "nautilus_trade_fill",
        "planner_mode": "strict",
        "fidelity_gate_sha256": "f" * 64,
    }


def _complete(tmp_path: Path):
    binding = _binding()
    run_dir = prepare_fresh_artifacts(
        result_root=tmp_path,
        nautilus_run_id="naut_safe_1",
        expected_binding=binding,
        yaml_content=YAML,
        argv=["python", "run_backtest_nautilus.py", "--strategy", "alpha"],
        process_identity={"pid": 123, "started_at_ns": 456, "argv_sha256": "a" * 64},
    )
    stored = json.loads((run_dir / "request.json").read_text(encoding="utf-8"))
    binding["yaml_sha256"] = stored["yaml_sha256"]
    # Expected binding is sealed by prepare; read it back for verification.
    binding = stored["expected_binding"]
    bind_fresh_process_identity(run_dir, pid=123, started_at_ns=456)
    finalize_fresh_artifacts(
        run_dir,
        status="done",
        metrics={"result_class": "VALIDATED"},
        fidelity_gate={"sha256": "f" * 64, "status": "passed"},
        process_identity={"pid": 123, "started_at_ns": 456, "argv_sha256": "a" * 64},
    )
    return run_dir, binding


def test_percent_units_normalize_to_fraction_ppb():
    assert canonical_fresh_economics(
        capital=1000.0,
        leverage=2,
        slippage_pct=0.01,
        fees_pct=0.055,
        maker_fees_pct=0.02,
    ) == {
        "capital_e8": 100_000_000_000,
        "leverage": 2,
        "slippage_rate_ppb": 100_000,
        "taker_fee_rate_ppb": 550_000,
        "maker_fee_rate_ppb": 200_000,
    }


def test_dispatch_recovery_uses_sealed_process_and_artifact_identity(tmp_path):
    binding = _binding() | {"dispatch_id": "dispatch_abc"}
    run_dir = prepare_fresh_artifacts(
        result_root=tmp_path,
        nautilus_run_id="naut_dispatch_abc",
        expected_binding=binding,
        yaml_content=YAML,
        argv=["python", "runner.py"],
        process_identity={"pid": 0, "started_at_ns": 456},
    )
    binding = json.loads((run_dir / "request.json").read_text())["expected_binding"]
    # pid=0 alone is ambiguous: a child may already exist before parent bind.
    with pytest.raises(FreshDispatchOrphaned, match="ambiguous"):
        recover_fresh_dispatch(
            tmp_path, "naut_dispatch_abc", binding, pid_is_alive=lambda _: False
        )
    assert run_dir.exists()

    mark_fresh_launch_failed(run_dir, error="Popen failed")
    assert recover_fresh_dispatch(
        tmp_path, "naut_dispatch_abc", binding, pid_is_alive=lambda _: False
    ) is None
    assert not run_dir.exists()

    run_dir = prepare_fresh_artifacts(
        result_root=tmp_path,
        nautilus_run_id="naut_dispatch_abc",
        expected_binding=binding,
        yaml_content=YAML,
        argv=["python", "runner.py"],
        process_identity={"pid": 0, "started_at_ns": 789},
    )
    binding = json.loads((run_dir / "request.json").read_text())["expected_binding"]
    bind_fresh_process_identity(run_dir, pid=123, started_at_ns=789)
    recovered = recover_fresh_dispatch(
        tmp_path, "naut_dispatch_abc", binding, pid_is_alive=lambda pid: pid == 123
    )
    assert recovered == {
        "nautilus_run_id": "naut_dispatch_abc",
        "artifact_dir": str(run_dir),
        "recovered": True,
    }


def test_child_self_bind_is_idempotent_and_preserves_manifest_integrity(tmp_path):
    binding = _binding() | {"dispatch_id": "dispatch_child"}
    run_dir = prepare_fresh_artifacts(
        result_root=tmp_path,
        nautilus_run_id="naut_dispatch_child",
        expected_binding=binding,
        yaml_content=YAML,
        argv=["python", "runner.py"],
        process_identity={"pid": 0, "started_at_ns": 456},
    )
    env = {
        "RTB_FRESH_ARTIFACT_DIR": str(run_dir),
        "RTB_FRESH_STARTED_AT_NS": "456",
    }
    self_bind_fresh_process_identity(environ=env, pid=4321)
    self_bind_fresh_process_identity(environ=env, pid=4321)
    manifest = json.loads((run_dir / "run-manifest.json").read_text())
    assert manifest["process_identity"] == {
        "pid": 4321,
        "started_at_ns": 456,
        "argv_sha256": manifest["argv_sha256"],
    }
    with pytest.raises(ArtifactVerificationError, match="conflicting"):
        self_bind_fresh_process_identity(environ=env, pid=9999)

    binding = json.loads((run_dir / "request.json").read_text())["expected_binding"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        recovered = list(
            pool.map(
                lambda _: recover_fresh_dispatch(
                    tmp_path,
                    "naut_dispatch_child",
                    binding,
                    pid_is_alive=lambda pid: pid == 4321,
                ),
                range(8),
            )
        )
    assert {item["nautilus_run_id"] for item in recovered} == {
        "naut_dispatch_child"
    }


def test_child_self_binding_uses_spawned_pid(tmp_path):
    binding = _binding() | {"dispatch_id": "dispatch_subprocess"}
    run_dir = prepare_fresh_artifacts(
        result_root=tmp_path,
        nautilus_run_id="naut_dispatch_subprocess",
        expected_binding=binding,
        yaml_content=YAML,
        argv=["python", "runner.py"],
        process_identity={"pid": 0, "started_at_ns": 456},
    )
    env = os.environ | {
        "RTB_FRESH_ARTIFACT_DIR": str(run_dir),
        "RTB_FRESH_STARTED_AT_NS": "456",
    }
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import os; from pathlib import Path; from backend_nautilus.api.fresh_run_artifacts import self_bind_fresh_process_identity; Path(os.environ['RTB_FRESH_ARTIFACT_DIR'], 'child-pid.txt').write_text(str(os.getpid())); self_bind_fresh_process_identity()",
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    stdout, stderr = child.communicate(timeout=10)
    assert child.returncode == 0, stderr or stdout
    manifest = json.loads((run_dir / "run-manifest.json").read_text())
    actual_child_pid = int((run_dir / "child-pid.txt").read_text())
    assert manifest["process_identity"]["pid"] == actual_child_pid


def test_dispatch_recovery_rejects_dead_or_mutated_identity(tmp_path):
    binding = _binding() | {"dispatch_id": "dispatch_dead"}
    run_dir = prepare_fresh_artifacts(
        result_root=tmp_path,
        nautilus_run_id="naut_dispatch_dead",
        expected_binding=binding,
        yaml_content=YAML,
        argv=["python", "runner.py"],
        process_identity={"pid": 0, "started_at_ns": 456},
    )
    binding = json.loads((run_dir / "request.json").read_text())["expected_binding"]
    bind_fresh_process_identity(run_dir, pid=321, started_at_ns=456)
    with pytest.raises(FreshDispatchOrphaned, match="no longer active"):
        recover_fresh_dispatch(
            tmp_path, "naut_dispatch_dead", binding, pid_is_alive=lambda _: False
        )
    with pytest.raises(ArtifactVerificationError, match="binding"):
        recover_fresh_dispatch(
            tmp_path,
            "naut_dispatch_dead",
            binding | {"dispatch_id": "dispatch_mutated"},
            pid_is_alive=lambda _: True,
        )
    manifest = json.loads((run_dir / "run-manifest.json").read_text())
    manifest["argv"].append("--mutated")
    (run_dir / "run-manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ArtifactVerificationError, match="argv"):
        recover_fresh_dispatch(
            tmp_path, "naut_dispatch_dead", binding, pid_is_alive=lambda _: True
        )


def test_fresh_launch_binding_rejects_runtime_unit_or_mode_mismatch():
    binding = _binding()
    validate_fresh_launch_binding(
        binding, date_from="2026-01-01", date_to="2026-01-10",
        capital=1000.0, leverage=2, slippage_pct=0.01, fees_pct=0.055,
        maker_fees_pct=0.02, cache_mode="none",
        execution_mode="nautilus_trade_fill", planner_mode="strict",
    )
    with pytest.raises(ValueError, match="economics"):
        validate_fresh_launch_binding(
            binding, date_from="2026-01-01", date_to="2026-01-10",
            capital=999.0, leverage=2, slippage_pct=0.01, fees_pct=0.055,
            maker_fees_pct=0.02, cache_mode="none",
            execution_mode="nautilus_trade_fill", planner_mode="strict",
        )


@pytest.mark.parametrize("run_id", ["../escape", "x;touch-pwned", "x|whoami"])
def test_traversal_and_shell_metacharacters_fail_before_directory_creation(tmp_path, run_id):
    with pytest.raises(ValueError):
        safe_run_directory(tmp_path, run_id)
    assert list(tmp_path.iterdir()) == []


def test_symlink_escape_is_rejected(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation unavailable on this host")

    with pytest.raises(ValueError, match="symlink"):
        safe_run_directory(link, "naut_safe_1")


def test_partial_and_tampered_artifacts_fail_closed(tmp_path):
    binding = _binding()
    run_dir = prepare_fresh_artifacts(
        result_root=tmp_path,
        nautilus_run_id="naut_partial",
        expected_binding=binding,
        yaml_content=YAML,
        argv=["python", "run_backtest_nautilus.py"],
        process_identity={"pid": 1, "started_at_ns": 2, "argv_sha256": "a" * 64},
    )
    stored = json.loads((run_dir / "request.json").read_text(encoding="utf-8"))
    with pytest.raises(ArtifactVerificationError, match="completion"):
        verify_fresh_artifacts(run_dir, stored["expected_binding"])

    run_dir, expected = _complete(tmp_path / "complete")
    (run_dir / "metrics.json").write_text('{"result_class":"SCREENING"}', encoding="utf-8")
    with pytest.raises(ArtifactVerificationError, match="hash"):
        verify_fresh_artifacts(run_dir, expected)


def test_pid_identity_mismatch_fails_closed(tmp_path):
    run_dir, expected = _complete(tmp_path)
    completion = json.loads((run_dir / "completion.json").read_text(encoding="utf-8"))
    completion["process_identity"]["pid"] = 999
    (run_dir / "completion.json").write_text(json.dumps(completion), encoding="utf-8")

    with pytest.raises(ArtifactVerificationError, match="process identity"):
        verify_fresh_artifacts(run_dir, expected)


def test_exact_artifacts_produce_appendable_validated_receipt(tmp_path):
    run_dir, expected = _complete(tmp_path)

    receipt = verify_fresh_artifacts(run_dir, expected)

    assert receipt["accepted"] is True
    assert receipt["result_class"] == "VALIDATED"
    assert len(receipt["receipt_sha256"]) == 64
    assert set(receipt["artifact_hashes"]) == {
        "request.json",
        "strategy.yaml",
        "run-manifest.json",
        "metrics.json",
        "fidelity-gate.json",
    }


def test_verify_fresh_artifacts_accepts_parity_warning_with_validated_result(tmp_path):
    """A VALIDATED native result with informational parity warning remains accepted."""
    binding = _binding()
    run_dir = prepare_fresh_artifacts(
        result_root=tmp_path,
        nautilus_run_id="naut_parity_warning",
        expected_binding=binding,
        yaml_content=YAML,
        argv=["python", "run_backtest_nautilus.py", "--strategy", "alpha"],
        process_identity={"pid": 123, "started_at_ns": 456, "argv_sha256": "a" * 64},
    )
    stored = json.loads((run_dir / "request.json").read_text(encoding="utf-8"))
    expected = stored["expected_binding"]
    bind_fresh_process_identity(run_dir, pid=123, started_at_ns=456)
    finalize_fresh_artifacts(
        run_dir,
        status="done",
        metrics={
            "result_class": "VALIDATED",
            "parity_report": {
                "status": "warning",
                "checks": {
                    "win_rate": {"native": 25.0, "compat": 21.9, "ok": False},
                    "total_pnl": {"informational_only": True},
                    "total_fees": {"informational_only": True},
                },
            },
        },
        fidelity_gate={"sha256": "f" * 64, "status": "passed"},
        process_identity={"pid": 123, "started_at_ns": 456, "argv_sha256": "a" * 64},
    )

    receipt = verify_fresh_artifacts(run_dir, expected)

    assert receipt["accepted"] is True
    assert receipt["result_class"] == "VALIDATED"
    metrics = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["parity_report"]["status"] == "warning"


def test_bounded_checkpoint_chain_is_required_and_mutation_fails(tmp_path):
    binding = _binding() | {
        "purpose": "BOUNDED_EXECUTABILITY_FIDELITY",
        "selector": "screening-signal-trailing-7d/v1",
        "generation_id": "freshgen_1",
    }
    binding["date_to"] = "2026-01-03"
    run_dir = prepare_fresh_artifacts(
        result_root=tmp_path, nautilus_run_id="naut_bounded", expected_binding=binding,
        yaml_content=YAML, argv=["python", "run_backtest_nautilus.py"],
        process_identity={"pid": 1, "started_at_ns": 2},
    )
    stored = json.loads((run_dir / "request.json").read_text())["expected_binding"]
    prior = append_fresh_daily_checkpoint(
        run_dir, generation_id="freshgen_1", day_index=0,
        interval_from="2026-01-01", interval_to="2026-01-02", progress={"trades": 0},
    )
    append_fresh_daily_checkpoint(
        run_dir, generation_id="freshgen_1", day_index=1,
        interval_from="2026-01-02", interval_to="2026-01-03", progress={"trades": 1},
        previous_sha256=prior["checkpoint_sha256"],
    )
    bind_fresh_process_identity(run_dir, pid=1, started_at_ns=2)
    finalize_fresh_artifacts(
        run_dir, status="done",
        metrics={
            "result_class": "VALIDATED",
            "execution_mode": "nautilus_trade_fill",
            "total_trades": 1,
            "date_from": "2026-01-01",
            "date_to": "2026-01-03",
        },
        fidelity_gate={"sha256": "f" * 64, "status": "passed"},
        process_identity={"pid": 1, "started_at_ns": 2},
    )
    receipt = verify_fresh_artifacts(run_dir, stored)
    assert receipt["purpose"] == "BOUNDED_EXECUTABILITY_FIDELITY"
    assert receipt["checkpoint_count"] == 2
    assert [item["day_index"] for item in receipt["checkpoints"]] == [0, 1]
    checkpoints = json.loads((run_dir / "daily-checkpoints.json").read_text())
    checkpoints[1]["progress"]["trades"] = 99
    (run_dir / "daily-checkpoints.json").write_text(json.dumps(checkpoints))
    with pytest.raises(ArtifactVerificationError, match="hash"):
        verify_fresh_artifacts(run_dir, stored)


def test_reverify_metrics_dates_and_hashes(tmp_path):
    binding = _binding() | {
        "purpose": "BOUNDED_EXECUTABILITY_FIDELITY",
        "selector": "screening-signal-trailing-7d/v1",
        "generation_id": "freshgen_metrics",
        "date_to": "2026-01-08",
    }
    run_dir = prepare_fresh_artifacts(
        result_root=tmp_path,
        nautilus_run_id="naut_metrics",
        expected_binding=binding,
        yaml_content=YAML,
        argv=["python", "run_backtest_nautilus.py"],
        process_identity={"pid": 1, "started_at_ns": 2},
    )
    stored = json.loads((run_dir / "request.json").read_text())["expected_binding"]
    previous = None
    for index in range(7):
        day = f"2026-01-0{index + 1}"
        next_day = f"2026-01-0{index + 2}"
        checkpoint = append_fresh_daily_checkpoint(
            run_dir,
            generation_id="freshgen_metrics",
            day_index=index,
            interval_from=day,
            interval_to=next_day,
            progress={"trades": index + 1},
            previous_sha256=previous,
        )
        previous = checkpoint["checkpoint_sha256"]
    bind_fresh_process_identity(run_dir, pid=1, started_at_ns=2)
    finalize_fresh_artifacts(
        run_dir,
        status="done",
        metrics={
            "result_class": "VALIDATED",
            "execution_mode": "nautilus_trade_fill",
            "total_trades": 1,
            "date_from": "2026-01-01",
            "date_to": "2026-01-08",
        },
        fidelity_gate={"sha256": "f" * 64, "status": "passed"},
        process_identity={"pid": 1, "started_at_ns": 2},
    )
    assert verify_fresh_artifacts(run_dir, stored)["accepted"] is True

    metrics_path = run_dir / "metrics.json"
    metrics = json.loads(metrics_path.read_text())
    metrics["date_to"] = "2026-01-09"
    metrics_path.write_text(json.dumps(metrics), encoding="utf-8")
    completion_path = run_dir / "completion.json"
    completion = json.loads(completion_path.read_text())
    completion["artifact_hashes"]["metrics.json"] = hashlib.sha256(
        metrics_path.read_bytes()
    ).hexdigest()
    completion_path.write_text(json.dumps(completion), encoding="utf-8")

    with pytest.raises(ArtifactVerificationError, match="metrics date window"):
        verify_fresh_artifacts(run_dir, stored)


def test_controlled_interruption_after_checkpoint_is_content_bound(tmp_path):
    binding = _binding() | {
        "purpose": "BOUNDED_EXECUTABILITY_FIDELITY",
        "selector": "screening-signal-trailing-7d/v1",
        "generation_id": "freshgen_interrupt",
    }
    run_dir = prepare_fresh_artifacts(
        result_root=tmp_path, nautilus_run_id="naut_interrupt", expected_binding=binding,
        yaml_content=YAML, argv=["python", "run_backtest_nautilus.py"],
        process_identity={"pid": 11, "started_at_ns": 22},
    )
    stored = json.loads((run_dir / "request.json").read_text())["expected_binding"]
    append_fresh_daily_checkpoint(
        run_dir, generation_id="freshgen_interrupt", day_index=0,
        interval_from="2026-01-01", interval_to="2026-01-02",
        progress={"completed_day_count": 1},
    )
    bind_fresh_process_identity(run_dir, pid=11, started_at_ns=22)
    request_fresh_interruption(
        run_dir, generation_id="freshgen_interrupt", process_id=11,
        reason="controlled_recovery_proof",
    )
    finalize_fresh_artifacts(
        run_dir, status="error", metrics={"result_class": "ERROR"},
        fidelity_gate={"sha256": "f" * 64, "status": "passed"},
        process_identity={"pid": 11, "started_at_ns": 22},
    )

    completion = json.loads((run_dir / "completion.json").read_text())
    assert completion["status"] == "interrupted"
    assert "interruption-request.json" in completion["artifact_hashes"]
    with pytest.raises(FreshReplayInterrupted):
        verify_fresh_artifacts(run_dir, stored)

    marker = json.loads((run_dir / "interruption-request.json").read_text())
    marker["reason"] = "tampered"
    (run_dir / "interruption-request.json").write_text(json.dumps(marker))
    with pytest.raises(ArtifactVerificationError, match="hash"):
        verify_fresh_artifacts(run_dir, stored)


@pytest.mark.asyncio
async def test_process_watcher_waits_through_parent_task_cancellation():
    released = threading.Event()

    class Process:
        def wait(self):
            released.wait(timeout=2)
            return 0

    task = asyncio.create_task(_wait_for_process_exit(Process()))
    await asyncio.sleep(0.01)
    task.cancel()
    released.set()

    assert await task == 0


def test_process_watcher_survives_asyncio_run_loop_shutdown():
    released = threading.Event()
    completed = threading.Event()

    class Process:
        def wait(self):
            released.wait(timeout=2)
            return 0

    async def launch():
        return _start_process_watcher(
            Process(), lambda returncode: completed.set() if returncode == 0 else None
        )

    watcher = asyncio.run(launch())
    released.set()
    watcher.join(timeout=2)

    assert completed.is_set()


def test_run_backtest_entrypoint_returns_before_process_and_finalizes_after_loop_shutdown(
    tmp_path,
):
    import backend_nautilus.api.backtest_routes as routes

    released = threading.Event()

    class Process:
        pid = 42420

        def wait(self):
            released.wait(timeout=2)
            return 0

    with (
        patch.object(routes, "_strategy_exists", return_value=True),
        patch.object(routes, "_check_data_available", return_value=["2026-06-08"]),
        patch.object(routes, "_RESULTS_DIR", tmp_path / "results"),
        patch.object(routes, "_LOGS_DIR", tmp_path / "logs"),
        patch.object(routes.subprocess, "Popen", return_value=Process()),
        patch.dict(routes._RUNS, {}, clear=True),
    ):
        started = time.monotonic()
        launched = asyncio.run(
            routes.run_backtest(
                routes.RunBody(
                    strategy="alpha",
                    date_from="2026-06-08",
                    date_to="2026-06-08",
                ),
                Response(),
            )
        )
        elapsed = time.monotonic() - started
        assert elapsed < 0.5
        assert routes._RUNS[launched["run_id"]].status == "running"

        released.set()
        deadline = time.monotonic() + 2
        while routes._RUNS[launched["run_id"]].status == "running" and time.monotonic() < deadline:
            time.sleep(0.01)

        assert routes._RUNS[launched["run_id"]].status == "done"


def test_run_backtest_dispatch_identity_is_idempotent_after_spawn_before_record(tmp_path):
    import backend_nautilus.api.backtest_routes as routes

    released = threading.Event()
    spawn_count = 0

    class Process:
        pid = 42421

        def wait(self):
            released.wait(timeout=2)
            return 0

    def popen(*args, **kwargs):
        nonlocal spawn_count
        spawn_count += 1
        return Process()

    binding = _binding() | {
        "yaml_sha256": canonical_yaml_sha256(YAML),
        "dispatch_id": "dispatch_0123456789abcdef0123456789abcdef",
    }
    body = routes.RunBody(
        yaml_content=YAML,
        date_from="2026-01-01",
        date_to="2026-01-10",
        capital=1000.0,
        leverage=2,
        slippage_pct=0.01,
        fees_pct=0.055,
        maker_fees_pct=0.02,
        planner_mode="strict",
        expected_binding=binding,
    )
    with (
        patch.object(
            routes,
            "_validate_yaml_content_static",
            return_value={
                "valid": True,
                "errors": [],
                "warnings": [],
                "strategy_name": "alpha",
            },
        ),
        patch.object(routes, "_check_data_available", return_value=["2026-01-01"]),
        patch.object(routes, "_RESULTS_DIR", tmp_path / "results"),
        patch.object(routes, "_LOGS_DIR", tmp_path / "logs"),
        patch.object(routes.subprocess, "Popen", side_effect=popen),
        patch.dict(routes._RUNS, {}, clear=True),
    ):
        first = asyncio.run(routes.run_backtest(body, Response()))
        second = asyncio.run(routes.run_backtest(body, Response()))
        assert first["run_id"] == second["run_id"]
        assert first["fresh_artifact_dir"] == second["fresh_artifact_dir"]
        assert spawn_count == 1
        released.set()


def test_route_recovers_actual_child_pid_without_parent_binding_or_respawn(tmp_path):
    import backend_nautilus.api.backtest_routes as routes
    import backend_nautilus.api.fresh_run_artifacts as artifacts

    spawn_count = 0
    original_popen = routes.subprocess.Popen
    child = None

    def popen(*args, **kwargs):
        nonlocal child, spawn_count
        spawn_count += 1
        child = original_popen(
            [
                sys.executable,
                "-c",
                "import os, time; from pathlib import Path; from backend_nautilus.api.fresh_run_artifacts import self_bind_fresh_process_identity; Path(os.environ['RTB_FRESH_ARTIFACT_DIR'], 'child-pid.txt').write_text(str(os.getpid())); self_bind_fresh_process_identity(); time.sleep(10)",
            ],
            cwd=kwargs["cwd"],
            stdout=kwargs["stdout"],
            stderr=kwargs["stderr"],
            env=kwargs["env"],
        )
        return child

    binding = _binding() | {
        "yaml_sha256": canonical_yaml_sha256(YAML),
        "dispatch_id": "dispatch_abcdef0123456789abcdef0123456789",
    }
    body = routes.RunBody(
        yaml_content=YAML,
        date_from="2026-01-01",
        date_to="2026-01-10",
        capital=1000.0,
        leverage=2,
        slippage_pct=0.01,
        fees_pct=0.055,
        maker_fees_pct=0.02,
        planner_mode="strict",
        expected_binding=binding,
    )
    with (
        patch.object(routes, "_validate_yaml_content_static", return_value={
            "valid": True, "errors": [], "warnings": [], "strategy_name": "alpha"
        }),
        patch.object(routes, "_check_data_available", return_value=["2026-01-01"]),
        patch.object(routes, "_RESULTS_DIR", tmp_path / "results"),
        patch.object(routes, "_LOGS_DIR", tmp_path / "logs"),
        patch.object(routes.subprocess, "Popen", side_effect=popen),
        patch.object(
            artifacts,
            "bind_fresh_process_identity",
            side_effect=AssertionError("the parent must not bind a venv launcher PID"),
        ),
        patch.dict(routes._RUNS, {}, clear=True),
    ):
        first = asyncio.run(routes.run_backtest(body, Response()))
        deadline = time.monotonic() + 3
        manifest_path = (
            tmp_path
            / "results"
            / "fresh-artifacts"
            / "naut_dispatch_abcdef0123456789abcdef0123456789"
            / "run-manifest.json"
        )
        while time.monotonic() < deadline:
            manifest = json.loads(manifest_path.read_text())
            if manifest["process_identity"]["pid"]:
                break
            time.sleep(0.01)
        assert child is not None
        child_pid = int((manifest_path.parent / "child-pid.txt").read_text())
        recovered = asyncio.run(routes.run_backtest(body, Response()))

    manifest = json.loads(
        Path(recovered["fresh_artifact_dir"], "run-manifest.json").read_text()
    )
    assert manifest["process_identity"]["pid"] == child_pid
    assert first["run_id"] == recovered["run_id"]
    assert recovered["run_id"] == "naut_dispatch_abcdef0123456789abcdef0123456789"
    assert spawn_count == 1
    child.terminate()
    child.wait(timeout=3)


def test_route_watcher_does_not_overwrite_child_owned_fresh_completion(tmp_path):
    import backend_nautilus.api.backtest_routes as routes

    original_popen = routes.subprocess.Popen

    class WindowsVenvLauncher:
        def __init__(self, child):
            self._child = child
            self.pid = child.pid + 100_000

        def wait(self):
            return self._child.wait()

    def popen(*_args, **kwargs):
        child_code = """
import json
import os
from pathlib import Path
from backend_nautilus.api.fresh_run_artifacts import (
    _read_json,
    finalize_fresh_artifacts,
    self_bind_fresh_process_identity,
)

self_bind_fresh_process_identity()
artifact_dir = Path(os.environ['RTB_FRESH_ARTIFACT_DIR'])
manifest = _read_json(artifact_dir / 'run-manifest.json', 'manifest')
binding = _read_json(artifact_dir / 'request.json', 'request')['expected_binding']
finalize_fresh_artifacts(
    artifact_dir,
    status='done',
    metrics={'result_class': 'VALIDATED'},
    fidelity_gate={'sha256': binding['fidelity_gate_sha256'], 'status': 'passed'},
    process_identity=manifest['process_identity'],
)
"""
        child = original_popen(
            [sys.executable, "-c", child_code],
            cwd=kwargs["cwd"],
            stdout=kwargs["stdout"],
            stderr=kwargs["stderr"],
            env=kwargs["env"],
        )
        return WindowsVenvLauncher(child)

    binding = _binding() | {
        "yaml_sha256": canonical_yaml_sha256(YAML),
        "dispatch_id": "dispatch_0123456789abcdef0123456789abcdef",
    }
    body = routes.RunBody(
        yaml_content=YAML,
        date_from="2026-01-01",
        date_to="2026-01-10",
        capital=1000.0,
        leverage=2,
        slippage_pct=0.01,
        fees_pct=0.055,
        maker_fees_pct=0.02,
        planner_mode="strict",
        expected_binding=binding,
    )
    with (
        patch.object(routes, "_validate_yaml_content_static", return_value={
            "valid": True, "errors": [], "warnings": [], "strategy_name": "alpha"
        }),
        patch.object(routes, "_check_data_available", return_value=["2026-01-01"]),
        patch.object(routes, "_RESULTS_DIR", tmp_path / "results"),
        patch.object(routes, "_LOGS_DIR", tmp_path / "logs"),
        patch.object(routes.subprocess, "Popen", side_effect=popen),
        patch.dict(routes._RUNS, {}, clear=True),
    ):
        launched = asyncio.run(routes.run_backtest(body, Response()))
        deadline = time.monotonic() + 3
        while routes._RUNS[launched["run_id"]].status == "running" and time.monotonic() < deadline:
            time.sleep(0.01)
        assert routes._RUNS[launched["run_id"]].status == "done"

    run_dir = Path(launched["fresh_artifact_dir"])
    stored = json.loads((run_dir / "request.json").read_text())["expected_binding"]
    assert verify_fresh_artifacts(run_dir, stored)["accepted"] is True


def test_nonterminal_completion_requires_replay_instead_of_rejecting_candidate(tmp_path):
    binding = _binding() | {
        "purpose": "BOUNDED_EXECUTABILITY_FIDELITY",
        "selector": "screening-signal-trailing-7d/v1",
        "generation_id": "freshgen_orphaned",
    }
    run_dir = prepare_fresh_artifacts(
        result_root=tmp_path,
        nautilus_run_id="naut_orphaned",
        expected_binding=binding,
        yaml_content=YAML,
        argv=["python", "run_backtest_nautilus.py"],
        process_identity={"pid": 55, "started_at_ns": 66},
    )
    bind_fresh_process_identity(run_dir, pid=55, started_at_ns=66)
    finalize_fresh_artifacts(
        run_dir,
        status="running",
        metrics={"result_class": "ERROR", "artifact_error": "metrics unavailable"},
        fidelity_gate={"status": "passed", "sha256": binding["fidelity_gate_sha256"]},
        process_identity={"pid": 55, "started_at_ns": 66},
    )
    stored = json.loads((run_dir / "request.json").read_text())["expected_binding"]

    with pytest.raises(FreshReplayInterrupted, match="did not reach terminal completion"):
        verify_fresh_artifacts(run_dir, stored)


def test_expired_fidelity_authority_requires_new_generation_not_candidate_rejection(tmp_path):
    binding = _binding() | {
        "purpose": "BOUNDED_EXECUTABILITY_FIDELITY",
        "selector": "screening-signal-trailing-7d/v1",
        "generation_id": "freshgen_stale",
    }
    binding["date_to"] = "2026-01-02"
    run_dir = prepare_fresh_artifacts(
        result_root=tmp_path, nautilus_run_id="naut_stale", expected_binding=binding,
        yaml_content=YAML, argv=["python", "run_backtest_nautilus.py"],
        process_identity={"pid": 31, "started_at_ns": 32},
    )
    stored = json.loads((run_dir / "request.json").read_text())["expected_binding"]
    append_fresh_daily_checkpoint(
        run_dir, generation_id="freshgen_stale", day_index=0,
        interval_from="2026-01-01", interval_to="2026-01-02",
        progress={"completed_day_count": 1, "observed_trade_count": 1},
    )
    bind_fresh_process_identity(run_dir, pid=31, started_at_ns=32)
    finalize_fresh_artifacts(
        run_dir, status="done",
        metrics={
            "result_class": "EXPERIMENTAL", "execution_mode": "nautilus_trade_fill",
            "total_trades": 1,
            "gate_status": "untested", "gate_metadata": {"untested_gates": ["determinism"]},
        },
        fidelity_gate={"sha256": "f" * 64, "status": "passed"},
        process_identity={"pid": 31, "started_at_ns": 32},
    )

    with pytest.raises(FreshFidelityAuthorityUnavailable, match="fresh fidelity authority stale or untested; refresh gates and start a new milestone"):
        verify_fresh_artifacts(run_dir, stored)
