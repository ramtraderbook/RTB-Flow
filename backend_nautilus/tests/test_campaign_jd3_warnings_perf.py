import pytest

from backend_nautilus.tests.test_campaign_performance import setup, artifact, gate, metrics, response


def test_out_of_range_timestamp_fails_closed(setup):
    client, db, tmp = setup
    trades = artifact(tmp / 'trades.json', [{'entry_time': 1e308, 'pnl_net': 0}])
    gate(db, 'replay', metrics(tmp, total_trades=1, total_pnl=0), {'companion_artifacts': {'trades': trades}})
    assert response(client).status_code == 409


def test_nonfinite_public_value_never_causes_serialization_error(setup, monkeypatch):
    client, _, _ = setup
    from backend_nautilus.campaign import performance
    monkeypatch.setattr(performance, 'build_performance', lambda *a, **kw: {'value': float('inf')})
    r = response(client)
    assert r.status_code == 200
    assert r.json()['value'] is None


def test_end_of_data_force_close_is_public(setup):
    client, db, tmp = setup
    trades = artifact(tmp / 'trades.json', [{'exit_reason': 'end_of_data_force_close', 'pnl_net': 0}])
    gate(db, 'replay', metrics(tmp, total_trades=1, total_pnl=0, by_exit_reason={'end_of_data_force_close': {'count': 1}}), {'companion_artifacts': {'trades': trades}})
    r = response(client)
    assert r.status_code == 200
    assert r.json()['replay']['trades']['rows'][0]['exit_reason'] == 'end_of_data_force_close'
    assert 'end_of_data_force_close' in r.json()['replay']['breakdowns']['by_exit_reason']


def test_other_results_root_degrades_only_series(setup, monkeypatch):
    client, db, tmp = setup
    trades = artifact(tmp / 'trades.json', [{'pnl_net': 0}])
    gate(db, 'replay', metrics(tmp, total_trades=1, total_pnl=0), {'companion_artifacts': {'trades': trades}})
    other = tmp / 'different-root'
    other.mkdir()
    monkeypatch.setattr('backend_nautilus.api.campaign_actions._RESULTS_ROOT', other)
    r = response(client)
    assert r.status_code == 200
    assert r.json()['replay']['trades']['status'] == 'unavailable'
    page = client.get('/api/campaigns/results/page').json()
    assert next(i for i in page['items'] if i['kind'] == 'candidate_result')['summary'] is not None


def test_empty_zero_trade_replay_is_consistent(setup):
    client, db, tmp = setup
    equity = artifact(tmp / 'equity.json', [])
    trades = artifact(tmp / 'trades.json', [])
    gate(db, 'replay', metrics(tmp, total_trades=0, total_pnl=0, initial_capital=100, final_capital=100), {'companion_artifacts': {'equity': equity, 'trades': trades}})
    r = response(client)
    assert r.status_code == 200
    assert r.json()['replay']['equity']['points'] == []
    assert r.json()['replay']['trades']['rows'] == []
    page = client.get('/api/campaigns/results/page').json()
    assert next(i for i in page['items'] if i['kind'] == 'candidate_result')['summary'] is not None


@pytest.mark.parametrize('field,bad', [('winners', 2), ('losers', 2), ('gross_profit', 8), ('gross_loss', 9), ('max_drawdown_abs', 9), ('max_drawdown_pct', 9)])
def test_inconsistent_derived_aggregates_refused(setup, field, bad):
    client, db, tmp = setup
    trades = artifact(tmp / 'trades.json', [{'pnl_net': 5}, {'pnl_net': -2}])
    equity = artifact(tmp / 'equity.json', [{'timestamp': '2026-01-01T00:00:00Z', 'equity': 100}, {'timestamp': '2026-01-02T00:00:00Z', 'equity': 105}, {'timestamp': '2026-01-03T00:00:00Z', 'equity': 103}])
    data = {'total_trades': 2, 'total_pnl': 3, 'initial_capital': 100, 'final_capital': 103, 'winners': 1, 'losers': 1, 'gross_profit': 5, 'gross_loss': 2, 'max_drawdown_abs': 2, 'max_drawdown_pct': 200 / 105}
    data[field] = bad
    gate(db, 'replay', metrics(tmp, **data), {'companion_artifacts': {'equity': equity, 'trades': trades}})
    assert response(client).status_code == 409


@pytest.mark.parametrize('value', ['2026-04-31T12:00:00Z', '10000-01-01T00:00:00Z', 'not a date', ''])
def test_present_unparseable_timestamp_fails_window_check(value):
    from backend_nautilus.campaign import performance as perf
    assert perf._within_window(value, 0, 10**13, terminal=True) is False


@pytest.mark.parametrize('value', ['2026-01-02T12:00:00+00:99', '2026-01-02T12:00:00+24:99', '2026-01-02T12:00:00-24:00'])
def test_invalid_timezone_offset_is_refused_by_performance_api(setup, value):
    client, db, tmp = setup
    trades = artifact(tmp / 'trades.json', [{'entry_time': value, 'pnl_net': 0}])
    gate(db, 'replay', metrics(tmp, total_trades=1, total_pnl=0), {'companion_artifacts': {'trades': trades}})
    assert response(client).status_code == 409


def test_absent_timestamp_is_still_accepted():
    from backend_nautilus.campaign import performance as perf
    assert perf._within_window(None, 0, 10**13, terminal=True) is True
