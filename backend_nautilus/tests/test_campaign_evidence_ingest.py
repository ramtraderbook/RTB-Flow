from contextlib import closing
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from backend_nautilus.tests.test_campaign_library_execution import inputs


@pytest.fixture
def evidence(inputs, tmp_path, monkeypatch):
    monkeypatch.setenv('RTB_EVIDENCE_KEY_PATH', str(tmp_path / 'evidence.key'))
    from backend_nautilus.campaign.library import get_strategy_config
    from backend_nautilus.campaign.store import CampaignStore
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        digest = get_strategy_config(store, inputs['config_id'])['version_id']
    with closing(sqlite3.connect(inputs['db_path'])) as conn:
        with conn:
            conn.execute("UPDATE campaign_candidates SET state='APPROVED_FOR_PAPER', yaml_sha256=? WHERE candidate_id='d'", (digest,))
            conn.execute("INSERT INTO campaign_transitions(campaign_id,candidate_id,from_state,to_state,ts_ms,actor) VALUES ('c','d','OOS_PASSED','APPROVED_FOR_PAPER',1000,'test')")
        assert conn.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone() == (0, 0, 0)
    strategy = 'campaign_' + hashlib.sha256(json.dumps([inputs['config_id'], 'c', 'd'], ensure_ascii=True).encode()).hexdigest()
    session = tmp_path / 'session'
    session.mkdir()
    snapshot = {'status': 'offline', 'mode': 'paper', 'session_id': 's1', 'campaign_id': 'c', 'candidate_id': 'd', 'strategy': strategy, 'strategy_yaml_sha256': digest, 'heartbeat_ts': 1704067300000, 'gate_status': {'enabled': True, 'dry_run': False}, 'trade_history': [{'entry_time': 1704067200000, 'status': 'CLOSED', 'direction': 'LONG', 'exit_reason': 'stop_loss'}]}
    (session / 'snapshot.json').write_text(json.dumps(snapshot), encoding='utf-8')
    replay = tmp_path / 'replay'
    replay.mkdir()
    (replay / 'metrics.json').write_text(json.dumps({'strategy': strategy, 'strategy_yaml_sha256': digest, 'result_class': 'VALIDATED', 'date_from': '2024-01-01', 'date_to': '2024-01-01'}), encoding='utf-8')
    (replay / 'trades.json').write_text('[]', encoding='utf-8')
    return inputs['db_path'], session, replay, snapshot, tmp_path / 'evidence'


def ingest(evidence, kind='paper', replay=True):
    from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore
    db, session, replay_dir, _, root = evidence
    from backend_nautilus.campaign.evidence_signing import sign_snapshot
    sign_snapshot(session / 'snapshot.json')
    return EvidenceIngestStore(str(db)).ingest(kind, 'c', 'd', session, 1704067400000, replay_dir=replay_dir if replay else None, evidence_root=root)


def count(db):
    with sqlite3.connect(db) as conn:
        exists = conn.execute("SELECT count(*) FROM sqlite_master WHERE name='campaign_ingested_evidence'").fetchone()[0]
        return conn.execute('SELECT count(*) FROM campaign_ingested_evidence').fetchone()[0] if exists else 0


def test_ingest_rejects_missing_session_without_mutating_database(tmp_path):
    from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore, EvidenceRejected
    db = tmp_path / 'campaign.db'
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE marker (value INTEGER)')
        conn.execute('INSERT INTO marker VALUES (1)')
    before = db.read_bytes()
    with pytest.raises(EvidenceRejected):
        EvidenceIngestStore(str(db)).ingest('paper', 'campaign', 'candidate', tmp_path / 'missing', 100, evidence_root=tmp_path)
    assert db.read_bytes() == before


@pytest.mark.parametrize('diagnostic', ['oversized', 'nonregular'])
def test_unreadable_diagnostic_is_ignored(evidence, monkeypatch, diagnostic):
    import stat
    from backend_nautilus.campaign import evidence_ingest as module
    db, session, replay, snapshot, root = evidence
    path = session / 'snapshot.json.signing_error.json'
    path.write_text('x' * (65537 if diagnostic == 'oversized' else 1))
    if diagnostic == 'nonregular':
        original = module._checked_lstat
        def inspect(p):
            info = original(p)
            if p == path:
                class Nonregular:
                    st_mode = stat.S_IFIFO
                    def __getattr__(self, name):
                        return getattr(info, name)
                return Nonregular()
            return info
        monkeypatch.setattr(module, '_checked_lstat', inspect)
    before = db.read_bytes()
    with pytest.raises(module.EvidenceRejected) as caught:
        module.EvidenceIngestStore(db).ingest('paper', 'c', 'd', session, 1, replay_dir=replay, evidence_root=root)
    assert caught.value.reason == 'unsigned'
    assert caught.value.signing_cause == 'signature_missing'
    assert db.read_bytes() == before


def test_deep_diagnostic_and_key_error_are_safe(evidence, monkeypatch):
    from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore, EvidenceRejected
    db, session, replay, snapshot, root = evidence
    snapshot['evidence_signing'] = {'enabled': False, 'key_id': None, 'last_error': 'secret raw error'}
    (session / 'snapshot.json').write_text(json.dumps(snapshot))
    (session / 'snapshot.json.signing_error.json').write_text('[' * 2000 + ']' * 2000)
    before = db.read_bytes()
    def no_connection(*args, **kwargs):
        pytest.fail('unsigned rejection must not open a database connection')
    monkeypatch.setattr(sqlite3, 'connect', no_connection)
    with pytest.raises(EvidenceRejected) as caught:
        EvidenceIngestStore(db).ingest('paper', 'c', 'd', session, 1, replay_dir=replay, evidence_root=root)
    assert caught.value.reason == 'unsigned'
    assert caught.value.signing_cause == 'key_unavailable'
    assert 'secret raw error' not in str(caught.value)
    assert db.read_bytes() == before


def test_optional_sidecar_link_does_not_block_signed_or_unsigned(evidence, tmp_path):
    from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore, EvidenceRejected
    db, session, replay, _, root = evidence
    target = tmp_path / 'target'
    target.write_text('untouched')
    try:
        (session / 'snapshot.json.signing_error.json').symlink_to(target)
    except OSError:
        pytest.skip('symlink unavailable')
    before = db.read_bytes()
    with pytest.raises(EvidenceRejected) as exc:
        EvidenceIngestStore(db).ingest('paper', 'c', 'd', session, 1, replay_dir=replay, evidence_root=root)
    assert exc.value.reason == 'unsigned'
    assert db.read_bytes() == before
    assert ingest(evidence)['kind'] == 'paper'
    assert target.read_text() == 'untouched'


def test_unsigned_refused_without_database_changes(evidence):
    from backend_nautilus.campaign.evidence_ingest import EvidenceRejected
    before = evidence[0].read_bytes()
    from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore
    with pytest.raises(EvidenceRejected, match='unsigned'):
        EvidenceIngestStore(str(evidence[0])).ingest('paper', 'c', 'd', evidence[1], 1704067400000, replay_dir=evidence[2], evidence_root=evidence[4])
    assert evidence[0].read_bytes() == before


@pytest.mark.parametrize('source', ['disabled', 'last_error', 'sidecar', 'stale'])
def test_unsigned_explanation(evidence, source):
    from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore, EvidenceRejected
    db, session, replay, snapshot, root = evidence
    snapshot['evidence_signing'] = {'enabled': source != 'disabled', 'last_error': 'key unavailable' if source == 'last_error' else None}
    path = session / 'snapshot.json'
    path.write_text(json.dumps(snapshot))
    if source in ('sidecar', 'stale'):
        (session / 'snapshot.json.signing_error.json').write_text(json.dumps({'schema': 'rtb-signing-error-v1', 'snapshot_sha256': hashlib.sha256(path.read_bytes()).hexdigest() if source == 'sidecar' else 'wrong', 'error': 'sign failure', 'key_id': None}))
    before = db.read_bytes()
    with pytest.raises(EvidenceRejected) as exc:
        EvidenceIngestStore(db).ingest('paper', 'c', 'd', session, 1, replay_dir=replay, evidence_root=root)
    assert exc.value.reason == 'unsigned'
    message = str(exc.value)
    assert exc.value.signing_cause == {'disabled': 'signing_disabled', 'last_error': 'key_unavailable', 'sidecar': 'key_unavailable', 'stale': 'signature_missing'}[source]
    assert 'sign failure' not in message
    assert db.read_bytes() == before


def test_stored_snapshot_ignores_unusable_legacy_but_not_signed(evidence, monkeypatch):
    from backend_nautilus.campaign import evidence_ingest as module
    row = ingest(evidence)
    store = module.EvidenceIngestStore(evidence[0])
    original = store.records
    bad = dict(row, evidence_id='old', snapshot_copy_path='unusable', signing_key_id=None)
    monkeypatch.setattr(store, 'records', lambda *args: [bad, *original(*args)])
    safe = module._safe_path
    def inspect(path, **kwargs):
        if str(path) == 'unusable':
            raise module.EvidenceRejected('path cannot be safely inspected')
        return safe(path, **kwargs)
    monkeypatch.setattr(module, '_safe_path', inspect)
    assert store.verify_stored_snapshot('c', 'd', 'paper', row['snapshot_copy_path']) == Path(row['snapshot_copy_path']).read_bytes()
    # An unusable signed row neither blocks other rows nor is accepted itself.
    bad['signing_key_id'] = 'signed'
    assert store.verify_stored_snapshot('c', 'd', 'paper', row['snapshot_copy_path']) == Path(row['snapshot_copy_path']).read_bytes()
    with pytest.raises(module.EvidenceRejected):
        store.verify_stored_snapshot('c', 'd', 'paper', 'unusable')


def test_missing_legacy_testnet_folder_is_still_excluded_as_legacy(evidence, monkeypatch, tmp_path):
    from backend_nautilus.campaign import evidence_ingest as module
    row = ingest(evidence)
    store = module.EvidenceIngestStore(evidence[0])
    gone = str(tmp_path / 'deleted-session' / 'snapshot.json')
    legacy = dict(row, evidence_id='old', snapshot_copy_path=gone, signing_key_id=None)
    monkeypatch.setattr(store, 'records', lambda *args: [legacy])
    with pytest.raises(module.EvidenceRejected) as caught:
        store.verify_stored_snapshot('c', 'd', 'testnet', gone)
    assert caught.value.reason == 'unsigned_legacy'


@pytest.mark.parametrize('reason', ['payload_hash_mismatch', 'key_mismatch'])
def test_bad_signature_ingest_preserves_database_bytes(evidence, monkeypatch, tmp_path, reason):
    from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore, EvidenceRejected
    from backend_nautilus.campaign.evidence_signing import sign_snapshot
    db, session, replay, _, root = evidence
    sign_snapshot(session / 'snapshot.json')
    if reason == 'payload_hash_mismatch':
        (session / 'snapshot.json').write_text('{}')
    else:
        monkeypatch.setenv('RTB_EVIDENCE_KEY_PATH', str(tmp_path / 'other-key'))
        from backend_nautilus.campaign.evidence_signing import load_or_create_key
        load_or_create_key()
    before = db.read_bytes()
    with pytest.raises(EvidenceRejected, match=reason):
        EvidenceIngestStore(str(db)).ingest('paper', 'c', 'd', session, 1704067400000, replay_dir=replay, evidence_root=root)
    assert db.read_bytes() == before


@pytest.mark.parametrize('kind', ['paper', 'testnet'])
def test_stored_key_binding_rejects_redirected_valid_key(evidence, monkeypatch, tmp_path, kind):
    from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore, EvidenceRejected
    from backend_nautilus.campaign.evidence_signing import sign_snapshot
    if kind == 'testnet':
        evidence[3]['mode'] = 'testnet'
        (evidence[1] / 'snapshot.json').write_text(json.dumps(evidence[3]))
    row = ingest(evidence, kind, kind == 'paper')
    assert row['signing_key_id']
    monkeypatch.setenv('RTB_EVIDENCE_KEY_PATH', str(tmp_path / 'other-key'))
    path = Path(row['snapshot_copy_path'])
    sign_snapshot(path)
    store = EvidenceIngestStore(str(evidence[0]))
    with pytest.raises(EvidenceRejected, match='key_mismatch'):
        if kind == 'paper':
            store.verified_paper_inputs('c', 'd')
        else:
            store.testnet_evidence_file('c', 'd', evidence[4])


def test_paper_ok_and_idempotent(evidence):
    from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore
    first = ingest(evidence)
    assert ingest(evidence) == first
    rows = EvidenceIngestStore(str(evidence[0])).records('c', 'd', 'paper')
    assert len(rows) == 1 and rows[0]['session_id'] == 's1'
    assert Path(rows[0]['snapshot_copy_path']).read_bytes() == (evidence[1] / 'snapshot.json').read_bytes()
    assert (Path(rows[0]['replay_copy_dir']) / 'metrics.json').is_file()


def test_testnet_excludes_unsigned_legacy(evidence):
    from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore
    db, session, _, snapshot, root = evidence
    snapshot['mode'] = 'testnet'
    (session / 'snapshot.json').write_text(json.dumps(snapshot))
    row = ingest(evidence, 'testnet', False)
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO campaign_ingested_evidence (evidence_id,campaign_id,candidate_id,kind,session_id,snapshot_sha256,snapshot_copy_path,session_started_ms,session_ended_ms,mode,ingested_at_ms) VALUES ('legacy','c','d','testnet','old','x','missing',1,1,'testnet',1)")
    before = db.read_bytes()
    path, _ = EvidenceIngestStore(str(db)).testnet_evidence_file('c', 'd', root)
    result = json.loads(Path(path).read_text())
    assert [r['session_id'] for r in result['sessions']] == [row['session_id']]
    assert result['excluded'] == [{'evidence_id': 'legacy', 'session_id': 'old', 'reason': 'unsigned_legacy'}]
    assert db.read_bytes() == before


def test_missing_key_ingest_preserves_database(evidence, monkeypatch, tmp_path):
    from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore, EvidenceRejected
    from backend_nautilus.campaign.evidence_signing import sign_snapshot
    db, session, replay, _, root = evidence
    sign_snapshot(session / 'snapshot.json')
    missing = tmp_path / 'missing-key'
    monkeypatch.setenv('RTB_EVIDENCE_KEY_PATH', str(missing))
    before = db.read_bytes()
    with pytest.raises(EvidenceRejected, match='key_missing'):
        EvidenceIngestStore(str(db)).ingest('paper', 'c', 'd', session, 1, replay_dir=replay, evidence_root=root)
    assert db.read_bytes() == before
    assert not missing.exists()


def test_testnet_ok_and_evidence_file(evidence):
    from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore
    db, session, _, snapshot, root = evidence
    snapshot['mode'] = 'testnet'
    (session / 'snapshot.json').write_text(json.dumps(snapshot), encoding='utf-8')
    ingest(evidence, 'testnet', False)
    store = EvidenceIngestStore(str(db))
    path, sessions_root = store.testnet_evidence_file('c', 'd', root)
    refs = json.loads(Path(path).read_text(encoding='utf-8'))['sessions']
    assert len(refs) == 1 and refs[0]['session_id'] == 's1'
    assert refs[0]['campaign_id'] == 'c' and refs[0]['candidate_id'] == 'd'
    raw = (Path(sessions_root) / refs[0]['snapshot_path']).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == refs[0]['snapshot_sha256']
    assert json.loads(raw) == snapshot


@pytest.mark.parametrize('case', ['wrong_sha', 'wrong_candidate', 'before', 'zero', 'online', 'dry_run', 'no_replay', 'not_validated', 'symlink'])
def test_refusals_leave_records_unchanged(evidence, case):
    from backend_nautilus.campaign.evidence_ingest import EvidenceRejected
    db, session, replay, snapshot, _ = evidence
    kind = 'paper'
    if case == 'wrong_sha': snapshot['strategy_yaml_sha256'] = 'wrong'
    if case == 'wrong_candidate': snapshot['candidate_id'] = 'other'
    if case == 'before': snapshot['trade_history'][0]['entry_time'] = 999
    if case == 'zero': snapshot['trade_history'] = []
    if case == 'online': snapshot['status'] = 'running'
    if case == 'dry_run':
        kind = 'testnet'
        snapshot['mode'] = 'testnet'
        snapshot['gate_status']['dry_run'] = True
    (session / 'snapshot.json').write_text(json.dumps(snapshot), encoding='utf-8')
    if case == 'not_validated':
        metrics = json.loads((replay / 'metrics.json').read_text())
        metrics['result_class'] = 'COMPAT'
        (replay / 'metrics.json').write_text(json.dumps(metrics))
    if case == 'symlink':
        (session / 'snapshot.json').rename(session / 'original.json')
        try:
            (session / 'snapshot.json').symlink_to(session / 'original.json')
        except OSError:
            pytest.skip('symlinks unavailable')
    before = count(db)
    with pytest.raises(EvidenceRejected) as error:
        ingest(evidence, kind, case != 'no_replay')
    if case == 'zero': assert str(error.value) == 'no trades to bind timing'
    assert count(db) == before


@pytest.mark.parametrize('change', ['no_closed', 'disabled'])
def test_testnet_requires_closed_trade_and_enabled_execution(evidence, change):
    from backend_nautilus.campaign.evidence_ingest import EvidenceRejected
    db, session, _, snapshot, _ = evidence
    snapshot['mode'] = 'testnet'
    if change == 'no_closed':
        snapshot['trade_history'][0]['status'] = 'OPEN'
    else:
        snapshot['gate_status']['enabled'] = False
    (session / 'snapshot.json').write_text(json.dumps(snapshot), encoding='utf-8')
    before = count(db)
    with pytest.raises(EvidenceRejected):
        ingest(evidence, 'testnet', False)
    assert count(db) == before


def test_duplicate_different_bytes_rejected(evidence):
    from backend_nautilus.campaign.evidence_ingest import EvidenceRejected
    ingest(evidence)
    snapshot = evidence[3]
    snapshot['heartbeat_ts'] += 1
    (evidence[1] / 'snapshot.json').write_text(json.dumps(snapshot), encoding='utf-8')
    with pytest.raises(EvidenceRejected):
        ingest(evidence)
    assert count(evidence[0]) == 1


def test_duplicate_changed_replay_rejected(evidence):
    from backend_nautilus.campaign.evidence_ingest import EvidenceRejected
    ingest(evidence)
    (evidence[2] / 'trades.json').write_text(json.dumps([{'status': 'CLOSED'}]), encoding='utf-8')
    with pytest.raises(EvidenceRejected, match='replay differs'):
        ingest(evidence)


@pytest.mark.parametrize('modified', ['snapshot.json', 'metrics.json', 'trades.json', 'legacy'])
def test_verified_paper_inputs_rejects_tampering_and_legacy(evidence, modified):
    from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore, EvidenceRejected
    row = ingest(evidence)
    store = EvidenceIngestStore(str(evidence[0]))
    assert store.verified_paper_inputs('c', 'd') == (row['snapshot_copy_path'], row['replay_copy_dir'])
    if modified == 'legacy':
        with sqlite3.connect(evidence[0]) as conn:
            conn.execute('UPDATE campaign_ingested_evidence SET replay_files_json=NULL')
    else:
        path = Path(row['snapshot_copy_path']) if modified == 'snapshot.json' else Path(row['replay_copy_dir']) / modified
        path.write_text('tampered', encoding='utf-8')
    with pytest.raises(EvidenceRejected):
        store.verified_paper_inputs('c', 'd')


@pytest.mark.parametrize('kind', ['paper', 'testnet'])
def test_stored_signature_is_revalidated(evidence, kind):
    from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore, EvidenceRejected
    if kind == 'testnet':
        evidence[3]['mode'] = 'testnet'
        (evidence[1] / 'snapshot.json').write_text(json.dumps(evidence[3]), encoding='utf-8')
    row = ingest(evidence, kind, kind == 'paper')
    path = Path(row['snapshot_copy_path'])
    signature = path.with_name(path.name + '.sig')
    assert signature.read_bytes() == (evidence[1] / 'snapshot.json.sig').read_bytes()
    sig = json.loads(signature.read_text())
    sig['mac'] = '0' * 64
    signature.write_text(json.dumps(sig))
    store = EvidenceIngestStore(str(evidence[0]))
    with pytest.raises(EvidenceRejected, match='bad_mac'):
        if kind == 'paper':
            store.verified_paper_inputs('c', 'd')
        else:
            store.testnet_evidence_file('c', 'd', evidence[4])


def test_publication_directory_changed_refused(evidence, monkeypatch):
    import os
    from backend_nautilus.campaign.evidence_ingest import EvidenceRejected
    original_link, original_lstat = os.link, os.lstat
    published_parent = None
    def link(source, dest, *args, **kwargs):
        nonlocal published_parent
        original_link(source, dest, *args, **kwargs)
        published_parent = Path(dest).parent
    def lstat(path, *args, **kwargs):
        info = original_lstat(path, *args, **kwargs)
        if published_parent is not None and Path(path) == published_parent:
            class Changed:
                def __getattr__(self, name):
                    return info.st_ino + 1 if name == 'st_ino' else getattr(info, name)
            return Changed()
        return info
    monkeypatch.setattr(os, 'link', link)
    monkeypatch.setattr(os, 'lstat', lstat)
    with pytest.raises(EvidenceRejected, match='publication directory identity changed'):
        ingest(evidence)
    assert count(evidence[0]) == 0


def test_directory_identity_changed_during_read_refused(evidence, monkeypatch):
    import os
    from backend_nautilus.campaign.evidence_ingest import EvidenceRejected
    original_open, original_lstat = os.open, os.lstat
    opened = False
    target = evidence[1] / 'snapshot.json'
    def open_file(path, *args, **kwargs):
        nonlocal opened
        fd = original_open(path, *args, **kwargs)
        if str(path) == str(target):
            opened = True
        return fd
    def lstat(path, *args, **kwargs):
        info = original_lstat(path, *args, **kwargs)
        if opened and Path(path) == evidence[1]:
            class Changed:
                def __getattr__(self, name):
                    return info.st_ino + 1 if name == 'st_ino' else getattr(info, name)
            return Changed()
        return info
    monkeypatch.setattr(os, 'open', open_file)
    monkeypatch.setattr(os, 'lstat', lstat)
    with pytest.raises(EvidenceRejected, match='directory identity changed'):
        ingest(evidence)


def test_swapped_input_refused(evidence, monkeypatch):
    import os
    from backend_nautilus.campaign.evidence_ingest import EvidenceRejected
    original = os.open
    target = evidence[1] / 'snapshot.json'
    replacement = evidence[1] / 'replacement.json'
    replacement.write_bytes(target.read_bytes())
    def swap(path, *args, **kwargs):
        if str(path) == str(target) and replacement.exists():
            target.unlink()
            replacement.rename(target)
        return original(path, *args, **kwargs)
    monkeypatch.setattr(os, 'open', swap)
    with pytest.raises(EvidenceRejected):
        ingest(evidence)


def test_second_paper_session_requires_explicit_supersede(evidence):
    from backend_nautilus.campaign.evidence_ingest import EvidenceRejected
    ingest(evidence)
    evidence[3]['session_id'] = 's2'
    (evidence[1] / 'snapshot.json').write_text(json.dumps(evidence[3]), encoding='utf-8')
    with pytest.raises(EvidenceRejected, match='active paper evidence exists'):
        ingest(evidence)


def test_supersede_same_session_replay_and_audit(evidence):
    from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore
    first = ingest(evidence)
    (evidence[2] / 'trades.json').write_text('[{"status":"CLOSED"}]', encoding='utf-8')
    store = EvidenceIngestStore(str(evidence[0]))
    second = store.ingest('paper', 'c', 'd', evidence[1], 1704067400001, replay_dir=evidence[2], evidence_root=evidence[4], supersede=first['evidence_id'], supersede_reason='correct replay')
    rows = store.records('c', 'd', 'paper')
    assert len(rows) == 2
    old = next(r for r in rows if r['evidence_id'] == first['evidence_id'])
    assert old['superseded_by'] == second['evidence_id'] and old['supersede_reason'] == 'correct replay'
    assert store.verified_paper_inputs('c', 'd') == (second['snapshot_copy_path'], second['replay_copy_dir'])


@pytest.mark.parametrize('verdict', ['PASS', 'FAIL'])
def test_second_session_supersede_and_verdict_lock(evidence, verdict):
    from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore, EvidenceRejected
    first = ingest(evidence)
    evidence[3]['session_id'] = 's2'
    (evidence[1] / 'snapshot.json').write_text(json.dumps(evidence[3]), encoding='utf-8')
    store = EvidenceIngestStore(str(evidence[0]))
    from backend_nautilus.campaign.evidence_signing import sign_snapshot
    sign_snapshot(evidence[1] / 'snapshot.json')
    second = store.ingest('paper', 'c', 'd', evidence[1], 1704067400001, replay_dir=evidence[2], evidence_root=evidence[4], supersede=first['evidence_id'], supersede_reason='new session')
    assert store.verified_paper_inputs('c', 'd')[0] == second['snapshot_copy_path']
    with sqlite3.connect(evidence[0]) as conn:
        conn.execute("INSERT INTO campaign_gate_results(campaign_id,candidate_id,gate_id,verdict,details_json,produced_at_ms) VALUES ('c','d','paper',?,'{}',1)", (verdict,))
    evidence[3]['session_id'] = 's3'
    (evidence[1] / 'snapshot.json').write_text(json.dumps(evidence[3]), encoding='utf-8')
    sign_snapshot(evidence[1] / 'snapshot.json')
    with pytest.raises(EvidenceRejected, match='paper gate already evaluated'):
        store.ingest('paper', 'c', 'd', evidence[1], 1704067400002, replay_dir=evidence[2], evidence_root=evidence[4], supersede=second['evidence_id'], supersede_reason='late')
    assert len(store.records('c', 'd', 'paper')) == 2


def test_inconclusive_paper_can_be_superseded(evidence):
    from backend_nautilus.campaign import machine
    from backend_nautilus.campaign.contracts import GateResult, Verdict
    from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore
    from backend_nautilus.campaign.store import CampaignStore
    evidence[3]['trade_history'][0]['status'] = 'OPEN'
    (evidence[1] / 'snapshot.json').write_text(json.dumps(evidence[3]), encoding='utf-8')
    first = ingest(evidence)
    with CampaignStore(str(evidence[0])) as campaign:
        machine.apply_gate_result(campaign, GateResult(gate_id='paper', campaign_id='c', candidate_id='d',
            verdict=Verdict.INCONCLUSIVE, artifact_path=None, artifact_sha256=None,
            details={'reason': 'no closed trades'}, produced_at_ms=2), ts_ms=2)
    evidence[3]['trade_history'][0]['status'] = 'CLOSED'
    (evidence[1] / 'snapshot.json').write_text(json.dumps(evidence[3]), encoding='utf-8')
    store = EvidenceIngestStore(str(evidence[0]))
    from backend_nautilus.campaign.evidence_signing import sign_snapshot
    sign_snapshot(evidence[1] / 'snapshot.json')
    second = store.ingest('paper', 'c', 'd', evidence[1], 1704067400001, replay_dir=evidence[2], evidence_root=evidence[4], supersede=first['evidence_id'], supersede_reason='corrected')
    assert store.verified_paper_inputs('c', 'd')[0] == second['snapshot_copy_path']
    assert next(row for row in store.records('c', 'd', 'paper') if row['evidence_id'] == first['evidence_id'])['superseded_by'] == second['evidence_id']


def test_legacy_unique_schema_migrates_on_supersede(evidence):
    from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore, _DDL
    with sqlite3.connect(evidence[0]) as conn:
        conn.execute(_DDL.replace('ingested_at_ms INTEGER NOT NULL)', 'ingested_at_ms INTEGER NOT NULL, UNIQUE(campaign_id,candidate_id,kind,session_id))'))
    first = ingest(evidence)
    (evidence[2] / 'trades.json').write_text('[{}]', encoding='utf-8')
    store = EvidenceIngestStore(str(evidence[0]))
    second = store.ingest('paper', 'c', 'd', evidence[1], 1704067400001, replay_dir=evidence[2], evidence_root=evidence[4], supersede=first['evidence_id'], supersede_reason='corrected')
    assert len(store.records('c', 'd', 'paper')) == 2
    assert store.verified_paper_inputs('c', 'd')[1] == second['replay_copy_dir']


def test_supersede_refused_during_paper_run(evidence):
    from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore, EvidenceRejected
    from backend_nautilus.campaign.stage_runs import StageRunStore
    from backend_nautilus.campaign.process_identity import SystemProcessProbe
    first = ingest(evidence)
    runs = StageRunStore(evidence[0], lambda: 1, SystemProcessProbe())
    assert runs.claim('c', 'd', 'paper', 'plan', 'input', 'owner', 60000).acquired
    (evidence[2] / 'trades.json').write_text('[1]', encoding='utf-8')
    with pytest.raises(EvidenceRejected, match='paper.*run'):
        EvidenceIngestStore(evidence[0]).ingest('paper', 'c', 'd', evidence[1], 1704067400001,
            replay_dir=evidence[2], evidence_root=evidence[4], supersede=first['evidence_id'], supersede_reason='replace')


def test_library_refuses_paper_evidence_superseded_before_claim(evidence, inputs, monkeypatch):
    import asyncio
    from backend_nautilus.approval.library_execution import execute_library
    from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore
    from backend_nautilus.campaign.store import CampaignStore
    from backend_nautilus.tests.test_campaign_driver import _seed_dual_replay_proof, _seed_dual_wfo_proof
    with sqlite3.connect(inputs['db_path']) as conn:
        conn.execute("UPDATE campaign_candidates SET state='CRIBADO_PASSED' WHERE candidate_id='d'")
    with CampaignStore(str(inputs['db_path'])) as store:
        _seed_dual_replay_proof(store, evidence[1].parent, campaign_id='c', candidate_id='d')
        _seed_dual_wfo_proof(store, evidence[1].parent, campaign_id='c', candidate_id='d')
        gates_before = [row['id'] for row in store.list_gate_results('d')]
    with sqlite3.connect(inputs['db_path']) as conn:
        conn.execute("UPDATE campaign_candidates SET state='APPROVED_FOR_PAPER' WHERE candidate_id='d'")
    first = ingest(evidence)
    original = EvidenceIngestStore.verified_paper_inputs
    def interleave(self, campaign, candidate):
        paths = original(self, campaign, candidate)
        (evidence[2] / 'trades.json').write_text('[1]', encoding='utf-8')
        self.ingest('paper', campaign, candidate, evidence[1], 1704067400001,
                    replay_dir=evidence[2], evidence_root=evidence[4],
                    supersede=first['evidence_id'], supersede_reason='replacement')
        return paths
    monkeypatch.setattr(EvidenceIngestStore, 'verified_paper_inputs', interleave)
    result = asyncio.run(execute_library(**inputs))
    assert result['status'] == 'BLOCKED'
    assert result['error'] == 'evidence superseded during evaluation'
    with CampaignStore(str(evidence[0]), read_only=True) as store:
        assert store.get_candidate('d')['state'] == 'APPROVED_FOR_PAPER'
        assert [row['id'] for row in store.list_gate_results('d')] == gates_before
