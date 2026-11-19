"""Durable campaign stage ownership with conservative process recovery."""
from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from dataclasses import dataclass

from backend_nautilus.campaign.process_identity import ProbeError
from backend_nautilus.campaign.store import CampaignStore, _open_db


class StageRunError(RuntimeError):
    """The requested transition is not authorized or cannot be proven safe."""


@dataclass(frozen=True)
class ClaimResult:
    run: dict | None
    acquired: bool
    reason: str


class StageRunStore:
    def __init__(self, db_path, clock, probe):
        self.db_path, self.clock, self.probe = str(db_path), clock, probe
        with CampaignStore(self.db_path) as store:
            store.ensure_schema()

    @contextmanager
    def _transaction(self):
        conn = _open_db(self.db_path)
        try:
            conn.execute('BEGIN IMMEDIATE')
            try:
                yield conn
                conn.execute('COMMIT')
            except BaseException:
                conn.execute('ROLLBACK')
                raise
        finally:
            conn.close()

    def _observed(self, pid, created_at):
        if pid is None:
            return 'gone'
        identity = self.probe.identity(pid)
        if not identity.alive:
            return 'gone'
        if identity.created_at is None or created_at is None:
            raise ProbeError('creation time unavailable')
        return 'alive' if identity.created_at == created_at else 'gone'

    def claim(self, campaign_id, candidate_id, stage, plan_sha256, input_sha256,
              owner_id, lease_ms, deadline_ms=None):
        if lease_ms <= 0 or not all((campaign_id, candidate_id, stage, plan_sha256, input_sha256, owner_id)):
            raise ValueError('invalid claim')
        now = self.clock()
        with self._transaction() as conn:
            complete = conn.execute("SELECT * FROM campaign_stage_runs WHERE campaign_id=? AND candidate_id=? AND stage=? AND plan_sha256=? AND input_sha256=? AND status='COMPLETE' ORDER BY attempt DESC LIMIT 1", (campaign_id, candidate_id, stage, plan_sha256, input_sha256)).fetchone()
            if complete:
                return ClaimResult(dict(complete), False, 'already_complete')
            row = conn.execute("SELECT * FROM campaign_stage_runs WHERE candidate_id=? AND stage=? AND status IN ('SPAWNING','RUNNING')", (candidate_id, stage)).fetchone()
            proof = None
            if row:
                try:
                    owner = self._observed(row['owner_pid'], row['owner_created_at'])
                    if owner == 'alive':
                        reason = 'deadline_exceeded' if row['deadline_at_ms'] is not None and now >= row['deadline_at_ms'] else 'in_progress'
                        return ClaimResult(dict(row), False, reason)
                    if row['status'] == 'SPAWNING':
                        return ClaimResult(dict(row), False, 'spawn_ambiguous')
                    child = self._observed(row['child_pid'], row['child_created_at'])
                    if child == 'alive':
                        return ClaimResult(dict(row), False, 'orphan_child_running')
                    proof = {'owner': {'pid': row['owner_pid'], 'created_at': row['owner_created_at'], 'observed': owner}, 'child': {'pid': row['child_pid'], 'created_at': row['child_created_at'], 'observed': child}, 'at_ms': now}
                except ProbeError:
                    return ClaimResult(dict(row), False, 'identity_unknown')
            try:
                pid, identity = self.probe.current_identity()
                if not identity.alive or identity.created_at is None:
                    raise ProbeError('current process identity unavailable')
            except ProbeError:
                return ClaimResult(dict(row) if row else None, False, 'identity_unknown')
            if row:
                conn.execute("UPDATE campaign_stage_runs SET status='ABANDONED', completed_at_ms=?, recovery_proof_json=? WHERE run_id=?", (now, json.dumps(proof, sort_keys=True), row['run_id']))
            attempt = conn.execute('SELECT COALESCE(MAX(attempt),0)+1 FROM campaign_stage_runs WHERE candidate_id=? AND stage=?', (candidate_id, stage)).fetchone()[0]
            run_id = uuid.uuid4().hex
            conn.execute("INSERT INTO campaign_stage_runs (run_id,campaign_id,candidate_id,stage,plan_sha256,input_sha256,status,owner_id,owner_pid,owner_created_at,heartbeat_at_ms,lease_expires_at_ms,deadline_at_ms,attempt,created_at_ms) VALUES (?,?,?,?,?,?,'SPAWNING',?,?,?,?,?,?,?,?)", (run_id, campaign_id, candidate_id, stage, plan_sha256, input_sha256, owner_id, pid, identity.created_at, now, now + lease_ms, deadline_ms, attempt, now))
            result = conn.execute('SELECT * FROM campaign_stage_runs WHERE run_id=?', (run_id,)).fetchone()
            return ClaimResult(dict(result), True, 'acquired')

    def _owned(self, conn, run_id, owner_id):
        row = conn.execute('SELECT * FROM campaign_stage_runs WHERE run_id=?', (run_id,)).fetchone()
        if not row or row['owner_id'] != owner_id or row['status'] not in ('SPAWNING', 'RUNNING'):
            raise StageRunError('run is not active or owned')
        try:
            pid, identity = self.probe.current_identity()
            if pid != row['owner_pid'] or not identity.alive or identity.created_at is None or identity.created_at != row['owner_created_at']:
                raise StageRunError('process is not the owner')
        except ProbeError as exc:
            raise StageRunError('owner identity unknown') from exc
        return row

    def mark_spawned(self, run_id, owner_id, child_pid, child_created_at):
        if not child_pid or child_created_at is None:
            raise ValueError('child identity required')
        with self._transaction() as conn:
            row = self._owned(conn, run_id, owner_id)
            if row['status'] != 'SPAWNING':
                raise StageRunError('run already spawned')
            conn.execute("UPDATE campaign_stage_runs SET status='RUNNING', child_pid=?, child_created_at=? WHERE run_id=?", (child_pid, child_created_at, run_id))

    def heartbeat(self, run_id, owner_id, lease_ms):
        if lease_ms <= 0:
            raise ValueError('lease must be positive')
        with self._transaction() as conn:
            self._owned(conn, run_id, owner_id)
            now = self.clock()
            conn.execute('UPDATE campaign_stage_runs SET heartbeat_at_ms=?, lease_expires_at_ms=? WHERE run_id=?', (now, now + lease_ms, run_id))

    def _finish(self, run_id, owner_id, status, evidence_ref=None):
        with self._transaction() as conn:
            self._owned(conn, run_id, owner_id)
            conn.execute('UPDATE campaign_stage_runs SET status=?, completed_at_ms=?, evidence_ref=? WHERE run_id=?', (status, self.clock(), evidence_ref, run_id))

    def complete(self, run_id, owner_id, evidence_ref=None):
        self._finish(run_id, owner_id, 'COMPLETE', evidence_ref)

    def fail(self, run_id, owner_id):
        self._finish(run_id, owner_id, 'FAILED')

    def release(self, run_id, owner_id):
        self._finish(run_id, owner_id, 'RELEASED')

    def operator_release(self, run_id, confirm_no_child):
        if confirm_no_child is not True:
            raise StageRunError('confirmation required')
        with self._transaction() as conn:
            row = conn.execute('SELECT * FROM campaign_stage_runs WHERE run_id=?', (run_id,)).fetchone()
            if not row or row['status'] not in ('SPAWNING', 'RUNNING'):
                raise StageRunError('run is not active')
            try:
                if self._observed(row['owner_pid'], row['owner_created_at']) == 'alive':
                    raise StageRunError('owner still alive')
            except ProbeError as exc:
                raise StageRunError('owner identity unknown') from exc
            now = self.clock()
            proof = json.dumps({'operator_asserted_no_child': True, 'at_ms': now}, sort_keys=True)
            conn.execute("UPDATE campaign_stage_runs SET status='ABANDONED', completed_at_ms=?, recovery_proof_json=? WHERE run_id=?", (now, proof, run_id))

    def list_runs(self, candidate_id=None):
        conn = _open_db(self.db_path, read_only=True)
        try:
            if candidate_id is None:
                rows = conn.execute('SELECT * FROM campaign_stage_runs ORDER BY rowid').fetchall()
            else:
                rows = conn.execute('SELECT * FROM campaign_stage_runs WHERE candidate_id=? ORDER BY rowid', (candidate_id,)).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()
