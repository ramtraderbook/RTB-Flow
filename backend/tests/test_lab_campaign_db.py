import sqlite3

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend_nautilus.api import campaign_routes
from backend_nautilus.campaign.store import CampaignStore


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
