"""One-way reconciliation of pre-terminal-policy Campaign history."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from .contracts import canonical_json, sha256_json
from .evidence_classifier import EvidenceBinding, EvidenceClass, EvidenceClassifier
from .terminal_verdict import TerminalVerdict, TerminalVerdictStore


class TerminalHistoryReconciler:
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)

    def reconcile(self, operation_id: str) -> dict[str, Any]:
        terminal = TerminalVerdictStore(self.db_path)
        existing = terminal.terminal_or_none(operation_id)
        if existing is not None:
            return existing
        with sqlite3.connect(self.db_path) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                """SELECT g.*,c.yaml_sha256,ca.brief_json,ca.is_from,ca.is_to,
                          ca.oos_from,ca.oos_to
                   FROM campaign_gate_results g
                   JOIN campaign_candidates c ON c.candidate_id=g.candidate_id
                   JOIN campaigns ca ON ca.campaign_id=g.campaign_id
                   JOIN strategy_approval_operations o ON o.operation_id=?
                   WHERE g.verdict='FAIL'
                     AND g.candidate_id=o.validated_candidate_id
                   ORDER BY g.produced_at_ms,g.id""",
                (operation_id,),
            ).fetchall()
        for row in rows:
            decision = self._verified_decision(operation_id, row)
            if decision is not None:
                return terminal.commit(decision)
        payload = {
            "evidence_class": "INFRASTRUCTURE_ERROR",
            "reason": "no historical failure has independently verifiable productive evidence",
            "same_binding_recovery_only": True,
            "downstream_calls": 0,
        }
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                """INSERT OR IGNORE INTO strategy_approval_receipts
                   (operation_id,kind,subject_sha256,payload_json,created_at_ms)
                   VALUES(?,?,?,?,strftime('%s','now')*1000)""",
                (operation_id, "terminal_reconciliation_infrastructure", sha256_json(payload), canonical_json(payload)),
            )
        return payload

    @staticmethod
    def _verified_decision(operation_id: str, row: sqlite3.Row) -> TerminalVerdict | None:
        path = Path(row["artifact_path"] or "")
        try:
            raw = path.read_bytes()
            artifact = json.loads(raw)
        except (OSError, ValueError, TypeError):
            return None
        digest = hashlib.sha256(raw).hexdigest()
        details = json.loads(row["details_json"])
        if digest != row["artifact_sha256"] or artifact.get("verdict") != "FAIL":
            return None
        if details.get("wfo_verdict", "FAIL") != "FAIL":
            return None
        brief = json.loads(row["brief_json"])
        run = artifact.get("run")
        execution = brief.get("execution") if isinstance(brief, dict) else None
        if not isinstance(run, dict) or not isinstance(execution, dict):
            return None
        if run.get("leverage") != execution.get("leverage"):
            return None
        windows = {
            "is_from": row["is_from"], "is_to": row["is_to"],
            "oos_from": row["oos_from"], "oos_to": row["oos_to"],
        }
        economics = {
            key: brief.get(key) for key in ("reference_capital", "execution", "sizing")
        }
        binding = EvidenceBinding(
            producer_id=row["producer_id"] or "",
            argv=(row["producer_id"] or "", row["artifact_path"]),
            strategy_sha256=row["yaml_sha256"], window_sha256=sha256_json(windows),
            economics_sha256=sha256_json(economics), cache_mode=row["cache_mode"] or "",
            evidence_scope=row["evidence_scope"] or "", artifact_path=path,
            artifact_sha256=digest, coverage_verified=True,
            independently_verified=True, returncode=0,
        )
        classified = EvidenceClassifier().classify(binding)
        if classified.evidence_class is not EvidenceClass.PRODUCTIVE:
            return None
        return TerminalVerdict(
            operation_id=operation_id, candidate_id=row["candidate_id"],
            verdict="PRODUCT_REJECTED", rejecting_gate_id=row["gate_id"],
            gate_result_id=row["id"], evidence_sha256=digest,
            yaml_sha256=row["yaml_sha256"], brief_sha256=sha256_json(brief),
            windows_sha256=binding.window_sha256,
            economics_sha256=binding.economics_sha256,
            evidence_profile=row["evidence_profile"] or "",
            evidence_scope=row["evidence_scope"] or "",
            producer_id=row["producer_id"] or "", cache_mode=row["cache_mode"] or "",
            full_is_performance_claim=bool(row["full_is_performance_claim"]),
            evidence_class=EvidenceClass.PRODUCTIVE,
            terminal_at_ms=int(row["produced_at_ms"]),
        )
