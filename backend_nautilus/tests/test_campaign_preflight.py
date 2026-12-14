import hashlib
import json
import sqlite3
import sys

import pytest

from backend_nautilus.tests.test_campaign_library_execution import inputs


def providers(**overrides):
    result = {
        'aggtrades_coverage_is': lambda start, end: {'complete': True, 'missing_days': []},
        'cribado_cache_coverage': lambda start, end: {'uncovered_dates': [], 'build_command': 'build cache'},
        'depth_routing': lambda data: False,
        'oi_window': lambda data: False,
        'funding_table': lambda: True,
        'funding_coverage': lambda start, end: [],
        'fidelity_gate_fresh': lambda: True,
        'oi_history_coverage': lambda start, end: [],
    }
    result.update(overrides)
    return result


@pytest.mark.parametrize('check,value,expected', [
    ('aggtrades_coverage_is', {'complete': False, 'missing_days': ['2024-01-01']}, 'fail'),
    ('cribado_cache_coverage', {'uncovered_dates': ['2024-01-01'], 'build_command': 'build cache'}, 'fail'),
    ('depth_routing', True, 'fail'),
    ('oi_window', True, 'fail'),
    ('funding_table', False, 'fail'),
])
def test_check_pass_fail_unknown(inputs, check, value, expected):
    from backend_nautilus.campaign.preflight import run_preflight
    def run(p):
        return run_preflight(inputs['db_path'], 'c', 'd', stage='cribado', providers=p)
    passing = run(providers())
    assert passing['ok']
    assert next(i for i in passing['items'] if i['id'] == check)['status'] == 'pass'
    failing = run(providers(**{check: lambda *args: value}))
    item = next(i for i in failing['items'] if i['id'] == check)
    assert item['status'] == expected
    assert failing['ok'] == (item['severity'] == 'advisory')
    def broken(*args):
        raise RuntimeError('unavailable')
    unknown = run(providers(**{check: broken}))
    item = next(i for i in unknown['items'] if i['id'] == check)
    assert item['status'] == 'unknown'
    assert unknown['ok'] == (item['severity'] == 'advisory')


@pytest.mark.parametrize('stage', ['replay', 'wfo', 'oos'])
def test_fidelity_and_is_oi_blocking(inputs, stage):
    from backend_nautilus.campaign.preflight import run_preflight
    calls = []
    p = providers(fidelity_gate_fresh=lambda: False,
                  oi_history_coverage=lambda start, end: calls.append((start, end)) or ['missing'])
    report = run_preflight(inputs['db_path'], 'c', 'd', stage=stage, providers=p)
    items = {item['id']: item for item in report['items']}
    assert not report['ok']
    assert items['fidelity_gate_fresh']['status'] == 'fail'
    assert items['fidelity_gate_fresh']['severity'] == 'blocking'
    if stage == 'replay':
        assert items['oi_history_coverage']['status'] == 'fail'
        assert items['oi_history_coverage']['severity'] == 'blocking'
    assert all('2024-03-01' not in str(call) and '2024-04-01' not in str(call) for call in calls)


@pytest.mark.parametrize('case,expected', [('missing', False), ('stale', False), ('failed', False), ('fresh', True)])
def test_fidelity_summary_freshness(tmp_path, monkeypatch, case, expected):
    from datetime import datetime, timedelta, timezone
    from backend_nautilus.campaign import preflight
    path = tmp_path / 'summary.json'
    monkeypatch.setenv('RTB_FIDELITY_GATES_SUMMARY', str(path))
    if case != 'missing':
        now = datetime.now(timezone.utc)
        generated = now - timedelta(days=9) if case == 'stale' else now
        path.write_text(json.dumps({'generated_at_utc': generated.isoformat(),
            'gate_status': 'failed' if case == 'failed' else 'passed',
            'nautilus_trader_available': True, 'python_executable': sys.executable,
            'failed_gates': []}), encoding='utf-8')
    assert preflight._fidelity() is expected


@pytest.mark.parametrize('change,expected', [
    ({}, True), ({'generated_at_utc': '2024-01-11T00:00:01Z'}, False),
    ({'generated_at_utc': '2024-01-02T23:59:59Z'}, False),
    ({'generated_at_utc': 'bad'}, False), ({'generated_at_utc': None}, False),
    ({'python_executable': 'wrong-python'}, False),
    ({'nautilus_trader_available': False}, False), ({'gate_status': 'failed'}, False),
    ({'failed_gates': ['bad']}, False), ({'untested_gates': ['bad']}, False),
    ({'untested_gates': 1}, False), ({'untested_gates': None}, False),
    ({'untested_gates': ''}, False), ({'untested_gates': {}}, False),
    ({'failed_gates': None}, False), ({'failed_gates': ''}, False),
    ({'failed_gates': {}}, False), ({'failed_gates': 0}, False),
    ({'python_executable': 1}, False), ({'gate_status': []}, False),
    ({'nautilus_trader_available': 1}, False), ({'generated_at_utc': []}, False),
    ({'untested_gates': []}, True),
])
def test_fidelity_summary_contract(tmp_path, monkeypatch, change, expected):
    from backend_nautilus.campaign import preflight
    executable = tmp_path / 'python.exe'
    executable.touch()
    monkeypatch.setenv('RTB_NAUTILUS_PYTHON', str(executable))
    path = tmp_path / 'summary.json'
    monkeypatch.setenv('RTB_FIDELITY_GATES_SUMMARY', str(path))
    data = {'generated_at_utc': '2024-01-10T00:00:00Z', 'python_executable': str(executable),
            'nautilus_trader_available': True, 'gate_status': 'passed', 'failed_gates': []}
    data.update(change)
    path.write_text(json.dumps(data), encoding='utf-8')
    assert preflight._fidelity(clock=lambda: '2024-01-10T00:00:00Z') is expected


def test_oos_only_fidelity_blocks(inputs):
    from backend_nautilus.campaign.preflight import run_preflight
    report = run_preflight(inputs['db_path'], 'c', 'd', stage='oos', providers=providers(
        aggtrades_coverage_is=lambda *a: {'complete': False, 'missing_days': ['missing']},
        oi_history_coverage=lambda *a: ['missing']))
    assert report['ok']
    assert [i['id'] for i in report['items'] if i['severity'] == 'blocking'] == ['fidelity_gate_fresh']


def test_fidelity_does_not_bind_fresh_manifest(tmp_path):
    import os
    import subprocess
    from backend_nautilus.api.fresh_run_artifacts import prepare_fresh_artifacts
    run_dir = prepare_fresh_artifacts(result_root=tmp_path, nautilus_run_id='naut_probe',
        expected_binding={}, yaml_content='name: probe', argv=['python'],
        process_identity={'pid': 0, 'started_at_ns': 1})
    manifest = run_dir / 'run-manifest.json'
    before = manifest.read_bytes()
    env = dict(os.environ, RTB_FRESH_ARTIFACT_DIR=str(run_dir), RTB_FRESH_STARTED_AT_NS='1')
    subprocess.run([sys.executable, '-B', '-c',
        'from backend_nautilus.campaign.preflight import _fidelity; _fidelity()'],
        env=env, check=True)
    assert manifest.read_bytes() == before


def test_cache_accepts_legacy_alias_without_writes(tmp_path, monkeypatch):
    from dataclasses import replace
    from backend_nautilus.backtest import cache
    from backend_nautilus.campaign import preflight
    root = tmp_path / 'data/nautilus_indicator_cache/btcusdt_precise'
    monkeypatch.setattr(cache, '_compute_hash_for_backend_nautilus', lambda: 'ed244264f188eb38')
    context = cache.resolve_nautilus_cache_context()
    key = cache.CacheKey.from_context(context, date='2024-01-01')
    cache.CacheStorage(root).save_empty(replace(key, code_hash='671fa38ee0a9f268'))
    before = {path.name: path.read_bytes() for path in root.iterdir()}
    monkeypatch.setattr(preflight, '_ROOT', tmp_path)
    monkeypatch.chdir(tmp_path)
    assert preflight._cache(key.date, key.date)['uncovered_dates'] == []
    assert {path.name: path.read_bytes() for path in root.iterdir()} == before
    monkeypatch.setattr(cache, '_compute_hash_for_backend_nautilus', lambda: 'changed')
    assert preflight._cache(key.date, key.date)['uncovered_dates'] == [key.date]
    assert {path.name: path.read_bytes() for path in root.iterdir()} == before


def test_cache_never_creates_absent_root(tmp_path, monkeypatch):
    from backend_nautilus.campaign import preflight
    monkeypatch.setattr(preflight, '_ROOT', tmp_path)
    monkeypatch.chdir(tmp_path)
    root = tmp_path / 'data/nautilus_indicator_cache/btcusdt_precise'
    result = preflight._cache('2024-01-01', '2024-01-02')
    assert result['uncovered_dates'] == ['2024-01-01', '2024-01-02']
    assert not root.exists()


def test_cache_coverage_matches_reference_on_seeded_data(tmp_path, monkeypatch):
    from backend_nautilus.backtest.cache import (CacheKey, CacheStorage, check_nautilus_cache_coverage,
        default_actor_plan_metadata, actor_plan_with_imbalance_warmup, resolve_nautilus_cache_context)
    from backend_nautilus.campaign import preflight
    root = tmp_path / 'data/nautilus_indicator_cache/btcusdt_precise'
    plan = actor_plan_with_imbalance_warmup(default_actor_plan_metadata(), enabled=False, lookback_days=0)
    context = resolve_nautilus_cache_context(symbol='btcusdt', execution_mode='compat_fixed_slippage', actor_plan=plan)
    storage = CacheStorage(root)
    storage.save_empty(CacheKey.from_context(context, date='2024-01-01'))
    (root / CacheKey.from_context(context, date='2024-01-02').file_name()).write_bytes(b'corrupt')
    reference = check_nautilus_cache_coverage('2024-01-01', '2024-01-03', cache_dir=root)
    monkeypatch.setattr(preflight, '_ROOT', tmp_path)
    monkeypatch.chdir(tmp_path)
    result = preflight._cache('2024-01-01', '2024-01-03')
    assert result == {'uncovered_dates': reference.uncovered_dates, 'build_command': reference.build_command}
    assert result['uncovered_dates'] == ['2024-01-02', '2024-01-03']


def test_oi_funding_and_smoke_advisories_use_is_only(inputs, tmp_path, monkeypatch):
    from backend_nautilus.campaign import preflight
    from datetime import datetime, timezone
    monkeypatch.setattr(preflight, '_ROOT', tmp_path)
    oi = tmp_path / 'data/btcusdt/oi_history'
    oi.mkdir(parents=True)
    for day in ('2024-01-03', '2024-01-04', '2024-01-06'):
        (oi / f'{day}.parquet').touch()
    funding = tmp_path / 'data/btcusdt/funding_rate/funding_rates.json'
    funding.parent.mkdir(parents=True)
    timestamp = int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    funding.write_text(json.dumps({'rows': [[timestamp, 0.0001]]}))
    p = providers(oi_window=lambda _: True)
    p.pop('funding_table')
    p.pop('funding_coverage')
    report = preflight.run_preflight(inputs['db_path'], 'c', 'd', stage='cribado', providers=p,
                                      smoke_from='2024-01-01', smoke_to='2024-01-02')
    items = {i['id']: i for i in report['items']}
    assert report['ok']
    assert items['oi_window']['status'] == 'fail' and '2024-01-03' in items['oi_window']['detail']
    assert '2024-01-01' in items['oi_window']['detail'] and '2024-01-05' in items['oi_window']['detail']
    assert items['funding_table']['status'] == 'fail' and '95' in items['funding_table']['detail']
    assert items['smoke_window']['status'] == 'fail' and 'inconclusive' in items['smoke_window']['detail']
    assert '2024-03-01' not in str(report) and '2024-04-01' not in str(report)


@pytest.mark.parametrize('end,expected', [('2024-01-01', 'fail'), ('2024-01-02', 'fail'), ('2024-01-03', 'pass')])
def test_smoke_window_inclusive_boundary(inputs, end, expected):
    from backend_nautilus.campaign.preflight import run_preflight
    report = run_preflight(inputs['db_path'], 'c', 'd', stage='cribado', providers=providers(),
                           smoke_from='2024-01-01', smoke_to=end)
    assert report['ok']
    assert next(i for i in report['items'] if i['id'] == 'smoke_window')['status'] == expected


def test_funding_full_and_absent_coverage(inputs, tmp_path, monkeypatch):
    from backend_nautilus.campaign import preflight
    from datetime import datetime, timezone
    monkeypatch.setattr(preflight, '_ROOT', tmp_path)
    path = tmp_path / 'data/btcusdt/funding_rate/funding_rates.json'
    path.parent.mkdir(parents=True)
    start = int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    path.write_text(json.dumps({'rows': [[start + i * 28800000, 0.0001] for i in range(96)]}))
    p = providers()
    p.pop('funding_table')
    p.pop('funding_coverage')
    report = preflight.run_preflight(inputs['db_path'], 'c', 'd', providers=p)
    item = next(i for i in report['items'] if i['id'] == 'funding_table')
    assert item['status'] == 'pass' and item['detail'] == 'missing IS funding settlements: 0'
    monkeypatch.setattr(preflight, '_funding', lambda: False)
    monkeypatch.setattr(preflight, '_funding_coverage', lambda start, end: ['2024-01-01T00:00Z'])
    report = preflight.run_preflight(inputs['db_path'], 'c', 'd', providers=p)
    item = next(i for i in report['items'] if i['id'] == 'funding_table')
    assert item['status'] == 'fail' and 'absent' in item['detail'] and '1' in item['detail']


def test_preflight_keeps_database_bytes(inputs):
    from backend_nautilus.campaign.preflight import run_preflight
    path = inputs['db_path']
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    run_preflight(path, 'c', 'd', stage='cribado', providers=providers())
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_monte_carlo_state_preflight_and_admission(inputs):
    from backend_nautilus.approval.service import validate_candidate_admission
    from backend_nautilus.campaign.preflight import run_preflight
    from backend_nautilus.campaign.store import CampaignStore

    with sqlite3.connect(inputs['db_path']) as db:
        db.execute("UPDATE campaign_candidates SET state='MONTE_CARLO_PASSED' WHERE candidate_id='d'")
        digest = db.execute("SELECT yaml_sha256 FROM campaign_candidates WHERE candidate_id='d'").fetchone()[0]
    implicit = run_preflight(inputs['db_path'], 'c', 'd', providers=providers())
    explicit = run_preflight(inputs['db_path'], 'c', 'd', stage='scenarios', providers=providers())
    assert implicit == explicit
    assert run_preflight(inputs['db_path'], 'c', 'd', stage='monte_carlo', providers=providers())['ok']
    validate_candidate_admission(inputs['db_path'], 'd', digest)
    assert 'MONTE_CARLO_PASSED' in CampaignStore._STATES_MINTED_OR_LATER


def test_depth_strategy_uses_real_planner(inputs):
    from backend_nautilus.campaign.preflight import _depth
    data = b'''name: depth_test
direction: LONG
required_conditions:
  - module: depth
    indicator: dom_bid_ask_ratio
    operator: ">"
    value: 1
    description: depth
exit_config:
  stop_loss:
    type: pct_from_entry
    value: 0.5
position_size:
  sizing_mode: fixed_usd
  fixed_usd_amount: 100
'''
    assert _depth(data)


def test_replay_does_not_block_on_cache_or_depth(inputs):
    from backend_nautilus.campaign.preflight import run_preflight
    report = run_preflight(inputs['db_path'], 'c', 'd', stage='replay',
                           providers=providers(depth_routing=lambda data: True))
    items = {item['id']: item for item in report['items']}
    assert report['ok'] and items['depth_routing']['status'] == 'fail'
    assert items['depth_routing']['severity'] == 'advisory'
    assert items['cribado_cache_coverage']['status'] == 'deferred'


def test_preflight_read_only_defers_oos(inputs, monkeypatch, capsys):
    from scripts import run_campaign
    from backend_nautilus.campaign.store import CampaignStore

    def forbidden(*args, **kwargs):
        raise AssertionError('OOS must not be revealed')
    monkeypatch.setattr(CampaignStore, 'reveal_oos_window', forbidden)
    with sqlite3.connect(inputs['db_path']) as db:
        before = db.execute('SELECT count(*) FROM campaign_oos_looks').fetchone()[0]
    monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'preflight', '--db', str(inputs['db_path']),
                                    '--campaign-id', 'c', '--candidate-id', 'd', '--stage', 'cribado'])
    code = run_campaign.main()
    output = capsys.readouterr()
    assert code in (0, 4) and not output.err
    report = json.loads(output.out)
    assert code == (0 if report['ok'] else 4)
    assert '2024-03-01' not in output.out and '2024-04-01' not in output.out
    assert next(item for item in report['items'] if item['id'] == 'aggtrades_coverage_oos')['status'] == 'deferred'
    with sqlite3.connect(inputs['db_path']) as db:
        assert db.execute('SELECT count(*) FROM campaign_oos_looks').fetchone()[0] == before


def test_drifted_is_window_never_calls_providers_or_reveals_oos(inputs):
    from backend_nautilus.campaign.preflight import run_preflight
    with sqlite3.connect(inputs['db_path']) as db:
        db.execute("UPDATE campaigns SET is_from=oos_from, is_to=oos_to WHERE campaign_id='c'")
    def forbidden(*args):
        pytest.fail('provider called with reserved window')
    report = run_preflight(inputs['db_path'], 'c', 'd', stage='cribado',
                           providers={key: forbidden for key in providers()})
    assert not report['ok']
    item = next(i for i in report['items'] if i['id'] == 'window_integrity')
    assert item['status'] == 'fail' and item['severity'] == 'blocking'
    assert '2024-03-01' not in str(report) and '2024-04-01' not in str(report)
    with sqlite3.connect(inputs['db_path']) as db:
        assert db.execute('SELECT count(*) FROM campaign_oos_looks').fetchone()[0] == 0


def test_changepoint_only_strategy_preflight_allows_cribado(inputs):
    from backend_nautilus.campaign import preflight
    data = b"""name: changepoint_test
direction: LONG
required_conditions:
  - module: orderflow
    indicator: changepoint_prob_5m
    operator: ">"
    value: 0.5
    description: changepoint
exit_config:
  stop_loss:
    type: pct_from_entry
    value: 0.5
position_size:
  sizing_mode: fixed_usd
  fixed_usd_amount: 100
"""
    plan = preflight._plan(data)
    assert plan.actor_trust_tiers and not plan.depth_actor_trust_tiers
    report = preflight.run_preflight(inputs['db_path'], 'c', 'd', stage='cribado',
        providers=providers(depth_routing=lambda _: preflight._depth(data)))
    assert report['ok']
    assert next(i for i in report['items'] if i['id'] == 'depth_routing')['status'] == 'pass'
