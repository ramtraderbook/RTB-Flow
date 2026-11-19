"""Frozen, non-financial finalist selection and sequential Replay decisions."""
import json

from backend_nautilus.campaign.store import _open_db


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


class FunnelStore:
    def __init__(self, db_path, prefilter=None):
        self.db_path = str(db_path)
        self.prefilter = prefilter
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
        candidates = conn.execute('SELECT candidate_id FROM campaign_candidates WHERE campaign_id=? ORDER BY candidate_id', (campaign_id,)).fetchall()
        pending, eligible = [], []
        for candidate in candidates:
            cid = candidate['candidate_id']
            gate = conn.execute("SELECT * FROM campaign_gate_results WHERE campaign_id=? AND candidate_id=? AND gate_id='cribado' ORDER BY id DESC LIMIT 1", (campaign_id, cid)).fetchone()
            if gate is None or gate['verdict'] not in ('PASS', 'FAIL', 'INCONCLUSIVE'):
                pending.append(cid)
                continue
            if gate['verdict'] != 'PASS':
                continue
            details = json.loads(gate['details_json'] or '{}')
            if self.prefilter is not None and not self.prefilter(cid, details):
                continue
            trades = details.get('total_trades', 0)
            if type(trades) is not int or trades < 0:
                trades = 0
            eligible.append((trades, cid, gate['id'], gate['artifact_sha256']))
        if pending:
            raise FunnelNotReady(pending)
        eligible.sort(key=lambda item: (-item[0], item[1]))
        for pos, (trades, cid, gid, sha) in enumerate(eligible[:funnel['shortlist_k']], 1):
            conn.execute('INSERT INTO campaign_funnel_members VALUES (?,?,?,?,?,?)', (campaign_id, pos, cid, trades, gid, sha))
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
            while True:
                member = _current(conn, campaign_id)
                if member is None:
                    break
                gate = conn.execute("SELECT id FROM campaign_gate_results WHERE campaign_id=? AND candidate_id=? AND gate_id='replay' AND verdict IN ('PASS','FAIL') ORDER BY id LIMIT 1", (campaign_id, member['candidate_id'])).fetchone()
                if gate is None:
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

    def _record_attempt(self, conn, campaign_id, replay_gate_result_id, now_ms):
        gate = conn.execute("SELECT * FROM campaign_gate_results WHERE id=? AND campaign_id=? AND gate_id='replay'", (replay_gate_result_id, campaign_id)).fetchone()
        if gate is None:
            raise ValueError('replay gate result not found for campaign')
        candidate_id, verdict, artifact_sha256 = gate['candidate_id'], gate['verdict'], gate['artifact_sha256']
        # Idempotente: si `reconcile` (u otro proceso) ya registro ESTE mismo gate
        # result, el fast-path post-apply es un no-op en vez de fallar.
        if conn.execute('SELECT 1 FROM campaign_funnel_attempts WHERE campaign_id=? AND replay_gate_result_id=?',
                        (campaign_id, replay_gate_result_id)).fetchone():
            return
        member = _current(conn, campaign_id)
        if not member or member['candidate_id'] != candidate_id:
            raise OutOfOrderAttempt(candidate_id)
        if verdict in ('INCONCLUSIVE', 'ENGINE_ERROR'):
            raise NonDecisive(verdict)
        if verdict not in ('PASS', 'FAIL'):
            raise ValueError('invalid verdict')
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

    def status(self, campaign_id):
        conn = _open_db(self.db_path, read_only=True)
        try:
            conn.execute('BEGIN')
            row = conn.execute('SELECT * FROM campaign_funnels WHERE campaign_id=?', (campaign_id,)).fetchone()
            members = conn.execute('SELECT * FROM campaign_funnel_members WHERE campaign_id=? ORDER BY position', (campaign_id,)).fetchall()
            attempts = conn.execute('SELECT * FROM campaign_funnel_attempts WHERE campaign_id=? ORDER BY position', (campaign_id,)).fetchall()
            return {'funnel': dict(row) if row else None, 'members': [dict(r) for r in members], 'attempts': [dict(r) for r in attempts]}
        finally:
            conn.close()

    def is_oos_eligible(self, campaign_id, candidate_id):
        funnel = self.status(campaign_id)['funnel']
        return funnel is None or (funnel['status'] == 'WINNER' and funnel['winner_candidate_id'] == candidate_id)
