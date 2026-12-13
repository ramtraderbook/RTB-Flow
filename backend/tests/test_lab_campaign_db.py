import sqlite3

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend_nautilus.api import campaign_routes
from backend_nautilus.campaign.store import CampaignStore
from backend.storage.database import Database


@pytest.mark.asyncio
@pytest.mark.parametrize('legacy', [False, True])
async def test_lab_connect_existing_accepts_data_schema_and_legacy_stage_schema(tmp_path, legacy):
    db = tmp_path / 'data.db'
    data = Database(str(db))
    await data.connect()
    await data.close()
    if legacy:
        with sqlite3.connect(db) as conn:
            conn.execute('DROP TABLE campaign_stage_runs')
    lab = Database(str(db))
    await lab.connect_existing()
    await lab.close()
    if legacy:
        with sqlite3.connect(db) as conn:
            assert conn.execute("SELECT name FROM sqlite_master WHERE name='campaign_stage_runs'").fetchone() is None
        from backend_nautilus.campaign.stage_runs import StageRunStore
        StageRunStore(db, lambda: 0, None)
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT sql FROM sqlite_master WHERE name='campaign_stage_runs_active'").fetchone()[0].startswith('CREATE UNIQUE INDEX')


@pytest.mark.asyncio
@pytest.mark.parametrize(('damage', 'expected'), [
    ('second_column', 'campaign_optimization_promotions missing columns: campaign_id'),
    ('additive_column', 'campaigns missing columns: evidence_profile'),
    ('missing_table', 'campaign_optimization_promotions must be a table'),
    ('view', 'campaign_optimization_promotions must be a table'),
])
async def test_lab_refuses_incomplete_schema_without_modifying_database(tmp_path, damage, expected):
    db = tmp_path / 'data.db'
    data = Database(str(db))
    await data.connect()
    await data.close()
    with sqlite3.connect(db) as conn:
        if damage == 'second_column':
            conn.execute('ALTER TABLE campaign_optimization_promotions DROP COLUMN campaign_id')
        elif damage == 'additive_column':
            conn.execute('ALTER TABLE campaigns DROP COLUMN evidence_profile')
        else:
            conn.execute('DROP TABLE campaign_optimization_promotions')
            if damage == 'view':
                conn.execute('CREATE VIEW campaign_optimization_promotions AS SELECT 1 AS id')
    before = db.read_bytes()
    lab = Database(str(db))
    with pytest.raises(RuntimeError) as exc:
        await lab.connect_existing()
    assert str(exc.value) == f'Lab database schema incomplete: {expected}; initialize with Data'
    assert lab._conn is None
    assert db.read_bytes() == before


def test_lab_campaigns_use_explicit_shared_database(tmp_path, monkeypatch):
    db = tmp_path / 'shared.db'
    with CampaignStore(str(db)) as store:
        store.ensure_schema()
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO campaigns (campaign_id, created_at_ms, symbol, brief_json, is_from, is_to, oos_from, oos_to) VALUES ('shared', 0, 'BTCUSDT', '{}', '2026-01-01', '2026-01-31', '2026-02-01', '2026-02-28')")
    monkeypatch.setenv('RTB_DB_PATH', str(db))
    from backend.lab_app import create_lab_app
    with TestClient(create_lab_app()) as client:
        response = client.get('/api/campaigns')
    assert response.status_code == 200
    assert [row['campaign_id'] for row in response.json()] == ['shared']


@pytest.mark.parametrize('value', [None, '', 'relative.db'])
def test_campaign_only_lab_rejects_missing_or_relative_db(tmp_path, monkeypatch, value):
    db = tmp_path / 'default.db'
    with CampaignStore(str(db)) as store:
        store.ensure_schema()
    monkeypatch.setattr(campaign_routes, '_DB_PATH', str(db))
    monkeypatch.delenv('RTB_LAB_GENERATOR', raising=False)
    monkeypatch.delenv('RTB_LAB_AI', raising=False)
    if value is None:
        monkeypatch.delenv('RTB_DB_PATH', raising=False)
    else:
        monkeypatch.setenv('RTB_DB_PATH', value)
    from backend.lab_app import create_lab_app
    with TestClient(create_lab_app()) as client:
        response = client.get('/api/campaigns')
        assert response.status_code == 503
        assert response.json() == {'detail': 'RTB_DB_PATH must be an explicit absolute path for Lab campaigns'}
        assert response.headers['cache-control'] == 'no-store'
        assert client.get('/api/lab/health').status_code == 200


def test_default_router_ignores_lab_database_environment(tmp_path, monkeypatch):
    db = tmp_path / 'default.db'
    with CampaignStore(str(db)) as store:
        store.ensure_schema()
    monkeypatch.setattr(campaign_routes, '_DB_PATH', str(db))
    monkeypatch.setenv('RTB_DB_PATH', str(tmp_path / 'other.db'))
    app = FastAPI()
    app.include_router(campaign_routes.router)
    with TestClient(app) as client:
        response = client.get('/api/campaigns')
    assert response.status_code == 200
    assert response.json() == []
