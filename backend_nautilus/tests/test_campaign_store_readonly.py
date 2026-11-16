import sqlite3

import pytest

from backend_nautilus.campaign.store import CampaignStore


def test_read_only_existing_wal_and_write_refusal(tmp_path):
    db = tmp_path / 'space #%25.db'
    with CampaignStore(str(db)) as writer:
        writer.ensure_schema()
        wal = db.with_name(db.name + '-wal')
        before = db.read_bytes(), wal.read_bytes()
        with CampaignStore(str(db), read_only=True) as reader:
            assert reader.list_campaigns() == []
            with pytest.raises(sqlite3.OperationalError, match='readonly'):
                reader.create_campaign(campaign_id='c', candidate_id='d', created_at_ms=1,
                    symbol='BTCUSDT', brief_json='{}', is_from='a', is_to='b', oos_from='c', oos_to='d')
        assert (db.read_bytes(), wal.read_bytes()) == before


def test_read_only_missing_and_default_create(tmp_path):
    db = tmp_path / 'missing.db'
    with pytest.raises(sqlite3.OperationalError):
        CampaignStore(str(db), read_only=True)
    assert list(tmp_path.iterdir()) == []
    with CampaignStore(str(db)) as store:
        store.ensure_schema()
        assert store.list_campaigns() == []
    assert db.is_file()


def test_existing_write_open_preserves_journal_and_never_creates(tmp_path):
    db = tmp_path / 'space #%25.db'
    with pytest.raises(sqlite3.OperationalError):
        CampaignStore(str(db), create=False)
    assert not db.exists()
    with sqlite3.connect(str(db)) as conn:
        assert conn.execute('PRAGMA journal_mode=delete').fetchone()[0] == 'delete'
        conn.execute('CREATE TABLE probe (value TEXT)')
    with CampaignStore(str(db), create=False) as store:
        assert store._conn.execute('PRAGMA journal_mode').fetchone()[0] == 'delete'
        store._conn.execute("INSERT INTO probe VALUES ('ok')")
    with sqlite3.connect(str(db)) as conn:
        assert conn.execute('SELECT value FROM probe').fetchone()[0] == 'ok'
        assert conn.execute('PRAGMA journal_mode').fetchone()[0] == 'delete'


def test_snapshot_ownership_and_nesting(tmp_path):
    db = tmp_path / 'campaign.db'
    with CampaignStore(str(db)) as writer:
        writer.ensure_schema()
        with pytest.raises(ValueError, match='idle read-only'):
            with writer.read_snapshot():
                pass
    with CampaignStore(str(db), read_only=True) as reader:
        with reader.read_snapshot():
            assert reader.list_campaigns() == []
            with pytest.raises(ValueError, match='idle read-only'):
                with reader.read_snapshot():
                    pass
            assert reader.list_campaigns() == []
        assert reader.list_campaigns() == []
