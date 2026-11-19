"""Lab must use an explicit Data-initialized database without migrating it."""
import asyncio
import sqlite3

import pytest
from fastapi.testclient import TestClient

from backend.storage.database import Database


async def _initialize(path):
    db = Database(str(path))
    try:
        await db.connect()
    finally:
        await db.close()


@pytest.mark.parametrize('flag', ['RTB_LAB_GENERATOR', 'RTB_LAB_AI'])
@pytest.mark.parametrize('value', [None, '', 'relative.db'])
def test_lab_requires_absolute_db_path(monkeypatch, tmp_path, flag, value):
    monkeypatch.setenv(flag, '1')
    monkeypatch.setenv('RTB_LAB_AI_DATA_PORT', '8000')
    if value is None:
        monkeypatch.delenv('RTB_DB_PATH', raising=False)
    else:
        monkeypatch.setenv('RTB_DB_PATH', value)
    from backend.lab_app import create_lab_app
    with pytest.raises(ValueError, match='RTB_DB_PATH.*absolute'):
        with TestClient(create_lab_app()):
            pass


def test_lab_rejects_missing_parent(monkeypatch, tmp_path):
    monkeypatch.setenv('RTB_LAB_GENERATOR', '1')
    monkeypatch.setenv('RTB_DB_PATH', str(tmp_path / 'missing' / 'db.sqlite'))
    from backend.lab_app import create_lab_app
    with pytest.raises(ValueError, match='RTB_DB_PATH.*parent'):
        with TestClient(create_lab_app()):
            pass


@pytest.mark.parametrize('flag', ['RTB_LAB_GENERATOR', 'RTB_LAB_AI'])
def test_lab_refuses_incomplete_data_schema_without_alter(monkeypatch, tmp_path, flag):
    path = tmp_path / 'shared.db'
    asyncio.run(_initialize(path))
    with sqlite3.connect(path) as conn:
        conn.execute('ALTER TABLE ai_analysis_history DROP COLUMN temperature')
        before = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
    monkeypatch.setenv(flag, '1')
    monkeypatch.setenv('RTB_LAB_AI_DATA_PORT', '8000')
    monkeypatch.setenv('RTB_DB_PATH', str(path))
    from backend.lab_app import create_lab_app
    with pytest.raises(RuntimeError, match='ai_analysis_history.*temperature'):
        with TestClient(create_lab_app()):
            pass
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT sql FROM sqlite_master WHERE type='table' ORDER BY name").fetchall() == before
        assert 'temperature' not in {row[1] for row in conn.execute('PRAGMA table_info(ai_analysis_history)')}


@pytest.mark.parametrize('flag', ['RTB_LAB_GENERATOR', 'RTB_LAB_AI'])
def test_lab_refuses_view_in_place_of_data_table_without_writes(monkeypatch, tmp_path, flag):
    path = tmp_path / 'shared.db'
    asyncio.run(_initialize(path))
    with sqlite3.connect(path) as conn:
        conn.execute('ALTER TABLE ai_analysis_history RENAME TO original_history')
        conn.execute('CREATE VIEW ai_analysis_history AS SELECT * FROM original_history')
    before = path.read_bytes()
    monkeypatch.setenv(flag, '1')
    monkeypatch.setenv('RTB_LAB_AI_DATA_PORT', '8000')
    monkeypatch.setenv('RTB_DB_PATH', str(path))
    from backend.lab_app import create_lab_app
    with pytest.raises(RuntimeError, match='ai_analysis_history.*table'):
        with TestClient(create_lab_app()):
            pass
    assert path.read_bytes() == before


def test_lab_serves_generator_and_ai_on_data_database(monkeypatch, tmp_path):
    path = tmp_path / 'shared.db'
    asyncio.run(_initialize(path))
    monkeypatch.setenv('RTB_LAB_GENERATOR', '1')
    monkeypatch.setenv('RTB_LAB_AI', '1')
    monkeypatch.setenv('RTB_LAB_AI_DATA_PORT', '8000')
    monkeypatch.setenv('RTB_DB_PATH', str(path))
    monkeypatch.setattr('backend.ai_analysis.module.AIAnalysisModule.has_llm_credentials', lambda self: True)
    from backend.lab_app import create_lab_app
    with TestClient(create_lab_app()) as client:
        assert client.get('/api/generator/status').status_code == 200
        assert client.get('/api/analysis/history').status_code == 200
