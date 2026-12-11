"""Append-only campaign event persistence."""

from tempfile import TemporaryDirectory
from pathlib import Path

from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.campaign.stage_runs import StageRunStore
from backend_nautilus.campaign.process_identity import ProcessIdentity
from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.machine import transition, apply_gate_result
from backend_nautilus.campaign.states import CampaignState


class Probe:
    def current_identity(self):
        return 10, ProcessIdentity(True, 1.0)

    def identity(self, pid):
        return ProcessIdentity(True, 1.0)


def test_event_schema_migrates_and_records_in_order():
    with TemporaryDirectory() as tmp:
        with CampaignStore(str(Path(tmp) / 'campaign.db')) as store:
            store.ensure_schema()
            store.ensure_schema()
            event_id = store.append_event(campaign_id='campaign', candidate_id='candidate',
                                          kind='campaign_started', stage=None,
                                          payload={'version': 1}, at_ms=123)
            events = store.list_events('campaign')
            assert len(events) == 1
            assert events[0]['id'] == event_id
            assert events[0]['payload'] == {'version': 1}
            assert events[0]['at_ms'] == 123
            assert store.list_events('other') == []


def test_stage_claim_records_one_event_without_changing_guard():
    with TemporaryDirectory() as tmp:
        db = str(Path(tmp) / 'campaign.db')
        runs = StageRunStore(db, lambda: 100, Probe())
        first = runs.claim('campaign', 'candidate', 'replay', 'plan', 'input', 'owner', 5)
        second = runs.claim('campaign', 'candidate', 'replay', 'plan', 'input', 'owner', 5)
        assert first.acquired and not second.acquired and second.reason == 'in_progress'
        with CampaignStore(db) as store:
            events = store.list_events('campaign')
        assert len(events) == 1
        assert events[0]['kind'] == 'stage_started'
        assert events[0]['stage_run_id'] == first.run['run_id']
        assert events[0]['stage'] == 'replay'
        assert events[0]['payload'] == {'attempt': 1}
        assert events[0]['at_ms'] == 100


def test_machine_records_transition_and_engine_error():
    with TemporaryDirectory() as tmp:
        with CampaignStore(str(Path(tmp) / 'campaign.db')) as store:
            store.ensure_schema()
            store.create_campaign(campaign_id='campaign', candidate_id='candidate', created_at_ms=10,
                                  symbol='BTCUSDT', brief_json='{}', is_from='a', is_to='b',
                                  oos_from='c', oos_to='d')
            transition(store, campaign_id='campaign', candidate_id='candidate',
                       from_state=CampaignState.IDEA, to_state=CampaignState.GENERATED,
                       ts_ms=11, actor='test')
            result = GateResult(gate_id='cribado', campaign_id='campaign', candidate_id='candidate',
                                verdict=Verdict.ENGINE_ERROR, artifact_path=None, artifact_sha256=None,
                                details={'reason': 'failure'}, produced_at_ms=12)
            apply_gate_result(store, result, ts_ms=12)
            events = store.list_events('campaign')
            assert [e['kind'] for e in events] == ['campaign_started', 'stage_transition', 'engine_error']
            assert events[-1]['stage'] == 'cribado'
            assert store.get_candidate('candidate')['state'] == 'GENERATED'
