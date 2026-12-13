import hashlib
import json
import sqlite3

from backend_nautilus.campaign.oos_policy import DEFAULT_OOS_POLICY

import pytest

from backend_nautilus.campaign import library, library_runner
from backend_nautilus.campaign.authoring import StrategyBrief, approve_parameters
from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.intake import create
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.campaign.states import CampaignState


class Gate:
    def __init__(self, name):
        self.name, self.calls = name, []

    def evaluate(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        ctx = args[0] if args else None
        return GateResult(self.name, ctx.campaign_id if ctx else kwargs['campaign_id'],
                          ctx.candidate_id if ctx else kwargs['candidate_id'],
                          Verdict.PASS, None, None, {}, 10)


@pytest.fixture
def setup(tmp_path):
    db = tmp_path / 'campaign.db'
    data = b'name: exact\n# preserve this comment\n'
    brief = StrategyBrief(symbol='BTCUSDT', timeframe='5m', directions='both',
        reference_capital=1000, sizing={}, execution={}, is_from='2024-01-01',
        is_to='2024-02-01', oos_from='2024-03-01', oos_to='2024-04-01',
        parameters={}, logic='test')
    with CampaignStore(str(db)) as store:
        store.ensure_schema()
        version = library.import_strategy_version(store, 'strategy', data, hashlib.sha256(data).hexdigest())
        config = library.register_strategy_config(store, version, brief)
    create(str(db), config, 'c-safe', 'd-safe', 0)
    with CampaignStore(str(db)) as store:
        gates = [Gate('static_validation'), Gate('smoke'), Gate('semantic_verification')]
        args = dict(config_id=config, campaign_id='c-safe', candidate_id='d-safe',
                    staging_root=tmp_path / 'staged', now_ms=10, actor='owner',
                    smoke_results_dir='supplied', acceptance_examples=('supplied',),
                    static_gate=gates[0], smoke_gate=gates[1], semantic_gate=gates[2])
        yield store, args, gates, data, db


def snapshot(store, db):
    return (dict(store.get_campaign_full('c-safe')), store.get_oos_status('c-safe'),
            dict(store.get_candidate_full('d-safe')),
            [dict(x) for x in store.list_transitions('d-safe')],
            [dict(x) for x in store.list_gate_results('d-safe')],
            tuple(p.read_bytes() if p.exists() else None for p in
                  (db, db.with_name(db.name + '-wal'))))


def advance(store, args, n=1):
    for _ in range(n):
        result = library_runner.advance_library_step(store, **args)
    return result


@pytest.mark.parametrize('campaign_id,candidate_id', [
    ('c/unsafe', 'd-safe'), ('c-safe', 'd/unsafe'),
    ('..', 'd-safe'), ('c-safe', '..'),
])
def test_unsafe_identity_refused_without_effects(setup, campaign_id, candidate_id):
    store, args, _, _, db = setup
    before = snapshot(store, db)
    with sqlite3.connect(str(db)) as connection:
        counts = tuple(connection.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                       for table in ('campaigns', 'campaign_candidates'))
    with pytest.raises(ValueError, match='invalid campaign or candidate identity'):
        create(str(db), args['config_id'], campaign_id, candidate_id, 0)
    with sqlite3.connect(str(db)) as connection:
        assert counts == tuple(connection.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                               for table in ('campaigns', 'campaign_candidates'))
    assert snapshot(store, db) == before
    assert not args['staging_root'].exists()


def test_one_step_exact_bytes_and_checkpoint(setup):
    store, args, gates, data, db = setup
    for target in ('GENERATED', 'STATIC_VALIDATED', 'SMOKE_PASSED', 'SEMANTIC_VERIFIED'):
        assert advance(store, args)['state'] == target
    assert gates[0].calls[0][1]['yaml_dict'] == {'name': 'exact'}
    ctx = gates[1].calls[0][0][0]
    staged = args['staging_root'] / (ctx.strategy_name + '.yaml')
    assert staged.read_bytes() == data
    assert gates[1].calls[0][1] == {'results_dir': 'supplied'}
    assert gates[2].calls[0][1]['examples'] == ('supplied',)
    before = snapshot(store, db)
    assert advance(store, args)['state'] == 'SEMANTIC_VERIFIED'
    assert snapshot(store, db) == before
    approve_parameters(store, campaign_id='c-safe', candidate_id='d-safe',
                       params_json=json.dumps({'campaign_oos_policy': DEFAULT_OOS_POLICY}), ts_ms=0)
    assert advance(store, args)['state'] == 'MINTED'
    assert store.get_candidate_full('d-safe')['yaml_sha256'] == hashlib.sha256(data).hexdigest()
    before = snapshot(store, db)
    assert advance(store, args)['state'] == 'MINTED'
    assert snapshot(store, db) == before
    assert [len(g.calls) for g in gates] == [1, 1, 1]


@pytest.mark.parametrize('field,value', [('config_id', 'wrong'), ('campaign_id', 'wrong'),
                                          ('candidate_id', 'wrong')])
def test_wrong_binding_preserves_everything(setup, field, value):
    store, args, gates, _, db = setup
    before = snapshot(store, db)
    args[field] = value
    with pytest.raises(ValueError):
        advance(store, args)
    assert snapshot(store, db) == before
    assert not args['staging_root'].exists()
    assert not any(g.calls for g in gates)
    args[field] = {'config_id': library.list_strategy_configs(store)[0]['config_id'],
                   'campaign_id': 'c-safe', 'candidate_id': 'd-safe'}[field]
    advance(store, args, 2)
    assert [row['id'] for row in store.list_transitions('d-safe')] == [1, 2]
    assert [row['id'] for row in store.list_gate_results('d-safe')] == [1]


def test_missing_checkpoint_no_driver(setup, monkeypatch):
    store, args, _, _, db = setup
    advance(store, args, 4)
    before = snapshot(store, db)
    def forbidden(**kwargs):
        raise AssertionError('driver constructed')
    args['driver_factory'] = forbidden
    monkeypatch.setattr(library_runner, 'stage_validated_yaml', forbidden)
    assert advance(store, args)['state'] == 'SEMANTIC_VERIFIED'
    assert snapshot(store, db) == before


def test_corrupt_approval_rejected_before_staging(setup, monkeypatch):
    store, args, _, _, db = setup
    advance(store, args, 4)
    approve_parameters(store, campaign_id='c-safe', candidate_id='d-safe',
                       params_json=json.dumps({'campaign_oos_policy': DEFAULT_OOS_POLICY}), ts_ms=0)
    with sqlite3.connect(str(db)) as connection:
        connection.execute("UPDATE campaign_candidates SET approved_params_sha256='wrong'")
    before = snapshot(store, db)
    def forbidden(**kwargs):
        raise AssertionError('driver constructed')
    args['driver_factory'] = forbidden
    monkeypatch.setattr(library_runner, 'stage_validated_yaml', forbidden)
    with pytest.raises(ValueError):
        advance(store, args)
    assert snapshot(store, db) == before


def test_invalid_root_and_mutated_staging_refused(setup, monkeypatch):
    store, args, _, _, db = setup
    bad = db.parent / 'file'
    bad.write_bytes(b'x')
    args['staging_root'] = bad
    before = snapshot(store, db)
    with pytest.raises(OSError):
        advance(store, args)
    assert snapshot(store, db) == before
    args['staging_root'] = db.parent / 'safe'
    original = library_runner.stage_validated_yaml
    def tamper(*a, **kw):
        path = original(*a, **kw)
        path.write_bytes(b'mutated')
        return path
    monkeypatch.setattr(library_runner, 'stage_validated_yaml', tamper)
    with pytest.raises(Exception, match='mutated'):
        advance(store, args)
    assert snapshot(store, db) == before


def test_existing_nonempty_approval_and_zero_timestamp(tmp_path):
    db = tmp_path / 'nonempty.db'
    data = b'name: strategy\nparameters: {period: 5}\n'
    brief = StrategyBrief(symbol='BTCUSDT', timeframe='5m', directions='both',
        reference_capital=1000, sizing={}, execution={}, is_from='2024-01-01',
        is_to='2024-02-01', oos_from='2024-03-01', oos_to='2024-04-01',
        parameters={'period': 5, 'campaign_oos_policy': DEFAULT_OOS_POLICY}, logic='test')
    with CampaignStore(str(db)) as store:
        store.ensure_schema()
        version = library.import_strategy_version(store, 's', data, hashlib.sha256(data).hexdigest())
        config = library.register_strategy_config(store, version, brief)
    create(str(db), config, 'c', 'd', 0)
    with CampaignStore(str(db)) as store:
        gates = [Gate('static_validation'), Gate('smoke'), Gate('semantic_verification')]
        args = dict(config_id=config, campaign_id='c', candidate_id='d',
                    staging_root=tmp_path / 'stage', now_ms=1, actor='test',
                    smoke_results_dir='supplied', acceptance_examples=(),
                    static_gate=gates[0], smoke_gate=gates[1], semantic_gate=gates[2])
        assert store.get_candidate_full('d')['owner_approval_ts_ms'] == 0
        assert advance(store, args, 5)['state'] == 'MINTED'
        assert store.get_candidate_full('d')['yaml_sha256'] == version


def test_other_candidate_checkpoint_not_inherited(setup):
    store, args, _, _, db = setup
    create(str(db), args['config_id'], 'other', 'other', 1)
    approve_parameters(store, campaign_id='other', candidate_id='other',
                       params_json=json.dumps({'campaign_oos_policy': DEFAULT_OOS_POLICY}), ts_ms=1)
    advance(store, args, 4)
    before = snapshot(store, db)
    assert advance(store, args)['status'] == 'AWAITING_APPROVAL'
    assert snapshot(store, db) == before


@pytest.mark.parametrize('data', [b'[]\n', b'null\n', b'hello\n'])
def test_non_mapping_version_refused_before_effects(setup, monkeypatch, data):
    store, args, gates, _, db = setup
    # Fault injection: the public importer normally rejects these roots.
    with monkeypatch.context() as fault:
        fault.setattr(library, 'project_parameters', lambda _: {})
        version = library.import_strategy_version(store, 'invalid-root', data, hashlib.sha256(data).hexdigest())
    brief = StrategyBrief(**library.get_strategy_config(store, args['config_id'])['brief'])
    config = library.register_strategy_config(store, version, brief)
    create(str(db), config, 'invalid', 'invalid', 2)
    args.update(config_id=config, campaign_id='invalid', candidate_id='invalid')
    before = (dict(store.get_candidate_full('invalid')), list(store.list_transitions('invalid')),
              tuple(p.read_bytes() if p.exists() else None for p in (db, db.with_name(db.name + '-wal'))))
    def forbidden(*a, **kw):
        raise AssertionError('unexpected side effect')
    monkeypatch.setattr(library_runner, 'stage_validated_yaml', forbidden)
    args['driver_factory'] = forbidden
    with pytest.raises(ValueError):
        advance(store, args)
    assert before == (dict(store.get_candidate_full('invalid')), list(store.list_transitions('invalid')),
                      tuple(p.read_bytes() if p.exists() else None for p in (db, db.with_name(db.name + '-wal'))))
    assert not args['staging_root'].exists()
    assert not any(g.calls for g in gates)


@pytest.mark.parametrize('state', [s for s in CampaignState if s not in {
    CampaignState.IDEA, CampaignState.GENERATED, CampaignState.STATIC_VALIDATED,
    CampaignState.SMOKE_PASSED, CampaignState.SEMANTIC_VERIFIED}])
def test_postmint_and_terminal_return_control(setup, monkeypatch, state):
    store, args, _, _, db = setup
    with sqlite3.connect(str(db)) as connection:
        connection.execute('UPDATE campaign_candidates SET state=?', (state.value,))
    before = snapshot(store, db)
    def forbidden(*a, **kw):
        raise AssertionError('unexpected downstream call')
    monkeypatch.setattr(library_runner, 'stage_validated_yaml', forbidden)
    args.update(driver_factory=forbidden, static_gate=None, smoke_gate=None, semantic_gate=None)
    assert advance(store, args) == {'status': 'CONTROL', 'state': state.value, 'downstream_calls': 0}
    assert snapshot(store, db) == before


def test_embedded_parameter_mismatch_before_staging(setup, monkeypatch):
    store, args, _, _, db = setup
    data = b'name: test\nparameters: {period: 5}\n'
    version = library.import_strategy_version(store, 'embedded', data, hashlib.sha256(data).hexdigest())
    brief = StrategyBrief(**library.get_strategy_config(store, args['config_id'])['brief'])
    config = library.register_strategy_config(store, version, brief)
    create(str(db), config, 'embedded', 'embedded', 1)
    args.update(config_id=config, campaign_id='embedded', candidate_id='embedded')
    advance(store, args, 4)
    approve_parameters(store, campaign_id='embedded', candidate_id='embedded', params_json=json.dumps({'period': 6, 'campaign_oos_policy': DEFAULT_OOS_POLICY}), ts_ms=2)
    before = (dict(store.get_candidate_full('embedded')), list(store.list_transitions('embedded')),
              db.read_bytes(), db.with_name(db.name + '-wal').read_bytes())
    def forbidden(*a, **kw):
        raise AssertionError('unexpected side effect')
    monkeypatch.setattr(library_runner, 'stage_validated_yaml', forbidden)
    args['driver_factory'] = forbidden
    with pytest.raises(ValueError, match='parameters mismatch'):
        advance(store, args)
    assert before == (dict(store.get_candidate_full('embedded')), list(store.list_transitions('embedded')),
                      db.read_bytes(), db.with_name(db.name + '-wal').read_bytes())


def test_verified_bytes_reach_real_mint_after_replacement(setup, monkeypatch):
    store, args, _, data, _ = setup
    advance(store, args, 4)
    approve_parameters(store, campaign_id='c-safe', candidate_id='d-safe', params_json=json.dumps({'campaign_oos_policy': DEFAULT_OOS_POLICY}), ts_ms=0)
    original = library_runner.read_verified_staged_yaml
    calls = []
    def replace_after_read(path, digest):
        verified = original(path, digest)
        calls.append(verified)
        path.write_bytes(b'name: replaced\n')
        return verified
    monkeypatch.setattr(library_runner, 'read_verified_staged_yaml', replace_after_read)
    assert advance(store, args)['state'] == 'MINTED'
    assert calls == [data]
    assert store.get_candidate_full('d-safe')['yaml_sha256'] == hashlib.sha256(data).hexdigest()


def test_corrupt_version_refused_before_staging(setup):
    store, args, _, _, db = setup
    with sqlite3.connect(str(db)) as connection:
        connection.execute("UPDATE campaign_strategy_versions SET yaml_bytes=?", (b'name: altered',))
    before = snapshot(store, db)
    with pytest.raises(Exception):
        advance(store, args)
    assert snapshot(store, db) == before
    assert not args['staging_root'].exists()
