"""Read-only independent audit of an already-produced WFO artifact."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from .contracts import BindingConflict


class ProductiveVerdictAuditor:
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)

    def audit_wfo(self, operation_id: str, expected_sha256: str) -> dict[str, Any]:
        with sqlite3.connect(self.db_path) as db:
            db.row_factory = sqlite3.Row
            row = db.execute(
                """SELECT g.* FROM campaign_gate_results g
                   LEFT JOIN strategy_fallback_candidates f ON f.candidate_id=g.candidate_id
                   JOIN strategy_approval_operations o ON o.operation_id=?
                   WHERE g.gate_id='wfo' AND g.artifact_sha256=?
                     AND (f.operation_id=o.operation_id OR g.candidate_id=o.validated_candidate_id)
                   ORDER BY g.produced_at_ms,g.id LIMIT 1""",
                (operation_id, expected_sha256),
            ).fetchone()
            terminal = db.execute(
                "SELECT evidence_sha256,receipt_sha256 FROM strategy_approval_terminal_verdicts WHERE operation_id=?",
                (operation_id,),
            ).fetchone()
        if row is None:
            raise BindingConflict("expected WFO evidence is not bound to operation")
        path = Path(row["artifact_path"] or "")
        try:
            raw = path.read_bytes()
            artifact = json.loads(raw)
            details = json.loads(row["details_json"])
        except (OSError, ValueError, TypeError) as exc:
            raise BindingConflict("WFO evidence is unreadable") from exc
        digest = hashlib.sha256(raw).hexdigest()
        if digest != expected_sha256 or digest != row["artifact_sha256"]:
            raise BindingConflict("WFO artifact hash mismatch")
        if (
            row["verdict"] != artifact.get("verdict")
            or details.get("wfo_verdict", row["verdict"]) != row["verdict"]
            or row["producer_id"] != "run_wfo_nautilus.py"
            or row["cache_mode"] != "none"
            or row["evidence_profile"] != "bounded_demo"
            or bool(row["full_is_performance_claim"])
        ):
            raise BindingConflict("WFO evidence metadata is not productive bounded evidence")
        folds = [
            {
                "fold_id": fold.get("fold_id", index),
                "is_trades": fold.get("is_metrics", {}).get("total_trades"),
                "is_pnl_pct": fold.get("is_metrics", {}).get("total_pnl_pct"),
                "oos_trades": fold.get("oos_metrics", {}).get("total_trades"),
                "oos_pnl_pct": fold.get("oos_metrics", {}).get("total_pnl_pct"),
            }
            for index, fold in enumerate(artifact.get("folds", []))
        ]
        if not folds:
            raise BindingConflict("WFO artifact has no independently auditable folds")
        authoritative = terminal is None or terminal["evidence_sha256"] == digest
        return {
            "operation_id": operation_id,
            "candidate_id": row["candidate_id"],
            "gate_result_id": row["id"],
            "artifact_path": str(path),
            "artifact_sha256": digest,
            "evidence_class": "PRODUCTIVE",
            "verdict": artifact["verdict"],
            "oos_profitable_count": artifact.get("oos_profitable_count"),
            "median_decay_pct": artifact.get("median_decay_pct"),
            "folds": folds,
            "authoritative": authoritative,
            "historical_non_authoritative": not authoritative,
            "terminal_receipt_sha256": terminal["receipt_sha256"] if terminal else None,
            "downstream_calls": 0,
        }
