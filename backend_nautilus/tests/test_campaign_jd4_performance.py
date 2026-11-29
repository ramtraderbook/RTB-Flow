"""Regression coverage for candidate performance integrity."""
import json
import sqlite3

import pytest

from backend_nautilus.tests.test_campaign_performance import setup, artifact, gate, metrics, response


@pytest.mark.parametrize('prior', [False, True])
def test_producer_eod_open_replay_is_readable(setup, prior):
    from backend_nautilus.backtest.metrics import BacktestMetrics
    from scripts.run_backtest_nautilus import _annotate_native_execution_metrics, _save_outputs
    client, db, tmp = setup
    trades = ([{'status': 'CLOSED', 'pnl_net': 10.0, 'entry_fee': 0.5, 'exit_fee': 0.5, 'duration_seconds': 300}] if prior else [])
    trades.append({'status': 'CLOSED', 'pnl_net': None, 'entry_fee': 1.0, 'exit_fee': 0.0,
                   'exit_source': 'native_end_of_data_synthetic', 'exit_reason': 'END_OF_DATA',
                   'eod_fee_booked_to_equity': True})
    equity = [{'timestamp': 1767225600000, 'equity': 1000.0, 'peak': 1000.0, 'drawdown_pct': 0.0},
              {'timestamp': 1767225601000, 'equity': 1009.0 if prior else 999.0, 'peak': 1009.0 if prior else 1000.0, 'drawdown_pct': 0.0 if prior else 0.1}]
    m = BacktestMetrics.calculate_from_event_ledger(trades, 1000.0, equity)
    m['reconciliation'] = BacktestMetrics.reconcile_three_way(m, trades, 1000.0)
    _annotate_native_execution_metrics(m, trades, len(trades))
    m['result_class'] = 'VALIDATED'
    _save_outputs(str(tmp), 'test', '2026-01-01', '2026-04-30', 1000.0, 1, 0.0, 0.0,
                  'nautilus_trade_fill', trades, m, equity, strategy_yaml_sha256='a' * 64)
    assert m['native_open_trades'] == 0
    assert m['reconciliation']['ok'] is True
    refs = {name: {'path': str(tmp / (name + '.json')), 'sha256': m['companion_sha256'][name]} for name in ('trades', 'equity')}
    import hashlib
    ref = {'path': str(tmp / 'metrics.json'), 'sha256': hashlib.sha256((tmp / 'metrics.json').read_bytes()).hexdigest()}
    gate(db, 'replay', ref, {'companion_artifacts': refs})
    r = response(client)
    assert r.status_code == 200, r.text
    assert r.json()['replay']['trades']['total'] == int(prior)
    (tmp / '.campaign_snapshots' / (m['companion_sha256']['trades'] + '.json')).write_text('[{"pnl_net": 99}]')
    assert response(client).status_code == 409


@pytest.mark.parametrize('kind', ['replay', 'oos'])
def test_binding_without_companion_references_fails_closed(setup, kind):
    client, db, tmp = setup
    ref = metrics(tmp, total_trades=0, total_pnl=0)
    companion = artifact(tmp / 'trades.json', [])
    row_id = gate(db, kind, ref, {'companion_artifacts': {'trades': companion}}, bind_oos=kind == 'oos')
    with sqlite3.connect(db) as con:
        details = json.loads(con.execute('SELECT details_json FROM campaign_gate_results WHERE id=?', (row_id,)).fetchone()[0])
        del details['companion_artifacts']
        con.execute('UPDATE campaign_gate_results SET details_json=? WHERE id=?', (json.dumps(details), row_id))
    assert response(client).status_code == 409


def test_open_position_reconciliation_is_accepted(setup):
    client, db, tmp = setup
    trades = artifact(tmp / 'trades.json', [{'pnl_net': 5}])
    ref = metrics(tmp, total_trades=1, total_pnl=3.5, initial_capital=100, final_capital=103.5,
                  native_open_trades=1, reconciliation={'ok': True, 'sum_trade_pnl': 5, 'unscored_open_fees': 2, 'unscored_open_funding': 0.5, 'anomalous_rows': 0})
    gate(db, 'replay', ref, {'companion_artifacts': {'trades': trades}})
    r = response(client)
    assert r.status_code == 200 and r.json()['replay']['trades']['total'] == 1


@pytest.mark.parametrize('fee,funding', [(1, 0.5), (-2, 0.5)])
def test_open_position_wrong_reconciliation_rejected(setup, fee, funding):
    client, db, tmp = setup
    trades = artifact(tmp / 'trades.json', [{'pnl_net': 5}])
    ref = metrics(tmp, total_trades=1, total_pnl=3.5, native_open_trades=1,
                  reconciliation={'ok': True, 'sum_trade_pnl': 5, 'unscored_open_fees': fee, 'unscored_open_funding': funding, 'anomalous_rows': 0})
    gate(db, 'replay', ref, {'companion_artifacts': {'trades': trades}})
    assert response(client).status_code == 409


def test_floored_equity_is_accepted(setup):
    client, db, tmp = setup
    equity = artifact(tmp / 'equity.json', [{'timestamp': '2026-01-01T00:00:00Z', 'equity': 100}, {'timestamp': '2026-01-02T00:00:00Z', 'equity': 0}])
    ref = metrics(tmp, total_pnl=-120, initial_capital=100, final_capital=-20, equity_floor_masked=True)
    gate(db, 'replay', ref, {'companion_artifacts': {'equity': equity}})
    assert response(client).status_code == 200


def test_negative_final_without_floor_flag_is_rejected(setup):
    client, db, tmp = setup
    equity = artifact(tmp / 'equity.json', [{'timestamp': '2026-01-01T00:00:00Z', 'equity': 100}, {'timestamp': '2026-01-02T00:00:00Z', 'equity': 0}])
    gate(db, 'replay', metrics(tmp, total_pnl=-120, initial_capital=100, final_capital=-20), {'companion_artifacts': {'equity': equity}})
    assert response(client).status_code == 409


def test_bound_unsealed_is_digest_verified(setup):
    client, db, tmp = setup
    trades = artifact(tmp / 'trades.json', [])
    gate(db, 'replay', metrics(tmp, total_trades=0, total_pnl=0), {'companion_artifacts': {'trades': trades}})
    r = response(client)
    assert r.status_code == 200 and r.json()['replay']['trades']['status'] == 'digest_verified'


@pytest.mark.parametrize('kind', ['replay', 'oos'])
def test_sealed_other_root_with_tampered_bytes_fails(setup, monkeypatch, kind):
    client, db, tmp = setup
    trades = artifact(tmp / 'trades.json', [])
    ref = metrics(tmp, total_trades=0, total_pnl=0, companion_sha256={'trades': trades['sha256']})
    gate(db, kind, ref, {'companion_artifacts': {'trades': trades}}, bind_oos=kind == 'oos')
    (tmp / '.campaign_snapshots' / (trades['sha256'] + '.json')).write_bytes(b'[1]')
    other = tmp / 'different-root'
    other.mkdir()
    monkeypatch.setattr('backend_nautilus.api.campaign_actions._RESULTS_ROOT', other)
    assert response(client).status_code == 409


@pytest.mark.parametrize('depth,expected', [(1, 200), (10000, 409)])
def test_deep_oos_companion_refused(setup, monkeypatch, depth, expected):
    import hashlib
    from backend_nautilus.campaign import performance
    client, db, tmp = setup
    raw = ('[' * depth + '{"pnl_net": 0}' + ']' * depth).encode()
    source = tmp / 'trades.json'
    source.write_bytes(raw)
    trades = {'path': str(source), 'sha256': hashlib.sha256(raw).hexdigest()}
    ref = metrics(tmp, total_trades=1, total_pnl=0)
    gate(db, 'replay', ref)
    gate(db, 'oos', ref, {'companion_artifacts': {'trades': trades}}, bind_oos=True)
    original = performance.json.loads
    seen = []
    def checked_loads(value, *args, **kwargs):
        if value == raw:
            seen.append(True)
            if depth > 1:
                raise RecursionError('deep JSON')
        return original(value, *args, **kwargs)
    monkeypatch.setattr(performance.json, 'loads', checked_loads)
    r = response(client)
    assert seen
    assert r.status_code == expected
    page = client.get('/api/campaigns/results/page')
    assert page.status_code == 200
    item = next(i for i in page.json()['items'] if i['kind'] == 'candidate_result')
    assert (item.get('summary_error') == 'integrity') == (expected == 409)
