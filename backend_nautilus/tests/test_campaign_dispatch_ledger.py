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


def test_gate_persistence_failure_leaves_started_trial_countable(tmp_path, monkeypatch):
    import backend_nautilus.campaign.driver as driver_module
    from backend_nautilus.campaign.search_cost import SearchCostStore
    from backend_nautilus.tests.test_campaign_driver import (
        _make_store, _seed_campaign, _seed_candidate_at, _make_driver, _FakeJobManager,
        _write_metrics, _IS_FROM, _IS_TO,
    )
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    result_dir = tmp_path / 'result'
    def produce():
        _write_metrics(result_dir, {'date_from': _IS_FROM, 'date_to': _IS_TO,
            'result_class': 'SCREENING', 'total_trades': 1})
        return result_dir, 'done', None
    def fail_persistence(*args, **kwargs):
        assert store.list_dispatches('camp1')[0]['outcome'] is None
        raise RuntimeError('persistence failed')
    monkeypatch.setattr(driver_module, 'apply_gate_result', fail_persistence)
    driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([produce]))
    with pytest.raises(RuntimeError, match='persistence failed'):
        asyncio.run(driver.advance(now_ms=42, poll_interval_s=0))
    assert store.list_dispatches('camp1')[0]['outcome'] is None
    assert store.list_gate_results('cand1') == []
    assert SearchCostStore(db).count_trials('camp1') == 1
    store.close()


def test_successful_dispatch_records_outcome_after_receipt(tmp_path):
    from backend_nautilus.tests.test_campaign_driver import (
        _make_store, _seed_campaign, _seed_candidate_at, _make_driver, _FakeJobManager,
        _write_metrics, _IS_FROM, _IS_TO,
    )
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    result_dir = tmp_path / 'result'
    def produce():
        _write_metrics(result_dir, {'date_from': _IS_FROM, 'date_to': _IS_TO,
            'result_class': 'SCREENING', 'total_trades': 1})
        return result_dir, 'done', None
    result = asyncio.run(_make_driver(store, tmp_path, job_manager=_FakeJobManager([produce])).advance(now_ms=42, poll_interval_s=0))
    assert result.verdict.value == 'PASS'
    assert store.list_gate_results('cand1')[-1]['verdict'] == 'PASS'
    assert store.list_dispatches('camp1')[0]['outcome'] == 'PASS'
    store.close()


def test_driver_oos_dispatch_does_not_disclose_dates(tmp_path):
    from backend_nautilus.tests.test_campaign_driver import _make_store, _seed_campaign, _seed_candidate_at, _make_driver, _FakeJobManager
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    class Jobs:
        async def spawn(self, **kwargs):
            return None
    driver = _make_driver(store, tmp_path, job_manager=Jobs())
    asyncio.run(driver._ledger_spawn('oos', 'native', '2099-01-01', '2099-01-31'))
    assert '2099-01-' not in str([dict(row) for row in store.list_dispatches()])
    assert '2099-01-' not in store._conn.execute('SELECT trial_identity FROM campaign_dispatch_ledger').fetchone()[0]
    store.close()


def test_ledger_spawn_missing_store_fails_closed():
    from backend_nautilus.campaign.driver import CampaignDriver
    class Jobs:
        async def spawn(self, **kwargs):
            pytest.fail('must not launch without the ledger')
    driver = CampaignDriver.__new__(CampaignDriver)
    driver._store, driver._campaign_id, driver._candidate_id, driver._jobs = None, 'c', 'd', Jobs()
    with pytest.raises((ValueError, RuntimeError)):
        asyncio.run(driver._ledger_spawn('cribado', 'native', '2026-01-01', '2026-01-02'))


def test_failed_dispatch_outcome_waits_for_gate_commit(tmp_path, monkeypatch):
    import backend_nautilus.campaign.driver as driver_module
    from backend_nautilus.tests.test_campaign_driver import (
        _make_store, _seed_campaign, _seed_candidate_at, _make_driver, _FakeJobManager,
    )
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    def fail_commit(*args, **kwargs):
        assert store.list_dispatches('camp1')[0]['outcome'] is None
        raise RuntimeError('gate commit failed')
    monkeypatch.setattr(driver_module, 'apply_gate_result', fail_commit)
    driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([lambda: (None, 'error', 'failure')]))
    with pytest.raises(RuntimeError, match='gate commit failed'):
        asyncio.run(driver.advance(now_ms=42, poll_interval_s=0))
    assert store.list_dispatches('camp1')[0]['outcome'] is None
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


def test_search_cost_counts_started_selection_and_reports_validation(tmp_path):
    from backend_nautilus.campaign.search_cost import SearchCostStore
    from backend_nautilus.tests.test_campaign_driver import _make_store, _seed_campaign, _seed_candidate_at
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    for identity, kind, outcome in [('a', 'selection', 'ENGINE_ERROR'),
                                     ('a', 'selection', 'PASS'),
                                     ('b', 'selection', None),
                                     ('c', 'selection', 'not_started'),
                                     ('v', 'validation', 'PASS')]:
        dispatch = store.record_dispatch_started('camp1', 'cand1', 'replay', 'native', identity, kind, 10)
        if outcome is not None:
            store.record_dispatch_outcome(dispatch, outcome, 11)
    summary = SearchCostStore(db).summary('camp1')
    assert summary['selection_trials'] == 2
    assert summary['validation_runs'] == 1
    assert summary['sources']['camp1'] == 'ledger+historical'
    store.close()


def test_mixed_projection_unions_historical_and_unfinished_dispatches(tmp_path):
    import json
    from backend_nautilus.campaign.search_cost import SearchCostStore, dispatch_trial_identity
    from backend_nautilus.tests.test_campaign_driver import _make_store, _seed_campaign, _seed_candidate_at

    db, store = _make_store(tmp_path)
    for cid in ('camp1', 'camp2'):
        _seed_campaign(db, cid)
        _seed_candidate_at(db, cid, cid + '-candidate', 'MINTED')
    config = {'capital': 1000, 'leverage': 2, 'fees_pct': 0.05, 'slippage_pct': 0.02}
    details = {'search_cost': {'identity_version': 2, 'yaml_sha256': 'x',
        'window_from': '2026-02-01', 'window_to': '2026-02-28',
        'execution_config': config, 'config_complete': True}}
    store.record_gate_evidence_only(campaign_id='camp1', candidate_id='camp1-candidate',
        gate_id='cribado', verdict='PASS', artifact_path=None, artifact_sha256=None,
        details_json=json.dumps(details), produced_at_ms=1)
    matching = dispatch_trial_identity('x', '2026-02-01', '2026-02-28', {'execution': config})
    for identity, kind, outcome in [(matching, 'selection', 'ENGINE_ERROR'),
                                     ('extra', 'selection', 'ENGINE_ERROR'),
                                     ('crashed', 'selection', None),
                                     ('rejected', 'selection', 'not_started'),
                                     ('done', 'selection', 'PASS'),
                                     ('validation', 'validation', 'PASS')]:
        dispatch = store.record_dispatch_started('camp2', 'camp2-candidate', 'replay', 'native', identity, kind, 10)
        if outcome is not None:
            store.record_dispatch_outcome(dispatch, outcome, 11)
    summary = SearchCostStore(db).summary('camp1')
    assert summary['trials'] == summary['selection_trials'] == 3
    assert summary['validation_runs'] == 1
    assert summary['sources'] == {'camp1': 'historical', 'camp2': 'ledger+historical'}
    assert summary['scope_note'] == 'search cost counts this database only'
    store.close()


def test_invalid_trial_class_is_refused_without_writing(tmp_path):
    with CampaignStore(str(tmp_path / 'campaign.db')) as store:
        store.ensure_schema()
        with pytest.raises(ValueError):
            store.record_dispatch_started('campaign', 'candidate', 'replay', 'native', 'identity', 'invalid', 10)
        assert store.list_dispatches() == []
