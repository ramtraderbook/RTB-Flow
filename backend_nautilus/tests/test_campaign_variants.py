import hashlib
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import json
import subprocess
import sys
from pathlib import Path

import pytest

from backend_nautilus.campaign import intake, library
from backend_nautilus.campaign.authoring import StrategyBrief
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.tests.test_campaign_intake_cli import BRIEF, YAML


@pytest.fixture
def setup(tmp_path):
    db = str(tmp_path / 'campaign.db')
    with CampaignStore(db) as store:
        store.ensure_schema()
        configs = []
        for i in range(3):
            data = YAML + f'# variant {i}\n'.encode()
            version = library.import_strategy_version(store, 'example', data, hashlib.sha256(data).hexdigest())
            configs.append(library.register_strategy_config(store, version, StrategyBrief(**BRIEF)))
    intake.create(db, configs[0], 'camp', 'first', 1)
    return db, configs


def snapshot(db):
    with CampaignStore(db, read_only=True) as store:
        return ([dict(r) for r in store.list_candidates_for_campaign('camp')],
                library.list_strategy_links(store), store.get_oos_status('camp'),
                dict(store.get_campaign_full('camp')))


def test_variant_automatically_opens_funnel(setup):
    from backend_nautilus.campaign.funnel import FunnelStore
    db, configs = setup
    intake.add_variant(db, configs[1], 'camp', 'v1', 2)
    funnel = FunnelStore(db).status('camp')['funnel']
    assert (funnel['status'], funnel['shortlist_k'], funnel['policy_version']) == ('OPEN', 2, 'funnel-v1')


def test_variant_refused_after_replay_evidence(setup):
    db, configs = setup
    with CampaignStore(db) as store:
        store.record_gate_evidence_only(campaign_id='camp', candidate_id='first', gate_id='replay', verdict='FAIL', artifact_path=None, artifact_sha256=None, details_json='{}', produced_at_ms=2)
    before = snapshot(db)
    with pytest.raises(ValueError, match='Replay'):
        intake.add_variant(db, configs[1], 'camp', 'v1', 3)
    assert snapshot(db) == before


@pytest.mark.parametrize('stage', ['replay', 'oos'])
@pytest.mark.parametrize('status', ['SPAWNING', 'RUNNING'])
def test_variant_refused_while_stage_in_flight(setup, stage, status):
    from types import SimpleNamespace
    from backend_nautilus.campaign.stage_runs import StageRunStore
    from backend_nautilus.campaign.funnel import FunnelStore

    db, configs = setup
    probe = SimpleNamespace(current_identity=lambda: (123, SimpleNamespace(alive=True, created_at=1)))
    runs = StageRunStore(db, lambda: 2, probe)
    claim = runs.claim('camp', 'first', stage, 'plan', 'input', 'owner', 100)
    assert claim.acquired
    if status == 'RUNNING':
        runs.mark_spawned(claim.run['run_id'], 'owner', 456, 1)
    before = snapshot(db)
    with pytest.raises(ValueError, match='stage in flight'):
        intake.add_variant(db, configs[1], 'camp', 'v1', 3)
    assert snapshot(db) == before
    assert FunnelStore(db).status('camp')['funnel'] is None


def test_variants_and_refusals(setup):
    db, configs = setup
    for i in (1, 2):
        result = intake.add_variant(db, configs[i], 'camp', f'v{i}', i + 1)
        assert result == dict(campaign_id='camp', candidate_id=f'v{i}', config_id=configs[i], state='IDEA', link_status='REQUESTED_UNVERIFIED')
    candidates, links, oos, campaign = snapshot(db)
    assert [r['state'] for r in candidates] == ['IDEA'] * 3
    assert {x['config_id'] for x in links} == set(configs)
    assert oos == (False, False)
    assert (campaign['is_from'], campaign['is_to']) == (BRIEF['is_from'], BRIEF['is_to'])
    for config, campaign_id, candidate, error in [(configs[1], 'camp', 'v1', 'candidate already exists'), (configs[0], 'camp', 'duplicate', 'duplicate campaign YAML'), (configs[1], 'missing', 'other', 'campaign not found')]:
        before = snapshot(db)
        with pytest.raises(ValueError, match=error):
            intake.add_variant(db, config, campaign_id, candidate, 5)
        after = snapshot(db)
        assert after == before
        assert tuple(map(len, after[:2])) == tuple(map(len, before[:2]))


def test_cli_variant_and_duplicate(setup):
    db, configs = setup
    script = Path(__file__).resolve().parents[2] / 'scripts/run_campaign.py'
    command = [sys.executable, '-B', str(script), 'add-variant', '--db', db, '--campaign-id', 'camp', '--candidate-id', 'v1', '--config-id', configs[1], '--ts-ms', '2']
    result = subprocess.run(command, capture_output=True, text=True, timeout=20)
    expected = dict(campaign_id='camp', candidate_id='v1', config_id=configs[1], state='IDEA', link_status='REQUESTED_UNVERIFIED')
    assert (result.returncode, result.stdout, result.stderr) == (0, json.dumps(expected, sort_keys=True, separators=(',', ':')) + '\n', '')
    before = snapshot(db)
    result = subprocess.run(command, capture_output=True, text=True, timeout=20)
    assert (result.returncode, result.stdout, result.stderr) == (2, '', 'candidate already exists\n')
    assert snapshot(db) == before


@pytest.mark.parametrize('config_index,campaign,error', [(0, 'camp', 'duplicate campaign YAML'), (1, 'missing', 'campaign not found')])
def test_cli_refusal_has_no_output_or_rows(setup, config_index, campaign, error):
    db, configs = setup
    script = Path(__file__).resolve().parents[2] / 'scripts/run_campaign.py'
    before = snapshot(db)
    result = subprocess.run([sys.executable, '-B', str(script), 'add-variant', '--db', db,
                             '--campaign-id', campaign, '--candidate-id', 'new',
                             '--config-id', configs[config_index], '--ts-ms', '4'],
                            capture_output=True, text=True, timeout=20)
    assert (result.returncode, result.stdout, result.stderr) == (2, '', error + '\n')
    after = snapshot(db)
    assert after == before
    assert tuple(map(len, after[:2])) == tuple(map(len, before[:2]))


@pytest.mark.parametrize('closed', ['oos', 'funnel'])
def test_closed_campaign_refuses(setup, closed):
    db, configs = setup
    add_variant = intake.add_variant
    if closed == 'oos':
        from backend_nautilus.campaign.authoring import approve_parameters
        digest = hashlib.sha256(YAML + b'# variant 0\n').hexdigest()
        with CampaignStore(db) as store:
            from backend_nautilus.campaign.oos_policy import DEFAULT_OOS_POLICY
            approve_parameters(store, campaign_id='camp', candidate_id='first', params_json=json.dumps({'campaign_oos_policy': DEFAULT_OOS_POLICY}), ts_ms=2)
            store.mint_candidate(campaign_id='camp', candidate_id='first', from_state='IDEA', to_state='MINTED', yaml_sha256=digest, ts_ms=2, actor='test')
            store.reveal_oos_window(campaign_id='camp', candidate_id='first', yaml_sha256=digest, ts_ms=2)
    else:
        from backend_nautilus.campaign.funnel import FunnelStore
        funnel = FunnelStore(db)
        funnel.open_funnel('camp')
        with CampaignStore(db) as store:
            store.record_gate_evidence_only(campaign_id='camp', candidate_id='first', gate_id='cribado', verdict='FAIL', artifact_path=None, artifact_sha256=None, details_json='{}', produced_at_ms=2)
        funnel.freeze('camp', 3)
    before = snapshot(db)
    with pytest.raises(ValueError, match='campaign OOS already reserved' if closed == 'oos' else 'campaign funnel is frozen'):
        add_variant(db, configs[1], 'camp', 'new', 4)
    after = snapshot(db)
    assert after == before
    assert tuple(map(len, after[:2])) == tuple(map(len, before[:2]))


def test_concurrent_same_candidate_only_one_succeeds(setup):
    db, configs = setup
    barrier = Barrier(2)
    def attempt(config):
        barrier.wait(timeout=10)
        try:
            return intake.add_variant(db, config, 'camp', 'raced', 4)
        except ValueError as exc:
            return str(exc)
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(attempt, configs[1:]))
    assert sum(isinstance(result, dict) for result in results) == 1
    assert sum(result == 'candidate already exists' for result in results) == 1
    candidates, links, oos, _ = snapshot(db)
    assert len(candidates) == len(links) == 2
    assert [row['candidate_id'] for row in candidates].count('raced') == 1
    assert oos == (False, False)
