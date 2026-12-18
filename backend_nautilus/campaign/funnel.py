"""Frozen, non-financial finalist selection and sequential Replay decisions."""
import json
import hashlib
from pathlib import Path

from backend_nautilus.campaign.maker_replay import cribado_activity_count, is_maker_screening
from backend_nautilus.campaign.store import CampaignStore, _open_db
from backend_nautilus.campaign.stage_runs import verified_dual_replay


class FunnelConflict(ValueError):
    """The funnel's immutable configuration conflicts with the request."""


class FunnelNotReady(ValueError):
    def __init__(self, pending_ids):
        self.pending_ids = pending_ids
        super().__init__(f'Cribado pending: {pending_ids}')


class OutOfOrderAttempt(ValueError):
    pass


class NonDecisive(ValueError):
    pass


_DDL = (
    '''CREATE TABLE IF NOT EXISTS campaign_funnels (
        campaign_id TEXT PRIMARY KEY, policy_version TEXT NOT NULL, shortlist_k INTEGER NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('OPEN','FROZEN','WINNER','NONE_PASS')),
        frozen_at_ms INTEGER, winner_candidate_id TEXT, version INTEGER NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS campaign_funnel_members (
        campaign_id TEXT NOT NULL, position INTEGER NOT NULL, candidate_id TEXT NOT NULL,
        activity_trades INTEGER NOT NULL, cribado_gate_result_id INTEGER NOT NULL,
        cribado_artifact_sha256 TEXT, PRIMARY KEY(campaign_id, position),
        UNIQUE(campaign_id, candidate_id))''',
    """CREATE TABLE IF NOT EXISTS campaign_funnel_boundaries (
        campaign_id TEXT PRIMARY KEY, frozen_after_gate_id INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS campaign_funnel_discards (
        campaign_id TEXT NOT NULL, candidate_id TEXT NOT NULL, reason TEXT NOT NULL,
        discarded_at_ms INTEGER NOT NULL, PRIMARY KEY(campaign_id, candidate_id))""",
    '''CREATE TABLE IF NOT EXISTS campaign_funnel_events (
        campaign_id TEXT NOT NULL, position INTEGER NOT NULL, candidate_id TEXT NOT NULL,
        replay_gate_result_id INTEGER NOT NULL, verdict TEXT NOT NULL,
        artifact_sha256 TEXT, recorded_at_ms INTEGER NOT NULL,
        UNIQUE(campaign_id, position, verdict))''',
    '''CREATE TABLE IF NOT EXISTS campaign_funnel_attempts (
        campaign_id TEXT NOT NULL, position INTEGER NOT NULL, candidate_id TEXT NOT NULL,
        replay_gate_result_id INTEGER NOT NULL, verdict TEXT NOT NULL,
        artifact_sha256 TEXT, recorded_at_ms INTEGER NOT NULL, UNIQUE(campaign_id, position))''',
)


def _current(conn, campaign_id):
    return conn.execute('''SELECT m.* FROM campaign_funnel_members m
        LEFT JOIN campaign_funnel_attempts a ON a.campaign_id=m.campaign_id AND a.position=m.position
        JOIN campaign_funnels f ON f.campaign_id=m.campaign_id
        WHERE m.campaign_id=? AND f.status='FROZEN' AND a.position IS NULL
        ORDER BY m.position LIMIT 1''', (campaign_id,)).fetchone()


def _has_marker(gate, position, boundary):
    try:
        marker = json.loads(gate['details_json'])['funnel_decisive']
        return (isinstance(marker, dict) and type(marker.get('position')) is int
                and type(marker.get('frozen_after_gate_id')) is int
                and marker['position'] == position and marker['frozen_after_gate_id'] == boundary)
    except (ValueError, TypeError, KeyError):
        return False


class FunnelStore:
    def __init__(self, db_path):
        self.db_path = str(db_path)
        conn = _open_db(self.db_path)
        try:
            for ddl in _DDL:
                conn.execute(ddl)
        finally:
            conn.close()

    def open_funnel(self, campaign_id, shortlist_k=2):
        if type(shortlist_k) is not int or shortlist_k < 1:
            raise ValueError('shortlist_k must be a positive integer')
        conn = _open_db(self.db_path)
        try:
            conn.execute('BEGIN IMMEDIATE')
            if not conn.execute('SELECT 1 FROM campaigns WHERE campaign_id=?', (campaign_id,)).fetchone():
                raise KeyError(campaign_id)
            row = conn.execute('SELECT shortlist_k FROM campaign_funnels WHERE campaign_id=?', (campaign_id,)).fetchone()
            if row and row['shortlist_k'] != shortlist_k:
                raise FunnelConflict('shortlist_k differs from existing funnel')
            if not row:
                stage_table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_stage_runs'").fetchone()
                if stage_table and conn.execute("""SELECT 1 FROM campaign_stage_runs r
                    JOIN campaign_candidates c ON c.campaign_id=r.campaign_id AND c.candidate_id=r.candidate_id
                    WHERE c.campaign_id=? AND r.stage IN ('replay','oos')
                    AND r.status IN ('SPAWNING','RUNNING') LIMIT 1""", (campaign_id,)).fetchone():
                    raise FunnelConflict('stage in flight')
                if conn.execute("SELECT 1 FROM campaign_oos_looks WHERE campaign_id=?", (campaign_id,)).fetchone() or conn.execute("SELECT 1 FROM campaign_gate_results WHERE campaign_id=? AND gate_id='replay'", (campaign_id,)).fetchone():
                    raise FunnelConflict('campaign already revealed OOS or attempted Replay')
                conn.execute("INSERT INTO campaign_funnels VALUES (?, 'funnel-v1', ?, 'OPEN', NULL, NULL, 1)", (campaign_id, shortlist_k))
            conn.execute('COMMIT')
        except BaseException:
            conn.execute('ROLLBACK')
            raise
        finally:
            conn.close()

    def _freeze(self, conn, campaign_id, now_ms):
        funnel = conn.execute('SELECT * FROM campaign_funnels WHERE campaign_id=?', (campaign_id,)).fetchone()
        if funnel is None:
            raise KeyError(campaign_id)
        if funnel['status'] != 'OPEN':
            return
        candidates = conn.execute('SELECT candidate_id, state FROM campaign_candidates WHERE campaign_id=? ORDER BY candidate_id', (campaign_id,)).fetchall()
        pending, eligible = [], []
        for candidate in candidates:
            cid = candidate['candidate_id']
            if conn.execute('SELECT 1 FROM campaign_funnel_discards WHERE campaign_id=? AND candidate_id=?', (campaign_id, cid)).fetchone():
                continue
            if candidate['state'] == 'CANDIDATE_REJECTED':
                conn.execute('INSERT OR IGNORE INTO campaign_funnel_discards VALUES (?,?,?,?)',
                             (campaign_id, cid, 'terminal rejected', now_ms))
                continue
            gate = conn.execute("SELECT * FROM campaign_gate_results WHERE campaign_id=? AND candidate_id=? AND gate_id='cribado' ORDER BY id DESC LIMIT 1", (campaign_id, cid)).fetchone()
            if gate is None:
                pending.append(cid)
                continue
            if gate['verdict'] in ('INCONCLUSIVE', 'ENGINE_ERROR'):
                pending.append(cid)
                continue
            if gate['verdict'] != 'PASS':
                continue
            try:
                data = Path(gate['artifact_path']).read_bytes()
                if hashlib.sha256(data).hexdigest() != gate['artifact_sha256']:
                    raise ValueError('hash mismatch')
                payload = json.loads(data)
                activity = cribado_activity_count(payload)
                if type(activity) is not int or activity < 0 or (activity == 0 and is_maker_screening(payload)):
                    raise ValueError('invalid Cribado activity count')
            except (OSError, TypeError, ValueError, KeyError, UnicodeError):
                conn.execute('INSERT OR IGNORE INTO campaign_funnel_discards VALUES (?,?,?,?)',
                             (campaign_id, cid, 'unverifiable Cribado artifact', now_ms))
                continue
            eligible.append((activity, cid, gate['id'], gate['artifact_sha256']))
        if pending:
            raise FunnelNotReady(pending)
        boundary = conn.execute('SELECT COALESCE(MAX(id),0) FROM campaign_gate_results WHERE campaign_id=?', (campaign_id,)).fetchone()[0]
        conn.execute('INSERT INTO campaign_funnel_boundaries VALUES (?,?)', (campaign_id, boundary))
        eligible.sort(key=lambda item: (-item[0], item[1]))
        for pos, (activity, cid, gid, sha) in enumerate(eligible[:funnel['shortlist_k']], 1):
            conn.execute('INSERT INTO campaign_funnel_members VALUES (?,?,?,?,?,?)', (campaign_id, pos, cid, activity, gid, sha))
        conn.execute('UPDATE campaign_funnels SET status=?, frozen_at_ms=?, version=version+1 WHERE campaign_id=?',
                     ('FROZEN' if eligible else 'NONE_PASS', now_ms, campaign_id))

    def freeze(self, campaign_id, now_ms):
        conn = _open_db(self.db_path)
        try:
            conn.execute('BEGIN IMMEDIATE')
            self._freeze(conn, campaign_id, now_ms)
            conn.execute('COMMIT')
        except BaseException:
            conn.execute('ROLLBACK')
            raise
        finally:
            conn.close()

    def reconcile(self, campaign_id, now_ms):
        conn = _open_db(self.db_path)
        try:
            conn.execute('BEGIN IMMEDIATE')
            try:
                self._freeze(conn, campaign_id, now_ms)
            except FunnelNotReady:
                pass
            rejected = conn.execute("""SELECT m.position, m.candidate_id FROM campaign_funnels f
                JOIN campaign_candidates c ON c.campaign_id=f.campaign_id AND c.candidate_id=f.winner_candidate_id
                JOIN campaign_funnel_members m ON m.campaign_id=f.campaign_id AND m.candidate_id=c.candidate_id
                WHERE f.campaign_id=? AND f.status='WINNER' AND c.state='CANDIDATE_REJECTED'
                AND NOT EXISTS (SELECT 1 FROM campaign_oos_looks o WHERE o.campaign_id=f.campaign_id)""", (campaign_id,)).fetchone()
            if rejected:
                boundary = conn.execute('SELECT COALESCE(MAX(id),0) FROM campaign_gate_results WHERE campaign_id=?', (campaign_id,)).fetchone()[0]
                conn.execute("INSERT INTO campaign_funnel_events VALUES (?,?,?,?,?,?,?)",
                             (campaign_id, rejected['position'], rejected['candidate_id'], boundary, 'REJECTED_DOWNSTREAM', None, now_ms))
                conn.execute('UPDATE campaign_funnel_boundaries SET frozen_after_gate_id=? WHERE campaign_id=?', (boundary, campaign_id))
                conn.execute("UPDATE campaign_funnels SET status='FROZEN', winner_candidate_id=NULL, version=version+1 WHERE campaign_id=?", (campaign_id,))
                if _current(conn, campaign_id) is None:
                    conn.execute("UPDATE campaign_funnels SET status='NONE_PASS' WHERE campaign_id=?", (campaign_id,))
            while True:
                member = _current(conn, campaign_id)
                if member is None:
                    break
                boundary = self._boundary(conn, campaign_id, member['position'])
                gates = conn.execute("""SELECT g.* FROM campaign_gate_results g
                    WHERE g.campaign_id=? AND g.candidate_id=? AND g.gate_id='replay'
                    AND g.verdict IN ('PASS','FAIL') AND g.artifact_sha256 IS NOT NULL AND g.id>?
                    AND EXISTS (SELECT 1 FROM campaign_transitions t WHERE t.gate_result_id=g.id
                        AND t.campaign_id=g.campaign_id AND t.candidate_id=g.candidate_id)
                    ORDER BY g.id""", (campaign_id, member['candidate_id'], boundary)).fetchall()
                gate = next((g for g in gates if _has_marker(g, member['position'], boundary)), None)
                if gate is None:
                    state = conn.execute('SELECT state FROM campaign_candidates WHERE campaign_id=? AND candidate_id=?', (campaign_id, member['candidate_id'])).fetchone()
                    if state and state['state'] == 'CANDIDATE_REJECTED':
                        skip_boundary = conn.execute('SELECT COALESCE(MAX(id),0) FROM campaign_gate_results WHERE campaign_id=?', (campaign_id,)).fetchone()[0]
                        conn.execute('INSERT INTO campaign_funnel_attempts VALUES (?,?,?,?,?,?,?)',
                                     (campaign_id, member['position'], member['candidate_id'], skip_boundary, 'SKIPPED', None, now_ms))
                        if _current(conn, campaign_id) is None:
                            conn.execute("UPDATE campaign_funnels SET status='NONE_PASS', version=version+1 WHERE campaign_id=?", (campaign_id,))
                        continue
                    break
                self._record_attempt(conn, campaign_id, gate['id'], now_ms)
            conn.execute('COMMIT')
        except BaseException:
            conn.execute('ROLLBACK')
            raise
        finally:
            conn.close()

    def next_decisive(self, campaign_id):
        conn = _open_db(self.db_path, read_only=True)
        try:
            row = _current(conn, campaign_id)
            return dict(row) if row else None
        finally:
            conn.close()

    def _boundary(self, conn, campaign_id, position):
        row = conn.execute('SELECT frozen_after_gate_id FROM campaign_funnel_boundaries WHERE campaign_id=?', (campaign_id,)).fetchone()
        if row is None:
            raise FunnelConflict('missing freeze boundary')
        previous = conn.execute("SELECT COALESCE(MAX(replay_gate_result_id),0) FROM campaign_funnel_attempts WHERE campaign_id=? AND position<?", (campaign_id, position)).fetchone()[0]
        return max(row[0], previous)

    def discard(self, campaign_id, candidate_id, reason, now_ms):
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError('reason required')
        conn = _open_db(self.db_path)
        try:
            conn.execute('BEGIN IMMEDIATE')
            funnel = conn.execute('SELECT status FROM campaign_funnels WHERE campaign_id=?', (campaign_id,)).fetchone()
            if not funnel or funnel['status'] != 'OPEN':
                raise FunnelConflict('discard requires an open funnel')
            if not conn.execute('SELECT 1 FROM campaign_candidates WHERE campaign_id=? AND candidate_id=?', (campaign_id, candidate_id)).fetchone():
                raise KeyError(candidate_id)
            conn.execute('INSERT INTO campaign_funnel_discards VALUES (?,?,?,?)', (campaign_id, candidate_id, reason, now_ms))
            conn.execute('COMMIT')
        except BaseException:
            conn.execute('ROLLBACK')
            raise
        finally:
            conn.close()

    def _record_attempt(self, conn, campaign_id, replay_gate_result_id, now_ms):
        gate = conn.execute("SELECT * FROM campaign_gate_results WHERE id=? AND campaign_id=? AND gate_id='replay'", (replay_gate_result_id, campaign_id)).fetchone()
        if gate is None:
            raise ValueError('replay gate result not found for campaign')
        candidate_id, verdict, artifact_sha256 = gate['candidate_id'], gate['verdict'], gate['artifact_sha256']
        # Idempotente: si `reconcile` (u otro proceso) ya registro ESTE mismo gate
        # result, el fast-path post-apply es un no-op en vez de fallar.
        if conn.execute('SELECT 1 FROM campaign_funnel_attempts WHERE campaign_id=? AND replay_gate_result_id=? AND verdict != \'SKIPPED\'',
                        (campaign_id, replay_gate_result_id)).fetchone():
            return
        member = _current(conn, campaign_id)
        if not member or member['candidate_id'] != candidate_id:
            raise OutOfOrderAttempt(candidate_id)
        if verdict in ('INCONCLUSIVE', 'ENGINE_ERROR'):
            raise NonDecisive(verdict)
        if verdict not in ('PASS', 'FAIL'):
            raise ValueError('invalid verdict')
        boundary = self._boundary(conn, campaign_id, member['position'])
        if (not _has_marker(gate, member['position'], boundary) or not artifact_sha256 or replay_gate_result_id <= boundary
                or not conn.execute('SELECT 1 FROM campaign_transitions WHERE gate_result_id=? AND campaign_id=? AND candidate_id=?', (replay_gate_result_id, campaign_id, candidate_id)).fetchone()):
            raise NonDecisive('Replay lacks fresh transition-backed artifact')
        if verdict == 'PASS':
            # Use this transaction's connection: winner selection must not race
            # an absent or altered durable Replay receipt.
            view = object.__new__(CampaignStore)
            view._conn = conn
            view._db_path = self.db_path
            if not verified_dual_replay(view, campaign_id, candidate_id, replay_gate_result_id):
                raise NonDecisive('dual replay proof required')
        conn.execute('INSERT INTO campaign_funnel_attempts VALUES (?,?,?,?,?,?,?)',
                     (campaign_id, member['position'], candidate_id, replay_gate_result_id, verdict, artifact_sha256, now_ms))
        if verdict == 'PASS':
            conn.execute("UPDATE campaign_funnels SET status='WINNER', winner_candidate_id=?, version=version+1 WHERE campaign_id=?", (candidate_id, campaign_id))
        elif _current(conn, campaign_id) is None:
            conn.execute("UPDATE campaign_funnels SET status='NONE_PASS', version=version+1 WHERE campaign_id=?", (campaign_id,))

    def record_attempt(self, campaign_id, replay_gate_result_id, now_ms):
        conn = _open_db(self.db_path)
        try:
            conn.execute('BEGIN IMMEDIATE')
            self._record_attempt(conn, campaign_id, replay_gate_result_id, now_ms)
            conn.execute('COMMIT')
        except BaseException:
            conn.execute('ROLLBACK')
            raise
        finally:
            conn.close()

    def status(self, campaign_id, *, conn=None):
        owned = conn is None
        if owned:
            conn = _open_db(self.db_path, read_only=True)
        try:
            if owned:
                conn.execute('BEGIN')
            row = conn.execute('SELECT * FROM campaign_funnels WHERE campaign_id=?', (campaign_id,)).fetchone()
            members = conn.execute('SELECT * FROM campaign_funnel_members WHERE campaign_id=? ORDER BY position', (campaign_id,)).fetchall()
            attempts = conn.execute('''SELECT * FROM campaign_funnel_attempts WHERE campaign_id=?
                UNION ALL SELECT * FROM campaign_funnel_events WHERE campaign_id=? ORDER BY position, recorded_at_ms''', (campaign_id, campaign_id)).fetchall()
            discards = conn.execute('SELECT * FROM campaign_funnel_discards WHERE campaign_id=? ORDER BY candidate_id', (campaign_id,)).fetchall()
            return {'funnel': dict(row) if row else None, 'members': [dict(r) for r in members], 'attempts': [dict(r) for r in attempts], 'discards': [dict(r) for r in discards]}
        finally:
            if owned:
                conn.close()

    def is_oos_eligible(self, campaign_id, candidate_id):
        conn = _open_db(self.db_path, read_only=True)
        try:
            funnel = conn.execute('SELECT status, winner_candidate_id FROM campaign_funnels WHERE campaign_id=?', (campaign_id,)).fetchone()
            if funnel is None:
                return True
            if funnel['status'] != 'WINNER' or funnel['winner_candidate_id'] != candidate_id:
                return False
            candidate = conn.execute('SELECT state FROM campaign_candidates WHERE campaign_id=? AND candidate_id=?', (campaign_id, candidate_id)).fetchone()
            return candidate is not None and candidate['state'] != 'CANDIDATE_REJECTED'
        finally:
            conn.close()
