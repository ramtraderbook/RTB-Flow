import sqlite3
from unittest.mock import AsyncMock

import pytest

from backend_nautilus.campaign.driver import StageInputs
from backend_nautilus.tests import test_campaign_driver as d


@pytest.mark.parametrize('state,method,expected', [
    ('MINTED', '_spawn_backtest', 'Backtest run failed'),
    ('REPLAY_PASSED', '_spawn_wfo', 'WFO run failed'),
    ('WFO_PASSED', '_spawn_robustness', 'Sensitivity run failed'),
])
def test_child_failure_reason_is_fixed_in_persistence(tmp_path, monkeypatch, caplog, state, method, expected):
    db, store = d._make_store(tmp_path)
    try:
        d._seed_campaign(db, 'camp1')
        d._seed_candidate_at(db, 'camp1', 'cand1', state)
        driver = d._make_driver(store, tmp_path, job_manager=d._FakeJobManager([]))
        raw = 'private diagnostic 2026-05-01'
        monkeypatch.setattr(driver, method, AsyncMock(return_value=(None, raw)))
        inputs = StageInputs(replay_results_dir=str(tmp_path / 'replay'), sensitivity_n_trials=25)
        result = d._run(driver.advance(now_ms=d._NOW_MS, stage_inputs=inputs))
        assert result.verdict.value == 'ENGINE_ERROR'
        assert result.details['reason'] == expected
        with sqlite3.connect(db) as con:
            verdict, details = con.execute('SELECT verdict, details_json FROM campaign_gate_results').fetchone()
            transitions = con.execute('SELECT count(*) FROM campaign_transitions').fetchone()[0]
        assert verdict == 'ENGINE_ERROR' and expected in details and raw not in details
        assert transitions == 0 and d._read_candidate(db, 'cand1')['state'] == state
        assert raw in caplog.text
    finally:
        store.close()
