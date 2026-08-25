"""Gate-specific terminal verification from durable authority and real artifacts."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.gates.analysis_gates import (
    LatencyGate,
    ScenariosGate,
    SensitivityGate,
    SensitivityThresholds,
    WfoGate,
)
from backend_nautilus.campaign.gates.backtest_gates import (
    BoundedReplayWitnessGate,
    CribadoGate,
    OosGate,
    ReplayGate,
)
from backend_nautilus.campaign.gates.base import GateContext
from backend_nautilus.campaign.gates.paper_approval_gate import ApprovedForPaperGate
from backend_nautilus.campaign.errors import CampaignError
from backend_nautilus.campaign.store import CampaignStore

from .contracts import sha256_json
from .evidence_classifier import EvidenceClass
from .terminal_history import TerminalHistoryReconciler
from .terminal_verdict import TerminalVerdict


_STAGE_AUTHORITY = {
    "cribado": ("cached_screening", "run_backtest_nautilus.py", "nautilus_native"),
    "replay": ("bounded_executability_fidelity", "fresh-native-import/v1", "none"),
    "wfo": ("bounded_stability_smoke", "run_wfo_nautilus.py", "none"),
    "sensitivity": ("bounded_trade_robustness", "run_robustness.py", "none"),
    "scenarios": ("bounded_execution_stress", "run_scenarios_nautilus.py", "none"),
    "latency": ("bounded_latency_stress", "latency_stress_sweep.py", "none"),
    "oos": ("bounded_one_look_demo", "run_backtest_nautilus.py", "none"),
    "approved_for_paper": (
        "bounded_demo_readiness", "profiled-approval-gate/v1", "none"
    ),
}


@dataclass(frozen=True)
class StageAuthorityInputs:
    strategy_name: str
    cribado_results_dir: str | None = None
    replay_results_dir: str | None = None
    bounded_fresh_artifact_dir: str | None = None
    bounded_fresh_receipt: dict[str, Any] | None = None
    wfo_json_path: str | None = None
    robustness_json_path: str | None = None
    scenarios_results_root: str | None = None
    latency_results_root: str | None = None
    oos_results_dir: str | None = None
    expected_oos_from: str | None = None
    expected_oos_to: str | None = None
    min_trades: int | None = None
    accept_wfo_warning: bool = False
    accept_scenarios_caution: bool = False


class StageAuthorityVerifier:
    """Re-run the declared production gate from its real artifact boundary."""

    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)

    def verify(
        self,
        operation_id: str,
        result: GateResult,
        inputs: StageAuthorityInputs,
    ) -> GateResult | None:
        details = result.to_plain_dict()
        if any(details.get(key) for key in ("injected", "fixture", "mock", "dry_run")):
            return None
        durable = self._durable_candidate(operation_id, result)
        if durable is None:
            return None
        store = CampaignStore(self.db_path)
        try:
            ctx = GateContext(
                result.campaign_id,
                result.candidate_id,
                inputs.strategy_name,
                inputs.scenarios_results_root,
                result.produced_at_ms,
                durable["yaml_sha256"],
            )
            observed = self._observe(store, ctx, result.gate_id, inputs)
        except (CampaignError, OSError, ValueError, TypeError, KeyError):
            return None
        finally:
            store.close()
        if observed is None or not self._matches_observation(operation_id, result, observed):
            return None
        if result.gate_id == "wfo" and TerminalHistoryReconciler(
            self.db_path
        ).verify_unpersisted_wfo(operation_id, result) is None:
            return None
        return observed

    def verify_source_stage_run(
        self, *, operation_id: str, candidate_id: str, stage: str, plan_sha256: str,
        input_sha256: str, producer_id: str, artifact_path: str,
        artifact_sha256: str | None, source_stage_run_id: str | None,
    ) -> bool:
        """Accept only the exact COMPLETE durable producer row named by evidence."""
        if not source_stage_run_id or not artifact_sha256:
            return False
        with sqlite3.connect(self.db_path) as db:
            row = db.execute(
                """SELECT 1 FROM strategy_approval_stage_runs WHERE stage_run_id=?
                   AND operation_id=? AND candidate_id=? AND stage=? AND plan_sha256=?
                   AND input_sha256=? AND producer_id=? AND artifact_path=?
                   AND artifact_sha256=? AND status='COMPLETE'""",
                (source_stage_run_id, operation_id, candidate_id, stage, plan_sha256,
                 input_sha256, producer_id, artifact_path, artifact_sha256),
            ).fetchone()
        return row is not None

    def _observe(
        self,
        store: CampaignStore,
        ctx: GateContext,
        gate_id: str,
        inputs: StageAuthorityInputs,
    ) -> GateResult | None:
        if gate_id == "cribado" and inputs.cribado_results_dir:
            return CribadoGate(store).evaluate(
                ctx, results_dir=inputs.cribado_results_dir
            )
        if gate_id == "replay":
            if inputs.bounded_fresh_artifact_dir and inputs.bounded_fresh_receipt:
                return BoundedReplayWitnessGate().evaluate(
                    ctx,
                    artifact_dir=inputs.bounded_fresh_artifact_dir,
                    expected_receipt=inputs.bounded_fresh_receipt,
                )
            if inputs.replay_results_dir:
                return ReplayGate(store).evaluate(
                    ctx,
                    results_dir=inputs.replay_results_dir,
                    min_trades=inputs.min_trades,
                )
        if gate_id == "wfo" and inputs.wfo_json_path:
            return WfoGate(store, accept_warning=inputs.accept_wfo_warning).evaluate(
                ctx, wfo_json_path=inputs.wfo_json_path
            )
        if gate_id == "sensitivity" and inputs.robustness_json_path:
            return SensitivityGate(
                store, thresholds=SensitivityThresholds(dsr_min=0.6)
            ).evaluate(ctx, robustness_json_path=inputs.robustness_json_path)
        if gate_id == "scenarios" and inputs.scenarios_results_root:
            return ScenariosGate(
                store, accept_caution=inputs.accept_scenarios_caution
            ).evaluate(ctx, results_root=inputs.scenarios_results_root)
        if gate_id == "latency" and inputs.latency_results_root:
            return LatencyGate().evaluate(ctx, results_root=inputs.latency_results_root)
        if (
            gate_id == "oos"
            and inputs.oos_results_dir
            and inputs.expected_oos_from
            and inputs.expected_oos_to
        ):
            return OosGate(store).evaluate(
                ctx,
                results_dir=inputs.oos_results_dir,
                expected_oos_from=inputs.expected_oos_from,
                expected_oos_to=inputs.expected_oos_to,
            )
        if (
            gate_id == "approved_for_paper"
            and inputs.scenarios_results_root
            and inputs.latency_results_root
        ):
            return ApprovedForPaperGate(
                scenarios_gate=ScenariosGate(
                    store, accept_caution=inputs.accept_scenarios_caution
                ),
                latency_gate=LatencyGate(),
            ).evaluate(
                ctx,
                scenarios_results_root=inputs.scenarios_results_root,
                latency_results_root=inputs.latency_results_root,
            )
        return None

    def _matches_observation(self, operation_id: str, result: GateResult, observed: GateResult) -> bool:
        details = result.to_plain_dict()
        scope, producer, cache_mode = _STAGE_AUTHORITY[result.gate_id]
        if (
            details.get("evidence_profile") != "bounded_demo"
            or details.get("evidence_scope") != scope
            or details.get("producer_id") != producer
            or details.get("cache_mode") != cache_mode
            or details.get("full_is_performance_claim") is not False
        ):
            return False
        expected_details = observed.to_plain_dict()
        expected_details.update(
            {
                "evidence_profile": "bounded_demo",
                "full_is_performance_claim": False,
                "plan_sha256": details.get("plan_sha256"),
                "input_sha256": details.get("input_sha256"),
                "source_stage_run_id": details.get("source_stage_run_id"),
                "evidence_scope": scope,
                "producer_id": producer,
                "cache_mode": cache_mode,
            }
        )
        source_stage_run_id = details.get("source_stage_run_id")
        input_sha256 = details.get("input_sha256")
        if not self.verify_source_stage_run(
            operation_id=operation_id,
            candidate_id=result.candidate_id, stage=result.gate_id,
            plan_sha256=details.get("plan_sha256", ""),
            input_sha256=input_sha256 or "", producer_id=producer,
            artifact_path=result.artifact_path or "", artifact_sha256=result.artifact_sha256,
            source_stage_run_id=source_stage_run_id,
        ):
            return False
        return (
            result.gate_id == observed.gate_id
            and result.campaign_id == observed.campaign_id
            and result.candidate_id == observed.candidate_id
            and result.verdict is observed.verdict
            and result.artifact_path == observed.artifact_path
            and result.artifact_sha256 == observed.artifact_sha256
            and result.produced_at_ms == observed.produced_at_ms
            and details == expected_details
        )

    def _durable_candidate(self, operation_id: str, result: GateResult):
        with sqlite3.connect(self.db_path) as db:
            db.row_factory = sqlite3.Row
            return db.execute(
                """SELECT c.yaml_sha256,ca.brief_json,ca.is_from,ca.is_to,
                          ca.oos_from,ca.oos_to
                   FROM campaign_candidates c
                   JOIN campaigns ca ON ca.campaign_id=c.campaign_id
                   JOIN strategy_approval_operations o ON o.operation_id=?
                   WHERE c.candidate_id=? AND c.campaign_id=?
                     AND c.candidate_id=o.validated_candidate_id""",
                (operation_id, result.candidate_id, result.campaign_id),
            ).fetchone()


class TerminalGateVerifier:
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)

    def verify(
        self,
        operation_id: str,
        result: GateResult,
        *,
        authority_inputs: StageAuthorityInputs,
    ) -> TerminalVerdict | None:
        terminal_outcome = result.verdict is Verdict.FAIL or (
            result.gate_id == "approved_for_paper" and result.verdict is Verdict.PASS
        )
        if not terminal_outcome or result.gate_id not in _STAGE_AUTHORITY:
            return None
        observed = StageAuthorityVerifier(self.db_path).verify(
            operation_id, result, authority_inputs
        )
        if observed is None:
            return None
        with sqlite3.connect(self.db_path) as db:
            db.row_factory = sqlite3.Row
            row = db.execute(
                """SELECT c.yaml_sha256,ca.brief_json,ca.is_from,ca.is_to,
                          ca.oos_from,ca.oos_to
                   FROM campaign_candidates c JOIN campaigns ca
                     ON ca.campaign_id=c.campaign_id
                   WHERE c.candidate_id=? AND c.campaign_id=?""",
                (result.candidate_id, result.campaign_id),
            ).fetchone()
        if row is None or not row["yaml_sha256"]:
            return None
        try:
            brief = json.loads(row["brief_json"])
        except (TypeError, ValueError):
            return None
        details = result.to_plain_dict()
        windows = {
            "is_from": row["is_from"], "is_to": row["is_to"],
            "oos_from": row["oos_from"], "oos_to": row["oos_to"],
        }
        economics = {
            key: brief.get(key) for key in ("reference_capital", "execution", "sizing")
        }
        evidence_sha256 = result.artifact_sha256 or sha256_json(
            {
                "gate_id": result.gate_id,
                "campaign_id": result.campaign_id,
                "candidate_id": result.candidate_id,
                "verdict": result.verdict.value,
                "verified_details": observed.to_plain_dict(),
            }
        )
        approved = result.gate_id == "approved_for_paper"
        scope, producer, cache_mode = _STAGE_AUTHORITY[result.gate_id]
        return TerminalVerdict(
            operation_id, result.candidate_id,
            "APPROVED_FOR_PAPER" if approved else "PRODUCT_REJECTED",
            None if approved else result.gate_id, None, evidence_sha256,
            row["yaml_sha256"], sha256_json(brief), sha256_json(windows),
            sha256_json(economics), "bounded_demo", scope, producer, cache_mode,
            False, EvidenceClass.PRODUCTIVE, result.produced_at_ms,
        )
