from pathlib import Path
import sqlite3

import pytest

from backend_nautilus.tests._engineering_r2_reader import BoundaryError, check_artifact, check_inventory, inspect_snapshot, observe_reads, redact_dates


def test_refuses_off_root_and_oos(tmp_path):
    root = tmp_path / 'results'
    root.mkdir()
    safe = root / 'smoke.json'
    safe.write_text('{}')
    assert check_artifact(safe, (root,)) == safe
    with pytest.raises(BoundaryError):
        check_artifact(tmp_path / 'outside.json', (root,))
    with pytest.raises(BoundaryError):
        check_artifact(root / 'oos' / 'evidence.json', (root,))


def test_refuses_symlink(tmp_path):
    root = tmp_path / 'results'
    root.mkdir()
    target = tmp_path / 'outside'
    target.write_text('{}')
    link = root / 'link'
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip('symlink creation unavailable')
    with pytest.raises(BoundaryError):
        check_artifact(link, (root,))


def test_snapshot_inventory_query_and_refusal(tmp_path):
    db = tmp_path / 'snapshot.db'
    with sqlite3.connect(db) as conn:
        conn.executescript('''
        CREATE TABLE campaigns(campaign_id TEXT);
        CREATE TABLE campaign_candidates(campaign_id TEXT, candidate_id TEXT, state TEXT, yaml_sha256 TEXT);
        CREATE TABLE campaign_gate_results(campaign_id TEXT, candidate_id TEXT, gate_id TEXT, artifact_path TEXT);
        CREATE TABLE campaign_stage_runs(campaign_id TEXT, candidate_id TEXT, stage TEXT);
        CREATE TABLE campaign_transitions(campaign_id TEXT, candidate_id TEXT, from_state TEXT, to_state TEXT);
        INSERT INTO campaigns VALUES ('b12-engfix-r2');
        INSERT INTO campaign_candidates VALUES ('b12-engfix-r2', 'b12-engfix-long-15e17997', 'CRIBADO_PASSED', '15e17997500f9c74478d88f62475436ea8bd3d5b442cf807d220ea22c149c601');
        ''')
    inspect_snapshot(db, (tmp_path,))
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO campaign_gate_results VALUES ('b12-engfix-r2','b12-engfix-long-15e17997','oos',NULL)")
    with pytest.raises(BoundaryError):
        inspect_snapshot(db, (tmp_path,))


def test_observer_refuses_reserved_and_external_evidence(tmp_path):
    root = tmp_path / 'results'
    root.mkdir()
    safe = root / 'ok.json'
    safe.write_text('{}')
    outside = tmp_path / 'other.json'
    outside.write_text('{}')
    with pytest.raises(BoundaryError, match='forbidden read attempted'):
        with observe_reads((root,), tmp_path):
            assert safe.read_text() == '{}'
            with pytest.raises(BoundaryError):
                outside.read_text()
            with pytest.raises(BoundaryError):
                (root / 'oos.json').read_text()


def test_date_redaction():
    assert redact_dates({'body': 'date 2026-07-25 and 2026-08-31T12:00:00Z'}) == {'body': 'date [date] and [date]T12:00:00Z'}


def test_inventory_refuses_wrong_state_and_unknown_objects():
    check_inventory('CRIBADO_PASSED', ['smoke', 'cribado'], ['optimization'], [('MINTED', 'CRIBADO_PASSED')])
    for args in [
        ('REPLAY_PASSED', [], [], []),
        ('CRIBADO_PASSED', ['oos'], [], []),
        ('CRIBADO_PASSED', [], ['replay'], []),
        ('CRIBADO_PASSED', [], [], [('CRIBADO_PASSED', 'OOS_PASSED')]),
    ]:
        with pytest.raises(BoundaryError):
            check_inventory(*args)
