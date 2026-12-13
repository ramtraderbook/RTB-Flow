import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from backend_nautilus.campaign.intake import prepare, persist, create
from backend_nautilus.campaign.oos_policy import DEFAULT_OOS_POLICY

APPROVED = json.dumps({'campaign_oos_policy': DEFAULT_OOS_POLICY}, sort_keys=True)
from backend_nautilus.campaign.store import CampaignStore

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts/run_campaign.py'
BRIEF = dict(symbol='BTCUSDT', timeframe='5m', directions='both', reference_capital=1000,
    sizing={}, execution={}, is_from='2026-01-01', is_to='2026-02-01',
    oos_from='2026-02-02', oos_to='2026-03-01', parameters={}, logic='test')


def fixture(tmp_path, yaml=b'name: example\nparameters: {}\n'):
    db = tmp_path / 'campaign.db'
    digest = hashlib.sha256(yaml).hexdigest()
    brief = prepare('example', yaml, digest, json.dumps(BRIEF).encode())
    config = persist(str(db), 'example', yaml, digest, brief)['config_id']
    create(str(db), config, 'c', 'd', 1)
    return db, config, digest


def call(tmp_path, db, config, digest, content=APPROVED, campaign='c', candidate='d'):
    params = tmp_path / 'params.json'
    params.write_text(content, encoding='utf-8')
    return subprocess.run([sys.executable, '-B', str(SCRIPT), 'approve-parameters', '--db', str(db),
        '--config-id', config, '--campaign-id', campaign, '--candidate-id', candidate,
        '--params', str(params), '--expected-yaml-sha256', digest, '--ts-ms', '0'],
        cwd=tmp_path, capture_output=True, text=True, timeout=20)


def snapshot(db):
    with CampaignStore(str(db), read_only=True) as store:
        return dict(store.get_candidate_full('d')), store.list_transitions('d'), store.list_gate_results('d'), store.get_oos_status('c')


def test_root_help_distinguishes_parameter_checkpoint(tmp_path):
    result = subprocess.run([sys.executable, '-B', str(SCRIPT), '--help'], cwd=tmp_path,
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0 and result.stderr == ''
    assert 'explicit parameter checkpoint' in result.stdout
    assert 'financial approval' in result.stdout
    assert 'approve-parameters' in result.stdout


def test_explicit_empty_and_zero(tmp_path):
    db, config, digest = fixture(tmp_path)
    before = snapshot(db)
    result = call(tmp_path, db, config, digest)
    assert result.returncode == 0 and result.stderr == ''
    out = json.loads(result.stdout)
    assert out == dict(config_id=config, campaign_id='c', candidate_id='d', yaml_sha256=digest,
                       approved_params_sha256=hashlib.sha256(APPROVED.encode()).hexdigest(), state='IDEA')
    after = snapshot(db)
    assert after[0]['owner_approval_ts_ms'] == 0 and after[0]['params_json'] == APPROVED
    assert after[0]['state'] == before[0]['state'] and after[1:] == before[1:]
    assert not (tmp_path / 'rtbflow.db').exists()


@pytest.mark.parametrize('kind', ['config', 'campaign', 'candidate', 'hash', 'embedded', 'json', 'list', 'nan', 'overflow', 'db'])
def test_rejections_preserve_public_state(tmp_path, kind):
    db, config, digest = fixture(tmp_path)
    before = snapshot(db)
    target = tmp_path / 'missing.db' if kind == 'db' else db
    result = call(tmp_path, target, 'wrong' if kind == 'config' else config,
        '0' * 64 if kind == 'hash' else digest,
        {'embedded': json.dumps({'x': 1, 'campaign_oos_policy': DEFAULT_OOS_POLICY}), 'json': '{', 'list': '[]', 'nan': '{"x":NaN}',
         'overflow': '{"x":1e999}'}.get(kind, APPROVED),
        'wrong' if kind == 'campaign' else 'c', 'wrong' if kind == 'candidate' else 'd')
    assert (result.returncode, result.stdout, result.stderr) == (2, '', 'parameter approval unavailable\n')
    assert snapshot(db) == before
    assert not (tmp_path / 'missing.db').exists() and not (tmp_path / 'rtbflow.db').exists()


def test_rejects_minted_without_mutation(tmp_path):
    db, config, digest = fixture(tmp_path)
    with CampaignStore(str(db)) as store:
        store.compare_and_swap_transition(campaign_id='c', candidate_id='d', from_state='IDEA',
            to_state='MINTED', ts_ms=2, actor='fixture')
    before = snapshot(db)
    result = call(tmp_path, db, config, digest)
    assert (result.returncode, result.stdout, result.stderr) == (2, '', 'parameter approval unavailable\n')
    assert snapshot(db) == before


def test_missing_schema_is_not_created(tmp_path):
    import sqlite3
    db = tmp_path / 'empty.db'
    with sqlite3.connect(str(db)):
        pass
    before = db.read_bytes()
    result = call(tmp_path, db, 'config', '0' * 64)
    assert (result.returncode, result.stdout, result.stderr) == (2, '', 'parameter approval unavailable\n')
    assert db.read_bytes() == before
    with sqlite3.connect(str(db)) as conn:
        assert conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == []


def test_disappeared_after_preflight_does_not_create(tmp_path, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location('campaign_cli_probe', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    db, config, digest = fixture(tmp_path)
    params = tmp_path / 'params.json'
    params.write_text(APPROVED, encoding='utf-8')
    missing = tmp_path / 'disappeared.db'
    original = module.CampaignStore
    def open_store(path, **kwargs):
        return original(str(missing) if kwargs.get('create') is False else path, **kwargs)
    monkeypatch.setattr(module, 'CampaignStore', open_store)
    before = snapshot(db)
    with pytest.raises(Exception, match='unable to open database'):
        module.approve_checkpoint(str(db), config, 'c', 'd', str(params), digest, 0)
    assert not missing.exists() and snapshot(db) == before


def test_reapproval_is_permitted(tmp_path):
    db, config, digest = fixture(tmp_path, b'name: example\n')
    assert call(tmp_path, db, config, digest, json.dumps({'x': 1, 'campaign_oos_policy': DEFAULT_OOS_POLICY})).returncode == 0
    result = call(tmp_path, db, config, digest, json.dumps({'x': 2, 'campaign_oos_policy': DEFAULT_OOS_POLICY}))
    assert result.returncode == 0 and result.stderr == ''
    assert json.loads(snapshot(db)[0]['params_json']) == {'x': 2, 'campaign_oos_policy': DEFAULT_OOS_POLICY}


def test_absent_mapping_explicit_not_derived(tmp_path):
    db, config, digest = fixture(tmp_path, b'name: example\n')
    result = call(tmp_path, db, config, digest, json.dumps({'x': 1, 'campaign_oos_policy': DEFAULT_OOS_POLICY}))
    assert result.returncode == 0 and result.stderr == ''
    assert json.loads(snapshot(db)[0]['params_json']) == {'x': 1, 'campaign_oos_policy': DEFAULT_OOS_POLICY}
