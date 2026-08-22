from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

from .contracts import BindingConflict, Checkpoint, Operation, StaleDecision, canonical_json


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
)


class ApprovalStore:
    def __init__(self, path: str | Path):
        self.path = str(path)
        with self._connect() as db:
            for ddl in DDL:
                db.execute(ddl)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def _operation(row: sqlite3.Row) -> Operation:
        return Operation(**{key: row[key] for key in Operation.__dataclass_fields__})

    def start(self, key: str, candidate_id: str, yaml_sha256: str) -> Operation:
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
                "INSERT INTO strategy_approval_operations VALUES (?,?,?,?,?,?,?,?,?)",
                (operation_id, key, candidate_id, yaml_sha256, "READY", "GENERATOR_VALIDATED", 0, now, now),
            )
        return self.get(operation_id)

    def get(self, operation_id: str) -> Operation:
        with self._connect() as db:
            row = db.execute("SELECT * FROM strategy_approval_operations WHERE operation_id=?", (operation_id,)).fetchone()
        if not row:
            raise KeyError(operation_id)
        return self._operation(row)

    def advance(self, operation_id: str, expected_version: int, state: str) -> Operation:
        now = int(time.time() * 1000)
        with self._connect() as db:
            changed = db.execute(
                "UPDATE strategy_approval_operations SET state=?,version=version+1,updated_at_ms=? WHERE operation_id=? AND version=?",
                (state, now, operation_id, expected_version),
            ).rowcount
        if changed != 1:
            raise StaleDecision("operation version changed")
        return self.get(operation_id)

    def await_owner(self, operation_id: str, kind: str, subject_sha256: str, payload: dict[str, Any]) -> Checkpoint:
        checkpoint_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{operation_id}:{kind}:{subject_sha256}"))
        with self._connect() as db:
            db.execute(
                "INSERT OR IGNORE INTO strategy_approval_decisions VALUES (?,?,?,?,?,'PENDING',NULL)",
                (checkpoint_id, operation_id, kind, subject_sha256, canonical_json(payload)),
            )
            db.execute("UPDATE strategy_approval_operations SET status='AWAITING_OWNER' WHERE operation_id=?", (operation_id,))
        return self.checkpoint(checkpoint_id)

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
