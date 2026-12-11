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
