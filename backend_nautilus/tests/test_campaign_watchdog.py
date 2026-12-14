from concurrent.futures import ThreadPoolExecutor
import hashlib
import sys

from scripts import run_campaign
from pathlib import Path
from tempfile import TemporaryDirectory

from backend_nautilus.campaign.process_identity import ProcessIdentity
from backend_nautilus.campaign.stage_runs import StageRunStore
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.campaign.watchdog import evaluate


def test_read_only_store_reads_uncheckpointed_wal(tmp_path):
    db = tmp_path / 'campaign.db'
    with CampaignStore(str(db)) as writer:
        writer._conn.execute('CREATE TABLE wal_probe (value TEXT)')
        writer._conn.execute("INSERT INTO wal_probe VALUES ('uncheckpointed')")
        assert Path(str(db) + '-wal').exists()
        with CampaignStore(str(db), read_only=True, sidecar_free=True) as reader:
            assert reader._conn.execute('SELECT value FROM wal_probe').fetchone()[0] == 'uncheckpointed'


def test_watchdog_dry_run_does_not_record_or_create_sidecars(tmp_path, monkeypatch):
    db = tmp_path / 'campaign.db'
    runs = StageRunStore(str(db), lambda: 100, Probe())
    runs.claim('campaign', 'candidate', 'replay', 'plan', 'input', 'owner', 5)
    with CampaignStore(str(db)) as store:
        store.ensure_schema()
    del runs
    before = hashlib.sha256(db.read_bytes()).digest()
    monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'watchdog', '--db', str(db), '--now-ms', '105', '--dry-run'])
    assert run_campaign.main() == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == ['campaign.db']
    assert hashlib.sha256(db.read_bytes()).digest() == before


def test_events_read_does_not_create_sidecars(tmp_path, monkeypatch):
    from backend_nautilus.tests.test_campaign_driver import _make_store, _seed_campaign
    db, store = _make_store(tmp_path)
    store.close()
    _seed_campaign(db, 'camp1')
    path = Path(db)
    before = hashlib.sha256(path.read_bytes()).digest()
    monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'events', '--db', db, '--campaign-id', 'camp1'])
    assert run_campaign.main() == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == [path.name]
    assert hashlib.sha256(path.read_bytes()).digest() == before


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


def test_malformed_stall_history_remains_uncertain(tmp_path):
    db = str(tmp_path / 'campaign.db')
    runs = StageRunStore(db, lambda: 100, Probe())
    run = runs.claim('campaign', 'candidate', 'replay', 'plan', 'input', 'owner', 100).run
    with CampaignStore(db) as store:
        store.ensure_schema()
        store._conn.execute("INSERT INTO campaign_events (campaign_id,candidate_id,stage_run_id,kind,stage,payload_json,at_ms) VALUES (?,?,?,?,?,?,?)",
                            ('campaign', 'candidate', run['run_id'], 'stall_detected', 'replay', '{broken', 100))
        before = runs.list_runs()
        alerts = evaluate(store, now_ms=101, heartbeat_ms=10, budgets={'replay': 100})
        assert len(alerts) == 1 and alerts[0]['status'] == 'uncertain'
        assert not any(e['kind'] == 'stall_cleared' for e in store.list_events('campaign'))
        assert runs.list_runs() == before


def test_finished_run_clears_stall_with_malformed_historical_payload(tmp_path):
    db = str(tmp_path / 'campaign.db')
    runs = StageRunStore(db, lambda: 100, Probe())
    run = runs.claim('c', 'd', 'replay', 'plan', 'input', 'owner', 5).run
    with CampaignStore(db) as store:
        store._conn.execute(
            'INSERT INTO campaign_events '
            '(campaign_id,candidate_id,stage_run_id,kind,payload_json,at_ms) '
            'VALUES (?,?,?,?,?,?)',
            ('c', 'd', run['run_id'], 'stall_detected', '{broken', 105),
        )
        runs.complete(run['run_id'], 'owner')
        before = runs.list_runs()
        for _ in range(2):
            assert evaluate(store, now_ms=110, heartbeat_ms=10,
                            budgets={'replay': 100}) == []
        assert runs.list_runs() == before
        assert [e['kind'] for e in store.list_events('c')].count('stall_cleared') == 1
