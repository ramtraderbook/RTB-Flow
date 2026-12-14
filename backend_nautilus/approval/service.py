from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
import sqlite3
from typing import Any

from .bridge import project_parameters, stage_validated_yaml, validate_staging_input, verify_staged_yaml
from .contracts import StaleDecision, sha256_json
from .store import ApprovalStore
from .terminal_verdict import TerminalVerdictStore
from backend_nautilus.campaign.states import CampaignState

_ADMISSIBLE_STATES = frozenset({
    CampaignState.MINTED, CampaignState.CRIBADO_PASSED, CampaignState.REPLAY_PASSED,
    CampaignState.WFO_PASSED, CampaignState.TRUE_WFO_PASSED, CampaignState.SENSITIVITY_PASSED, CampaignState.MONTE_CARLO_PASSED,
    CampaignState.SCENARIOS_PASSED,
    CampaignState.LATENCY_PASSED, CampaignState.OOS_PASSED, CampaignState.APPROVED_FOR_PAPER,
    CampaignState.PAPER_PASSED, CampaignState.TESTNET_PASSED,
})


class CandidateAdmissionError(ValueError):
    """The candidate is not bound to the supplied campaign YAML."""


def validate_candidate_admission(db_path: str | Path, candidate_id: str, yaml_sha256: str) -> None:
    from backend_nautilus.campaign.store import CampaignStore
    try:
        # A read-only WAL connection can leave newly created sidecars behind on
        # close. An existing-only writable handle cleans them on its last close;
        # admission itself still performs only a SELECT.
        with CampaignStore(str(db_path), create=False) as campaign:
            candidate = campaign.get_candidate(candidate_id)
    except sqlite3.OperationalError as exc:
        if 'no such table: campaign_candidates' not in str(exc):
            raise
        candidate = None
    if candidate is None or candidate['yaml_sha256'] != yaml_sha256:
        raise CandidateAdmissionError('campaign candidate missing or YAML hash mismatch')
    if candidate['state'] not in _ADMISSIBLE_STATES:
        raise CandidateAdmissionError('campaign candidate state is not admissible')


class ApprovalService:
    """Restart-safe application service; each call performs at most one transition."""

    def __init__(self, store: ApprovalStore, results_root: str | Path):
        self.store = store
        self.results_root = Path(results_root)

    def start(self, idempotency_key: str, candidate_id: str, name: str, yaml_bytes: bytes, yaml_sha256: str) -> dict[str, Any]:
        validate_staging_input(self.results_root, name, yaml_bytes, yaml_sha256)
        validate_candidate_admission(self.store.path, candidate_id, yaml_sha256)
        operation = self.store.start(idempotency_key, candidate_id, yaml_sha256)
        staged = stage_validated_yaml(self.results_root, name, yaml_bytes, yaml_sha256)
        verify_staged_yaml(staged, yaml_sha256)
        parameters = project_parameters(yaml_bytes)
        subject = sha256_json(parameters)
        self.store.record_receipt(operation.operation_id, "validated_bridge", yaml_sha256, {"candidate_id": candidate_id, "staged_path": str(staged)})
        checkpoint = self.store.await_owner(operation.operation_id, "PARAMETERS", subject, {"parameters": parameters, "staged_path": str(staged)})
        return self._response(self.store.get(operation.operation_id), checkpoint)

    def approve(self, operation_id: str, checkpoint_id: str, subject_sha256: str) -> dict[str, Any]:
        try:
            checkpoint = self.store.approve(operation_id, checkpoint_id, subject_sha256)
        except StaleDecision as exc:
            return {"operation_id": operation_id, "status": "REFUSED", "reason": str(exc), "evidence_class": "productive"}
        return self._response(self.store.get(operation_id), checkpoint)

    def status(self, operation_id: str) -> dict[str, Any]:
        receipt = TerminalVerdictStore(self.store.path).get(operation_id)
        if receipt is not None:
            return receipt
        operation = self.store.get(operation_id)
        if operation.status == 'AWAITING_OWNER':
            pending = self.store.pending_checkpoints(operation_id)
            if len(pending) > 1:
                return self._response(operation) | {
                    'status': 'AMBIGUOUS_PENDING', 'next_action': 'resolve_ambiguity',
                    'pending_checkpoints': [{'checkpoint_id': cp.checkpoint_id, 'kind': cp.kind} for cp in pending],
                }
            if len(pending) == 1:
                return self._response(operation, pending[0])
        return self._response(operation)

    def resume(self, operation_id: str, execute_step=None) -> dict[str, Any]:
        value = self.status(operation_id)
        if 'verdict' in value or value.get('status') in {'COMPLETE', 'FAILED'}:
            return value
        if value.get('status') == 'AMBIGUOUS_PENDING':
            return value
        if value.get('status') == 'AWAITING_OWNER' and 'checkpoint' in value:
            return value | {'next_action': 'approve'}
        if value.get('status') == 'READY' and execute_step is not None:
            operation = self.store.get(operation_id)
            with self.store._connect() as db:
                decisions = db.execute("SELECT subject_sha256 FROM strategy_approval_decisions WHERE operation_id=? AND kind='PARAMETERS' AND status='ACCEPTED'", (operation_id,)).fetchall()
                link = db.execute("SELECT l.campaign_id,l.config_id,c.version_id,v.yaml_bytes FROM campaign_strategy_links l JOIN campaign_strategy_configs c ON c.config_id=l.config_id JOIN campaign_strategy_versions v ON v.version_id=c.version_id WHERE l.candidate_id=?", (operation.validated_candidate_id,)).fetchone()
            if (len(decisions) != 1 or link is None or link['version_id'] != operation.yaml_sha256
                    or decisions[0]['subject_sha256'] != sha256_json(project_parameters(link['yaml_bytes']))):
                raise CandidateAdmissionError('accepted parameters or campaign binding unavailable')
            return execute_step(link['config_id'], link['campaign_id'], operation.validated_candidate_id)
        return value | {
            'status': 'BLOCKED',
            'reason': 'campaign stage plan, producer, input binding and artifact path are not supplied by this CLI',
            'next_action': 'supply runtime stage inputs through the campaign execution interface',
        }

    @staticmethod
    def _response(operation, checkpoint=None) -> dict[str, Any]:
        value = operation.as_dict() | {"evidence_class": "productive", "downstream_calls": 0}
        if checkpoint is not None:
            value["checkpoint"] = asdict(checkpoint)
        return value
