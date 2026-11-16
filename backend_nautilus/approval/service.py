from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any

from .bridge import project_parameters, stage_validated_yaml, validate_staging_input, verify_staged_yaml
from .contracts import StaleDecision, sha256_json
from .store import ApprovalStore
from .terminal_verdict import TerminalVerdictStore


class ApprovalService:
    """Restart-safe application service; each call performs at most one transition."""

    def __init__(self, store: ApprovalStore, results_root: str | Path):
        self.store = store
        self.results_root = Path(results_root)

    def start(self, idempotency_key: str, candidate_id: str, name: str, yaml_bytes: bytes, yaml_sha256: str) -> dict[str, Any]:
        validate_staging_input(self.results_root, name, yaml_bytes, yaml_sha256)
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
        return self._response(self.store.get(operation_id))

    @staticmethod
    def _response(operation, checkpoint=None) -> dict[str, Any]:
        value = operation.as_dict() | {"evidence_class": "productive", "downstream_calls": 0}
        if checkpoint is not None:
            value["checkpoint"] = asdict(checkpoint)
        return value
