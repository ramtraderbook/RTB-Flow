"""One-action, restart-safe coordinator for the bounded fallback round."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .contracts import BindingConflict, sha256_json
from .store import ApprovalStore


class FallbackCoordinator:
    POLICY_VERSION = "fallback-round/v1"

    def __init__(self, store: ApprovalStore):
        self.store = store

    @staticmethod
    def round_id(operation_id: str, wfo_receipt_sha256: str) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{operation_id}:{wfo_receipt_sha256}"))

    def _verified_wfo(self, operation_id: str) -> dict[str, Any]:
        operation = self.store.get(operation_id)
        if operation.state != "CANDIDATE_REJECTED":
            raise BindingConflict("fallback requires a rejected operation")
        with sqlite3.connect(self.store.path) as db:
            db.row_factory = sqlite3.Row
            gate = db.execute(
                """SELECT * FROM campaign_gate_results
                   WHERE candidate_id=? AND gate_id='wfo' AND verdict='FAIL'
                   ORDER BY id DESC LIMIT 1""",
                (operation.validated_candidate_id,),
            ).fetchone()
            if gate is None:
                raise BindingConflict("productive WFO FAIL is missing")
            transition = db.execute(
                """SELECT 1 FROM campaign_transitions
                   WHERE candidate_id=? AND to_state='CANDIDATE_REJECTED'
                     AND gate_result_id=? AND actor='gate:wfo'""",
                (operation.validated_candidate_id, gate["id"]),
            ).fetchone()
        if transition is None:
            raise BindingConflict("WFO rejection transition is missing")
        details = json.loads(gate["details_json"])
        expected = {
            "evidence_profile": "bounded_demo",
            "producer_id": "run_wfo_nautilus.py",
            "cache_mode": "none",
        }
        if any(details.get(key) != value for key, value in expected.items()):
            raise BindingConflict("WFO producer/profile/cache evidence is invalid")
        artifact = Path(gate["artifact_path"])
        if not artifact.is_file():
            raise BindingConflict("WFO artifact is missing")
        actual = hashlib.sha256(artifact.read_bytes()).hexdigest()
        if actual != gate["artifact_sha256"]:
            raise BindingConflict("WFO artifact hash changed")
        return dict(gate) | {"verified_sha256": actual}

    def tick(self, operation_id: str) -> dict[str, Any]:
        operation = self.store.get(operation_id)
        if operation.active_round_id:
            round_row = self.store.get_fallback_round(operation.active_round_id)
            candidate = self.store.current_fallback_candidate(round_row["round_id"])
            if candidate is not None:
                return {
                    "action": "RESUME_CANDIDATE",
                    "round_id": round_row["round_id"],
                    "candidate_id": candidate["candidate_id"],
                    "ordinal": candidate["ordinal"],
                    "downstream_calls": 0,
                }
            return {
                "action": "AWAIT_FALLBACK_BUNDLE",
                "round_id": round_row["round_id"],
                "next_ordinal": int(round_row["current_ordinal"]) + 1,
                "downstream_calls": 0,
            }

        gate = self._verified_wfo(operation_id)
        payload = {
            "policy_version": self.POLICY_VERSION,
            "operation_id": operation_id,
            "failed_candidate_id": operation.validated_candidate_id,
            "wfo_gate_result_id": gate["id"],
            "wfo_receipt_sha256": gate["verified_sha256"],
            "maximum_candidates": 4,
        }
        subject = sha256_json(payload)
        checkpoint = self.store.await_owner(operation_id, "FALLBACK_ROUND", subject, payload)
        if checkpoint.status != "ACCEPTED":
            return {
                "action": "AWAIT_FALLBACK_AUTHORIZATION",
                "checkpoint": asdict(checkpoint),
                "downstream_calls": 0,
            }
        round_row = self.store.create_fallback_round(
            operation_id=operation_id,
            trigger_candidate_id=operation.validated_candidate_id,
            wfo_gate_result_id=gate["id"],
            wfo_receipt_sha256=gate["verified_sha256"],
            authorization_checkpoint_id=checkpoint.checkpoint_id,
        )
        return {"action": "ROUND_OPENED", "round_id": round_row["round_id"], "downstream_calls": 0}
