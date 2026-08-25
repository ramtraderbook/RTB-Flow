"""Sole atomic writer and read guard for approval-operation terminals."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .contracts import BindingConflict, canonical_json, sha256_json
from .evidence_classifier import EvidenceClass


TERMINAL_VERDICTS = frozenset({"APPROVED_FOR_PAPER", "PRODUCT_REJECTED"})


@dataclass(frozen=True)
class TerminalVerdict:
    operation_id: str
    candidate_id: str
    verdict: str
    rejecting_gate_id: str | None
    gate_result_id: int | None
    evidence_sha256: str
    yaml_sha256: str
    brief_sha256: str
    windows_sha256: str
    economics_sha256: str
    evidence_profile: str
    evidence_scope: str
    producer_id: str
    cache_mode: str
    full_is_performance_claim: bool
    evidence_class: EvidenceClass
    terminal_at_ms: int

    def receipt(self) -> dict[str, Any]:
        value = asdict(self)
        value["evidence_class"] = self.evidence_class.value
        value["downstream_calls"] = 0
        value["full_is_performance_claim"] = bool(self.full_is_performance_claim)
        value["receipt_sha256"] = sha256_json(value)
        return value


class TerminalVerdictStore:
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)

    def get(self, operation_id: str) -> dict[str, Any] | None:
        with sqlite3.connect(self.db_path) as db:
            row = db.execute(
                "SELECT receipt_json FROM strategy_approval_terminal_verdicts WHERE operation_id=?",
                (operation_id,),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def terminal_or_none(self, operation_id: str) -> dict[str, Any] | None:
        return self.get(operation_id)

    def assert_mutable(self, operation_id: str) -> None:
        receipt = self.get(operation_id)
        if receipt is not None:
            raise BindingConflict(
                f"operation is terminal: {receipt['verdict']} receipt={receipt['receipt_sha256']}"
            )

    def commit(self, decision: TerminalVerdict) -> dict[str, Any]:
        if decision.evidence_class is not EvidenceClass.PRODUCTIVE:
            raise BindingConflict("terminal verdict requires productive evidence")
        if decision.verdict not in TERMINAL_VERDICTS:
            raise ValueError("unsupported terminal verdict")
        if decision.verdict == "PRODUCT_REJECTED" and not decision.rejecting_gate_id:
            raise BindingConflict("product rejection requires rejecting gate")
        if decision.verdict == "APPROVED_FOR_PAPER" and decision.rejecting_gate_id is not None:
            raise BindingConflict("approval cannot name a rejecting gate")
        receipt = decision.receipt()
        with sqlite3.connect(self.db_path, timeout=30) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT receipt_json FROM strategy_approval_terminal_verdicts WHERE operation_id=?",
                (decision.operation_id,),
            ).fetchone()
            if existing is not None:
                current = json.loads(existing[0])
                if current == receipt:
                    return current
                raise BindingConflict("terminal verdict already committed")
            operation = db.execute(
                "SELECT yaml_sha256 FROM strategy_approval_operations WHERE operation_id=?",
                (decision.operation_id,),
            ).fetchone()
            candidate = db.execute(
                "SELECT campaign_id FROM campaign_candidates WHERE candidate_id=?",
                (decision.candidate_id,),
            ).fetchone()
            if operation is None or candidate is None:
                raise BindingConflict("terminal binding is not durable")
            if operation["yaml_sha256"] != decision.yaml_sha256:
                raise BindingConflict("terminal YAML binding conflicts with operation")
            db.execute(
                """INSERT INTO strategy_approval_terminal_verdicts VALUES
                   (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    decision.operation_id, decision.candidate_id, decision.verdict,
                    decision.rejecting_gate_id, decision.gate_result_id,
                    decision.evidence_sha256, decision.yaml_sha256, decision.brief_sha256,
                    decision.windows_sha256, decision.economics_sha256,
                    decision.evidence_profile, decision.evidence_scope, decision.producer_id,
                    decision.cache_mode, int(decision.full_is_performance_claim),
                    decision.terminal_at_ms, 0, receipt["receipt_sha256"], canonical_json(receipt),
                ),
            )
            db.execute(
                """UPDATE strategy_approval_operations
                   SET state=?,status='TERMINAL',version=version+1,updated_at_ms=?,
                       terminal_receipt_sha256=?,terminal_at_ms=?
                   WHERE operation_id=? AND terminal_receipt_sha256 IS NULL""",
                (
                    decision.verdict, decision.terminal_at_ms,
                    receipt["receipt_sha256"], decision.terminal_at_ms,
                    decision.operation_id,
                ),
            )
            db.execute(
                "UPDATE campaign_candidates SET state=?,updated_at_ms=? WHERE candidate_id=?",
                (decision.verdict, decision.terminal_at_ms, decision.candidate_id),
            )
            db.execute(
                "UPDATE campaigns SET status=? WHERE campaign_id=?",
                (decision.verdict, candidate["campaign_id"]),
            )
            db.execute(
                """INSERT OR IGNORE INTO strategy_approval_receipts
                   (operation_id,kind,subject_sha256,payload_json,created_at_ms)
                   VALUES(?,?,?,?,?)""",
                (
                    decision.operation_id, "terminal_verdict", receipt["receipt_sha256"],
                    canonical_json(receipt), decision.terminal_at_ms,
                ),
            )
        return receipt
