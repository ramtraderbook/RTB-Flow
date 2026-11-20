import json
import sqlite3

import pytest

from backend_nautilus.approval.store import ApprovalStore
from backend_nautilus.approval.terminal_gate_verifier import (
    StageAuthorityInputs,
    TerminalGateVerifier,
)
from backend_nautilus.campaign import authoring
from backend_nautilus.campaign.gates.analysis_gates import (
    LatencyGate,
    ScenariosGate,
    SensitivityGate,
    SensitivityThresholds,
)
from backend_nautilus.campaign.gates.backtest_gates import (
    CribadoGate,
    OosGate,
    ReplayGate,
)
from backend_nautilus.campaign.gates.base import GateContext
from backend_nautilus.campaign.store import CampaignStore


_YAML_SHA = "a" * 64
_NOW_MS = 1767225600000


def _authority(tmp_path):
    db_path = tmp_path / "approval.db"
    approval = ApprovalStore(db_path)
    operation = approval.start("key", "candidate-1", _YAML_SHA)
    store = CampaignStore(str(db_path)); store.ensure_schema()
    brief = authoring.StrategyBrief(
        symbol="BTCUSDT", timeframe="5m", directions="both", logic="test",
        reference_capital=5000.0, sizing={},
        execution={"leverage": 2, "taker_fee": 0.00055, "maker_fee": 0.0002,
                   "slippage_pct": 0.01, "evaluation_moment": "closed_bar"},
        is_from="2025-12-01", is_to="2026-01-31",
        oos_from="2026-02-01", oos_to="2026-02-28", parameters={},
    )
    authoring.create_campaign(store, brief, campaign_id="campaign-1",
                              candidate_id="candidate-1", ts_ms=1)
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE campaign_candidates SET yaml_sha256=? WHERE candidate_id='candidate-1'", (_YAML_SHA,))
    ctx = GateContext("campaign-1", "candidate-1", "alpha", None, _NOW_MS, _YAML_SHA)
    return db_path, operation.operation_id, store, ctx


def _decorate(result):
    scopes = {
        "cribado": ("cached_screening", "run_backtest_nautilus.py", "nautilus_native"),
        "replay": ("bounded_executability_fidelity", "fresh-native-import/v1", "none"),
        "wfo": ("bounded_stability_smoke", "run_wfo_nautilus.py", "none"),
        "sensitivity": ("bounded_trade_robustness", "run_robustness.py", "none"),
        "scenarios": ("bounded_execution_stress", "run_scenarios_nautilus.py", "none"),
        "latency": ("bounded_latency_stress", "latency_stress_sweep.py", "none"),
        "oos": ("bounded_one_look_demo", "run_backtest_nautilus.py", "none"),
    }
    scope, producer, cache = scopes[result.gate_id]
    from dataclasses import replace

    return replace(result, details=dict(result.details) | {
        "evidence_profile": "bounded_demo",
        "full_is_performance_claim": False,
        "plan_sha256": "plan",
        "source_stage_run_id": None,
        "evidence_scope": scope,
        "producer_id": producer,
        "cache_mode": cache,
    })


def _real_gate_failure(tmp_path, gate_id, store, ctx):
    if gate_id in {"cribado", "replay", "oos"}:
        root = tmp_path / gate_id; root.mkdir()
        window = (
            ("2026-02-01", "2026-02-28")
            if gate_id == "oos" else ("2025-12-01", "2026-01-31")
        )
        payload = {
            "strategy_yaml_sha256": _YAML_SHA, "strategy": "alpha",
            "date_from": window[0], "date_to": window[1],
            "result_class": "SCREENING", "execution_mode": "nautilus_trade_fill",
            "total_trades": 0,
            "validation_status": "WARNING" if gate_id in {"replay", "oos"} else "OK",
        }
        artifact = root / "metrics.json"; artifact.write_text(json.dumps(payload))
        if gate_id == "cribado":
            result = CribadoGate(store).evaluate(ctx, results_dir=str(root))
            inputs = StageAuthorityInputs("alpha", cribado_results_dir=str(root))
        elif gate_id == "replay":
            result = ReplayGate(store).evaluate(ctx, results_dir=str(root))
            inputs = StageAuthorityInputs("alpha", replay_results_dir=str(root))
        else:
            result = OosGate(store).evaluate(
                ctx, results_dir=str(root), expected_oos_from=window[0],
                expected_oos_to=window[1]
            )
            inputs = StageAuthorityInputs(
                "alpha", oos_results_dir=str(root), expected_oos_from=window[0],
                expected_oos_to=window[1]
            )
    elif gate_id == "sensitivity":
        artifact = tmp_path / "robustness.json"
        artifact.write_text(json.dumps({
            "run": {"strategy": "alpha", "date_from": "2025-12-01",
                    "date_to": "2026-01-31", "execution_mode": "nautilus_trade_fill",
                    "validation_status": "VALIDATED"},
            "overfit_stats": {"dsr": 0.1}, "strategy_yaml_sha256": _YAML_SHA,
        }))
        result = SensitivityGate(
            store, SensitivityThresholds(dsr_min=0.6)
        ).evaluate(ctx, robustness_json_path=str(artifact))
        inputs = StageAuthorityInputs("alpha", robustness_json_path=str(artifact))
    elif gate_id == "scenarios":
        root = tmp_path / "scenarios"; run = root / "scenarios_alpha_run"; run.mkdir(parents=True)
        artifact = run / "scenarios.json"
        artifact.write_text(json.dumps({
            "promotion_gate": "REJECT",
            "run": {"date_from": "2025-12-01", "date_to": "2026-01-31"},
            "meta": {"strategy": "alpha", "strategy_yaml_sha256": _YAML_SHA,
                     "generated_at": "2026-01-01T00:00:00Z"},
        }))
        result = ScenariosGate(store, accept_caution=False).evaluate(
            ctx, results_root=str(root)
        )
        inputs = StageAuthorityInputs("alpha", scenarios_results_root=str(root))
    else:
        root = tmp_path / "latency"; run = root / "alpha_run"; run.mkdir(parents=True)
        artifact = run / "summary.json"
        artifact.write_text(json.dumps({
            "verdict": {"passes_latency_gate": False},
            "meta": {"strategy": "alpha", "strategy_yaml_sha256": _YAML_SHA,
                     "generated_at": "2026-01-01T00:00:00Z"},
        }))
        result = LatencyGate().evaluate(ctx, results_root=str(root))
        inputs = StageAuthorityInputs("alpha", latency_results_root=str(root))
    assert result.verdict.value == "FAIL"
    return _decorate(result), inputs, artifact


@pytest.mark.parametrize(
    "gate_id", ["cribado", "replay", "sensitivity", "scenarios", "latency", "oos"]
)
def test_real_shape_failure_is_verified_and_mutation_is_rejected(tmp_path, gate_id):
    db_path, operation_id, store, ctx = _authority(tmp_path)
    result, inputs, artifact = _real_gate_failure(tmp_path, gate_id, store, ctx)
    source, owner = ApprovalStore(db_path).claim_stage_run(
        operation_id, result.candidate_id, gate_id, "plan", "input",
        result.details["producer_id"], result.artifact_path or str(artifact), now_ms=1, lease_ms=100,
    )
    assert owner
    ApprovalStore(db_path).complete_stage_run(source.stage_run_id, result.artifact_sha256, now_ms=2)
    from dataclasses import replace
    result = replace(result, details=dict(result.details) | {
        "source_stage_run_id": source.stage_run_id, "input_sha256": "input",
    })
    verifier = TerminalGateVerifier(db_path)

    decision = verifier.verify(operation_id, result, authority_inputs=inputs)

    assert decision is not None
    assert decision.verdict == "PRODUCT_REJECTED"
    assert decision.rejecting_gate_id == gate_id

    artifact.write_text("{}")
    assert verifier.verify(operation_id, result, authority_inputs=inputs) is None


@pytest.mark.parametrize(
    "gate_id", ["cribado", "replay", "wfo", "sensitivity", "scenarios", "latency", "oos"]
)
def test_trivial_artifact_never_authorizes_terminal(tmp_path, gate_id):
    db_path, operation_id, _store, _ctx = _authority(tmp_path)
    artifact = tmp_path / "trivial.json"; artifact.write_text("{}")
    from backend_nautilus.campaign.contracts import GateResult, Verdict

    result = _decorate(GateResult(
        gate_id, "campaign-1", "candidate-1", Verdict.FAIL,
        str(artifact), "0" * 64, {}, _NOW_MS,
    ))
    assert TerminalGateVerifier(db_path).verify(
        operation_id, result, authority_inputs=StageAuthorityInputs("alpha")
    ) is None


def test_source_stage_run_resolves_exact_complete_bound_row(tmp_path):
    from backend_nautilus.approval.terminal_gate_verifier import StageAuthorityVerifier

    db_path = tmp_path / "approval.db"
    store = ApprovalStore(db_path)
    operation = store.start("key", "candidate-1", _YAML_SHA)
    claim, _ = store.claim_stage_run(
        operation.operation_id, "candidate-1", "cribado", "plan-a", "input-a",
        "run_backtest_nautilus.py", "artifact.json", now_ms=1, lease_ms=100,
    )
    store.complete_stage_run(claim.stage_run_id, "artifact-sha", now_ms=2)

    verifier = StageAuthorityVerifier(db_path)
    assert verifier.verify_source_stage_run(
        operation_id=operation.operation_id,
        candidate_id="candidate-1",
        stage="cribado",
        plan_sha256="plan-a",
        input_sha256="input-a",
        producer_id="run_backtest_nautilus.py",
        artifact_path="artifact.json",
        artifact_sha256="artifact-sha",
        source_stage_run_id=claim.stage_run_id,
    )
    assert not verifier.verify_source_stage_run(
        operation_id=operation.operation_id,
        candidate_id="candidate-1",
        stage="cribado",
        plan_sha256="plan-a",
        input_sha256="input-a",
        producer_id="run_backtest_nautilus.py",
        artifact_path="artifact.json",
        artifact_sha256="wrong",
        source_stage_run_id=claim.stage_run_id,
    )
