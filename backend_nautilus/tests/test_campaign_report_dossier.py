"""Dossier read-only contract."""
import dataclasses
import hashlib
import json
import sqlite3
from pathlib import Path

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


@pytest.mark.parametrize('partial', [False, True])
def test_true_wfo_projects_verified_train_selection(tmp_path, monkeypatch, partial):
    from backend_nautilus.analysis.optimization_grid import build_grid_plan
    from backend_nautilus.signals.strategy_loader import parse_strategy_dict
    from backend_nautilus.campaign import true_wfo
    from backend_nautilus.campaign.authoring import compute_params_sha256
    from backend_nautilus.tests.test_campaign_true_wfo_driver import _stage_fixture, PROVENANCE
    from backend_nautilus.tests.test_campaign_driver import _make_store, _seed_campaign, _seed_candidate_at

    source = b'name: fixture\ncooldown_seconds: 300\nmax_daily_trades: 10\n'
    axes = {'cooldown_seconds': {'step': 1, 'n_steps': 1}, 'max_daily_trades': {'step': 1, 'n_steps': 1}}
    plan, _ = build_grid_plan(source, axes, 9, load_strategy=parse_strategy_dict)
    declaration = {'holding_bound_days': 1, 'purge_days': 1, 'embargo_days': 1, 'budget_margin': 0.1}
    params = json.dumps({'true_wfo': declaration, 'optimization': {'parameters': axes, 'max_points': 9, 'shortlist_k': 2}})
    digest = hashlib.sha256(source).hexdigest()
    folds = _stage_fixture(tmp_path, forward=18, grid=plan['points'])
    for fold in folds:
        legacy_ref = fold['legacy_train']['metrics']
        legacy_metrics = json.loads(Path(legacy_ref['path']).read_bytes())
        legacy_metrics.update(total_pnl_haircut=30, total_pnl_pct_haircut=30)
        raw = json.dumps(legacy_metrics).encode()
        Path(legacy_ref['path']).write_bytes(raw)
        legacy_ref['sha256'] = hashlib.sha256(raw).hexdigest()
        fold['forward_legacy']['sample']['train_pct'] = 30
    economics = true_wfo.brief_trial_economics({})
    for fold in folds:
        fold['selection_identities'] = ([true_wfo.selection_identity(p, fold['train_window'], economics, 'cribado') for p in plan['points']]
            + [true_wfo.selection_identity(p, fold['train_window'], economics, 'replay') for p in fold['points']])
    evidence = true_wfo.build_stage_evidence(campaign_id='c', candidate_id='d', yaml_sha256=digest,
        plan_sha256=plan['plan_sha256'], folds=folds, initial_capital=500, read_bytes=lambda p: Path(p).read_bytes())
    evidence.update(base_yaml_sha256=digest, engine_provenance=PROVENANCE,
                    declaration_sha256=compute_params_sha256(json.dumps(declaration)))
    if partial:
        fold = folds[0]
        ref = fold['legacy_train']['metrics']
        metrics = json.loads(Path(ref['path']).read_bytes())
        metrics['native_open_trades'] = 1
        raw = json.dumps(metrics).encode()
        Path(ref['path']).write_bytes(raw)
        ref['sha256'] = hashlib.sha256(raw).hexdigest()
        entries = list(fold['cribado'].values())
        dispatches = []
        for number, item in enumerate(entries, 1):
            item['dispatch_id'] = number
            dispatches.append({'dispatch_id': number, 'output_hashes': {'metrics': item['sha256']}})
        for run in list(fold['train'].values()) + [fold['legacy_train'], fold['forward_native'], fold['forward_legacy']]:
            number = len(dispatches) + 1
            run['metrics']['dispatch_id'] = number
            dispatches.append({'dispatch_id': number, 'output_hashes': {'metrics': run['metrics']['sha256'], 'trades': run['trades']['sha256']}})
        fold['started_dispatches'] = dispatches
        fold.pop('forward_native')
        fold.pop('forward_legacy')
        _, _, dsr = true_wfo.stage_dsr([], len(set(fold['selection_identities'])))
        evidence.update(folds=[fold], partial=True, stopped_at={'fold': 0, 'stage': 'legacy_train'},
                        reason='open position at forward window end (entry time not exported)',
                        verdict='INCONCLUSIVE', aggregates={'native': 'INCONCLUSIVE', 'legacy': 'INCONCLUSIVE'}, dsr=dsr)
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'c')
    _seed_candidate_at(db, 'c', 'd', 'MINTED', yaml_sha256=digest,
                       owner_approval_ts_ms=1, approved_params_sha256=compute_params_sha256(params))
    source_path = tmp_path / 'minted.yaml'
    source_path.write_bytes(source)
    store._conn.execute('UPDATE campaign_candidates SET params_json=?, yaml_path=? WHERE candidate_id=?', (params, str(source_path), 'd'))
    store._conn.execute("INSERT INTO campaign_gate_results (campaign_id,candidate_id,gate_id,verdict,details_json,produced_at_ms) VALUES ('c','d','true_wfo',?,?,0)",
                        (evidence['verdict'], json.dumps({'true_wfo_evidence': evidence})))
    monkeypatch.setattr('backend_nautilus.campaign.machine.verify_true_wfo_gate', lambda *args: None)
    report = build_candidate_status_report(store, campaign_id='c', candidate_id='d')
    panel = next(s for s in report.stages if s.gate_id == 'true_wfo')
    assert panel.integrity_checked
    first = panel.details['folds'][0]
    assert first['train_selection_verdict'] == 'PASS'
    assert first['train'] == {'native': {'trades': 10, 'pnl_haircut': 20, 'objective': 20},
                              'legacy': {'trades': 10, 'pnl_haircut': 30, 'objective': 30}}
    assert 'forward_verdict' not in first
    if partial:
        assert first['forward'] == {}
    else:
        assert first['forward']['native']['pnl'] == 18
    train_path = Path(folds[0]['train']['p0001']['metrics']['path'])
    train_path.write_bytes(b'{}')
    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id='c', candidate_id='d')
    store.close()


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
