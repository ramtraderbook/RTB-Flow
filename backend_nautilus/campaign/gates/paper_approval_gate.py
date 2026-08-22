"""Safe aggregate gate whose successful result authorizes, but never starts, paper."""

from __future__ import annotations

from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.gates.analysis_gates import LatencyGate, ScenariosGate
from backend_nautilus.campaign.gates.base import GateContext

_SEVERITY_ORDER = (Verdict.FAIL, Verdict.ENGINE_ERROR, Verdict.INCONCLUSIVE, Verdict.PASS)


class ApprovedForPaperGate:
    """Re-check scenarios and latency evidence at the approval boundary."""

    gate_id = "approved_for_paper"

    def __init__(self, *, scenarios_gate: ScenariosGate, latency_gate: LatencyGate) -> None:
        self._scenarios_gate = scenarios_gate
        self._latency_gate = latency_gate

    def evaluate(
        self,
        ctx: GateContext,
        *,
        scenarios_results_root: str = "results",
        latency_results_root: str = "results/latency_stress",
    ) -> GateResult:
        scenarios = self._scenarios_gate.evaluate(ctx, results_root=scenarios_results_root)
        latency = self._latency_gate.evaluate(ctx, results_root=latency_results_root)
        verdict = min((scenarios.verdict, latency.verdict), key=_SEVERITY_ORDER.index)
        return GateResult(
            gate_id=self.gate_id,
            campaign_id=ctx.campaign_id,
            candidate_id=ctx.candidate_id,
            verdict=verdict,
            artifact_path=None,
            artifact_sha256=None,
            details={
                "scenarios": {"verdict": scenarios.verdict.value, "artifact_path": scenarios.artifact_path, "details": scenarios.to_plain_dict()},
                "latency": {"verdict": latency.verdict.value, "artifact_path": latency.artifact_path, "details": latency.to_plain_dict()},
            },
            produced_at_ms=ctx.now_ms,
        )
