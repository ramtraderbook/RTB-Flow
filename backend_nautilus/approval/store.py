from __future__ import annotations

import json
from contextlib import contextmanager, closing
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

from .contracts import (
    BindingConflict,
    Checkpoint,
    Operation,
    StageRun,
    StaleDecision,
    canonical_json,
    sha256_json,
)


DDL = (
    """CREATE TABLE IF NOT EXISTS strategy_approval_operations (
      operation_id TEXT PRIMARY KEY, idempotency_key TEXT UNIQUE NOT NULL,
      validated_candidate_id TEXT NOT NULL, yaml_sha256 TEXT NOT NULL,
      status TEXT NOT NULL, state TEXT NOT NULL, version INTEGER NOT NULL,
      created_at_ms INTEGER NOT NULL, updated_at_ms INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS strategy_approval_decisions (
      checkpoint_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL, kind TEXT NOT NULL,
      subject_sha256 TEXT NOT NULL, payload_json TEXT NOT NULL, status TEXT NOT NULL,
      decided_at_ms INTEGER, UNIQUE(operation_id, kind, subject_sha256))""",
    """CREATE TABLE IF NOT EXISTS strategy_approval_receipts (
      id INTEGER PRIMARY KEY AUTOINCREMENT, operation_id TEXT NOT NULL, kind TEXT NOT NULL,
      subject_sha256 TEXT NOT NULL, payload_json TEXT NOT NULL, created_at_ms INTEGER NOT NULL,
      UNIQUE(operation_id, kind, subject_sha256))""",
    """CREATE TABLE IF NOT EXISTS strategy_approval_stage_runs (
      stage_run_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL, candidate_id TEXT NOT NULL,
      stage TEXT NOT NULL, plan_sha256 TEXT NOT NULL, input_sha256 TEXT NOT NULL,
      producer_id TEXT NOT NULL, artifact_path TEXT NOT NULL, artifact_sha256 TEXT,
      status TEXT NOT NULL, lease_expires_at_ms INTEGER NOT NULL, created_at_ms INTEGER NOT NULL,
      completed_at_ms INTEGER, UNIQUE(operation_id, candidate_id, stage, plan_sha256, input_sha256, producer_id, artifact_path, status))""",
    """CREATE TABLE IF NOT EXISTS strategy_approval_terminal_verdicts (
      operation_id TEXT PRIMARY KEY, candidate_id TEXT NOT NULL, verdict TEXT NOT NULL,
      rejecting_gate_id TEXT, gate_result_id INTEGER, evidence_sha256 TEXT NOT NULL,
      yaml_sha256 TEXT NOT NULL, brief_sha256 TEXT NOT NULL, windows_sha256 TEXT NOT NULL,
      economics_sha256 TEXT NOT NULL, evidence_profile TEXT NOT NULL, evidence_scope TEXT NOT NULL,
      producer_id TEXT NOT NULL, cache_mode TEXT NOT NULL, full_is_performance_claim INTEGER NOT NULL,
      terminal_at_ms INTEGER NOT NULL, downstream_calls INTEGER NOT NULL, receipt_sha256 TEXT NOT NULL,
      receipt_json TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS strategy_fallback_rounds (
      round_id TEXT PRIMARY KEY, operation_id TEXT UNIQUE NOT NULL,
      trigger_candidate_id TEXT NOT NULL, wfo_gate_result_id INTEGER NOT NULL,
      wfo_receipt_sha256 TEXT NOT NULL, authorization_checkpoint_id TEXT NOT NULL,
      max_candidates INTEGER NOT NULL CHECK(max_candidates=4), state TEXT NOT NULL,
      current_ordinal INTEGER NOT NULL DEFAULT 0, winner_candidate_id TEXT,
      version INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS strategy_candidate_identities (
      operation_id TEXT NOT NULL, candidate_id TEXT PRIMARY KEY,
      content_sha256 TEXT NOT NULL, semantic_sha256 TEXT NOT NULL,
      UNIQUE(operation_id,content_sha256), UNIQUE(operation_id,semantic_sha256))""",
    """CREATE TABLE IF NOT EXISTS strategy_fallback_candidates (
      candidate_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL, round_id TEXT NOT NULL,
      ordinal INTEGER NOT NULL, bundle_manifest_sha256 TEXT NOT NULL,
      content_sha256 TEXT NOT NULL, semantic_sha256 TEXT NOT NULL,
      p0_run_id TEXT NOT NULL, campaign_id TEXT NOT NULL, state TEXT NOT NULL,
      disposition TEXT, governed_hashes_json TEXT NOT NULL,
      UNIQUE(round_id,ordinal))""",
    """CREATE TABLE IF NOT EXISTS strategy_candidate_approval_bindings (
      candidate_id TEXT NOT NULL, kind TEXT NOT NULL, decision_checkpoint_id TEXT NOT NULL,
      governed_hashes_sha256 TEXT NOT NULL, PRIMARY KEY(candidate_id,kind))""",
    """CREATE TABLE IF NOT EXISTS strategy_fallback_events (
      id INTEGER PRIMARY KEY AUTOINCREMENT, round_id TEXT NOT NULL,
      candidate_id TEXT, event_type TEXT NOT NULL, payload_json TEXT NOT NULL,
      created_at_ms INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS strategy_governed_briefs (
      governed_brief_sha256 TEXT PRIMARY KEY, canonical_json TEXT NOT NULL,
      economics_sha256 TEXT NOT NULL, windows_sha256 TEXT NOT NULL,
      policy_version TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS strategy_revised_rounds (
      round_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL, round_no INTEGER NOT NULL,
      parent_round_id TEXT UNIQUE NOT NULL, parent_governed_brief_sha256 TEXT NOT NULL,
      governed_brief_sha256 TEXT NOT NULL, authorization_checkpoint_id TEXT UNIQUE NOT NULL,
      authorization_subject_sha256 TEXT NOT NULL, max_candidates INTEGER NOT NULL CHECK(max_candidates=4),
      state TEXT NOT NULL, current_ordinal INTEGER NOT NULL DEFAULT 0,
      winner_candidate_id TEXT, version INTEGER NOT NULL DEFAULT 0,
      UNIQUE(operation_id,round_no))""",
    """CREATE TABLE IF NOT EXISTS strategy_revised_identities (
      operation_id TEXT NOT NULL, candidate_id TEXT PRIMARY KEY,
      raw_yaml_sha256 TEXT NOT NULL, semantic_sha256 TEXT NOT NULL,
      identity_version TEXT NOT NULL CHECK(identity_version='semantic-identity/revised-v1'),
      UNIQUE(operation_id,raw_yaml_sha256), UNIQUE(operation_id,semantic_sha256))""",
)


class ApprovalStore:
    def __init__(self, path: str | Path):
        self.path = str(path)
        with self._connect() as db:
            for ddl in DDL:
                db.execute(ddl)
            stage_columns = {row[1] for row in db.execute("PRAGMA table_info(strategy_approval_stage_runs)")}
            for name, kind in (("owner_pid", "INTEGER"), ("owner_created_at", "REAL"), ("screening_in_process", "INTEGER NOT NULL DEFAULT 0")):
                if name not in stage_columns:
                    db.execute(f"ALTER TABLE strategy_approval_stage_runs ADD COLUMN {name} {kind}")
            columns = {row[1] for row in db.execute("PRAGMA table_info(strategy_approval_operations)")}
            for name, ddl in (
                ("terminal_receipt_sha256", "TEXT"),
                ("terminal_at_ms", "INTEGER"),
                ("active_round_id", "TEXT"),
                ("active_candidate_id", "TEXT"),
            ):
                if name not in columns:
                    db.execute(f"ALTER TABLE strategy_approval_operations ADD COLUMN {name} {ddl}")

    @contextmanager
    def _connect(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            with db:
                yield db

    @staticmethod
    def _operation(row: sqlite3.Row) -> Operation:
        values = {}
        for key in Operation.__dataclass_fields__:
            try:
                values[key] = row[key]
            except IndexError:
                values[key] = None
        return Operation(**values)

    def start(self, key: str, candidate_id: str, yaml_sha256: str) -> Operation:
        return self._start(key, candidate_id, yaml_sha256, "GENERATOR_VALIDATED")

    def start_pending(self, key: str, candidate_id: str, subject_sha256: str) -> Operation:
        return self._start(key, candidate_id, subject_sha256, "BUNDLE_ADMITTED")

    def _start(self, key: str, candidate_id: str, yaml_sha256: str, initial_state: str) -> Operation:
        now = int(time.time() * 1000)
        operation_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"rtbflow:{key}"))
        with self._connect() as db:
            row = db.execute("SELECT * FROM strategy_approval_operations WHERE idempotency_key=?", (key,)).fetchone()
            if row:
                op = self._operation(row)
                if (op.validated_candidate_id, op.yaml_sha256) != (candidate_id, yaml_sha256):
                    raise BindingConflict("idempotency key is already bound to different content")
                return op
            db.execute(
                """INSERT INTO strategy_approval_operations
                   (operation_id,idempotency_key,validated_candidate_id,yaml_sha256,status,state,version,created_at_ms,updated_at_ms)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (operation_id, key, candidate_id, yaml_sha256, "READY", initial_state, 0, now, now),
            )
        return self.get(operation_id)

    def get(self, operation_id: str) -> Operation:
        with self._connect() as db:
            row = db.execute("SELECT * FROM strategy_approval_operations WHERE operation_id=?", (operation_id,)).fetchone()
        if not row:
            raise KeyError(operation_id)
        return self._operation(row)

    def advance(self, operation_id: str, expected_version: int, state: str, *, status: str | None = None) -> Operation:
        from .terminal_verdict import TerminalVerdictStore
        TerminalVerdictStore(self.path).assert_mutable(operation_id)
        now = int(time.time() * 1000)
        with self._connect() as db:
            changed = db.execute(
                "UPDATE strategy_approval_operations SET state=?,status=COALESCE(?,status),version=version+1,updated_at_ms=? WHERE operation_id=? AND version=?",
                (state, status, now, operation_id, expected_version),
            ).rowcount
        if changed != 1:
            raise StaleDecision("operation version changed")
        return self.get(operation_id)

    @staticmethod
    def _fallback_event(db: sqlite3.Connection, round_id: str, candidate_id: str | None,
                        event_type: str, payload: dict[str, Any]) -> None:
        db.execute(
            "INSERT INTO strategy_fallback_events(round_id,candidate_id,event_type,payload_json,created_at_ms) VALUES(?,?,?,?,?)",
            (round_id, candidate_id, event_type, canonical_json(payload), int(time.time() * 1000)),
        )

    def register_original_identity(self, operation_id: str, candidate_id: str,
                                   content_sha256: str, semantic_sha256: str) -> None:
        with self._connect() as db:
            try:
                db.execute(
                    "INSERT INTO strategy_candidate_identities VALUES(?,?,?,?)",
                    (operation_id, candidate_id, content_sha256, semantic_sha256),
                )
            except sqlite3.IntegrityError as exc:
                row = db.execute(
                    "SELECT * FROM strategy_candidate_identities WHERE candidate_id=?", (candidate_id,)
                ).fetchone()
                if row is None or (row["operation_id"], row["content_sha256"], row["semantic_sha256"]) != (
                    operation_id, content_sha256, semantic_sha256
                ):
                    raise BindingConflict("identity conflicts with operation lineage") from exc

    def create_fallback_round(self, *, operation_id: str, trigger_candidate_id: str,
                              wfo_gate_result_id: int, wfo_receipt_sha256: str,
                              authorization_checkpoint_id: str) -> dict[str, Any]:
        round_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{operation_id}:{wfo_receipt_sha256}"))
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM strategy_fallback_rounds WHERE operation_id=?", (operation_id,)
            ).fetchone()
            if existing:
                if existing["round_id"] != round_id:
                    raise BindingConflict("one fallback round is allowed per operation")
                return dict(existing)
            db.execute(
                """INSERT INTO strategy_fallback_rounds
                (round_id,operation_id,trigger_candidate_id,wfo_gate_result_id,wfo_receipt_sha256,
                 authorization_checkpoint_id,max_candidates,state,current_ordinal,version)
                VALUES(?,?,?,?,?,?,4,'OPEN',0,0)""",
                (round_id, operation_id, trigger_candidate_id, wfo_gate_result_id,
                 wfo_receipt_sha256, authorization_checkpoint_id),
            )
            db.execute(
                "UPDATE strategy_approval_operations SET active_round_id=?,active_candidate_id=NULL WHERE operation_id=?",
                (round_id, operation_id),
            )
            self._fallback_event(db, round_id, None, "ROUND_OPENED", {"max_candidates": 4})
            return dict(db.execute("SELECT * FROM strategy_fallback_rounds WHERE round_id=?", (round_id,)).fetchone())

    def get_fallback_round(self, round_id: str) -> dict[str, Any]:
        with self._connect() as db:
            row = db.execute("SELECT * FROM strategy_fallback_rounds WHERE round_id=?", (round_id,)).fetchone()
        if row is None:
            raise KeyError(round_id)
        return dict(row)

    def list_fallback_candidates(self, round_id: str) -> list[dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM strategy_fallback_candidates WHERE round_id=? ORDER BY ordinal", (round_id,)
            ).fetchall()
        return [dict(row) for row in rows]

    def current_fallback_candidate(self, round_id: str) -> dict[str, Any] | None:
        rows = self.list_fallback_candidates(round_id)
        return rows[-1] if rows and rows[-1]["disposition"] != "PRODUCT_REJECTED" else None

    def allocate_fallback_candidate(self, *, round_id: str, bundle_manifest_sha256: str,
                                    content_sha256: str, semantic_sha256: str,
                                    governed_hashes: dict[str, Any]) -> dict[str, Any]:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            round_row = db.execute("SELECT * FROM strategy_fallback_rounds WHERE round_id=?", (round_id,)).fetchone()
            if round_row is None:
                raise KeyError(round_id)
            if round_row["state"] != "OPEN":
                raise BindingConflict("fallback round is closed")
            current = db.execute(
                "SELECT * FROM strategy_fallback_candidates WHERE round_id=? ORDER BY ordinal DESC LIMIT 1", (round_id,)
            ).fetchone()
            if current and current["disposition"] != "PRODUCT_REJECTED":
                raise BindingConflict("current candidate must reach productive rejection before allocation")
            duplicate = db.execute(
                "SELECT semantic_sha256 FROM strategy_candidate_identities WHERE operation_id=? AND (content_sha256=? OR semantic_sha256=?)",
                (round_row["operation_id"], content_sha256, semantic_sha256),
            ).fetchone()
            if duplicate:
                kind = "semantic" if duplicate["semantic_sha256"] == semantic_sha256 else "content"
                raise BindingConflict(f"{kind} identity already exists in operation lineage")
            ordinal = int(round_row["current_ordinal"]) + 1
            if ordinal > int(round_row["max_candidates"]):
                raise BindingConflict("fallback candidate budget exhausted")
            candidate_id = f"candidate:{round_id}:{ordinal}"
            p0_run_id = f"fallback:{round_id}:{ordinal}:{content_sha256[:12]}"
            campaign_id = f"campaign:{round_id}:{ordinal}"
            try:
                db.execute("INSERT INTO strategy_candidate_identities VALUES(?,?,?,?)",
                           (round_row["operation_id"], candidate_id, content_sha256, semantic_sha256))
                db.execute(
                    """INSERT INTO strategy_fallback_candidates VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (candidate_id, round_row["operation_id"], round_id, ordinal,
                     bundle_manifest_sha256, content_sha256, semantic_sha256, p0_run_id,
                     campaign_id, "ALLOCATED", None, canonical_json(governed_hashes)),
                )
            except sqlite3.IntegrityError as exc:
                raise BindingConflict("candidate identity or ordinal conflicts") from exc
            db.execute("UPDATE strategy_fallback_rounds SET current_ordinal=?,version=version+1 WHERE round_id=?",
                       (ordinal, round_id))
            db.execute("UPDATE strategy_approval_operations SET active_candidate_id=? WHERE operation_id=?",
                       (candidate_id, round_row["operation_id"]))
            self._fallback_event(db, round_id, candidate_id, "CANDIDATE_ALLOCATED", {"ordinal": ordinal})
            return dict(db.execute("SELECT * FROM strategy_fallback_candidates WHERE candidate_id=?", (candidate_id,)).fetchone())

    def set_fallback_disposition(self, candidate_id: str, disposition: str) -> dict[str, Any]:
        if disposition not in {"INFRA_BLOCKED", "PRODUCT_REJECTED", "APPROVED_FOR_PAPER"}:
            raise ValueError("unsupported fallback disposition")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM strategy_fallback_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
            if row is None:
                raise KeyError(candidate_id)
            if row["disposition"] in {"PRODUCT_REJECTED", "APPROVED_FOR_PAPER"}:
                if row["disposition"] != disposition:
                    raise BindingConflict("terminal candidate disposition cannot change")
                return dict(row)
            db.execute("UPDATE strategy_fallback_candidates SET disposition=?,state=? WHERE candidate_id=?",
                       (disposition, disposition, candidate_id))
            if disposition == "APPROVED_FOR_PAPER":
                db.execute("UPDATE strategy_fallback_rounds SET state='APPROVED_FOR_PAPER',winner_candidate_id=?,version=version+1 WHERE round_id=?",
                           (candidate_id, row["round_id"]))
                db.execute("UPDATE strategy_approval_operations SET state='APPROVED_FOR_PAPER',status='COMPLETE',active_candidate_id=? WHERE operation_id=?",
                           (candidate_id, row["operation_id"]))
            elif disposition == "PRODUCT_REJECTED" and int(row["ordinal"]) == 4:
                db.execute("UPDATE strategy_fallback_rounds SET state='FALLBACK_EXHAUSTED',version=version+1 WHERE round_id=?",
                           (row["round_id"],))
                db.execute("UPDATE strategy_approval_operations SET state='FALLBACK_EXHAUSTED',status='FAILED' WHERE operation_id=?",
                           (row["operation_id"],))
            self._fallback_event(db, row["round_id"], candidate_id, disposition, {})
            return dict(db.execute("SELECT * FROM strategy_fallback_candidates WHERE candidate_id=?", (candidate_id,)).fetchone())

    def bind_candidate_approval(self, *, candidate_id: str, kind: str,
                                decision_checkpoint_id: str,
                                governed_hashes_sha256: str) -> None:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            decision = db.execute(
                "SELECT * FROM strategy_approval_decisions WHERE checkpoint_id=?",
                (decision_checkpoint_id,),
            ).fetchone()
            if decision is None or decision["status"] != "ACCEPTED" or decision["kind"] != kind:
                raise BindingConflict("candidate approval is not an accepted matching decision")
            if decision["subject_sha256"] != governed_hashes_sha256:
                raise BindingConflict("candidate approval governed vector changed")
            if kind == "PARAMETERS":
                owner = db.execute(
                    "SELECT candidate_id FROM strategy_candidate_approval_bindings WHERE decision_checkpoint_id=? AND kind=?",
                    (decision_checkpoint_id, kind),
                ).fetchone()
                if owner is not None and owner["candidate_id"] != candidate_id:
                    raise BindingConflict("candidate approval cannot cross candidate boundaries")
            existing = db.execute(
                "SELECT * FROM strategy_candidate_approval_bindings WHERE candidate_id=? AND kind=?",
                (candidate_id, kind),
            ).fetchone()
            if existing:
                if (existing["decision_checkpoint_id"], existing["governed_hashes_sha256"]) != (
                    decision_checkpoint_id, governed_hashes_sha256
                ):
                    raise BindingConflict("candidate approval binding is immutable")
                return
            db.execute(
                "INSERT INTO strategy_candidate_approval_bindings VALUES(?,?,?,?)",
                (candidate_id, kind, decision_checkpoint_id, governed_hashes_sha256),
            )

    def has_candidate_approval(self, candidate_id: str, kind: str,
                               governed_hashes_sha256: str) -> bool:
        with self._connect() as db:
            row = db.execute(
                """SELECT 1 FROM strategy_candidate_approval_bindings b
                   JOIN strategy_approval_decisions d ON d.checkpoint_id=b.decision_checkpoint_id
                   WHERE b.candidate_id=? AND b.kind=? AND b.governed_hashes_sha256=?
                     AND d.status='ACCEPTED' AND d.subject_sha256=b.governed_hashes_sha256""",
                (candidate_id, kind, governed_hashes_sha256),
            ).fetchone()
        return row is not None

    def persist_governed_brief(self, *, governed_brief_sha256: str, canonical_json: str,
                               economics_sha256: str, windows_sha256: str,
                               policy_version: str) -> None:
        values = (governed_brief_sha256, canonical_json, economics_sha256,
                  windows_sha256, policy_version)
        with self._connect() as db:
            existing = db.execute(
                "SELECT * FROM strategy_governed_briefs WHERE governed_brief_sha256=?",
                (governed_brief_sha256,),
            ).fetchone()
            if existing:
                actual = tuple(existing[key] for key in (
                    "governed_brief_sha256", "canonical_json", "economics_sha256",
                    "windows_sha256", "policy_version"
                ))
                if actual != values:
                    raise BindingConflict("governed brief hash binding is immutable")
                return
            db.execute("INSERT INTO strategy_governed_briefs VALUES(?,?,?,?,?)", values)

    def register_revised_identity(self, operation_id: str, candidate_id: str,
                                  raw_yaml_sha256: str, semantic_sha256: str) -> None:
        values = (operation_id, candidate_id, raw_yaml_sha256, semantic_sha256,
                  "semantic-identity/revised-v1")
        with self._connect() as db:
            try:
                db.execute("INSERT INTO strategy_revised_identities VALUES(?,?,?,?,?)", values)
            except sqlite3.IntegrityError as exc:
                row = db.execute("SELECT * FROM strategy_revised_identities WHERE candidate_id=?", (candidate_id,)).fetchone()
                if row is None or tuple(row[key] for key in (
                    "operation_id", "candidate_id", "raw_yaml_sha256", "semantic_sha256", "identity_version"
                )) != values:
                    raise BindingConflict("candidate identity already exists in operation lineage") from exc

    def prepare_revised_round_authorization(
        self, *, operation_id: str, parent_round_id: str,
        parent_governed_brief_sha256: str, new_governed_brief_sha256: str,
        owner_identity: str, caller_timestamp: str,
    ) -> Checkpoint:
        with self._connect() as db:
            parent = db.execute(
                "SELECT * FROM strategy_fallback_rounds WHERE round_id=? AND operation_id=?",
                (parent_round_id, operation_id),
            ).fetchone()
            if parent is None:
                parent = db.execute(
                    "SELECT * FROM strategy_revised_rounds WHERE round_id=? AND operation_id=?",
                    (parent_round_id, operation_id),
                ).fetchone()
            if parent is None or parent["state"] != "FALLBACK_EXHAUSTED":
                raise BindingConflict("parent round must be exhausted")
            rejection_count = db.execute(
                "SELECT COUNT(DISTINCT candidate_id) FROM strategy_fallback_events "
                "WHERE round_id=? AND event_type='PRODUCT_REJECTED'", (parent_round_id,)
            ).fetchone()[0]
            if rejection_count != 4 or int(parent["current_ordinal"]) != 4:
                raise BindingConflict("exhausted parent must retain four rejection links")
            briefs = {}
            for digest in (parent_governed_brief_sha256, new_governed_brief_sha256):
                briefs[digest] = db.execute(
                    "SELECT * FROM strategy_governed_briefs WHERE governed_brief_sha256=?", (digest,)
                ).fetchone()
            if any(value is None for value in briefs.values()):
                raise BindingConflict("governed brief is not persisted")
            if parent_governed_brief_sha256 == new_governed_brief_sha256:
                raise BindingConflict("revised governed brief must be different")
            old, new = briefs[parent_governed_brief_sha256], briefs[new_governed_brief_sha256]
            if (old["economics_sha256"], old["windows_sha256"]) != (
                new["economics_sha256"], new["windows_sha256"]
            ):
                raise BindingConflict("economics and windows must remain unchanged")
            round_no = 2 if "round_no" not in parent.keys() else int(parent["round_no"]) + 1
        payload = {
            "decision": "AUTHORIZE_REVISED_BRIEF_ROUND",
            "parent_round_id": parent_round_id,
            "parent_governed_brief_sha256": parent_governed_brief_sha256,
            "new_governed_brief_sha256": new_governed_brief_sha256,
            "economics_sha256": new["economics_sha256"],
            "windows_sha256": new["windows_sha256"],
            "max_candidates": 4,
            "owner_identity": owner_identity,
            "caller_timestamp": caller_timestamp,
            "round_no": round_no,
        }
        return self.await_owner(operation_id, "REVISED_BRIEF_ROUND", sha256_json(payload), payload)

    def create_revised_round(self, *, operation_id: str, checkpoint_id: str) -> dict[str, Any]:
        checkpoint = self.checkpoint(checkpoint_id)
        if checkpoint.operation_id != operation_id or checkpoint.kind != "REVISED_BRIEF_ROUND" or checkpoint.status != "ACCEPTED":
            raise BindingConflict("accepted revised-round authorization is required")
        p = checkpoint.payload
        round_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{operation_id}:{p['parent_round_id']}:{p['new_governed_brief_sha256']}"))
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM strategy_revised_rounds WHERE operation_id=? OR authorization_checkpoint_id=?", (operation_id, checkpoint_id)).fetchone():
                raise BindingConflict("revised round already exists")
            db.execute(
                "INSERT INTO strategy_revised_rounds VALUES(?,?,?,?,?,?,?,?,4,'OPEN',0,NULL,0)",
                (round_id, operation_id, p["round_no"], p["parent_round_id"],
                 p["parent_governed_brief_sha256"], p["new_governed_brief_sha256"],
                 checkpoint_id, checkpoint.subject_sha256),
            )
            db.execute("UPDATE strategy_approval_operations SET active_round_id=?,active_candidate_id=NULL,state='FALLBACK_ACTIVE',status='READY' WHERE operation_id=?", (round_id, operation_id))
            self._fallback_event(db, round_id, None, "ROUND_OPENED", {"max_candidates": 4, "round_no": p["round_no"]})
            return dict(db.execute("SELECT * FROM strategy_revised_rounds WHERE round_id=?", (round_id,)).fetchone())

    def get_revised_round(self, round_id: str) -> dict[str, Any]:
        with self._connect() as db:
            row = db.execute("SELECT * FROM strategy_revised_rounds WHERE round_id=?", (round_id,)).fetchone()
        if row is None:
            raise KeyError(round_id)
        return dict(row)

    def allocate_revised_candidate(self, *, round_id: str, bundle_manifest_sha256: str,
                                   raw_yaml_sha256: str, semantic_sha256: str,
                                   governed_hashes: dict[str, Any]) -> dict[str, Any]:
        from .terminal_verdict import TerminalVerdictStore
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM strategy_revised_rounds WHERE round_id=?", (round_id,)).fetchone()
            if row is None:
                raise KeyError(round_id)
            TerminalVerdictStore(self.path).assert_mutable(row["operation_id"])
            if row["state"] != "OPEN":
                raise BindingConflict("revised round is closed")
            current = db.execute("SELECT * FROM strategy_fallback_candidates WHERE round_id=? ORDER BY ordinal DESC LIMIT 1", (round_id,)).fetchone()
            if current and current["disposition"] != "PRODUCT_REJECTED":
                raise BindingConflict("current candidate must reach productive rejection before allocation")
            if db.execute(
                "SELECT 1 FROM strategy_candidate_identities WHERE operation_id=? AND (content_sha256=? OR semantic_sha256=?)",
                (row["operation_id"], raw_yaml_sha256, semantic_sha256),
            ).fetchone() or db.execute(
                "SELECT 1 FROM strategy_revised_identities WHERE operation_id=? AND (raw_yaml_sha256=? OR semantic_sha256=?)",
                (row["operation_id"], raw_yaml_sha256, semantic_sha256),
            ).fetchone():
                raise BindingConflict("candidate identity already exists in operation lineage")
            ordinal = int(row["current_ordinal"]) + 1
            if ordinal > 4:
                raise BindingConflict("revised candidate budget exhausted")
            candidate_id = f"candidate:{round_id}:{ordinal}"
            values = (candidate_id, row["operation_id"], round_id, ordinal,
                      bundle_manifest_sha256, raw_yaml_sha256, semantic_sha256,
                      f"revised:{round_id}:{ordinal}:{raw_yaml_sha256[:12]}",
                      f"campaign:{round_id}:{ordinal}", "ALLOCATED", None,
                      canonical_json(governed_hashes))
            try:
                db.execute("INSERT INTO strategy_candidate_identities VALUES(?,?,?,?)", (row["operation_id"], candidate_id, raw_yaml_sha256, semantic_sha256))
                db.execute("INSERT INTO strategy_revised_identities VALUES(?,?,?,?,?)", (row["operation_id"], candidate_id, raw_yaml_sha256, semantic_sha256, "semantic-identity/revised-v1"))
                db.execute("INSERT INTO strategy_fallback_candidates VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", values)
            except sqlite3.IntegrityError as exc:
                raise BindingConflict("candidate identity or ordinal conflicts") from exc
            db.execute("UPDATE strategy_revised_rounds SET current_ordinal=?,version=version+1 WHERE round_id=?", (ordinal, round_id))
            db.execute("UPDATE strategy_approval_operations SET active_candidate_id=? WHERE operation_id=?", (candidate_id, row["operation_id"]))
            self._fallback_event(db, round_id, candidate_id, "CANDIDATE_ALLOCATED", {"ordinal": ordinal})
            return dict(db.execute("SELECT * FROM strategy_fallback_candidates WHERE candidate_id=?", (candidate_id,)).fetchone())

    def set_revised_disposition(self, candidate_id: str, disposition: str) -> dict[str, Any]:
        if disposition not in {"INFRA_BLOCKED", "PRODUCT_REJECTED", "APPROVED_FOR_PAPER"}:
            raise ValueError("unsupported revised disposition")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM strategy_fallback_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
            if row is None or db.execute("SELECT 1 FROM strategy_revised_rounds WHERE round_id=?", (row["round_id"] if row else "",)).fetchone() is None:
                raise KeyError(candidate_id)
            if row["disposition"] in {"PRODUCT_REJECTED", "APPROVED_FOR_PAPER"}:
                if row["disposition"] != disposition:
                    raise BindingConflict("terminal candidate disposition cannot change")
                return dict(row)
            db.execute("UPDATE strategy_fallback_candidates SET disposition=?,state=? WHERE candidate_id=?", (disposition, disposition, candidate_id))
            if disposition == "APPROVED_FOR_PAPER":
                db.execute("UPDATE strategy_revised_rounds SET state='APPROVED_FOR_PAPER',winner_candidate_id=?,version=version+1 WHERE round_id=?", (candidate_id, row["round_id"]))
                db.execute("UPDATE strategy_approval_operations SET state='APPROVED_FOR_PAPER',status='COMPLETE' WHERE operation_id=?", (row["operation_id"],))
            elif disposition == "PRODUCT_REJECTED" and int(row["ordinal"]) == 4:
                db.execute("UPDATE strategy_revised_rounds SET state='FALLBACK_EXHAUSTED',version=version+1 WHERE round_id=?", (row["round_id"],))
                db.execute("UPDATE strategy_approval_operations SET state='FALLBACK_EXHAUSTED',status='FAILED' WHERE operation_id=?", (row["operation_id"],))
            self._fallback_event(db, row["round_id"], candidate_id, disposition, {})
            return dict(db.execute("SELECT * FROM strategy_fallback_candidates WHERE candidate_id=?", (candidate_id,)).fetchone())

    def await_owner(self, operation_id: str, kind: str, subject_sha256: str, payload: dict[str, Any]) -> Checkpoint:
        checkpoint_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{operation_id}:{kind}:{subject_sha256}"))
        with self._connect() as db:
            db.execute(
                "INSERT OR IGNORE INTO strategy_approval_decisions VALUES (?,?,?,?,?,'PENDING',NULL)",
                (checkpoint_id, operation_id, kind, subject_sha256, canonical_json(payload)),
            )
            db.execute(
                """UPDATE strategy_approval_operations SET status='AWAITING_OWNER'
                   WHERE operation_id=? AND EXISTS
                   (SELECT 1 FROM strategy_approval_decisions WHERE checkpoint_id=? AND status='PENDING')""",
                (operation_id, checkpoint_id),
            )
        return self.checkpoint(checkpoint_id)

    def pending_checkpoints(self, operation_id: str) -> list[Checkpoint]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM strategy_approval_decisions WHERE operation_id=? AND status='PENDING' ORDER BY checkpoint_id",
                (operation_id,),
            ).fetchall()
        return [Checkpoint(row['checkpoint_id'], row['operation_id'], row['kind'],
                           row['subject_sha256'], json.loads(row['payload_json']), row['status'])
                for row in rows]

    def checkpoint(self, checkpoint_id: str) -> Checkpoint:
        with self._connect() as db:
            row = db.execute("SELECT * FROM strategy_approval_decisions WHERE checkpoint_id=?", (checkpoint_id,)).fetchone()
        if not row:
            raise KeyError(checkpoint_id)
        return Checkpoint(row["checkpoint_id"], row["operation_id"], row["kind"], row["subject_sha256"], json.loads(row["payload_json"]), row["status"])

    def approve(self, operation_id: str, checkpoint_id: str, subject_sha256: str) -> Checkpoint:
        checkpoint = self.checkpoint(checkpoint_id)
        if checkpoint.operation_id != operation_id or checkpoint.subject_sha256 != subject_sha256:
            raise StaleDecision("approval is not bound to the pending subject")
        if checkpoint.status == "ACCEPTED":
            return checkpoint
        with self._connect() as db:
            db.execute("UPDATE strategy_approval_decisions SET status='ACCEPTED',decided_at_ms=? WHERE checkpoint_id=? AND status='PENDING'", (int(time.time()*1000), checkpoint_id))
            db.execute("UPDATE strategy_approval_operations SET status='READY' WHERE operation_id=?", (operation_id,))
        return self.checkpoint(checkpoint_id)

    def record_receipt(self, operation_id: str, kind: str, subject_sha256: str, payload: dict[str, Any]) -> None:
        with self._connect() as db:
            db.execute("INSERT OR IGNORE INTO strategy_approval_receipts(operation_id,kind,subject_sha256,payload_json,created_at_ms) VALUES(?,?,?,?,?)", (operation_id, kind, subject_sha256, canonical_json(payload), int(time.time()*1000)))

    def receipts(self, operation_id: str) -> list[dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute("SELECT * FROM strategy_approval_receipts WHERE operation_id=? ORDER BY id", (operation_id,)).fetchall()
        return [dict(row) | {"payload": json.loads(row["payload_json"])} for row in rows]

    @staticmethod
    def _stage_run(row: sqlite3.Row) -> StageRun:
        return StageRun(**{key: row[key] for key in StageRun.__dataclass_fields__})

    def claim_stage_run(
        self, operation_id: str, candidate_id: str, stage: str, plan_sha256: str,
        input_sha256: str, producer_id: str, artifact_path: str, *, now_ms: int,
        lease_ms: int, owner: tuple[int, float] | None = None, probe: Any = None,
        screening_in_process: bool = False,
    ) -> tuple[StageRun, bool]:
        """Claim one durable producer slot; a live same binding observes its owner."""
        if self.get(operation_id).validated_candidate_id != candidate_id:
            raise BindingConflict("stage run candidate conflicts with operation")
        binding = (operation_id, candidate_id, stage, plan_sha256, input_sha256, producer_id, artifact_path)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                """SELECT * FROM strategy_approval_stage_runs WHERE operation_id=? AND candidate_id=?
                   AND stage=? ORDER BY created_at_ms DESC""", binding[:3],
            ).fetchall()
            for row in rows:
                current = self._stage_run(row)
                if current.status == "RUNNING" and current.lease_expires_at_ms > now_ms:
                    if (current.plan_sha256, current.input_sha256, current.producer_id, current.artifact_path) == binding[3:]:
                        return current, False
                    raise BindingConflict("a different live stage binding already owns this stage")
                if current.status == "RUNNING":
                    if stage == "bundle_screening":
                        # The original producer must have declared containment; a
                        # replacement cannot retroactively assert it.
                        if not (row["screening_in_process"] and screening_in_process
                                and self._owner_gone(row, probe)):
                            return current, False
                    changed = db.execute(
                        "UPDATE strategy_approval_stage_runs SET status=? WHERE stage_run_id=? AND status='RUNNING' AND lease_expires_at_ms<=?",
                        (f'SUPERSEDED:{current.stage_run_id}', current.stage_run_id, now_ms),
                    ).rowcount
                    if changed != 1:
                        raise StaleDecision("stage run lease changed while claiming")
            run_id = str(uuid.uuid4())
            db.execute(
                """INSERT INTO strategy_approval_stage_runs
                   (stage_run_id,operation_id,candidate_id,stage,plan_sha256,input_sha256,producer_id,artifact_path,artifact_sha256,status,lease_expires_at_ms,created_at_ms,completed_at_ms,owner_pid,owner_created_at,screening_in_process)
                   VALUES (?,?,?,?,?,?,?,?,NULL,'RUNNING',?,?,NULL,?,?,?)""",
                (run_id, *binding, now_ms + lease_ms, now_ms, *(owner or (None, None)), int(screening_in_process)),
            )
        return self.stage_run(run_id), True

    @staticmethod
    def _owner_gone(row: sqlite3.Row, probe: Any) -> bool:
        if row["owner_pid"] is None or row["owner_created_at"] is None or probe is None:
            return False
        try:
            identity = probe.identity(row["owner_pid"])
            return not identity.alive or (identity.created_at is not None and
                                           identity.created_at != row["owner_created_at"])
        except Exception:
            return False

    def operator_release_stage_run(self, stage_run_id: str, confirm_no_screening: bool = False, *, probe: Any = None) -> dict[str, Any]:
        from backend_nautilus.campaign.process_identity import SystemProcessProbe
        if confirm_no_screening is not True:
            raise ValueError("explicit confirmation that screening stopped is required")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM strategy_approval_stage_runs WHERE stage_run_id=?", (stage_run_id,)).fetchone()
            if row is None:
                raise KeyError(stage_run_id)
            if row["stage"] != "bundle_screening" or row["status"] != "RUNNING":
                raise ValueError("no running bundle screening claim")
            legacy = row["owner_pid"] is None and row["owner_created_at"] is None
            if not legacy and not self._owner_gone(row, probe or SystemProcessProbe()):
                raise ValueError("owner is alive or identity cannot be proven gone")
            payload = {"stage_run_id": stage_run_id, "confirm_no_screening": True,
                       "owner_pid": row["owner_pid"], "owner_created_at": row["owner_created_at"],
                       "owner_proof": "legacy_unknown" if legacy else "owner_gone"}
            db.execute("UPDATE strategy_approval_stage_runs SET status=? WHERE stage_run_id=?", (f'RELEASED:{stage_run_id}', stage_run_id))
            db.execute("INSERT INTO strategy_approval_receipts(operation_id,kind,subject_sha256,payload_json,created_at_ms) VALUES(?,?,?,?,?)",
                       (row["operation_id"], "bundle_screening_operator_release", sha256_json(payload), canonical_json(payload), int(time.time()*1000)))
        return payload

    def running_screening_stage(self, operation_id: str) -> str:
        with self._connect() as db:
            rows = db.execute("SELECT stage_run_id FROM strategy_approval_stage_runs WHERE operation_id=? AND stage='bundle_screening' AND status='RUNNING'", (operation_id,)).fetchall()
        if len(rows) != 1:
            raise ValueError("expected exactly one running bundle screening claim")
        return rows[0][0]

    def stage_run(self, stage_run_id: str) -> StageRun:
        with self._connect() as db:
            row = db.execute("SELECT * FROM strategy_approval_stage_runs WHERE stage_run_id=?", (stage_run_id,)).fetchone()
        if row is None:
            raise KeyError(stage_run_id)
        return self._stage_run(row)

    def renew_stage_run(self, stage_run_id: str, now_ms: int, lease_ms: int) -> None:
        if lease_ms <= 0:
            raise ValueError('lease must be positive')
        with self._connect() as db:
            changed = db.execute("UPDATE strategy_approval_stage_runs SET lease_expires_at_ms=? WHERE stage_run_id=? AND status='RUNNING'", (now_ms + lease_ms, stage_run_id)).rowcount
            if changed != 1:
                raise StaleDecision('stage run is no longer runnable')

    def release_stage_run(self, stage_run_id: str) -> None:
        with self._connect() as db:
            db.execute("UPDATE strategy_approval_stage_runs SET status=? WHERE stage_run_id=? AND status='RUNNING'",
                       (f'RELEASED:{stage_run_id}', stage_run_id))

    def complete_stage_run(self, stage_run_id: str, artifact_sha256: str, *, now_ms: int,
                           receipt: tuple[str, str, dict[str, Any]] | None = None) -> StageRun:
        with self._connect() as db:
            changed = db.execute(
                """UPDATE strategy_approval_stage_runs SET status='COMPLETE',artifact_sha256=?,completed_at_ms=?
                   WHERE stage_run_id=? AND status='RUNNING'""",
                (artifact_sha256, now_ms, stage_run_id),
            ).rowcount
            if changed != 1:
                raise StaleDecision("stage run is no longer runnable")
            if receipt is not None:
                kind, subject, payload = receipt
                db.execute("""INSERT OR IGNORE INTO strategy_approval_receipts
                    (operation_id,kind,subject_sha256,payload_json,created_at_ms)
                    SELECT operation_id,?,?,?,? FROM strategy_approval_stage_runs WHERE stage_run_id=?""",
                    (kind, subject, canonical_json(payload), now_ms, stage_run_id))
        return self.stage_run(stage_run_id)
