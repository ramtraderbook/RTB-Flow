"""Public read API checks on owned synthetic data, never financial proof."""
import hashlib
import json
import sqlite3
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend_nautilus.api import campaign_routes as routes
from backend_nautilus.campaign import library, machine
from backend_nautilus.campaign.authoring import StrategyBrief
from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.store import CampaignStore


@pytest.fixture
def context(tmp_path, monkeypatch, request):
    db = tmp_path / 'campaign.db'
    data = b'# exact bytes\r\nname: example\r\nparameters: {}\r\n'
    sha = hashlib.sha256(data).hexdigest()
    identity, campaign, candidate = 'Caf\u00e9 BTC/alpha', 'camp:uno', 'candidate:uno'
    brief = StrategyBrief(symbol='BTCUSDT', timeframe=getattr(request, 'param', '15m'), directions='both',
        reference_capital=1000, sizing={}, execution={}, is_from='2026-01-01',
        is_to='2026-01-31', oos_from='2026-02-01', oos_to='2026-02-28',
        parameters={}, logic='private logic')
    with CampaignStore(str(db)) as store:
        store.ensure_schema()
        library.import_strategy_version(store, identity, data, sha)
        config = library.register_strategy_config(store, sha, brief)
        store.create_campaign(campaign_id=campaign, candidate_id=candidate, created_at_ms=0,
            symbol=brief.symbol, brief_json=brief.to_json(), is_from=brief.is_from,
            is_to=brief.is_to, oos_from=brief.oos_from, oos_to=brief.oos_to)
        library.attach_config_to_candidate(store, config, campaign, candidate)
        for verdict in (Verdict.INCONCLUSIVE, Verdict.ENGINE_ERROR, Verdict.INCONCLUSIVE):
            machine.apply_gate_result(store, GateResult(gate_id='wfo', campaign_id=campaign,
                candidate_id=candidate, verdict=verdict, artifact_path='private/path',
                artifact_sha256=None, details={'reason': '2026-02-01 private/path'},
                produced_at_ms=0), ts_ms=0)
    monkeypatch.setattr(routes, '_DB_PATH', str(db))
    app = FastAPI()
    app.include_router(routes.router)
    return dict(db=db, data=data, sha=sha, identity=identity, campaign=campaign,
                candidate=candidate, config=config, app=app)


def public_state(ctx):
    with CampaignStore(str(ctx['db']), read_only=True) as store:
        with store.read_snapshot():
            return (dict(store.get_candidate(ctx['candidate'])),
                [dict(r) for r in store.list_transitions(ctx['candidate'])],
                [dict(r) for r in store.list_gate_results(ctx['candidate'])],
                store.get_oos_status(ctx['campaign']),
                library.get_strategy_config(store, ctx['config']),
                library.list_config_candidate_links(store, ctx['config']))


def inventory(ctx):
    return {p.name: p.read_bytes() for p in ctx['db'].parent.iterdir()
            if p.is_file() and not p.name.endswith('-shm')}


def yaml_url(ctx, sha=None, identity=None):
    return ('/api/campaigns/library/'+quote(identity or ctx['identity'], safe='')
            +'/versions/'+(sha or ctx['sha'])+'/yaml')


def test_indexes_link_configuration_without_claiming_final_attempt(context):
    ctx = context
    before = public_state(ctx), inventory(ctx)
    with TestClient(ctx['app']) as client:
        executions = client.get('/api/campaigns/executions')
        results = client.get('/api/campaigns/results')
        libraries = client.get('/api/campaigns/library')
    assert [executions.status_code, results.status_code, libraries.status_code] == [200]*3
    execution, = executions.json()
    assert execution['state'] == 'IDEA' and execution['integrity_checked'] is False
    assert execution['latest_gate'] == {'gate_result_id': 3, 'gate_id': 'wfo', 'verdict': 'INCONCLUSIVE'}
    configuration, = execution['configurations']
    assert configuration == dict(config_id=ctx['config'], strategy_id=ctx['identity'],
        yaml_sha256=ctx['sha'], symbol='BTCUSDT', primary_timeframe='15m',
        entry_cadence='5m', link_status='REQUESTED_UNVERIFIED')
    assert [r['gate_result_id'] for r in results.json()] == [1, 3]
    for result in results.json():
        assert result['kind'] == 'gate_attempt' and result['currentness'] == 'unknown'
        assert result['candidate_outcome'] is None and result['integrity_checked'] is False
        assert result['configurations'] == [configuration]
    assert libraries.json()[0]['strategy_id'] == ctx['identity']
    for response in (executions, results, libraries):
        for private in ('2026-02-01', '2026-02-28', 'private/path', 'private logic'):
            assert private not in response.text
    assert (public_state(ctx), inventory(ctx)) == before


@pytest.mark.parametrize('context', ['30s'], indirect=True)
def test_existing_timeframe_metadata_does_not_change_entry_cadence(context):
    before = public_state(context), inventory(context)
    with TestClient(context['app']) as client:
        response = client.get('/api/campaigns/library')
    assert response.status_code == 200
    config = response.json()[0]['versions'][0]['configurations'][0]
    assert config['primary_timeframe'] == '30s' and config['entry_cadence'] == '5m'
    assert (public_state(context), inventory(context)) == before


def test_exact_export_and_missing_versions_preserve_everything(context):
    ctx = context
    before = public_state(ctx), inventory(ctx)
    with TestClient(ctx['app']) as client:
        response = client.get(yaml_url(ctx))
        missing = client.get(yaml_url(ctx, sha='0'*64))
        wrong_identity = client.get(yaml_url(ctx, identity='other'))
        rejected_write = client.post('/api/campaigns/library')
    assert response.status_code == 200 and response.content == ctx['data']
    assert response.headers['content-type'] == 'application/yaml'
    assert response.headers['content-disposition'] == f'attachment; filename="{ctx["sha"]}.yaml"'
    assert missing.status_code == wrong_identity.status_code == 404
    assert missing.json() == wrong_identity.json() == {'detail': 'strategy version not found'}
    assert rejected_write.status_code == 405
    assert (public_state(ctx), inventory(ctx)) == before


@pytest.mark.parametrize('endpoint', ['/api/campaigns', '/api/campaigns/executions',
                                     '/api/campaigns/results', '/api/campaigns/library'])
def test_missing_database_refuses_without_creation(tmp_path, monkeypatch, endpoint):
    db = tmp_path/'missing.db'
    monkeypatch.setattr(routes, '_DB_PATH', str(db))
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        response = client.get(endpoint)
    assert response.status_code == 503
    assert 'schema not initialized' in response.json()['detail']
    assert list(tmp_path.iterdir()) == []


def test_public_session_is_read_only_and_legacy_shape_preserved(context, monkeypatch):
    ctx = context
    before = public_state(ctx), inventory(ctx)
    with CampaignStore(str(ctx['db']), read_only=True) as reader:
        campaign = reader.list_campaigns()[0]
        expected = {key: campaign[key] for key in
                    ('campaign_id', 'created_at_ms', 'symbol', 'is_from', 'is_to', 'status')}
    original = routes.CampaignStore
    refusals = []
    def inspect_connection(*args, **kwargs):
        store = original(*args, **kwargs)
        # Probe the actual request connection before snapshot BEGIN. Inside a
        # snapshot, a nested-transaction refusal cannot prove physical read-only.
        try:
            store.create_campaign(campaign_id='forbidden', candidate_id='forbidden',
                created_at_ms=0, symbol='BTCUSDT', brief_json='{}',
                is_from='2026-01-01', is_to='2026-01-31',
                oos_from='2026-02-01', oos_to='2026-02-28')
        except sqlite3.OperationalError as exc:
            refusals.append((exc.sqlite_errorcode, str(exc)))
        except BaseException:
            store.close()
            raise
        return store
    monkeypatch.setattr(routes, 'CampaignStore', inspect_connection)
    with TestClient(ctx['app']) as client:
        response = client.get('/api/campaigns')
    assert response.status_code == 200
    # Assert outside the ASGI worker: pytest.Failed is a BaseException and
    # otherwise masks a negative control with an AnyIO portal shutdown error.
    assert refusals == [(sqlite3.SQLITE_READONLY, 'attempt to write a readonly database')]
    assert response.json() == [expected]
    assert (public_state(ctx), inventory(ctx)) == before


def test_related_reads_share_one_snapshot(context, monkeypatch):
    ctx = context
    original = CampaignStore.list_campaigns
    fired = []
    def concurrent_update(reader):
        rows = original(reader)
        if not fired:
            fired.append(True)
            with CampaignStore(str(ctx['db']), create=False) as writer:
                # Synthetic concurrent writer, not an HTTP effect or financial verdict.
                writer.compare_and_swap_transition(campaign_id=ctx['campaign'],
                    candidate_id=ctx['candidate'], from_state='IDEA',
                    to_state='CANDIDATE_REJECTED', ts_ms=0, actor='fixture')
        return rows
    monkeypatch.setattr(CampaignStore, 'list_campaigns', concurrent_update)
    with TestClient(ctx['app']) as client:
        first = client.get('/api/campaigns/executions')
        second = client.get('/api/campaigns/executions')
    assert first.status_code == second.status_code == 200
    assert first.json()[0]['state'] == 'IDEA'
    assert second.json()[0]['state'] == 'CANDIDATE_REJECTED'
    assert len(fired) == 1


def test_corrupt_version_refuses_without_disclosure_or_mutation(context, monkeypatch):
    ctx = context
    before = public_state(ctx), inventory(ctx)
    original = CampaignStore.get_strategy_version
    def corrupt(store, version):
        row = original(store, version)
        return {**row, 'yaml_bytes': b'private malformed content'} if row else row
    with monkeypatch.context() as patch:
        patch.setattr(CampaignStore, 'get_strategy_version', corrupt)
        with TestClient(ctx['app']) as client:
            responses = [client.get('/api/campaigns/'+name)
                         for name in ('executions', 'results', 'library')]
            responses.append(client.get(yaml_url(ctx)))
        for response in responses:
            assert response.status_code == 409
            assert response.json() == {'detail': 'invalid library integrity'}
    assert (public_state(ctx), inventory(ctx)) == before
