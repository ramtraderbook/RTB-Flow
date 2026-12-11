"""Append-only campaign event persistence."""

import hashlib
import pytest
from tempfile import TemporaryDirectory
from pathlib import Path

from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.campaign.stage_runs import StageRunStore
from backend_nautilus.campaign.process_identity import ProcessIdentity
from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.machine import transition, apply_gate_result
from backend_nautilus.campaign.states import CampaignState
from backend_nautilus.campaign import library
from backend_nautilus.campaign.authoring import StrategyBrief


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
            with pytest.raises(ValueError):
                store.append_event(campaign_id='campaign', candidate_id='candidate', kind='verdict',
                                   stage='oos', payload={'verdict': 'PASS', 'contents': 'secret 2024-03-01'}, at_ms=124)
            assert len(store.list_events('campaign')) == 1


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


def test_optimization_verdict_is_atomic_and_idempotent():
    with TemporaryDirectory() as tmp:
        with CampaignStore(str(Path(tmp) / 'campaign.db')) as store:
            store.ensure_schema()
            base = b'name: example\nparameters: {x: 1}\nstop_loss: 1\n'
            winner = base.replace(b'stop_loss: 1', b'stop_loss: 2')
            digest = lambda data: hashlib.sha256(data).hexdigest()
            version = library.import_strategy_version(store, 'strategy', base, digest(base))
            brief = StrategyBrief(symbol='BTCUSDT', timeframe='5m', directions='both',
                reference_capital=1000, sizing={}, execution={}, is_from='2024-01-01',
                is_to='2024-02-01', oos_from='2024-03-01', oos_to='2024-04-01', parameters={}, logic='test')
            config = library.register_strategy_config(store, version, brief)
            store.create_campaign(campaign_id='c', candidate_id='d', created_at_ms=1,
                symbol=brief.symbol, brief_json=brief.to_json(), is_from=brief.is_from, is_to=brief.is_to,
                oos_from=brief.oos_from, oos_to=brief.oos_to, approved_params_sha256='approved', owner_approval_ts_ms=1)
            library.attach_config_to_candidate(store, config, 'c', 'd')
            evidence = {'campaign_id': 'c', 'candidate_id': 'd', 'gate_id': 'optimization',
                        'verdict': 'PASS', 'artifact_path': None, 'artifact_sha256': None,
                        'details_json': '{}', 'produced_at_ms': 2}
            args = dict(campaign_id='c', candidate_id='d', expected_config_id=config,
                        new_yaml_bytes=winner, new_yaml_sha256=digest(winner), expected_state='IDEA',
                        expected_approved_params_sha256='approved', gate_evidence=evidence)
            library.promote_optimized_version(store, **args)
            library.promote_optimized_version(store, **args)
            events = [e for e in store.list_events('c') if e['kind'] == 'verdict']
            assert len(events) == 1 and events[0]['stage'] == 'optimization'
            assert events[0]['payload']['verdict'] == 'PASS'


def test_read_only_api_returns_events_and_open_alerts():
    from backend_nautilus.api.campaign_actions import campaign_observability
    from backend_nautilus.api.campaign_routes import lab_db_path
    from backend_nautilus.campaign.watchdog import evaluate
    with TemporaryDirectory() as tmp:
        db = str(Path(tmp) / 'campaign.db')
        runs = StageRunStore(db, lambda: 100, Probe())
        with CampaignStore(db) as store:
            store.create_campaign(campaign_id='c', candidate_id='d', created_at_ms=1,
                symbol='BTCUSDT', brief_json='{}', is_from='2024-01-01', is_to='2024-02-01',
                oos_from='2024-03-01', oos_to='2024-04-01')
        runs.claim('c', 'd', 'replay', 'plan', 'input', 'owner', 5)
        with CampaignStore(db) as store:
            evaluate(store, now_ms=105, heartbeat_ms=10, budgets={'replay': 100})
        token = lab_db_path.set(db)
        try:
            result = campaign_observability('c')
        finally:
            lab_db_path.reset(token)
        assert len(result['events']) == 3
        assert len(result['open_alerts']) == 1
        assert result['open_alerts'][0]['kind'] == 'stall_detected'
