"""Synthetic audit of known versus unverified true-WFO child outcomes."""
from backend_nautilus.approval import true_wfo_checkpoint as checkpoint
from backend_nautilus.campaign.search_cost import projection
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.tests.test_campaign_true_wfo_checkpoint import env, run, WrapperRunner, SOURCE
from scripts import run_campaign_true_wfo as wrapper


def test_known_child_failure_survives_reopen_and_retry(env):
    root, db, store, sha = env
    runner = WrapperRunner(interrupt=True)
    invocation_ts = 123456789
    result = checkpoint.run_checkpoint(store=store, db_path=db, campaign_id='c', candidate_id='d',
        config_id='config', config={'version_id': sha}, base_yaml=SOURCE,
        staging_root=root / 'staging', results_root=root / 'results', staged_name='campaign_x',
        runner=runner, timestamp=invocation_ts, actor='test', preflight=lambda: None,
        claim_run=lambda digest: (None, lambda ok: None), run_timeout_s=50000)
    assert result['status'] == 'BLOCKED'
    rows = store.list_dispatches('c')
    assert len(rows) == 2
    assert rows[0]['outcome'] is None
    failed_id = rows[1]['dispatch_id']
    assert (rows[1]['outcome'], rows[1]['outcome_at_ms']) == ('ENGINE_ERROR', invocation_ts)
    before = projection(store._conn, 'c')
    with CampaignStore(db, create=False) as reopened:
        failed = next(r for r in reopened.list_dispatches('c') if r['dispatch_id'] == failed_id)
        assert (failed['outcome'], failed['outcome_at_ms']) == ('ENGINE_ERROR', invocation_ts)
        assert projection(reopened._conn, 'c') == before
    runner.interrupt = False
    assert run(env, runner, [])['state'] == 'TRUE_WFO_PASSED'
    failed = next(r for r in store.list_dispatches('c') if r['dispatch_id'] == failed_id)
    assert (failed['outcome'], failed['outcome_at_ms']) == ('ENGINE_ERROR', invocation_ts)
    after = projection(store._conn, 'c')
    assert after['selection_trials'] == 15
    assert after['validation_runs'] == 9


def test_unverified_child_output_does_not_record_failure(env, monkeypatch):
    original = wrapper.run_true_wfo
    async def unverified(**kwargs):
        spawn = kwargs['spawn_cribado']
        async def invalid(point, window):
            await spawn(point, window)
            raise ValueError('unverified output')
        kwargs['spawn_cribado'] = invalid
        return await original(**kwargs)
    monkeypatch.setattr(wrapper, 'run_true_wfo', unverified)
    assert run(env, WrapperRunner(), [])['status'] == 'BLOCKED'
    rows = env[2].list_dispatches('c')
    assert len(rows) == 1
    assert rows[0]['outcome'] is None and rows[0]['outcome_at_ms'] is None
    with CampaignStore(env[1], create=False) as reopened:
        row = reopened.list_dispatches('c')[0]
        assert row['outcome'] is None and row['outcome_at_ms'] is None
