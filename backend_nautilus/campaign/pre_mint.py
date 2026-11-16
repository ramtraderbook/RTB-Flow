"""One-step dispatch of existing pre-mint transitions and gates.

The caller owns candidate creation, artifact verification and all approvals.
Unsupported states return None without touching the store or gates.
"""

from pathlib import Path
from typing import Any

from backend_nautilus.campaign import machine
from backend_nautilus.campaign.gates.base import GateContext
from backend_nautilus.campaign.states import CampaignState
from backend_nautilus.campaign.store import CampaignStore


def advance_pre_mint_step(
    store: CampaignStore, *, state: CampaignState, campaign_id: str,
    candidate_id: str, yaml_dict: Any, staged_yaml: Path, now_ms: int,
    smoke_results_dir: str, acceptance_examples: Any, static_gate: Any,
    smoke_gate: Any, semantic_gate: Any, actor: str,
) -> dict[str, Any] | None:
    """Dispatch exactly one supported step; return its public result or None."""
    if state == CampaignState.IDEA:
        machine.transition(
            store, campaign_id=campaign_id, candidate_id=candidate_id,
            from_state=state, to_state=CampaignState.GENERATED, ts_ms=now_ms,
            actor=actor,
        )
        return {"status": "ADVANCED", "state": CampaignState.GENERATED.value,
                "downstream_calls": 0}
    if state == CampaignState.GENERATED:
        result = static_gate.evaluate(
            campaign_id=campaign_id, candidate_id=candidate_id,
            yaml_dict=yaml_dict, produced_at_ms=now_ms,
        )
    elif state == CampaignState.STATIC_VALIDATED:
        result = smoke_gate.evaluate(
            GateContext(campaign_id, candidate_id, staged_yaml.stem,
                        str(staged_yaml.parent), now_ms),
            results_dir=smoke_results_dir,
        )
    elif state == CampaignState.SMOKE_PASSED:
        result = semantic_gate.evaluate(
            campaign_id=campaign_id, candidate_id=candidate_id,
            examples=acceptance_examples, produced_at_ms=now_ms,
        )
    else:
        return None
    machine.apply_gate_result(store, result, ts_ms=now_ms)
    state = CampaignState(store.get_candidate(candidate_id)["state"])
    if state == CampaignState.CANDIDATE_REJECTED:
        status = "PRODUCT_REJECTED"
    elif state.value in {"GENERATED", "STATIC_VALIDATED", "SMOKE_PASSED"}:
        status = "BLOCKED" if result.verdict.value in {"ENGINE_ERROR", "INCONCLUSIVE"} else "ADVANCED"
    else:
        status = "ADVANCED"
    return {"status": status, "state": state.value, "downstream_calls": 0}
