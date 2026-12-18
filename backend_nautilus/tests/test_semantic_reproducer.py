import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend_nautilus.approval.contracts import UnsafeArtifact
from backend_nautilus.approval.semantic_reproducer import (
    NautilusReproductionRunner, read_signal_receipt,
)
from backend_nautilus.tests.test_campaign_semantic_inputs import (
    SHA, YAML, document, load, store,
)


def test_read_signal_receipt_returns_bound_observation_summary(tmp_path):
    path = tmp_path / "signals.json"
    path.write_text(json.dumps({
        "window": {"from": "2026-01-01", "to": "2026-01-02"},
        "entry_signal_observations": {
            "strategy_yaml_sha256": "a" * 64,
            "observations": [{"side": "LONG"}, {"side": "SHORT"}],
            "count": 2,
        },
    }))

    observed = read_signal_receipt(path, "a" * 64, {"from": "2026-01-01", "to": "2026-01-02"})

    assert observed["count"] == 2
    assert observed["sides"] == ["LONG", "SHORT"]


def test_read_signal_receipt_rejects_mismatched_binding(tmp_path):
    path = tmp_path / "signals.json"
    path.write_text(json.dumps({
        "date_from": "2026-01-01", "date_to": "2026-01-02",
        "strategy_yaml_sha256": "b" * 64, "observations": [], "count": 0,
    }))

    with pytest.raises(UnsafeArtifact, match="not bound"):
        read_signal_receipt(path, "a" * 64, {"from": "2026-01-01", "to": "2026-01-02"})


def plan_for(store, *, two=False, identity="authored"):
    payload = document("2024-02-28T00:00:00Z", "2024-03-02T00:00:00Z")
    payload["examples"][0]["example_id"] = identity
    if two:
        payload["examples"].append({**payload["examples"][0], "example_id": "second"})
    return load(store, payload)


def runner_for(tmp_path, calls, *, plan=None, failure=None, yaml_bytes=YAML):
    import hashlib
    staged = tmp_path / "staged.yaml"
    staged.write_bytes(yaml_bytes)
    digest = hashlib.sha256(yaml_bytes).hexdigest()

    def execute(argv, **kwargs):
        calls.append((argv, kwargs))
        output = Path(argv[argv.index("--output") + 1])
        if failure == "exit":
            return SimpleNamespace(returncode=7)
        if failure == "missing" or (failure == "second_missing" and len(calls) == 2):
            return SimpleNamespace(returncode=0)
        output.mkdir(parents=True, exist_ok=True)
        receipt = {
            "date_from": argv[argv.index("--from") + 1],
            "date_to": argv[argv.index("--to") + 1],
            "entry_signal_observations": {
                "strategy_yaml_sha256": digest, "observations": [], "count": 0,
            },
        }
        if failure == "hash":
            receipt["entry_signal_observations"]["strategy_yaml_sha256"] = "0" * 64
        if failure == "window":
            receipt["date_to"] = "2024-03-02"
        (output / "metrics.json").write_text(json.dumps(receipt))
        if failure == "multiple":
            (output / "extra").mkdir()
            (output / "extra/metrics.json").write_text(json.dumps(receipt))
        return SimpleNamespace(returncode=0)

    options = {} if plan is None else {"semantic_inputs": plan}
    return NautilusReproductionRunner(
        project_root=tmp_path, staged_yaml=staged, strategy_name="staged",
        output_root=tmp_path / "outputs", python="fixture-python",
        run_process=execute, **options,
    )


def test_maker_reproducer_requests_cross(tmp_path, store):
    example = plan_for(store).examples_file.examples[0]
    calls = []
    runner_for(tmp_path, calls, yaml_bytes=YAML + b'\nexecution:\n  tp_order: limit_post_only\n')(example)
    assert len(calls) == 1
    argv, _ = calls[0]
    assert argv[argv.index('--limit-fill-rule') + 1] == 'cross'


def test_legacy_runner_keeps_original_argv_callback_and_outcome(tmp_path, store):
    plan = plan_for(store)
    example = plan.examples_file.examples[0]
    calls = []
    result = runner_for(tmp_path, calls)(example)
    assert calls == [([
        "fixture-python", str(tmp_path / "scripts/run_backtest_nautilus.py"),
        "--strategy", "staged", "--strategies-dir", str(tmp_path),
        "--from", example.window_from, "--to", example.window_to,
        "--output", str(tmp_path / "outputs/authored"), "--yes",
    ], {"cwd": tmp_path, "text": True, "capture_output": True, "check": False})]
    assert (result.example_id, result.actual, result.side, result.count) == (
        "authored", "no_signal", None, 0,
    )


def test_day_runner_binds_receipt_and_uses_fresh_safe_output(tmp_path, store):
    plan = plan_for(store, identity="../../escape:CON")
    example = plan.examples_file.examples[0]
    calls = []
    runner = runner_for(tmp_path, calls, plan=plan)
    results = [runner(example), runner(example)]
    outputs = [Path(argv[argv.index("--output") + 1]) for argv, _ in calls]
    assert outputs[0] != outputs[1]
    assert all(path.parent == tmp_path / "outputs" for path in outputs)
    assert set((tmp_path / "outputs").iterdir()) == set(outputs)
    assert not (tmp_path / "escape").exists()
    for (argv, kwargs), output in zip(calls, outputs):
        assert argv == [
            "fixture-python", str(tmp_path / "scripts/run_backtest_nautilus.py"),
            "--strategy", "staged", "--strategies-dir", str(tmp_path),
            "--from", "2024-02-28", "--to", "2024-03-01",
            "--output", str(output), "--yes",
        ]
        assert kwargs == {"cwd": tmp_path, "text": True, "capture_output": True, "check": False}
    assert [(r.example_id, r.actual, r.side, r.count) for r in results] == [
        (example.example_id, "no_signal", None, 0),
        (example.example_id, "no_signal", None, 0),
    ]
    assert example.window_to == "2024-03-02T00:00:00Z"
    assert example.expectation == "no_signal" and example.count_max == 0


@pytest.mark.parametrize("defect", [
    "yaml", "missing", "duplicate", "order", "widened",
    "invalid_calendar", "naive", "zero_year",
])
def test_day_plan_refuses_unbound_or_forged_windows_before_effects(tmp_path, store, defect):
    plan = plan_for(store, two=True)
    examples, windows = plan.examples_file.examples, plan.day_windows
    if defect == "yaml":
        plan = replace(plan, examples_file=replace(plan.examples_file, strategy_yaml_sha256="0" * 64))
    elif defect == "missing":
        plan = replace(plan, day_windows=windows[:1])
    elif defect == "duplicate":
        plan = replace(plan, examples_file=replace(plan.examples_file, examples=(examples[0], examples[0])),
                       day_windows=(windows[0], windows[0]))
    elif defect == "order":
        plan = replace(plan, day_windows=windows[::-1])
    elif defect == "widened":
        plan = replace(plan, day_windows=(replace(windows[0], date_to="2024-03-02"), windows[1]))
    else:
        start = {"invalid_calendar": "2024-02-31T00:00:00Z",
                 "naive": "2024-02-28T00:00:00",
                 "zero_year": "0000-02-28T00:00:00Z"}[defect]
        plan = replace(plan, examples_file=replace(
            plan.examples_file, examples=(replace(examples[0], window_from=start), examples[1]),
        ), day_windows=(replace(windows[0], date_from=start[:10]), windows[1]))
    calls = []
    with pytest.raises(UnsafeArtifact):
        runner_for(tmp_path, calls, plan=plan)
    assert calls == [] and not (tmp_path / "outputs").exists()
    assert (tmp_path / "staged.yaml").read_bytes() == YAML


@pytest.mark.parametrize("defect", ["unknown", "changed", "yaml"])
def test_day_call_rechecks_original_example_and_staged_yaml(tmp_path, store, defect):
    plan = plan_for(store)
    calls = []
    runner = runner_for(tmp_path, calls, plan=plan)
    example = plan.examples_file.examples[0]
    if defect == "unknown":
        example = replace(example, example_id="unknown")
    elif defect == "changed":
        example = replace(example, count_max=1)
    else:
        (tmp_path / "staged.yaml").write_bytes(b"name: changed\n")
    before = (tmp_path / "staged.yaml").read_bytes()
    with pytest.raises(UnsafeArtifact):
        runner(example)
    assert calls == [] and not (tmp_path / "outputs").exists()
    assert (tmp_path / "staged.yaml").read_bytes() == before


@pytest.mark.parametrize("failure,message", [
    ("exit", "fresh semantic reproduction failed: 7"),
    ("missing", "no unique metrics receipt"),
    ("multiple", "no unique metrics receipt"),
    ("hash", "not bound to YAML and window"),
    ("window", "not bound to YAML and window"),
])
def test_day_runner_preserves_existing_execution_receipt_guards(tmp_path, store, failure, message):
    plan = plan_for(store)
    calls = []
    runner = runner_for(tmp_path, calls, plan=plan, failure=failure)
    with pytest.raises(UnsafeArtifact, match=message):
        runner(plan.examples_file.examples[0])
    assert len(calls) == 1


def test_day_runner_never_reuses_a_previous_receipt(tmp_path, store):
    plan = plan_for(store)
    calls = []
    runner = runner_for(tmp_path, calls, plan=plan, failure="second_missing")
    example = plan.examples_file.examples[0]
    runner(example)
    receipt = next((tmp_path / "outputs").rglob("metrics.json"))
    original = receipt.read_bytes()
    with pytest.raises(UnsafeArtifact, match="no unique metrics receipt"):
        runner(example)
    assert len(calls) == 2 and receipt.read_bytes() == original


@pytest.mark.parametrize("start", [
    None,
    "٢٠٢٤-٠٢-٢٨T00:00:00Z",
    "2024-03-03T00:00:00Z",
])
def test_manual_noncanonical_bounds_refuse_before_effects(tmp_path, store, start):
    plan = plan_for(store)
    example = replace(plan.examples_file.examples[0], window_from=start)
    forged = replace(
        plan,
        examples_file=replace(plan.examples_file, examples=(example,)),
    )
    calls = []
    with pytest.raises(UnsafeArtifact) as caught:
        runner_for(tmp_path, calls, plan=forged)
    assert str(caught.value) == (
        "prepared semantic inputs contain invalid day windows"
    )
    assert calls == []
    assert not (tmp_path / "outputs").exists()
    assert (tmp_path / "staged.yaml").read_bytes() == YAML
