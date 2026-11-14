import hashlib
import sqlite3
from dataclasses import replace

import pytest

from backend_nautilus.campaign.authoring import StrategyBrief
from backend_nautilus.campaign.errors import UnsupportedSymbolError
from backend_nautilus.campaign import library
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.campaign.schema import (
    CAMPAIGN_RECONCILE_TARGETS, CAMPAIGN_TABLES_DDL, CREATE_CAMPAIGN_STRATEGY_CONFIGS,
)


@pytest.fixture
def context(tmp_path):
    with CampaignStore(str(tmp_path / 'campaign.db')) as store:
        store.ensure_schema()
        data = b'name: example\nparameters: {}\n'
        version = library.import_strategy_version(store, 'example', data, hashlib.sha256(data).hexdigest())
        brief = StrategyBrief(symbol='BTCUSDT', timeframe='5m', directions='both',
                              reference_capital=1000, sizing={'b': 2, 'a': 1}, execution={},
                              is_from='2026-01-01', is_to='2026-02-01',
                              oos_from='2026-02-02', oos_to='2026-03-01',
                              parameters={}, logic='test')
        yield store, version, brief


def test_identity_and_immutable_snapshots(context):
    store, version, brief = context
    first = library.register_strategy_config(store, version, brief)
    assert library.register_strategy_config(store, version, replace(brief, sizing={'a': 1, 'b': 2})) == first
    assert len(library.list_strategy_configs(store)) == 1
    brief.sizing['a'] = 3
    second = library.register_strategy_config(store, version, brief)
    assert first != second
    assert library.get_strategy_config(store, first)['brief']['sizing']['a'] == 1
    assert library.get_strategy_config(store, second)['brief']['sizing']['a'] == 3
    raw = b'name: second\nparameters: {}\n'
    version2 = library.import_strategy_version(store, 'example', raw, hashlib.sha256(raw).hexdigest())
    assert library.register_strategy_config(store, version2, brief) != second
    assert library.register_strategy_config(store, version, replace(brief, is_to='2026-01-31')) != second
    assert library.register_strategy_config(store, version, replace(brief, reference_capital=2000)) != second
    assert library.get_strategy_config(store, 'missing') is None
    assert set(library.get_strategy_config(store, first)) == {'config_id', 'version_id', 'brief'}


@pytest.mark.parametrize('kind,error', [('missing', ValueError), ('invalid', UnsupportedSymbolError),
                                      ('nan', ValueError), ('infinity', ValueError)])
def test_invalid_requests_preserve_state_and_bytes(context, tmp_path, kind, error):
    store, version, brief = context
    library.register_strategy_config(store, version, brief)
    store.create_campaign(campaign_id='c', candidate_id='d', created_at_ms=1, symbol='BTCUSDT',
                          brief_json='{}', is_from='a', is_to='b', oos_from='c', oos_to='d')
    store.compare_and_swap_transition(campaign_id='c', candidate_id='d', from_state='IDEA',
                                      to_state='GENERATED', ts_ms=2, actor='owner')
    before = (library.list_strategy_configs(store), store.get_strategy_version(version),
              dict(store.get_campaign_full('c')), dict(store.get_candidate_full('d')),
              [dict(row) for row in store.list_transitions('d')])
    path = tmp_path / 'campaign.db'
    wal = tmp_path / 'campaign.db-wal'
    files = (path.read_bytes(), wal.read_bytes())
    request = {'missing': ('0' * 64, brief), 'invalid': (version, replace(brief, symbol='invalid')),
               'nan': (version, replace(brief, sizing={'bad': float('nan')})),
               'infinity': (version, replace(brief, execution={'bad': float('inf')}))}[kind]
    with pytest.raises(error):
        library.register_strategy_config(store, *request)
    assert (path.read_bytes(), wal.read_bytes()) == files
    assert (library.list_strategy_configs(store), store.get_strategy_version(version),
            dict(store.get_campaign_full('c')), dict(store.get_candidate_full('d')),
            [dict(row) for row in store.list_transitions('d')]) == before
    store.compare_and_swap_transition(campaign_id='c', candidate_id='d', from_state='GENERATED',
                                      to_state='IDEA', ts_ms=3, actor='owner')
    assert [row['id'] for row in store.list_transitions('d')] == [1, 2]


@pytest.mark.parametrize('column,value', [('brief_json', '{}'), ('version_id', 'missing'),
                                         ('config_id', 'tampered')])
def test_corruption_refused_by_get_and_list(context, tmp_path, column, value):
    store, version, brief = context
    config = library.register_strategy_config(store, version, brief)
    with sqlite3.connect(str(tmp_path / 'campaign.db')) as conn:
        conn.execute(f'UPDATE campaign_strategy_configs SET {column} = ?', (value,))
    key = value if column == 'config_id' else config
    with pytest.raises(ValueError):
        library.get_strategy_config(store, key)
    with pytest.raises(ValueError):
        library.list_strategy_configs(store)


def test_corrupt_version_refused(context, tmp_path):
    store, version, brief = context
    config = library.register_strategy_config(store, version, brief)
    with sqlite3.connect(str(tmp_path / 'campaign.db')) as conn:
        conn.execute('UPDATE campaign_strategy_versions SET yaml_bytes = ?', (b'changed',))
    for operation in (lambda: library.get_strategy_config(store, config),
                      lambda: library.list_strategy_configs(store),
                      lambda: library.register_strategy_config(store, version, brief)):
        with pytest.raises(ValueError):
            operation()


def test_failed_insert_rolls_back_and_connection_recovers(context, tmp_path):
    store, version, brief = context
    path = tmp_path / 'campaign.db'
    wal = tmp_path / 'campaign.db-wal'
    with sqlite3.connect(str(path)) as conn:
        conn.execute("CREATE TRIGGER config_failure AFTER INSERT ON campaign_strategy_configs "
                     "BEGIN SELECT RAISE(ABORT, 'failure'); END")
        conn.commit()
        before = (path.read_bytes(), wal.read_bytes())
        with pytest.raises(sqlite3.IntegrityError, match='failure'):
            library.register_strategy_config(store, version, brief)
        assert (path.read_bytes(), wal.read_bytes()) == before
        assert library.list_strategy_configs(store) == []
        conn.execute('DROP TRIGGER config_failure')
        conn.commit()
        config = library.register_strategy_config(store, version, brief)
        assert library.get_strategy_config(store, config)['version_id'] == version


def test_legacy_and_existing_store_bootstraps(context, tmp_path):
    import asyncio
    from backend.storage.database import Database

    store, version, brief = context
    original = library.register_strategy_config(store, version, brief)
    store.ensure_schema()
    assert library.get_strategy_config(store, original)['version_id'] == version
    path = str(tmp_path / 'legacy.db')

    async def bootstrap():
        db = Database(path)
        await db.connect()
        await db.close()

    asyncio.run(bootstrap())
    with CampaignStore(path) as legacy:
        data = b'name: legacy\nparameters: {}\n'
        version2 = library.import_strategy_version(legacy, 'legacy', data, hashlib.sha256(data).hexdigest())
        config = library.register_strategy_config(legacy, version2, brief)
        assert library.get_strategy_config(legacy, config)['version_id'] == version2


@pytest.mark.parametrize('legacy', [False, True])
def test_upgrade_existing_schema_preserves_version_and_campaign(tmp_path, legacy):
    import asyncio
    from backend.storage.database import Database

    path = str(tmp_path / 'old.db')
    with sqlite3.connect(path) as conn:
        for ddl in CAMPAIGN_TABLES_DDL:
            if ddl != CREATE_CAMPAIGN_STRATEGY_CONFIGS:
                conn.execute(ddl)
        for table, columns in CAMPAIGN_RECONCILE_TARGETS:
            for column, kind in columns.items():
                conn.execute(f'ALTER TABLE {table} ADD COLUMN {column} {kind}')
    data = b'name: old\nparameters: {}\n'
    with CampaignStore(path) as store:
        version = library.import_strategy_version(store, 'old', data, hashlib.sha256(data).hexdigest())
        store.create_campaign(campaign_id='c', candidate_id='d', created_at_ms=1, symbol='BTCUSDT',
                              brief_json='{}', is_from='a', is_to='b', oos_from='c', oos_to='d')
        before = (store.get_strategy_version(version), dict(store.get_campaign_full('c')),
                  dict(store.get_candidate_full('d')))
        if not legacy:
            store.ensure_schema()
    if legacy:
        async def bootstrap():
            db = Database(path)
            await db.connect()
            await db.close()
        asyncio.run(bootstrap())
    with CampaignStore(path) as store:
        assert (store.get_strategy_version(version), dict(store.get_campaign_full('c')),
                dict(store.get_candidate_full('d'))) == before
        brief = StrategyBrief(symbol='BTCUSDT', timeframe='5m', directions='both',
                              reference_capital=1000, sizing={}, execution={},
                              is_from='2026-01-01', is_to='2026-02-01',
                              oos_from='2026-02-02', oos_to='2026-03-01',
                              parameters={}, logic='test')
        config = library.register_strategy_config(store, version, brief)
        assert library.get_strategy_config(store, config)['version_id'] == version


def _request_file_bytes(path):
    return tuple(
        file.read_bytes() if file.exists() else None
        for file in (path, path.with_name(path.name + "-wal"))
    )


def test_nested_request_capture_and_returned_value_isolation(context):
    import json

    store, version, brief = context
    request = replace(
        brief,
        sizing={"nested": {"values": [1, 2]}},
        execution={"nested": {"fee": 0.0005}},
    )
    expected = json.loads(request.to_json())
    config = library.register_strategy_config(store, version, request)

    request.sizing["nested"]["values"].append(3)
    request.execution["nested"]["fee"] = 0.5
    returned = library.get_strategy_config(store, config)
    assert returned["brief"] == expected

    returned["brief"]["sizing"]["nested"]["values"].append(4)
    assert library.get_strategy_config(store, config)["brief"] == expected
    assert set(returned) == {"config_id", "version_id", "brief"}


def test_serialized_numeric_overflow_refuses_without_writes(context, tmp_path):
    import json
    import math

    store, version, brief = context
    config = library.register_strategy_config(store, version, brief)
    serialized = brief.to_json().replace(
        '"reference_capital": 1000', '"reference_capital": 1e999'
    )
    parsed = json.loads(serialized)
    assert math.isinf(parsed["reference_capital"])

    class OverflowBrief(StrategyBrief):
        def to_json(self):
            return serialized

    with pytest.raises(ValueError) as reference:
        json.dumps(parsed, allow_nan=False)

    before = _request_file_bytes(tmp_path / "campaign.db")
    catalog = library.list_strategy_configs(store)
    with pytest.raises(ValueError) as actual:
        library.register_strategy_config(store, version, OverflowBrief())

    assert str(actual.value) == str(reference.value)
    assert _request_file_bytes(tmp_path / "campaign.db") == before
    assert library.list_strategy_configs(store) == catalog
    assert library.register_strategy_config(store, version, brief) == config
    assert _request_file_bytes(tmp_path / "campaign.db") == before


def test_contended_public_registration_deduplicates(context, tmp_path):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    store, version, brief = context
    barrier = threading.Barrier(2)
    path = str(tmp_path / "campaign.db")

    def register():
        with CampaignStore(path, busy_timeout_ms=3000) as competing:
            barrier.wait(timeout=10)
            return library.register_strategy_config(competing, version, brief)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(register) for _ in range(2)]
        ids = [future.result(timeout=15) for future in futures]

    assert ids[0] == ids[1]
    assert [row["config_id"] for row in library.list_strategy_configs(store)] == [
        ids[0]
    ]
