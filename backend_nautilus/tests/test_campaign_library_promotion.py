import hashlib

import pytest

from backend_nautilus.campaign import library
from backend_nautilus.campaign.authoring import StrategyBrief
from backend_nautilus.campaign.errors import StaleStateError
from backend_nautilus.campaign.store import CampaignStore


def sha(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def setup(tmp_path):
    with CampaignStore(str(tmp_path / 'campaign.db')) as store:
        store.ensure_schema()
        base = b'name: example\nparameters: {x: 1}\nstop_loss: 1\n'
        version = library.import_strategy_version(store, 'strategy', base, sha(base))
        brief = StrategyBrief(symbol='BTCUSDT', timeframe='5m', directions='both',
            reference_capital=1000, sizing={}, execution={}, is_from='2024-01-01',
            is_to='2024-02-01', oos_from='2024-03-01', oos_to='2024-04-01',
            parameters={}, logic='test')
        config = library.register_strategy_config(store, version, brief)
        store.create_campaign(campaign_id='c', candidate_id='d', created_at_ms=1,
            symbol=brief.symbol, brief_json=brief.to_json(), is_from=brief.is_from,
            is_to=brief.is_to, oos_from=brief.oos_from, oos_to=brief.oos_to,
            approved_params_sha256='approved', owner_approval_ts_ms=1)
        library.attach_config_to_candidate(store, config, 'c', 'd')
        yield store, config, base


def promote(store, config, data, **overrides):
    args = dict(campaign_id='c', candidate_id='d', expected_config_id=config,
        new_yaml_bytes=data, new_yaml_sha256=sha(data), expected_state='IDEA',
        expected_approved_params_sha256='approved')
    args.update(overrides)
    return library.promote_optimized_version(store, **args)


def test_promote_repeat_and_attach_unchanged(setup):
    store, config, base = setup
    optimized = base.replace(b'stop_loss: 1', b'stop_loss: 2')
    result = promote(store, config, optimized)
    assert promote(store, config, optimized) == result
    assert result['previous_config_id'] == config
    new_id = result['config_id']
    assert library.get_config_candidate_link(store, new_id, 'd')['status'] == 'REQUESTED_UNVERIFIED'
    assert library.get_config_candidate_link(store, config, 'd') is None
    assert library.get_strategy_config(store, new_id)['brief'] == library.get_strategy_config(store, config)['brief']
    assert store.get_strategy_version(sha(optimized))['strategy_id'] == 'strategy'
    assert len(library.list_optimization_promotions(store, 'd')) == 1
    with pytest.raises(ValueError):
        library.attach_config_to_candidate(store, config, 'c', 'd')


@pytest.mark.parametrize('guard', ['state', 'wrong_state', 'link', 'approval', 'minted', 'campaign'])
def test_guard_refuses_without_writes(setup, guard):
    store, config, base = setup
    args = {}
    if guard == 'state':
        store.compare_and_swap_transition(campaign_id='c', candidate_id='d', from_state='IDEA', to_state='GENERATED', ts_ms=2, actor='test')
    elif guard == 'wrong_state':
        args['expected_state'] = 'MINTED'
    elif guard == 'link':
        args['expected_config_id'] = 'missing'
    elif guard == 'approval':
        args['expected_approved_params_sha256'] = 'wrong'
    elif guard == 'minted':
        store._conn.execute("UPDATE campaign_candidates SET yaml_sha256='minted' WHERE candidate_id='d'")
    else:
        args['campaign_id'] = 'other'
    before = (library.list_strategy_configs(store), store.list_strategy_versions('strategy'), dict(store.get_candidate_full('d')))
    with pytest.raises(StaleStateError):
        promote(store, config, base.replace(b'stop_loss: 1', b'stop_loss: 2'), **args)
    assert (library.list_strategy_configs(store), store.list_strategy_versions('strategy'), dict(store.get_candidate_full('d'))) == before
    assert library.list_optimization_promotions(store, 'd') == []


def test_base_winner_is_idempotent(setup):
    store, config, base = setup
    assert promote(store, config, base) == {'previous_config_id': config, 'config_id': config}
    assert promote(store, config, base) == {'previous_config_id': config, 'config_id': config}
    assert len(library.list_optimization_promotions(store, 'd')) == 1


def test_transaction_rolls_back_after_version_insert(setup):
    import sqlite3
    store, config, base = setup
    store._conn.execute("CREATE TRIGGER fail_promotion BEFORE INSERT ON campaign_optimization_promotions BEGIN SELECT RAISE(ABORT, 'failure'); END")
    data = base.replace(b'stop_loss: 1', b'stop_loss: 2')
    with pytest.raises(sqlite3.IntegrityError):
        promote(store, config, data)
    assert store.get_strategy_version(sha(data)) is None
    assert library.get_config_candidate_link(store, config, 'd') is not None
    assert library.list_optimization_promotions(store, 'd') == []


def test_existing_schema_upgrade_preserves_data_and_is_idempotent(tmp_path):
    import sqlite3
    from backend_nautilus.campaign.schema import (CAMPAIGN_TABLES_DDL,
        CAMPAIGN_RECONCILE_TARGETS, CREATE_CAMPAIGN_OPTIMIZATION_PROMOTIONS)

    path = str(tmp_path / 'old.db')
    with sqlite3.connect(path) as conn:
        for ddl in CAMPAIGN_TABLES_DDL:
            if ddl != CREATE_CAMPAIGN_OPTIMIZATION_PROMOTIONS:
                conn.execute(ddl)
        for table, columns in CAMPAIGN_RECONCILE_TARGETS:
            for column, kind in columns.items():
                conn.execute(f'ALTER TABLE {table} ADD COLUMN {column} {kind}')
    with CampaignStore(path) as store:
        store.create_campaign(campaign_id='c', candidate_id='d', created_at_ms=1,
            symbol='BTCUSDT', brief_json='{}', is_from='a', is_to='b',
            oos_from='c', oos_to='d')
        before = (dict(store.get_campaign_full('c')), dict(store.get_candidate_full('d')))
        assert store._conn.execute("SELECT 1 FROM sqlite_master WHERE name='campaign_optimization_promotions'").fetchone() is None
        store.ensure_schema()
        store.ensure_schema()
        assert (dict(store.get_campaign_full('c')), dict(store.get_candidate_full('d'))) == before
        assert library.list_optimization_promotions(store, 'd') == []
        assert store._conn.execute("SELECT count(*) FROM sqlite_master WHERE name='campaign_optimization_promotions'").fetchone()[0] == 1


def test_parameters_cannot_change(setup):
    store, config, base = setup
    with pytest.raises(ValueError):
        promote(store, config, base.replace(b'x: 1', b'x: 2'))
    assert len(store.list_strategy_versions('strategy')) == 1
