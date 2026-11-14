import hashlib
import sqlite3

import pytest

from backend_nautilus.campaign.library import import_strategy_version
from backend_nautilus.campaign.schema import CAMPAIGN_RECONCILE_TARGETS, CAMPAIGN_TABLES_DDL
from backend_nautilus.campaign.store import CampaignStore

YAML = b'# comment\r\nname: example\r\nparameters: {}\r\n'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def add(store, identity, data=YAML, sha=None):
    return import_strategy_version(store, identity, data, digest(data) if sha is None and isinstance(data, bytes) else sha)


def snapshot(store):
    strategies = store.list_strategies()
    return (strategies, [(identity, store.list_strategy_versions(identity),
                         [store.get_strategy_version(v['version_id']) for v in store.list_strategy_versions(identity)])
                        for identity in strategies])


@pytest.fixture
def store(tmp_path):
    with CampaignStore(str(tmp_path / 'campaign.db')) as db:
        db.ensure_schema()
        yield db


def test_exact_bytes_duplicate_and_new_version(store):
    first = add(store, 'logical')
    before = snapshot(store)
    assert add(store, 'logical') == first
    assert snapshot(store) == before
    changed = YAML + b'# another\r\n'
    second = add(store, 'logical', changed)
    assert second != first
    assert store.get_strategy_version(first)['yaml_bytes'] == YAML
    assert store.get_strategy_version(second)['yaml_bytes'] == changed
    assert [v['version_id'] for v in store.list_strategy_versions('logical')] == [first, second]
    assert store.list_strategies() == ['logical']


def test_same_name_does_not_merge_and_unknown_version_is_absent(store):
    first = add(store, 'one')
    second_bytes = YAML + b'# different\r\n'
    second = add(store, 'two', second_bytes)
    assert first != second
    assert store.list_strategies() == ['one', 'two']
    assert store.get_strategy_version(first)['yaml_bytes'] == YAML
    assert store.get_strategy_version(second)['yaml_bytes'] == second_bytes
    assert store.get_strategy_version('0' * 64) is None


def test_duplicate_cannot_move_between_identities(store):
    version = add(store, 'one')
    before = snapshot(store)
    with pytest.raises(ValueError):
        add(store, 'two')
    assert snapshot(store) == before
    assert store.get_strategy_version(version)['yaml_bytes'] == YAML


@pytest.mark.parametrize('identity,data,sha', [('', YAML, digest(YAML)), ('x', b'[]', digest(b'[]')), ('x', b'not: [yaml', digest(b'not: [yaml')), ('x', YAML, '0' * 64), ('x', 'not bytes', digest(YAML))])
def test_invalid_import_has_no_effect(store, identity, data, sha):
    version = add(store, 'one')
    before = snapshot(store)
    with pytest.raises((ValueError, TypeError)):
        add(store, identity, data, sha)
    assert snapshot(store) == before
    assert store.get_strategy_version(version)['yaml_bytes'] == YAML


def test_refusal_preserves_existing_campaign_and_transition_counter(store):
    store.create_campaign(campaign_id='c', candidate_id='d', created_at_ms=1, symbol='BTCUSDT', brief_json='{}', is_from='a', is_to='b', oos_from='c', oos_to='d')
    store.compare_and_swap_transition(campaign_id='c', candidate_id='d', from_state='IDEA', to_state='GENERATED', ts_ms=2, actor='owner')
    add(store, 'one')
    before = (snapshot(store), dict(store.get_campaign_full('c')), dict(store.get_candidate_full('d')),
              [dict(r) for r in store.list_transitions('d')], store.get_oos_status('c'))
    with pytest.raises(ValueError):
        add(store, 'two')
    assert (snapshot(store), dict(store.get_campaign_full('c')), dict(store.get_candidate_full('d')),
            [dict(r) for r in store.list_transitions('d')], store.get_oos_status('c')) == before
    store.compare_and_swap_transition(campaign_id='c', candidate_id='d', from_state='GENERATED', to_state='IDEA', ts_ms=3, actor='owner')
    assert [r['id'] for r in store.list_transitions('d')] == [1, 2]


def test_post_insert_failure_rolls_back_and_connection_recovers(store, tmp_path):
    raw = b'name: rollback\nparameters: {}\n'
    db_path = tmp_path / 'campaign.db'
    wal_path = tmp_path / 'campaign.db-wal'
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("CREATE TRIGGER library_failure AFTER INSERT ON campaign_strategy_versions "
                     "BEGIN SELECT RAISE(ABORT, 'independent failure'); END")
        conn.commit()
        before = (db_path.read_bytes(), wal_path.read_bytes())
        with pytest.raises(sqlite3.IntegrityError, match='independent failure'):
            add(store, 'rollback', raw)
        assert (db_path.read_bytes(), wal_path.read_bytes()) == before
        assert store.list_strategies() == []
        assert store.get_strategy_version(digest(raw)) is None
        conn.execute('DROP TRIGGER library_failure')
        conn.commit()
        version = add(store, 'rollback', raw)
        assert version == digest(raw)
        assert store.get_strategy_version(version)['yaml_bytes'] == raw
    finally:
        conn.close()


def test_corrupt_bytes_refused(tmp_path):
    path = str(tmp_path / 'campaign.db')
    with CampaignStore(path) as db:
        db.ensure_schema()
        version = add(db, 'one')
    with sqlite3.connect(path) as conn:
        conn.execute('UPDATE campaign_strategy_versions SET yaml_bytes = ?', (b'changed',))
    with CampaignStore(path) as db:
        before = (db.list_strategies(), db.list_strategy_versions('one'))
        with pytest.raises(ValueError):
            db.get_strategy_version(version)
        with pytest.raises(ValueError):
            add(db, 'one')
        assert (db.list_strategies(), db.list_strategy_versions('one')) == before


def test_legacy_bootstrap_provisions_library_in_same_database(tmp_path):
    import asyncio
    from backend.storage.database import Database

    path = str(tmp_path / 'legacy.db')

    async def bootstrap():
        db = Database(path)
        await db.connect()
        await db.close()

    asyncio.run(bootstrap())
    with CampaignStore(path) as db:
        version = add(db, 'one')
        assert db.get_strategy_version(version)['yaml_bytes'] == YAML


def test_existing_campaign_survives_schema_initialization(tmp_path):
    path = str(tmp_path / 'old.db')
    # Construct the old shared schema, without the new library table.
    with sqlite3.connect(path) as conn:
        for ddl in CAMPAIGN_TABLES_DDL[:5]:
            conn.execute(ddl)
        for table, columns in CAMPAIGN_RECONCILE_TARGETS:
            for column, kind in columns.items():
                conn.execute(f'ALTER TABLE {table} ADD COLUMN {column} {kind}')
    with CampaignStore(path) as db:
        db.create_campaign(campaign_id='c', candidate_id='d', created_at_ms=1, symbol='BTCUSDT', brief_json='{}', is_from='a', is_to='b', oos_from='c', oos_to='d')
        db.compare_and_swap_transition(campaign_id='c', candidate_id='d', from_state='IDEA', to_state='GENERATED', ts_ms=2, actor='owner')
        before = (dict(db.get_campaign_full('c')), dict(db.get_candidate_full('d')), [dict(r) for r in db.list_transitions('d')], db.get_oos_status('c'))
        db.ensure_schema()
        db.ensure_schema()
        add(db, 'one')
        assert (dict(db.get_campaign_full('c')), dict(db.get_candidate_full('d')), [dict(r) for r in db.list_transitions('d')], db.get_oos_status('c')) == before
