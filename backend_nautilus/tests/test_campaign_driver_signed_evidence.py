"""Direct driver must not promote caller-forged live evidence."""
import hashlib
import json

import pytest

from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.driver import CampaignDriver, StageInputs
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.tests.test_campaign_driver import _FakeJobManager, _NOW_MS, _run
from backend_nautilus.tests.test_campaign_final_integration import _seed_approval_replay
from backend_nautilus.tests.test_campaign_library_execution import inputs
from backend_nautilus.tests.test_campaign_library_execution_integration import mint_fixture


@pytest.mark.parametrize('kind', ['paper', 'testnet'])
def test_unsigned_direct_evidence_never_advances(inputs, tmp_path, kind):
    strategy, yaml_hash = mint_fixture(inputs)
    with CampaignStore(str(inputs['db_path'])) as store:
        _seed_approval_replay(store, tmp_path, yaml_hash, strategy)
        state = 'APPROVED_FOR_PAPER' if kind == 'paper' else 'PAPER_PASSED'
        store._conn.execute("UPDATE campaign_candidates SET state=? WHERE candidate_id='d'", (state,))
        trade = {'status': 'CLOSED', 'direction': 'LONG', 'exit_reason': 'stop_loss', 'entry_time': _NOW_MS}
        identity = {'campaign_id': 'c', 'candidate_id': 'd', 'strategy': strategy, 'strategy_yaml_sha256': yaml_hash}
        snapshot = tmp_path / 'snapshot.json'
        snapshot.write_text(json.dumps({**identity, 'status': 'offline', 'mode': kind,
            'session_id': 's1', 'heartbeat_ts': _NOW_MS, 'gate_status': {'enabled': True, 'dry_run': False},
            'trade_history': [trade]}))
        if kind == 'paper':
            replay = tmp_path / 'paper-replay'
            replay.mkdir()
            (replay / 'metrics.json').write_text(json.dumps({**identity, 'result_class': 'VALIDATED',
                'date_from': '2026-01-01', 'date_to': '2026-01-01'}))
            (replay / 'trades.json').write_text(json.dumps([trade]))
            stage = StageInputs(paper_session_snapshot_path=str(snapshot), paper_replay_results_dir=str(replay))
        else:
            manifest = tmp_path / 'manifest.json'
            manifest.write_text(json.dumps({'sessions': [{**identity, 'session_id': 's1',
                'snapshot_path': snapshot.name, 'snapshot_sha256': hashlib.sha256(snapshot.read_bytes()).hexdigest()}]}))
            stage = StageInputs(candidate_evidence_path=str(manifest), sessions_root=str(tmp_path),
                                testnet_min_sessions=1, testnet_max_age_days=30)
        jobs = _FakeJobManager([])
        driver = CampaignDriver(store, campaign_id='c', candidate_id='d', strategy_name=strategy,
            strategies_dir=str(tmp_path), results_root=str(tmp_path), logs_dir=str(tmp_path), job_manager=jobs)
        before = store.list_transitions('d')
        result = _run(driver.advance(now_ms=_NOW_MS, stage_inputs=stage))
        assert result.verdict == Verdict.INCONCLUSIVE
        assert 'evidence' in result.details['reason']
        assert store.get_candidate('d')['state'] == state
        assert store.list_transitions('d') == before
        assert store.list_gate_results('d')[-1]['verdict'] == 'INCONCLUSIVE'
        assert not jobs.spawn_calls
