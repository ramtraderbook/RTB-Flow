"""Candidate-scoped pre-mint composition for governed revised rounds.

The root approval operation keeps its original validated binding immutable.  A
revised candidate owns a separate Campaign lineage and an exact PARAMETERS
decision vector before minting.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml

from backend_nautilus.approval.contracts import canonical_json, sha256_json
from backend_nautilus.approval.bridge import project_parameters, read_verified_staged_yaml
from backend_nautilus.campaign import authoring, machine
from backend_nautilus.campaign.gates.base import GateContext
from backend_nautilus.campaign.states import CampaignState


def candidate_parameter_vector(
    *, parameters: dict[str, Any], yaml_sha256: str, semantic_sha256: str,
    economics_sha256: str, windows_sha256: str,
) -> str:
    """Return the component-exact owner decision subject for one candidate."""
    return sha256_json({
        "parameters": parameters,
        "yaml_sha256": yaml_sha256,
        "semantic_sha256": semantic_sha256,
        "economics_sha256": economics_sha256,
        "windows_sha256": windows_sha256,
    })


@dataclass(frozen=True)
class RevisedCampaignContext:
    operation_id: str
    campaign_id: str
    candidate_id: str
    staged_yaml: Path
    yaml_sha256: str
    semantic_sha256: str
    economics_sha256: str
    windows_sha256: str
    brief: Any
    smoke_results_dir: str
    acceptance_examples: Any


class RevisedCampaignCoordinator:
    """Advance one child Campaign state without rewriting the root operation."""

    def __init__(self, approval_store, campaign_store) -> None:
        self.approval_store = approval_store
        self.campaign_store = campaign_store

    def advance_pre_mint(
        self, ctx: RevisedCampaignContext, *, now_ms: int,
        static_gate, smoke_gate, semantic_gate,
    ) -> dict[str, Any]:
        yaml_bytes = read_verified_staged_yaml(ctx.staged_yaml, ctx.yaml_sha256)
        parameters = dict(project_parameters(yaml_bytes))
        yaml_dict = yaml.safe_load(yaml_bytes)
        row = self.campaign_store.get_candidate(ctx.candidate_id)

        if row is None:
            if self.campaign_store.get_campaign(ctx.campaign_id) is not None:
                raise RuntimeError("revised campaign exists without its exact candidate")
            authoring.create_campaign(
                self.campaign_store, ctx.brief,
                campaign_id=ctx.campaign_id, candidate_id=ctx.candidate_id,
                ts_ms=now_ms,
            )
            return self._advanced(CampaignState.IDEA)

        state = CampaignState(row["state"])
        if state == CampaignState.IDEA:
            machine.transition(
                self.campaign_store, campaign_id=ctx.campaign_id,
                candidate_id=ctx.candidate_id, from_state=state,
                to_state=CampaignState.GENERATED, ts_ms=now_ms,
                actor="codex-revised-approval",
            )
            return self._advanced(CampaignState.GENERATED)

        if state == CampaignState.GENERATED:
            result = static_gate.evaluate(
                campaign_id=ctx.campaign_id, candidate_id=ctx.candidate_id,
                yaml_dict=yaml_dict, produced_at_ms=now_ms,
            )
            machine.apply_gate_result(self.campaign_store, result, ts_ms=now_ms)
            return self._gate_result(ctx.candidate_id, result.verdict)

        if state == CampaignState.STATIC_VALIDATED:
            result = smoke_gate.evaluate(
                GateContext(
                    ctx.campaign_id, ctx.candidate_id, ctx.staged_yaml.stem,
                    str(ctx.staged_yaml.parent), now_ms,
                ),
                results_dir=ctx.smoke_results_dir,
            )
            machine.apply_gate_result(self.campaign_store, result, ts_ms=now_ms)
            return self._gate_result(ctx.candidate_id, result.verdict)

        if state == CampaignState.SMOKE_PASSED:
            result = semantic_gate.evaluate(
                campaign_id=ctx.campaign_id, candidate_id=ctx.candidate_id,
                examples=ctx.acceptance_examples, produced_at_ms=now_ms,
            )
            machine.apply_gate_result(self.campaign_store, result, ts_ms=now_ms)
            return self._gate_result(ctx.candidate_id, result.verdict)

        if state == CampaignState.SEMANTIC_VERIFIED:
            subject = candidate_parameter_vector(
                parameters=parameters, yaml_sha256=ctx.yaml_sha256,
                semantic_sha256=ctx.semantic_sha256,
                economics_sha256=ctx.economics_sha256,
                windows_sha256=ctx.windows_sha256,
            )
            checkpoint = self.approval_store.await_owner(
                ctx.operation_id, "PARAMETERS", subject,
                {
                    "candidate_id": ctx.candidate_id,
                    "parameters": parameters,
                    "yaml_sha256": ctx.yaml_sha256,
                    "semantic_sha256": ctx.semantic_sha256,
                    "economics_sha256": ctx.economics_sha256,
                    "windows_sha256": ctx.windows_sha256,
                },
            )
            if checkpoint.status != "ACCEPTED":
                return {
                    "status": "AWAITING_OWNER", "state": state.value,
                    "checkpoint": asdict(checkpoint), "downstream_calls": 0,
                }
            self.approval_store.bind_candidate_approval(
                candidate_id=ctx.candidate_id, kind="PARAMETERS",
                decision_checkpoint_id=checkpoint.checkpoint_id,
                governed_hashes_sha256=subject,
            )
            authoring.approve_parameters(
                self.campaign_store, campaign_id=ctx.campaign_id,
                candidate_id=ctx.candidate_id,
                params_json=canonical_json(parameters), ts_ms=now_ms,
            )
            machine.mint(
                self.campaign_store, campaign_id=ctx.campaign_id,
                candidate_id=ctx.candidate_id, from_state=state,
                yaml_bytes=yaml_bytes,
                params_sha256=authoring.compute_params_sha256(canonical_json(parameters)),
                ts_ms=now_ms, actor="codex-revised-approval",
            )
            return self._advanced(CampaignState.MINTED)

        return self._advanced(state)

    def _gate_result(self, candidate_id: str, verdict) -> dict[str, Any]:
        state = CampaignState(self.campaign_store.get_candidate(candidate_id)["state"])
        if state == CampaignState.CANDIDATE_REJECTED:
            status = "PRODUCT_REJECTED"
        elif state.value in {"GENERATED", "STATIC_VALIDATED", "SMOKE_PASSED"}:
            status = "BLOCKED" if verdict.value in {"ENGINE_ERROR", "INCONCLUSIVE"} else "ADVANCED"
        else:
            status = "ADVANCED"
        return {"status": status, "state": state.value, "downstream_calls": 0}

    @staticmethod
    def _advanced(state: CampaignState) -> dict[str, Any]:
        return {"status": "ADVANCED", "state": state.value, "downstream_calls": 0}
