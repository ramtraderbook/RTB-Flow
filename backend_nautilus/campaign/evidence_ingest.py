"""Ingest offline session claims; never launches or authenticates a session.

The earliest/latest trade entry timestamps are stored as timing bounds, not
proof of the actual session start/end. YAML hashes bind bytes, not parameters
which are absent from those bytes.
"""
from __future__ import annotations

import hashlib
import json
import ntpath
import os
import re
import sqlite3
import stat
import tempfile
from pathlib import Path

from backend_nautilus.campaign.gates.live_gates import (
    _date_str_to_epoch_ms, _entry_time_to_epoch_ms, _LIVE_TRADE_HISTORY_CAP,
    RESULT_CLASS_VALIDATED,
)
from backend_nautilus.campaign.library import get_config_candidate_link
from backend_nautilus.campaign.store import CampaignStore, _open_db
from backend_nautilus.campaign.evidence_signing import _verify_bytes


class EvidenceRejected(ValueError):
    """The supplied evidence cannot be bound to this candidate."""

    def __init__(self, reason, message=None, *, signing_cause=None):
        self.reason = reason
        allowed = {'key_unavailable', 'signing_failed', 'signing_disabled', 'signature_missing'}
        self.signing_cause = signing_cause if reason == 'unsigned' and signing_cause in allowed else None
        super().__init__(message or reason)


_DDL = '''CREATE TABLE IF NOT EXISTS campaign_ingested_evidence (
    evidence_id TEXT PRIMARY KEY, campaign_id TEXT NOT NULL, candidate_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('paper','testnet')), session_id TEXT NOT NULL,
    snapshot_sha256 TEXT NOT NULL, snapshot_copy_path TEXT NOT NULL, replay_copy_dir TEXT,
    session_started_ms INTEGER NOT NULL, session_ended_ms INTEGER NOT NULL, mode TEXT NOT NULL,
    ingested_at_ms INTEGER NOT NULL, signing_key_id TEXT)'''


def _safe_path(value, *, tree=False, session_tree=False):
    text = os.fspath(value)
    drive, tail = ntpath.splitdrive(text)
    parts = re.split(r'[\\/]+', tail)
    if (not text or '\x00' in text or text.startswith(('\\\\', '//'))
            or (drive and (not re.fullmatch(r'[A-Za-z]:', drive) or not tail.startswith(('\\', '/'))))
            or any(p in ('.', '..') or re.fullmatch(r'(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?', p.rstrip(' .'), re.I) for p in parts)):
        raise EvidenceRejected('invalid path')
    path = Path(os.path.abspath(text))
    def check(p):
        try:
            info = os.stat(p, follow_symlinks=False)
        except FileNotFoundError:
            return None
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise EvidenceRejected('path contains link or reparse point')
        return info
    try:
        for p in reversed((path, *path.parents)):
            check(p)
        pending, count = [path] if tree else [], 0
        while pending:
            current = pending.pop()
            info = check(current)
            if info is None or not stat.S_ISDIR(info.st_mode):
                continue
            with os.scandir(current) as entries:
                for entry in entries:
                    count += 1
                    if count > 100000:
                        raise EvidenceRejected('directory too large')
                    child = Path(entry.path)
                    if session_tree and current == path and entry.name == 'snapshot.json.signing_error.json':
                        continue
                    info = check(child)
                    if info is not None and stat.S_ISDIR(info.st_mode):
                        pending.append(child)
    except OSError as exc:
        raise EvidenceRejected('path cannot be safely inspected') from exc
    return path


def _identity(info):
    return info.st_dev, info.st_ino


def _checked_lstat(path):
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
        raise EvidenceRejected('path contains link or reparse point')
    return info


def _read_file(path, *, max_bytes=None):
    path = _safe_path(path)
    try:
        parents = [(p, _identity(_checked_lstat(p))) for p in reversed(path.parents)]
        before = _checked_lstat(path)
        if not stat.S_ISREG(before.st_mode) or (max_bytes is not None and before.st_size > max_bytes):
            raise EvidenceRejected('file cannot be safely read')
        fd = os.open(path, os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))
        with os.fdopen(fd, 'rb') as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or _identity(before) != _identity(opened):
                raise EvidenceRejected('file identity changed')
            raw = stream.read() if max_bytes is None else stream.read(max_bytes + 1)
            if max_bytes is not None and len(raw) > max_bytes:
                raise EvidenceRejected('file too large')
            if _identity(_checked_lstat(path)) != _identity(opened):
                raise EvidenceRejected('file identity changed')
        for parent, identity in parents:
            if _identity(_checked_lstat(parent)) != identity:
                raise EvidenceRejected('directory identity changed')
        return raw
    except OSError as exc:
        raise EvidenceRejected('path cannot be safely read') from exc


def _json_file(path, expected, *, max_bytes=None):
    try:
        raw = _read_file(path, max_bytes=max_bytes)
        value = json.loads(raw)
    except (OSError, ValueError, UnicodeError, RecursionError) as exc:
        if isinstance(exc, EvidenceRejected):
            raise
        raise EvidenceRejected('invalid evidence JSON') from exc
    if not isinstance(value, expected):
        raise EvidenceRejected('invalid evidence JSON')
    return raw, value


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _verified_signature(path, raw, expected_key_id=None):
    signature_path = path.with_name(path.name + '.sig')
    _safe_path(signature_path)
    if not signature_path.exists():
        raise EvidenceRejected('unsigned')
    signature = _read_file(signature_path)
    try:
        ok, reason = _verify_bytes(raw, signature, expected_key_id)
    except (OSError, ValueError) as exc:
        raise EvidenceRejected('signature verification unavailable') from exc
    if not ok:
        raise EvidenceRejected(reason)
    return signature


def _publish(root, digest, name, raw):
    directory = root / '.campaign_evidence' / digest
    _safe_path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    _safe_path(directory)
    dest = directory / name
    _safe_path(dest)
    if dest.exists():
        if _read_file(dest) != raw:
            raise EvidenceRejected('content-addressed artifact conflict')
        return dest
    # Atomic no-replace publication; verify both link identity and directory chain.
    parents = [(p, _identity(_checked_lstat(p))) for p in reversed((directory, *directory.parents))]
    with tempfile.NamedTemporaryFile(dir=directory, delete=True) as temp:
        temp.write(raw)
        temp.flush()
        os.fsync(temp.fileno())
        source_id = _identity(os.fstat(temp.fileno()))
        created = False
        try:
            try:
                os.link(temp.name, dest)
                created = True
            except FileExistsError:
                if _read_file(dest) != raw:
                    raise EvidenceRejected('content-addressed artifact conflict')
                return dest
            if _identity(_checked_lstat(dest)) != source_id:
                raise EvidenceRejected('published file identity changed')
            for parent, identity in parents:
                if _identity(_checked_lstat(parent)) != identity:
                    raise EvidenceRejected('publication directory identity changed')
            if not directory.resolve().is_relative_to(root.resolve()):
                raise EvidenceRejected('publication outside evidence root')
        except (OSError, ValueError) as exc:
            if created:
                try:
                    if _identity(os.lstat(dest)) == source_id:
                        os.unlink(dest)
                except OSError:
                    pass
            if isinstance(exc, EvidenceRejected):
                raise
            raise EvidenceRejected('publication cannot be safely verified') from exc
    return dest


class EvidenceIngestStore:
    def __init__(self, db_path):
        self.db_path = str(db_path)

    def records(self, campaign_id, candidate_id, kind=None):
        conn = _open_db(self.db_path, read_only=True)
        try:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_ingested_evidence'").fetchone():
                return []
            sql = 'SELECT * FROM campaign_ingested_evidence WHERE campaign_id=? AND candidate_id=?'
            args = [campaign_id, candidate_id]
            if kind is not None:
                if kind not in ('paper', 'testnet'):
                    raise EvidenceRejected('invalid kind')
                sql += ' AND kind=?'
                args.append(kind)
            return [dict(row) for row in conn.execute(sql + ' ORDER BY evidence_id', args)]
        finally:
            conn.close()

    def ingest(self, kind, campaign_id, candidate_id, session_dir, now_ms, replay_dir=None, *, evidence_root, supersede=None, supersede_reason=None, project=None):
        if kind not in ('paper', 'testnet'):
            raise EvidenceRejected('invalid kind')
        session = _safe_path(session_dir, tree=True, session_tree=True)
        root = _safe_path(evidence_root)
        if not session.is_dir():
            raise EvidenceRejected('session directory missing')
        _safe_path(session / 'snapshot.json')
        raw, snapshot = _json_file(session / 'snapshot.json', dict)
        try:
            signature = _verified_signature(session / 'snapshot.json', raw)
        except EvidenceRejected as exc:
            if exc.reason != 'unsigned':
                raise
            cause = 'signature_missing'
            block = snapshot.get('evidence_signing')
            if isinstance(block, dict):
                if isinstance(block.get('last_error'), str) and block['last_error']:
                    cause = 'signing_failed' if block.get('key_id') else 'key_unavailable'
                elif block.get('enabled') is False:
                    cause = 'signing_disabled'
            try:
                _, sidecar = _json_file(session / 'snapshot.json.signing_error.json', dict, max_bytes=65536)
                if (sidecar.get('schema') == 'rtb-signing-error-v1'
                        and sidecar.get('snapshot_sha256') == _digest(raw)
                        and isinstance(sidecar.get('error'), str) and sidecar['error']):
                    cause = 'signing_failed' if sidecar.get('key_id') else 'key_unavailable'
            except (EvidenceRejected, OSError, ValueError, RecursionError):
                pass
            raise EvidenceRejected('unsigned', 'unsigned: ' + cause.replace('_', ' '), signing_cause=cause) from exc
        signing_key_id = json.loads(signature)['key_id']
        if snapshot.get('status') != 'offline' or snapshot.get('mode') != kind:
            raise EvidenceRejected('session is not offline in requested mode')
        if kind == 'testnet':
            gate = snapshot.get('gate_status')
            if not isinstance(gate, dict) or gate.get('enabled') is not True or gate.get('dry_run') is not False:
                raise EvidenceRejected('testnet execution not enabled')
        session_id = snapshot.get('session_id')
        if not isinstance(session_id, str) or not session_id.strip():
            raise EvidenceRejected('session identity missing')
        trades = snapshot.get('trade_history')
        if not isinstance(trades, list) or len(trades) >= _LIVE_TRADE_HISTORY_CAP:
            raise EvidenceRejected('trade history incomplete')
        if not trades:
            raise EvidenceRejected('no trades to bind timing')
        if kind == 'testnet' and not any(isinstance(trade, dict) and trade.get('status') == 'CLOSED' for trade in trades):
            raise EvidenceRejected('testnet requires a closed trade')
        entries = []
        for trade in trades:
            entry = _entry_time_to_epoch_ms(trade.get('entry_time')) if isinstance(trade, dict) else None
            if entry is None:
                raise EvidenceRejected('invalid trade timestamp')
            entries.append(entry)
        if kind == 'paper' and replay_dir is None:
            raise EvidenceRejected('paper replay required')
        with CampaignStore(self.db_path, read_only=True) as store, store.read_snapshot():
            candidate = store.get_candidate_full(candidate_id)
            if not candidate or candidate['campaign_id'] != campaign_id or not candidate['yaml_sha256']:
                raise EvidenceRejected('candidate identity mismatch')
            rows = store._conn.execute(
                'SELECT config_id FROM campaign_strategy_links WHERE campaign_id=? AND candidate_id=?', (campaign_id, candidate_id)).fetchall()
            if len(rows) != 1:
                raise EvidenceRejected('candidate strategy binding unavailable')
            config_id = rows[0]['config_id']
            link = get_config_candidate_link(store, config_id, candidate_id)
            if not link or link['status'] != 'YAML_HASH_MATCH':
                raise EvidenceRejected('candidate strategy binding unavailable')
            strategy = 'campaign_' + _digest(json.dumps([config_id, campaign_id, candidate_id], ensure_ascii=True).encode('utf-8'))
            identity = {'campaign_id': campaign_id, 'candidate_id': candidate_id, 'strategy': strategy,
                        'strategy_yaml_sha256': candidate['yaml_sha256']}
            if any(snapshot.get(k) != v for k, v in identity.items()):
                raise EvidenceRejected('snapshot identity mismatch')
            transition = store._conn.execute("SELECT MAX(ts_ms) FROM campaign_transitions WHERE campaign_id=? AND candidate_id=? AND to_state='APPROVED_FOR_PAPER'", (campaign_id, candidate_id)).fetchone()[0]
            if transition is None or any(entry < transition for entry in entries):
                raise EvidenceRejected('trade precedes paper approval')
        metrics_raw = trades_raw = None
        if kind == 'paper':
            replay = _safe_path(replay_dir, tree=True)
            metrics_raw, metrics = _json_file(replay / 'metrics.json', dict)
            trades_raw, _ = _json_file(replay / 'trades.json', list)
            if metrics.get('result_class') != RESULT_CLASS_VALIDATED or metrics.get('strategy_yaml_sha256') != identity['strategy_yaml_sha256'] or metrics.get('strategy') != strategy:
                raise EvidenceRejected('replay identity or result class invalid')
            start = _date_str_to_epoch_ms(metrics.get('date_from'))
            end = _date_str_to_epoch_ms(metrics.get('date_to'))
            if start is None or end is None or start > end or any(not start <= entry < end + 86400000 for entry in entries):
                raise EvidenceRejected('replay window mismatch')
        digest = _digest(raw)
        conn = _open_db(self.db_path, create=False)
        try:
            conn.execute('BEGIN IMMEDIATE')
            conn.execute(_DDL)
            schema = conn.execute("SELECT sql FROM sqlite_master WHERE name='campaign_ingested_evidence'").fetchone()[0]
            if 'UNIQUE(campaign_id,candidate_id,kind,session_id)' in ''.join(schema.split()):
                conn.execute('ALTER TABLE campaign_ingested_evidence RENAME TO campaign_ingested_evidence_old')
                conn.execute(_DDL)
                old_columns = [row['name'] for row in conn.execute('PRAGMA table_info(campaign_ingested_evidence_old)')]
                if 'replay_files_json' in old_columns:
                    conn.execute('ALTER TABLE campaign_ingested_evidence ADD COLUMN replay_files_json TEXT')
                names = ','.join(old_columns)
                conn.execute(f'INSERT INTO campaign_ingested_evidence ({names}) SELECT {names} FROM campaign_ingested_evidence_old')
                conn.execute('DROP TABLE campaign_ingested_evidence_old')
            columns = {row['name'] for row in conn.execute('PRAGMA table_info(campaign_ingested_evidence)')}
            for name, typ in (('superseded_by', 'TEXT'), ('supersede_reason', 'TEXT'), ('superseded_at_ms', 'INTEGER')):
                if name not in columns:
                    conn.execute(f'ALTER TABLE campaign_ingested_evidence ADD COLUMN {name} {typ}')
            if 'replay_files_json' not in columns:
                conn.execute('ALTER TABLE campaign_ingested_evidence ADD COLUMN replay_files_json TEXT')
            if 'signing_key_id' not in columns:
                conn.execute('ALTER TABLE campaign_ingested_evidence ADD COLUMN signing_key_id TEXT')
            replay_files = ({'metrics.json': _digest(metrics_raw), 'trades.json': _digest(trades_raw)}
                            if metrics_raw is not None else None)
            existing = conn.execute('SELECT * FROM campaign_ingested_evidence WHERE campaign_id=? AND candidate_id=? AND kind=? AND session_id=? AND superseded_by IS NULL', (campaign_id, candidate_id, kind, session_id)).fetchone()
            if existing:
                if existing['signing_key_id'] != signing_key_id:
                    raise EvidenceRejected('key_mismatch')
                try:
                    previous_files = json.loads(existing['replay_files_json']) if kind == 'paper' else None
                except (TypeError, ValueError):
                    previous_files = None
                if existing['snapshot_sha256'] == digest and (kind != 'paper' or previous_files == replay_files):
                    result = dict(existing)
                    if project is not None:
                        result = project(conn, result)
                    conn.execute('COMMIT')
                    return result
                if kind != 'paper':
                    raise EvidenceRejected('session identity already ingested with different bytes')
                if supersede is None and existing['snapshot_sha256'] == digest:
                    raise EvidenceRejected('replay differs from the ingested replay; use --supersede EVIDENCE_ID --supersede-reason TEXT')
            active = conn.execute("SELECT * FROM campaign_ingested_evidence WHERE campaign_id=? AND candidate_id=? AND kind='paper' AND superseded_by IS NULL", (campaign_id, candidate_id)).fetchall() if kind == 'paper' else []
            if len(active) > 1:
                raise EvidenceRejected('paper evidence unavailable or ambiguous')
            if active:
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_stage_runs'").fetchone():
                    try:
                        busy = conn.execute("SELECT 1 FROM campaign_stage_runs WHERE campaign_id=? AND candidate_id=? AND stage='paper' AND status IN ('SPAWNING','RUNNING') LIMIT 1", (campaign_id, candidate_id)).fetchone()
                    except sqlite3.DatabaseError as exc:
                        raise EvidenceRejected('paper stage run cannot be inspected') from exc
                    if busy:
                        raise EvidenceRejected('paper stage run active; supersede refused')
                if supersede != active[0]['evidence_id'] or not isinstance(supersede_reason, str) or not supersede_reason.strip():
                    raise EvidenceRejected('active paper evidence exists; re-ingest with supersede=<evidence_id> and a reason')
                if conn.execute("SELECT 1 FROM campaign_gate_results WHERE campaign_id=? AND candidate_id=? AND gate_id='paper' AND verdict IN ('PASS','FAIL') LIMIT 1", (campaign_id, candidate_id)).fetchone():
                    raise EvidenceRejected('paper gate already evaluated; supersede refused')
            elif supersede is not None or supersede_reason is not None:
                raise EvidenceRejected('no active paper evidence to supersede')
            snapshot_path = _publish(root, digest, 'snapshot.json', raw)
            _publish(root, digest, 'snapshot.json.sig', signature)
            replay_path = None
            if metrics_raw is not None:
                replay_digest = _digest(metrics_raw + b'\0' + trades_raw)
                replay_path = _publish(root, replay_digest, 'metrics.json', metrics_raw).parent
                _publish(root, replay_digest, 'trades.json', trades_raw)
            evidence_id = _digest(json.dumps([campaign_id, candidate_id, kind, session_id, digest, replay_files, supersede], ensure_ascii=True, sort_keys=True).encode())
            conn.execute('INSERT INTO campaign_ingested_evidence (evidence_id,campaign_id,candidate_id,kind,session_id,snapshot_sha256,snapshot_copy_path,replay_copy_dir,session_started_ms,session_ended_ms,mode,ingested_at_ms,replay_files_json,signing_key_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)', (evidence_id, campaign_id, candidate_id, kind, session_id, digest, str(snapshot_path), str(replay_path) if replay_path else None, min(entries), max(entries), kind, now_ms, json.dumps(replay_files, sort_keys=True) if replay_files else None, signing_key_id))
            if active:
                conn.execute('UPDATE campaign_ingested_evidence SET superseded_by=?, supersede_reason=?, superseded_at_ms=? WHERE evidence_id=?', (evidence_id, supersede_reason, now_ms, active[0]['evidence_id']))
            result = dict(conn.execute('SELECT * FROM campaign_ingested_evidence WHERE evidence_id=?', (evidence_id,)).fetchone())
            if project is not None:
                result = project(conn, result)
            conn.execute('COMMIT')
            return result
        except BaseException:
            if conn.in_transaction:
                conn.execute('ROLLBACK')
            raise
        finally:
            conn.close()

    def verify_stored_snapshot(self, campaign_id, candidate_id, kind, path, *, expected_sha256=None):
        """Verify an exact ingested snapshot against its persisted trust root."""
        def key(value):
            # Textual identity only: never touches the filesystem, so an unusable stored
            # path can neither block other rows nor hide its own legacy status.
            return os.path.normcase(os.path.abspath(os.fspath(value)))
        try:
            wanted = key(path)
        except (TypeError, ValueError):
            raise EvidenceRejected('stored signature binding unavailable')
        rows = []
        for row in self.records(campaign_id, candidate_id, kind):
            if row.get('superseded_by') is not None:
                continue
            try:
                if key(row['snapshot_copy_path']) == wanted:
                    rows.append(row)
            except (TypeError, ValueError, KeyError):
                continue
        if len(rows) != 1:
            raise EvidenceRejected('stored signature binding unavailable')
        if not rows[0].get('signing_key_id'):
            # S4: a legacy unsigned session is excluded even when its folder is gone.
            raise EvidenceRejected('unsigned_legacy' if kind == 'testnet' else 'stored signature binding unavailable')
        # Signed rows: the strict path checks still apply and fail closed.
        path = _safe_path(path)
        raw = _read_file(path)
        digest = _digest(raw)
        if digest != rows[0]['snapshot_sha256'] or (expected_sha256 is not None and digest != expected_sha256):
            raise EvidenceRejected('stored snapshot mismatch')
        _verified_signature(path, raw, rows[0]['signing_key_id'])
        # JD-A-302: callers must use these exact verified bytes, never a second read.
        return raw

    def verified_paper_inputs(self, campaign_id, candidate_id, *, include_bytes=False):
        rows = [row for row in self.records(campaign_id, candidate_id, 'paper') if row.get('superseded_by') is None]
        if len(rows) != 1:
            raise EvidenceRejected('paper evidence unavailable or ambiguous')
        row = rows[0]
        try:
            files = json.loads(row.get('replay_files_json'))
            if not isinstance(files, dict) or set(files) != {'metrics.json', 'trades.json'}:
                raise ValueError('missing replay hashes')
            snapshot = Path(row['snapshot_copy_path'])
            replay = Path(row['replay_copy_dir'])
            raw = _read_file(snapshot)
            if _digest(raw) != row['snapshot_sha256']:
                raise EvidenceRejected('stored snapshot mismatch')
            if not row.get('signing_key_id'):
                raise EvidenceRejected('stored signature binding unavailable')
            _verified_signature(snapshot, raw, row['signing_key_id'])
            replay_bytes = {}
            for name, digest in files.items():
                replay_bytes[name] = _read_file(replay / name)
                if _digest(replay_bytes[name]) != digest:
                    raise EvidenceRejected('stored replay mismatch')
        except (TypeError, ValueError, OSError) as exc:
            if isinstance(exc, EvidenceRejected):
                raise
            raise EvidenceRejected('paper evidence unverifiable') from exc
        if include_bytes:
            return str(snapshot), str(replay), {'snapshot.json': raw, **replay_bytes}
        return str(snapshot), str(replay)

    def testnet_evidence_file(self, campaign_id, candidate_id, evidence_root):
        root = _safe_path(evidence_root)
        refs, excluded = [], []
        for row in self.records(campaign_id, candidate_id, 'testnet'):
            if not row.get('signing_key_id'):
                excluded.append({'evidence_id': row['evidence_id'], 'session_id': row['session_id'], 'reason': 'unsigned_legacy'})
                continue
            path = _safe_path(row['snapshot_copy_path'])
            try:
                relative = path.relative_to(root)
                raw, snapshot = _json_file(path, dict)
            except ValueError as exc:
                raise EvidenceRejected('snapshot outside evidence root') from exc
            _verified_signature(path, raw, row['signing_key_id'])
            if _digest(raw) != row['snapshot_sha256'] or snapshot.get('session_id') != row['session_id'] or snapshot.get('campaign_id') != campaign_id or snapshot.get('candidate_id') != candidate_id:
                raise EvidenceRejected('stored snapshot mismatch')
            refs.append({'campaign_id': campaign_id, 'candidate_id': candidate_id,
                         'strategy': snapshot.get('strategy'), 'strategy_yaml_sha256': snapshot.get('strategy_yaml_sha256'),
                         'session_id': row['session_id'], 'snapshot_path': relative.as_posix(), 'snapshot_sha256': row['snapshot_sha256']})
        raw = json.dumps({'sessions': refs, 'excluded': excluded}, sort_keys=True, separators=(',', ':')).encode('utf-8')
        return str(_publish(root, _digest(raw), 'testnet_evidence.json', raw)), str(root)
