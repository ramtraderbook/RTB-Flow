"""Append-only campaign event persistence."""

import hashlib
import json
import sqlite3
import pytest
from tempfile import TemporaryDirectory
from pathlib import Path

from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.campaign.stage_runs import StageRunStore
from backend_nautilus.campaign.process_identity import ProcessIdentity
from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.machine import transition, apply_gate_result, mint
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


def test_historical_event_payload_is_projected_on_read():
    with TemporaryDirectory() as tmp:
        with CampaignStore(str(Path(tmp) / 'campaign.db')) as store:
            store.ensure_schema()
            store._conn.execute("INSERT INTO campaign_events (campaign_id,candidate_id,kind,stage,payload_json,at_ms) VALUES (?,?,?,?,?,?)",
                ('c', 'd', 'verdict', 'oos', '{"verdict":"PASS","contents":"secret 2024-03-01","gate_result_id":3}', 1))
            event = store.list_events('c')[0]
            assert event['payload'] == {'verdict': 'PASS', 'gate_result_id': 3}
            assert 'secret' not in str(event) and '2024-03-01' not in str(event)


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


def test_stub_ladder_records_ordered_events(monkeypatch):
    from backend_nautilus.campaign import monte_carlo
    monkeypatch.setattr(monte_carlo, 'approved_parameters', lambda *args: {})
    with TemporaryDirectory() as tmp:
        db = str(Path(tmp) / 'campaign.db')
        runs = StageRunStore(db, lambda: 10, Probe())
        with CampaignStore(db) as store:
            store.create_campaign(campaign_id='c', candidate_id='d', created_at_ms=1,
                symbol='BTCUSDT', brief_json='{}', is_from='a', is_to='b', oos_from='c', oos_to='d',
                params_json='{}', owner_approval_ts_ms=1, approved_params_sha256='approved')
            transition(store, campaign_id='c', candidate_id='d', from_state=CampaignState.IDEA,
                       to_state=CampaignState.GENERATED, ts_ms=2, actor='test')
            gates = ['static_validation', 'smoke', 'semantic_verification', 'cribado', 'replay',
                     'wfo', 'sensitivity', 'scenarios', 'latency', 'oos', 'approved_for_paper']
            expected = [('campaign_started', None), ('stage_transition', None)]
            for i, gate in enumerate(gates):
                if gate == 'cribado':
                    mint(store, campaign_id='c', candidate_id='d', from_state=CampaignState.SEMANTIC_VERIFIED,
                         yaml_bytes=b'name: stub', params_sha256='approved', ts_ms=3, actor='test')
                    expected.append(('stage_transition', None))
                claim = runs.claim('c', 'd', gate, 'plan', 'input', 'owner', 100)
                assert claim.acquired
                expected.append(('stage_started', gate))
                result = GateResult(gate, 'c', 'd', Verdict.PASS, None, None, {}, 10 + i)
                apply_gate_result(store, result, ts_ms=10 + i)
                runs.complete(claim.run['run_id'], 'owner')
                expected.extend([('verdict', gate), ('stage_transition', gate)])
            assert [(e['kind'], e['stage']) for e in store.list_events('c')] == expected
            assert store.get_candidate('d')['state'] == 'APPROVED_FOR_PAPER'


@pytest.mark.parametrize('gate,state', [('true_wfo', 'WFO_PASSED'), ('monte_carlo', 'SENSITIVITY_PASSED')])
@pytest.mark.parametrize('verdict', [Verdict.PASS, Verdict.ENGINE_ERROR])
def test_checkpoint_event_and_gate_are_atomic(gate, state, verdict, monkeypatch):
    from backend_nautilus.campaign import machine, monte_carlo
    monkeypatch.setattr(machine, 'verify_true_wfo_gate', lambda *args, **kwargs: None)
    evidence = {'verdict': 'PASS', 'stats': 1}
    monkeypatch.setattr(monte_carlo, 'approved_parameters', lambda *args: {'monte_carlo': {}})
    monkeypatch.setattr(monte_carlo, 'evaluate_candidate', lambda *args: evidence)
    monkeypatch.setattr(monte_carlo, 'input_snapshot', lambda *args: {'digest': 1})
    with TemporaryDirectory() as tmp:
        for fail in (True, False):
            with CampaignStore(str(Path(tmp) / ('fail.db' if fail else 'ok.db'))) as store:
                store.ensure_schema()
                store.create_campaign(campaign_id='c', candidate_id='d', created_at_ms=1,
                    symbol='BTCUSDT', brief_json='{}', is_from='a', is_to='b', oos_from='c', oos_to='d')
                store._conn.execute('UPDATE campaign_candidates SET state=?,params_json=? WHERE candidate_id=?',
                                    (state, json.dumps({'true_wfo': {}}), 'd'))
                details = {'monte_carlo_evidence': evidence} if gate == 'monte_carlo' and verdict is Verdict.PASS else {}
                result = GateResult(gate, 'c', 'd', verdict, None, None, details, 2)
                kind = 'verdict' if verdict is Verdict.PASS else 'engine_error'
                if fail:
                    store._conn.execute("CREATE TRIGGER reject_event BEFORE INSERT ON campaign_events WHEN NEW.kind='" + kind + "' BEGIN SELECT RAISE(ABORT, 'event failure'); END")
                    with pytest.raises(sqlite3.IntegrityError):
                        apply_gate_result(store, result, ts_ms=2)
                    assert store._conn.execute('SELECT count(*) FROM campaign_gate_results').fetchone()[0] == 0
                    assert store.get_candidate('d')['state'] == state
                else:
                    gate_id = apply_gate_result(store, result, ts_ms=2)
                    events = [e for e in store.list_events('c') if e['kind'] == kind]
                    assert len(events) == 1 and events[0]['stage'] == gate
                    assert events[0]['payload'] == {'verdict': verdict.value, 'gate_result_id': gate_id}
                    assert store._conn.execute('SELECT verdict FROM campaign_gate_results WHERE id=?', (gate_id,)).fetchone()[0] == verdict.value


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


@pytest.mark.parametrize('sql', [
    'UPDATE campaign_events SET at_ms=2 WHERE id=?',
    'DELETE FROM campaign_events WHERE id=?',
])
def test_event_rows_reject_rewrite(tmp_path, sql):
    with CampaignStore(str(tmp_path / 'campaign.db')) as store:
        event_id = store.append_event(
            campaign_id='c', candidate_id='d', kind='verdict',
            stage='wfo', payload={'verdict': 'PASS'}, at_ms=1,
        )
        before = store.list_events('c')
        with pytest.raises(sqlite3.IntegrityError):
            store._conn.execute(sql, (event_id,))
        assert store.list_events('c') == before


def test_event_history_does_not_expose_raw_dedup_text(tmp_path):
    marker = 'synthetic private file contents'
    with CampaignStore(str(tmp_path / 'campaign.db')) as store:
        store.ensure_schema()
        store._conn.execute(
            'INSERT INTO campaign_events '
            '(campaign_id,kind,payload_json,at_ms,dedup_key) VALUES (?,?,?,?,?)',
            ('c', 'verdict', '{"verdict":"PASS"}', 1, marker),
        )
        events = store.list_events('c')
        assert events[0]['payload'] == {'verdict': 'PASS'}
        assert marker not in json.dumps(events)


def test_invalid_dedup_key_is_rejected_without_writing(tmp_path):
    with CampaignStore(str(tmp_path / 'campaign.db')) as store:
        with pytest.raises(ValueError, match='dedup'):
            store.append_event(campaign_id='c', candidate_id='d', kind='verdict',
                               stage='wfo', payload={'verdict': 'PASS'}, at_ms=1,
                               dedup_key='private content')
        store.ensure_schema()
        assert store.list_events('c') == []


def test_one_malformed_legacy_payload_does_not_hide_history(tmp_path):
    with CampaignStore(str(tmp_path / 'campaign.db')) as store:
        store.ensure_schema()
        store._conn.execute(
            'INSERT INTO campaign_events '
            '(campaign_id,kind,payload_json,at_ms) VALUES (?,?,?,?)',
            ('c', 'verdict', '{broken', 1),
        )
        good = store.append_event(
            campaign_id='c', candidate_id='d', kind='verdict',
            stage='wfo', payload={'verdict': 'PASS'}, at_ms=2,
        )
        assert any(e['id'] == good for e in store.list_events('c'))


@pytest.mark.parametrize('verb', ['REPLACE', 'INSERT OR REPLACE'])
@pytest.mark.parametrize('collision', ['id', 'dedup_key'])
def test_event_replace_rejected_from_other_connection(tmp_path, verb, collision):
    db = str(tmp_path / 'events.db')
    with CampaignStore(db) as store:
        store.ensure_schema()
        event_id = store.append_event(campaign_id='c', candidate_id='d', kind='verdict',
            stage='wfo', payload={'verdict': 'PASS'}, at_ms=1, dedup_key='verdict:one')
        before = tuple(store._conn.execute('SELECT * FROM campaign_events WHERE id=?', (event_id,)).fetchone())
        with sqlite3.connect(db) as other:
            with pytest.raises(sqlite3.IntegrityError):
                if collision == 'id':
                    other.execute(f"{verb} INTO campaign_events(id,campaign_id,kind,payload_json,at_ms) VALUES(?,?,?,?,?)",
                                  (event_id, 'x', 'verdict', '{}', 2))
                else:
                    other.execute(f"{verb} INTO campaign_events(campaign_id,kind,payload_json,at_ms,dedup_key) VALUES(?,?,?,?,?)",
                                  ('x', 'verdict', '{}', 2, 'verdict:one'))
        assert tuple(store._conn.execute('SELECT * FROM campaign_events WHERE id=?', (event_id,)).fetchone()) == before


@pytest.mark.parametrize('by_id', [True, False])
def test_events_cannot_be_replaced_from_second_connection(tmp_path, by_id):
    from contextlib import closing

    db = tmp_path / 'campaign.db'
    with CampaignStore(str(db)) as store:
        event_id = store.append_event(
            campaign_id='c', candidate_id='d', kind='verdict', stage='wfo',
            payload={'verdict': 'PASS'}, at_ms=1, dedup_key='verdict:probe',
        )
        before = store.list_events('c')
        with closing(sqlite3.connect(db)) as other:
            with pytest.raises(sqlite3.IntegrityError):
                other.execute(
                    'REPLACE INTO campaign_events '
                    '(id,campaign_id,kind,payload_json,at_ms,dedup_key) '
                    'VALUES (?,?,?,?,?,?)',
                    (event_id if by_id else None, 'c', 'verdict',
                     '{"verdict":"FAIL"}', 2, 'verdict:probe'),
                )
        assert store.list_events('c') == before
