from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from backend_nautilus.campaign.process_identity import ProcessIdentity
from backend_nautilus.campaign.stage_runs import StageRunStore
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.campaign.watchdog import evaluate


class Probe:
    def current_identity(self):
        return 10, ProcessIdentity(True, 1.0)

    def identity(self, pid):
        return ProcessIdentity(True, 1.0)


def test_lease_alert_is_deduplicated_and_cleared_without_run_mutation():
    with TemporaryDirectory() as tmp:
        db = str(Path(tmp) / 'db')
        runs = StageRunStore(db, lambda: 100, Probe())
        run = runs.claim('campaign', 'candidate', 'replay', 'plan', 'input', 'owner', 5).run
        before = runs.list_runs()
        with CampaignStore(db) as store:
            assert evaluate(store, now_ms=104, heartbeat_ms=10, budgets={'replay': 100}) == []
            alerts = evaluate(store, now_ms=105, heartbeat_ms=10, budgets={'replay': 100})
            assert len(alerts) == 1 and alerts[0]['run_id'] == run['run_id']
            assert 'lease_expired' in alerts[0]['reasons']
            assert evaluate(store, now_ms=105, heartbeat_ms=10, budgets={'replay': 100}) == alerts
            assert runs.list_runs() == before
            assert [e['kind'] for e in store.list_events('campaign')].count('stall_detected') == 1
            runs.heartbeat(run['run_id'], 'owner', 20)
            refreshed = runs.list_runs()
            assert evaluate(store, now_ms=105, heartbeat_ms=10, budgets={'replay': 100}) == []
            assert [e['kind'] for e in store.list_events('campaign')].count('stall_cleared') == 1
            assert runs.list_runs() == refreshed


def test_uncertainty_and_boundary_preserve_run_rows():
    with TemporaryDirectory() as tmp:
        db = str(Path(tmp) / 'db')
        runs = StageRunStore(db, lambda: 100, Probe())
        run = runs.claim('campaign', 'candidate', 'replay', 'plan', 'input', 'owner', 20, 110).run
        with CampaignStore(db) as store:
            store._conn.execute("UPDATE campaign_stage_runs SET heartbeat_at_ms='invalid' WHERE run_id=?", (run['run_id'],))
            before = [tuple(row) for row in store._conn.execute('SELECT * FROM campaign_stage_runs')]
            alerts = evaluate(store, now_ms=109, heartbeat_ms=10, budgets={'replay': 100})
            assert len(alerts) == 1 and alerts[0]['status'] == 'uncertain'
            assert 'invalid_heartbeat_at_ms' in alerts[0]['uncertainty']
            at_deadline = evaluate(store, now_ms=110, heartbeat_ms=10, budgets={'replay': 100})
            assert 'deadline_exceeded' in at_deadline[0]['reasons']
            assert [tuple(row) for row in store._conn.execute('SELECT * FROM campaign_stage_runs')] == before


def test_concurrent_evaluations_open_one_episode():
    with TemporaryDirectory() as tmp:
        db = str(Path(tmp) / 'db')
        runs = StageRunStore(db, lambda: 100, Probe())
        runs.claim('campaign', 'candidate', 'replay', 'plan', 'input', 'owner', 5)
        before = runs.list_runs()
        def poll(_):
            with CampaignStore(db, create=False) as store:
                return evaluate(store, now_ms=105, heartbeat_ms=10, budgets={'replay': 100})
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(poll, range(2)))
        assert results[0] == results[1]
        with CampaignStore(db, create=False) as store:
            assert sum(e['kind'] == 'stall_detected' for e in store.list_events('campaign')) == 1
        assert runs.list_runs() == before


def test_heartbeat_clears_lease_when_optional_policies_are_absent():
    with TemporaryDirectory() as tmp:
        db = str(Path(tmp) / 'db')
        clock = [100]
        runs = StageRunStore(db, lambda: clock[0], Probe())
        run = runs.claim('campaign', 'candidate', 'replay', 'plan', 'input', 'owner', 5).run
        with CampaignStore(db) as store:
            evaluate(store, now_ms=105, heartbeat_ms=None, budgets={})
            clock[0] = 106
            runs.heartbeat(run['run_id'], 'owner', 20)
            result = evaluate(store, now_ms=106, heartbeat_ms=None, budgets={})
            assert result[0]['status'] == 'uncertain'
            assert [e['kind'] for e in store.list_events('campaign')].count('stall_cleared') == 1


def test_completed_run_clears_an_open_stall():
    with TemporaryDirectory() as tmp:
        db = str(Path(tmp) / 'db')
        runs = StageRunStore(db, lambda: 100, Probe())
        run = runs.claim('campaign', 'candidate', 'replay', 'plan', 'input', 'owner', 5).run
        with CampaignStore(db) as store:
            evaluate(store, now_ms=105, heartbeat_ms=10, budgets={'replay': 100})
            store._conn.execute("UPDATE campaign_stage_runs SET status='COMPLETE' WHERE run_id=?", (run['run_id'],))
            before = [tuple(row) for row in store._conn.execute('SELECT * FROM campaign_stage_runs')]
            assert evaluate(store, now_ms=106, heartbeat_ms=10, budgets={'replay': 100}) == []
            assert evaluate(store, now_ms=107, heartbeat_ms=10, budgets={'replay': 100}) == []
            assert [e['kind'] for e in store.list_events('campaign')].count('stall_cleared') == 1
            assert [tuple(row) for row in store._conn.execute('SELECT * FROM campaign_stage_runs')] == before
