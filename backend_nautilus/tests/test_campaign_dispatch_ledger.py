"""Durable, single-outcome campaign dispatch accounting."""
import sqlite3
import asyncio

import pytest

from backend_nautilus.campaign.store import CampaignStore


def test_ledger_migrates_existing_database_and_survives_reopen(tmp_path):
    db = str(tmp_path / 'campaign.db')
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE existing_data (value TEXT NOT NULL)')
        conn.execute("INSERT INTO existing_data VALUES ('preserved')")
    with CampaignStore(db) as store:
        store.ensure_schema()
        store.ensure_schema()
        first = store.record_dispatch_started('campaign', 'candidate', 'replay', 'native', 'identity', 'selection', 10)
        second = store.record_dispatch_started('other', 'candidate2', 'wfo', 'forward', 'identity2', 'validation', 11)
        assert first != second
        assert store.list_dispatches('campaign')[0]['dispatch_id'] == first
        assert len(store.list_dispatches()) == 2
        store.record_dispatch_outcome(first, 'ENGINE_ERROR', 12)
        with pytest.raises(ValueError):
            store.record_dispatch_outcome(first, 'PASS', 13)
        with pytest.raises(ValueError):
            store.record_dispatch_outcome(999999, 'PASS', 13)
    with CampaignStore(db) as store:
        store.ensure_schema()
        row = store.list_dispatches('campaign')[0]
        assert (row['campaign_id'], row['candidate_id'], row['stage'], row['dispatch_type']) == ('campaign', 'candidate', 'replay', 'native')
        assert (row['trial_identity'], row['trial_class'], row['started'], row['started_at_ms']) == ('identity', 'selection', 1, 10)
        assert (row['outcome'], row['outcome_at_ms']) == ('ENGINE_ERROR', 12)
        assert store.list_dispatches('other')[0]['outcome'] is None
        assert store._conn.execute('SELECT value FROM existing_data').fetchone()[0] == 'preserved'


def test_driver_records_before_failed_child(tmp_path):
    from backend_nautilus.tests.test_campaign_driver import (
        _make_store, _seed_campaign, _seed_candidate_at, _make_driver, _FakeJobManager,
    )
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')

    def fail():
        rows = store.list_dispatches('camp1')
        assert len(rows) == 1 and rows[0]['outcome'] is None
        assert rows[0]['stage'] == 'cribado' and rows[0]['trial_class'] == 'selection'
        return None, 'error', 'failure'

    driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([fail]))
    result = asyncio.run(driver.advance(now_ms=42, poll_interval_s=0))
    assert result.verdict.value == 'ENGINE_ERROR'
    assert store.list_dispatches('camp1')[0]['outcome'] == 'ENGINE_ERROR'
    store.close()


def test_driver_launch_refusal_is_not_started(tmp_path):
    from fastapi import HTTPException
    from backend_nautilus.tests.test_campaign_driver import _make_store, _seed_campaign, _seed_candidate_at, _make_driver
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    class Refused:
        async def spawn(self, **kwargs):
            assert len(store.list_dispatches('camp1')) == 1
            raise HTTPException(status_code=409, detail='busy')
    result = asyncio.run(_make_driver(store, tmp_path, job_manager=Refused()).advance(now_ms=42, poll_interval_s=0))
    assert result.verdict.value == 'ENGINE_ERROR'
    assert store.list_dispatches('camp1')[0]['outcome'] == 'not_started'
    store.close()


def test_driver_preflight_refusal_creates_no_row(tmp_path):
    from backend_nautilus.tests.test_campaign_driver import _make_store, _seed_campaign, _seed_candidate_at, _make_driver, _FakeJobManager
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    store._conn.execute("UPDATE campaigns SET brief_json=? WHERE campaign_id='camp1'", ('{"execution":null}',))
    result = asyncio.run(_make_driver(store, tmp_path, job_manager=_FakeJobManager([])).advance(now_ms=42, poll_interval_s=0))
    assert result.verdict.value == 'ENGINE_ERROR'
    assert store.list_dispatches('camp1') == []
    store.close()


def test_invalid_trial_class_is_refused_without_writing(tmp_path):
    with CampaignStore(str(tmp_path / 'campaign.db')) as store:
        store.ensure_schema()
        with pytest.raises(ValueError):
            store.record_dispatch_started('campaign', 'candidate', 'replay', 'native', 'identity', 'invalid', 10)
        assert store.list_dispatches() == []
