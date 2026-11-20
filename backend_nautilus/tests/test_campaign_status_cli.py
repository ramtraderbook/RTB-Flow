import hashlib
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from backend_nautilus.campaign.intake import prepare, persist, create
from backend_nautilus.campaign.contracts import GATE_TARGETS
from backend_nautilus.campaign.store import CampaignStore

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts/run_campaign.py'
YAML = b'name: example\nparameters: {}\n'
BRIEF = dict(symbol='BTCUSDT', timeframe='5m', directions='both', reference_capital=1000,
    sizing={}, execution={}, is_from='2026-01-01', is_to='2026-02-01',
    oos_from='2026-02-02', oos_to='2026-03-01', parameters={}, logic='test')


def invoke(cwd, db, config, campaign='c', candidate='d'):
    return subprocess.run([sys.executable, '-B', str(SCRIPT), 'status', '--db', str(db),
        '--config-id', config, '--campaign-id', campaign, '--candidate-id', candidate],
        cwd=cwd, capture_output=True, text=True, timeout=20)


@pytest.fixture
def setup(tmp_path):
    db = tmp_path / 'campaign.db'
    digest = hashlib.sha256(YAML).hexdigest()
    brief = prepare('example', YAML, digest, json.dumps(BRIEF).encode())
    ids = persist(str(db), 'example', YAML, digest, brief)
    create(str(db), ids['config_id'], 'c', 'd', 1)
    return tmp_path, db, ids['config_id']


def test_idea_status_exact_and_readonly(setup):
    cwd, db, config = setup
    with CampaignStore(str(db)) as store:
        wal = db.with_name(db.name + '-wal')
        before = db.read_bytes(), wal.read_bytes()
        result = invoke(cwd, db, config)
        stages = [dict(gate_id=gate, present=False, verdict=None,
            linked_to_transition=False, integrity_checked=False) for gate in GATE_TARGETS]
        expected = {'config_id': config, 'link_status': 'REQUESTED_UNVERIFIED',
                    'campaign_id': 'c', 'candidate_id': 'd', 'current_state': 'IDEA', 'stages': stages,
                    'staged_strategy_name': 'campaign_' + hashlib.sha256(json.dumps([config, 'c', 'd'], ensure_ascii=True).encode('utf-8')).hexdigest(),
                    'yaml_sha256': None}
        assert (result.returncode, result.stdout, result.stderr) == (0, json.dumps(expected, sort_keys=True, separators=(',', ':')) + '\n', '')
        assert (db.read_bytes(), wal.read_bytes()) == before
        assert BRIEF['oos_from'] not in result.stdout and BRIEF['oos_to'] not in result.stdout
        assert store.list_gate_results('d') == [] and store.list_transitions('d') == []


@pytest.mark.parametrize('which', ['db', 'config', 'campaign', 'candidate'])
def test_missing_or_crossed_identity_refuses_without_mutation(setup, which):
    cwd, db, config = setup
    with CampaignStore(str(db)):
        wal = db.with_name(db.name + '-wal')
        before = db.read_bytes(), wal.read_bytes()
        target = cwd / 'missing.db' if which == 'db' else db
        result = invoke(cwd, target, 'missing' if which == 'config' else config,
                        'missing' if which == 'campaign' else 'c', 'missing' if which == 'candidate' else 'd')
        assert (result.returncode, result.stdout, result.stderr) == (2, '',
            ('campaign database not found' if which == 'db' else 'campaign link not found') + '\n')
        assert (db.read_bytes(), wal.read_bytes()) == before
        assert not (cwd / 'missing.db').exists()
        assert not (cwd / 'rtbflow.db').exists()


def test_persisted_gate_progress(setup):
    cwd, db, config = setup
    with CampaignStore(str(db)) as store:
        store.record_gate_evidence_only(campaign_id='c', candidate_id='d', gate_id='static_validation',
            verdict='PASS', artifact_path=None, artifact_sha256=None, details_json='{}', produced_at_ms=2)
        wal = db.with_name(db.name + '-wal')
        before = db.read_bytes(), wal.read_bytes()
        result = invoke(cwd, db, config)
        assert result.returncode == 0 and result.stderr == ''
        report = json.loads(result.stdout)
        panel = next(stage for stage in report['stages'] if stage['gate_id'] == 'static_validation')
        assert panel == dict(gate_id='static_validation', present=True, verdict='PASS',
            linked_to_transition=False, integrity_checked=False)
        assert report['current_state'] == 'IDEA'
        assert (db.read_bytes(), wal.read_bytes()) == before


def test_crossed_and_invalid_bindings(setup):
    cwd, db, config = setup
    create(str(db), config, 'other', 'other-candidate', 2)
    with CampaignStore(str(db)) as store:
        wal = db.with_name(db.name + '-wal')
        before = db.read_bytes(), wal.read_bytes()
        result = invoke(cwd, db, config, 'c', 'other-candidate')
        assert (result.returncode, result.stdout, result.stderr) == (2, '', 'campaign link not found\n')
        assert (db.read_bytes(), wal.read_bytes()) == before
        with sqlite3.connect(str(db)) as conn:
            conn.execute("UPDATE campaigns SET is_from='broken' WHERE campaign_id='c'")
        before = db.read_bytes(), wal.read_bytes()
        result = invoke(cwd, db, config)
        assert (result.returncode, result.stdout, result.stderr) == (2, '', 'invalid strategy link\n')
        assert (db.read_bytes(), wal.read_bytes()) == before


def test_reserved_dates_in_evidence_are_not_disclosed(setup):
    cwd, db, config = setup
    with CampaignStore(str(db)) as store:
        store.record_gate_evidence_only(campaign_id='c', candidate_id='d', gate_id='static_validation',
            verdict='PASS', artifact_path=None, artifact_sha256=None,
            details_json=json.dumps({'note': '2026-02-15'}), produced_at_ms=2)
        wal = db.with_name(db.name + '-wal')
        before = db.read_bytes(), wal.read_bytes()
        result = invoke(cwd, db, config)
        assert result.returncode == 0 and result.stderr == ''
        assert '2026-02-15' not in result.stdout
        assert (db.read_bytes(), wal.read_bytes()) == before


def test_missing_artifact_refuses(setup):
    cwd, db, config = setup
    with CampaignStore(str(db)) as store:
        store.record_gate_evidence_only(campaign_id='c', candidate_id='d', gate_id='smoke',
            verdict='PASS', artifact_path=None, artifact_sha256=None, details_json='{}', produced_at_ms=2)
        wal = db.with_name(db.name + '-wal')
        before = db.read_bytes(), wal.read_bytes()
        result = invoke(cwd, db, config)
        assert (result.returncode, result.stdout, result.stderr) == (2, '', 'campaign status unavailable\n')
        assert (db.read_bytes(), wal.read_bytes()) == before


def test_malformed_evidence_refuses(setup):
    cwd, db, config = setup
    with CampaignStore(str(db)) as store:
        store.record_gate_evidence_only(campaign_id='c', candidate_id='d', gate_id='static_validation',
            verdict='PASS', artifact_path=None, artifact_sha256=None, details_json='[]', produced_at_ms=2)
        wal = db.with_name(db.name + '-wal')
        before = db.read_bytes(), wal.read_bytes()
        result = invoke(cwd, db, config)
        assert (result.returncode, result.stdout) == (2, '')
        assert result.stderr == 'campaign status unavailable\n'
        assert (db.read_bytes(), wal.read_bytes()) == before


def test_date_named_candidate_is_not_filtered(setup):
    cwd, db, config = setup
    create(str(db), config, '2026-02-02', '2026-02-15', 1)
    result = invoke(cwd, db, config, '2026-02-02', '2026-02-15')
    assert result.returncode == 0 and result.stderr == ''
    assert json.loads(result.stdout)['candidate_id'] == '2026-02-15'


def test_report_error_never_echoes_arbitrary_evidence(setup):
    cwd, db, config = setup
    with CampaignStore(str(db)) as store:
        store.record_gate_evidence_only(campaign_id='c', candidate_id='d', gate_id='wfo',
            verdict='PASS', artifact_path=None, artifact_sha256=None,
            details_json=json.dumps({'wfo_verdict': '2026-02-15'}), produced_at_ms=2)
        result = invoke(cwd, db, config)
        assert (result.returncode, result.stdout, result.stderr) == (2, '', 'campaign status unavailable\n')


def test_status_reads_one_snapshot_during_writer(setup, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location('status_probe', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    cwd, db, config = setup
    original = module.get_config_candidate_link
    def interleave(store, config_id, candidate_id):
        link = original(store, config_id, candidate_id)
        with CampaignStore(str(db)) as writer:
            writer.record_gate_evidence_only(campaign_id='c', candidate_id='d', gate_id='static_validation',
                verdict='PASS', artifact_path=None, artifact_sha256=None, details_json='{}', produced_at_ms=2)
        return link
    monkeypatch.setattr(module, 'get_config_candidate_link', interleave)
    report = module.status(str(db), config, 'c', 'd')
    assert report['link_status'] == 'REQUESTED_UNVERIFIED'
    assert not next(s for s in report['stages'] if s['gate_id'] == 'static_validation')['present']
    with CampaignStore(str(db), read_only=True) as reader:
        from backend_nautilus.campaign.reporting import build_candidate_status_report
        assert next(s for s in build_candidate_status_report(reader, campaign_id='c', candidate_id='d').stages if s.gate_id == 'static_validation').present
