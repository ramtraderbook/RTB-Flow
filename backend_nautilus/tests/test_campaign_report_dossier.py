"""Dossier read-only contract."""
import dataclasses
import hashlib
import json
import sqlite3

import pytest

from backend_nautilus.campaign.errors import ReportIntegrityError
from backend_nautilus.campaign.reporting import build_candidate_status_report, build_run_report
from backend_nautilus.campaign.store import CampaignStore


def test_legacy_observability_without_event_table(tmp_path):
    db = str(tmp_path / 'campaign.db')
    store = CampaignStore(db)
    store.ensure_schema()
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO campaigns (campaign_id, created_at_ms, symbol, brief_json, is_from, is_to, oos_from, oos_to) VALUES ('c', 0, 'BTCUSDT', '{}', '2020-01-01', '2020-01-31', '2020-02-01', '2020-02-28')")
        conn.execute("INSERT INTO campaign_candidates (candidate_id, campaign_id, state, created_at_ms, updated_at_ms) VALUES ('x', 'c', 'MINTED', 0, 0)")
        conn.execute('DROP TABLE campaign_events')
    report = build_run_report(store, campaign_id='c', candidate_id='x', now_ms=100)
    assert report.wfo_policy == {'status': 'unsealed_legacy'}
    assert report.observability == {'events': [], 'alerts': [], 'events_table': 'absent (database predates campaign events)'}
    store.close()


def _store(tmp_path, policy=None, *, seal=True):
    store = CampaignStore(str(tmp_path / 'dossier.db'))
    store.ensure_schema()
    brief = {'wfo_policy': policy} if policy is not None else {}
    store._conn.execute("INSERT INTO campaigns (campaign_id, created_at_ms, symbol, brief_json, is_from, is_to, oos_from, oos_to) VALUES ('c',0,'BTCUSDT',?,'2020-01-01','2020-01-31','2020-02-01','2020-02-28')", (json.dumps(brief),))
    store._conn.execute("INSERT INTO campaign_candidates (candidate_id,campaign_id,state,created_at_ms,updated_at_ms) VALUES ('x','c','MINTED',0,0)")
    if seal:
        raw = json.dumps({'policy': policy}, sort_keys=True, separators=(',', ':'), ensure_ascii=True)
        digest = hashlib.sha256(raw.encode()).hexdigest()
        store._conn.execute('INSERT INTO campaign_wfo_policy_seals VALUES (?,?,?,0)', ('c', raw, digest))
    else:
        digest = None
    return store, digest


def _policy():
    return {'version': 'btc-wfo-tf-v1', 'timeframe': '5m', 'mode': 'rolling',
            'n_folds': 3, 'is_days': 10, 'oos_days': 5, 'purge': 1, 'embargo': 1,
            'usable_from': '2020-01-01', 'usable_to': '2020-01-31',
            'fallback': True, 'reason': 'insufficient validated IS coverage',
            'override_reason': 'operator geometry'}


@pytest.mark.parametrize('builder', [build_run_report, build_candidate_status_report])
def test_sealed_policy_and_brief_mismatch_fail_closed(tmp_path, builder):
    policy = _policy()
    store, digest = _store(tmp_path, policy)
    report = builder(store, campaign_id='c', candidate_id='x', now_ms=100)
    assert report.wfo_policy == {**policy, 'seal_sha256': digest}
    store._conn.execute('UPDATE campaigns SET brief_json=? WHERE campaign_id=?',
                        (json.dumps({'wfo_policy': {**policy, 'n_folds': 4}}), 'c'))
    with pytest.raises(ReportIntegrityError):
        builder(store, campaign_id='c', candidate_id='x', now_ms=100)
    store.close()


def test_events_and_current_alerts_are_read_only(tmp_path):
    from backend_nautilus.campaign.stage_runs import StageRunStore
    from backend_nautilus.tests.test_campaign_watchdog import Probe
    store, _ = _store(tmp_path, seal=False)
    runs = StageRunStore(str(tmp_path / 'dossier.db'), lambda: 100, Probe())
    run = runs.claim('c', 'x', 'replay', 'plan', 'input', 'owner', 5).run
    store.append_event(campaign_id='c', candidate_id='x', kind='verdict', stage='replay',
                       payload={'verdict': 'PASS', 'gate_result_id': 3}, at_ms=100,
                       dedup_key='private-dedup')
    store._conn.execute("INSERT INTO campaign_events (campaign_id,candidate_id,kind,stage,payload_json,at_ms,dedup_key) VALUES ('c','x','verdict','replay',?,101,'hidden')",
                        (json.dumps({'verdict': 'PASS', 'private': 'do not disclose'}),))
    before = store.list_events('c')
    report = build_run_report(store, campaign_id='c', candidate_id='x', now_ms=105)
    assert report.observability['events'] == before
    assert report.observability['events'][-2]['payload'] == {'verdict': 'PASS', 'gate_result_id': 3}
    assert report.observability['events'][-1]['payload'] == {'verdict': 'PASS'}
    assert 'do not disclose' not in json.dumps(report.observability)
    assert all('dedup_key' not in e for e in report.observability['events'])
    alerts = report.observability['alerts']
    assert len(alerts) == 1 and alerts[0]['run_id'] == run['run_id']
    assert alerts[0]['status'] == 'stalled' and 'lease_expired' in alerts[0]['reasons']
    assert store.list_events('c') == before
    store.close()


@pytest.mark.parametrize('funded', [True, False])
def test_report_funding_stress_from_verified_mc(tmp_path, monkeypatch, funded):
    from backend_nautilus.campaign import monte_carlo
    from backend_nautilus.backtest import funding_rates
    from backend_nautilus.campaign.performance import _epoch_ms
    monkeypatch.setattr(funding_rates, 'get_rate', lambda _: 0.001)
    monkeypatch.setattr(funding_rates, 'table_meta', lambda: {'rows': 1})
    monkeypatch.setattr(monte_carlo, 'verify_dual_pair', lambda *args: None)
    window = {'timestamp_ms': _epoch_ms('2026-01-02T08:00:00Z'), 'side': 1.0,
              'quantity': 1.0, 'mark_price': 100.0, 'notional': 100.0,
              'rate': 0.001, 'cash_flow': -0.1}
    trade = {'direction': 'LONG', 'entry_time': '2026-01-02T07:00:00Z',
             'exit_time': '2026-01-02T09:00:00Z', 'entry_price': 100, 'exit_price': 110,
             'position_size_usdt': 100, 'entry_fee': 0.02, 'exit_fee': 0.055,
             'pnl_gross': 10, 'pnl_net': 9.825, 'entry_quantity': 1.0,
             'accrued_funding': -0.1, 'funding_windows': [window] if funded else [],
             'exit_reason': 'max_hold_time', 'exit_decision_ms': _epoch_ms('2026-01-02T09:00:00Z'),
             'exit_fill_time_ms': _epoch_ms('2026-01-02T09:00:00Z')}
    metrics = {'maker_fees_pct': 0.02, 'fees_pct': 0.05, 'slippage_pct': 0,
               'total_trades': 30, 'date_from': '2026-01-01', 'date_to': '2026-01-30',
               'execution_mode': 'nautilus_trade_fill', 'capital': 1000, 'initial_capital': 1000,
               'total_funding': 999999}
    def ref(name, obj):
        raw = json.dumps(obj).encode()
        path = tmp_path / name
        path.write_bytes(raw)
        return {'path': str(path), 'sha256': hashlib.sha256(raw).hexdigest()}
    m, t = ref('metrics.json', metrics), ref('trades.json', [trade] * 30)
    item = {'verdict': 'PASS', 'artifact_path': m['path'], 'artifact_sha256': m['sha256'],
            'companion_artifacts': {'trades': t}}
    declaration = {'seed': 7, 'n_sims': 2, 'dropout': 0,
                   'cost_ranges': {'source': 'operator', 'maker_fee': [0, 0], 'taker_fee': [0, 0],
                                   'slippage': [0, 0], 'funding': [0.001, 0.001]}}
    def derive(*args):
        return monte_carlo.evaluate({'native': item, 'legacy': item}, declaration, {})
    evidence = derive()
    store, _ = _store(tmp_path, seal=False)
    store._conn.execute("INSERT INTO campaign_gate_results (campaign_id,candidate_id,gate_id,verdict,details_json,produced_at_ms) VALUES ('c','x','monte_carlo',?,?,0)",
                        (evidence['verdict'], json.dumps({'monte_carlo_evidence': evidence})))
    monkeypatch.setattr(monte_carlo, 'evaluate_candidate', derive)
    report = build_run_report(store, campaign_id='c', candidate_id='x', now_ms=100)
    status = build_candidate_status_report(store, campaign_id='c', candidate_id='x', now_ms=100)
    panel = next(stage for stage in status.stages if stage.gate_id == 'monte_carlo')
    assert panel.integrity_checked and panel.details['monte_carlo'] == report.monte_carlo
    for model in report.monte_carlo['models'].values():
        assert model['funding_stress'] == ('applied' if funded else 'not_applied (no verified exposure)')
        if not funded:
            assert model['stats']['reason'] == 'funding cash flow does not match accrued funding'
    for result in (report, status):
        rendered = json.dumps(dataclasses.asdict(result))
        assert '2020-02-01' not in rendered and '2020-02-28' not in rendered
    store.close()
