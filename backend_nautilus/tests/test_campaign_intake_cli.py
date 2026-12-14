import hashlib
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from backend_nautilus.campaign import library
from backend_nautilus.campaign.store import CampaignStore

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts' / 'run_campaign.py'
YAML = b'# exact\r\nname: example\r\nparameters: {}\r\n'
BRIEF = dict(symbol='BTCUSDT', timeframe='5m', directions='both', reference_capital=1000,
             sizing={}, execution={}, is_from='2026-01-01', is_to='2026-02-01',
             oos_from='2026-02-02', oos_to='2026-03-01', parameters={}, logic='test')


def invoke(*args):
    return subprocess.run([sys.executable, '-B', str(SCRIPT), *map(str, args)],
                          capture_output=True, text=True, timeout=20)


@pytest.fixture
def inputs(tmp_path):
    y = tmp_path / 'strategy.yaml'
    b = tmp_path / 'brief.json'
    db = tmp_path / 'campaign.db'
    y.write_bytes(YAML)
    b.write_text(json.dumps(BRIEF), encoding='utf-8')
    return y, b, db


def args(inputs, identity='example', digest=None):
    y, b, db = inputs
    return ['import-yaml', '--yaml', y, '--expected-sha256',
            digest or hashlib.sha256(y.read_bytes()).hexdigest(), '--strategy-id', identity,
            '--brief', b, '--db', db]


def test_success_repeat_and_identity_conflict(inputs):
    first = invoke(*args(inputs))
    assert first.returncode == 0 and first.stderr == ''
    result = json.loads(first.stdout)
    assert set(result) == {'strategy_id', 'version_id', 'config_id'}
    assert result['strategy_id'] == 'example'
    assert result['version_id'] == hashlib.sha256(YAML).hexdigest()
    second = invoke(*args(inputs))
    assert (second.returncode, second.stdout, second.stderr) == (0, first.stdout, '')
    with CampaignStore(str(inputs[2])) as store:
        assert store.get_strategy_version(result['version_id'])['yaml_bytes'] == YAML
        assert library.get_strategy_config(store, result['config_id'])['brief']['parameters'] == {}
        before = (store.list_strategies(), library.list_strategy_configs(store))
    conflict = invoke(*args(inputs, identity='other'))
    assert (conflict.returncode, conflict.stdout, conflict.stderr) == (2, '', 'strategy identity conflict or corrupt YAML\n')
    with CampaignStore(str(inputs[2])) as store:
        assert (store.list_strategies(), library.list_strategy_configs(store)) == before


@pytest.mark.parametrize('case,error', [
    ('root', 'invalid strategy YAML'), ('yaml', 'invalid strategy YAML'),
    ('hash', 'YAML hash mismatch'), ('identity', 'invalid strategy identity'),
    ('brief', "StrategyBrief omite seccion(es) requerida(s), sin default silencioso: ['(1) mercado: symbol', '(1) mercado: timeframe', '(2) direcciones de trade (long/short/both)', '(3) capital de referencia', '(4) sizing', '(5) parametros de ejecucion', '(6) ventana in-sample: desde', '(6) ventana in-sample: hasta', '(6) ventana out-of-sample reservada: desde', '(6) ventana out-of-sample reservada: hasta', '(7) parametros de estrategia (puede ser un vacio explicito)', '(8) logica de trading en lenguaje natural']"), ('overflow', 'Out of range float values are not JSON compliant: inf'),
])
def test_rejection_before_db(inputs, case, error):
    y, b, db = inputs
    if case == 'root':
        y.write_bytes(b'[]')
    elif case == 'yaml':
        y.write_bytes(b'not: [yaml')
    elif case == 'brief':
        b.write_text('{}', encoding='utf-8')
    elif case == 'overflow':
        b.write_text(json.dumps(BRIEF).replace('1000', '1e999'), encoding='utf-8')
    command = args(inputs, identity='' if case == 'identity' else 'example',
                   digest='0' * 64 if case == 'hash' else None)
    before = (y.read_bytes(), b.read_bytes())
    result = invoke(*command)
    assert (result.returncode, result.stdout, result.stderr) == (2, '', error + '\n')
    assert not db.exists()
    assert (y.read_bytes(), b.read_bytes()) == before


def test_required_db_and_help(inputs):
    result = invoke(*args(inputs)[:-2])
    usage = ('usage: run_campaign.py import-yaml [-h] --yaml YAML\n'
             '                                   --expected-sha256 EXPECTED_SHA256\n'
             '                                   --strategy-id STRATEGY_ID --brief BRIEF\n'
             '                                   --db DB\n')
    assert (result.returncode, result.stdout, result.stderr) == (
        2, '', usage + 'run_campaign.py import-yaml: error: the following arguments are required: --db\n')
    before = {p.name: p.read_bytes() for p in inputs[2].parent.iterdir()}
    help_result = invoke('import-yaml', '--help')
    assert (help_result.returncode, help_result.stdout, help_result.stderr) == (
        0, usage + '\nRegisters a library request only; does not create or advance a Campaign, mint,\n'
        'evaluate, or grant approval.\n\noptions:\n'
        '  -h, --help            show this help message and exit\n'
        '  --yaml YAML\n  --expected-sha256 EXPECTED_SHA256\n'
        '  --strategy-id STRATEGY_ID\n  --brief BRIEF\n  --db DB\n', '')
    assert {p.name: p.read_bytes() for p in inputs[2].parent.iterdir()} == before
    assert not inputs[2].exists()


def test_config_failure_leaves_version_and_retry(inputs):
    db = inputs[2]
    with CampaignStore(str(db)) as store:
        store.ensure_schema()
    with sqlite3.connect(str(db)) as conn:
        conn.execute("CREATE TRIGGER fail_config BEFORE INSERT ON campaign_strategy_configs "
                     "BEGIN SELECT RAISE(ABORT, 'injected'); END")
    failed = invoke(*args(inputs))
    assert (failed.returncode, failed.stdout, failed.stderr) == (2, '', 'configuration registration failed; version exists; retry with identical inputs: injected\n')
    with CampaignStore(str(db)) as store:
        assert store.get_strategy_version(hashlib.sha256(YAML).hexdigest())['yaml_bytes'] == YAML
        assert library.list_strategy_configs(store) == []
    with sqlite3.connect(str(db)) as conn:
        conn.execute('DROP TRIGGER fail_config')
    retried = invoke(*args(inputs))
    assert retried.returncode == 0 and retried.stderr == ''
    assert json.loads(retried.stdout)['version_id'] == hashlib.sha256(YAML).hexdigest()


@pytest.mark.parametrize('constant', ['NaN', 'Infinity', '-Infinity'])
def test_nonfinite_constants_before_db(inputs, constant):
    inputs[1].write_text(json.dumps(BRIEF).replace('1000', constant), encoding='utf-8')
    before = {p.name: p.read_bytes() for p in inputs[2].parent.iterdir()}
    result = invoke(*args(inputs))
    assert (result.returncode, result.stdout, result.stderr) == (2, '', f'nonfinite JSON: {constant}\n')
    assert {p.name: p.read_bytes() for p in inputs[2].parent.iterdir()} == before


def test_nonempty_parameters_remain_request_only(inputs):
    request = {**BRIEF, 'parameters': {'period': 7, 'nested': {'enabled': True}}}
    inputs[1].write_text(json.dumps(request), encoding='utf-8')
    result = invoke(*args(inputs))
    assert result.returncode == 0 and result.stderr == ''
    ids = json.loads(result.stdout)
    with CampaignStore(str(inputs[2])) as store:
        assert library.get_strategy_config(store, ids['config_id'])['brief']['parameters'] == request['parameters']
        assert store.list_campaigns() == []
        assert store.get_strategy_version(ids['version_id'])['yaml_bytes'] == YAML
    repeat = invoke(*args(inputs))
    assert (repeat.returncode, repeat.stdout, repeat.stderr) == (0, result.stdout, '')


@pytest.mark.parametrize('case,error', [
    ('root', 'invalid strategy YAML'), ('yaml', 'invalid strategy YAML'),
    ('hash', 'YAML hash mismatch'), ('identity', 'invalid strategy identity'),
    ('conflict', 'strategy identity conflict or corrupt YAML'),
    ('brief', 'nonfinite JSON: NaN'),
    ('invalid-brief', "StrategyBrief omite seccion(es) requerida(s), sin default silencioso: ['(1) mercado: symbol', '(1) mercado: timeframe', '(2) direcciones de trade (long/short/both)', '(3) capital de referencia', '(4) sizing', '(5) parametros de ejecucion', '(6) ventana in-sample: desde', '(6) ventana in-sample: hasta', '(6) ventana out-of-sample reservada: desde', '(6) ventana out-of-sample reservada: hasta', '(7) parametros de estrategia (puede ser un vacio explicito)', '(8) logica de trading en lenguaje natural']"),
    ('infinity', 'nonfinite JSON: Infinity'), ('negative', 'nonfinite JSON: -Infinity'),
    ('overflow', 'Out of range float values are not JSON compliant: inf'),
])
def test_rejections_preserve_populated_database(inputs, case, error):
    y, brief_path, db = inputs
    with CampaignStore(str(db)) as store:
        store.ensure_schema()
        version = library.import_strategy_version(store, 'example', YAML, hashlib.sha256(YAML).hexdigest())
        from backend_nautilus.campaign.authoring import StrategyBrief
        config = library.register_strategy_config(store, version, StrategyBrief(**BRIEF))
        store.create_campaign(campaign_id='c', candidate_id='d', created_at_ms=1, symbol='BTCUSDT',
                              brief_json='{}', is_from=BRIEF['is_from'], is_to=BRIEF['is_to'],
                              oos_from=BRIEF['oos_from'], oos_to=BRIEF['oos_to'])
        with sqlite3.connect(str(db)) as conn:
            conn.execute("UPDATE campaign_candidates SET state='MINTED', yaml_sha256=? WHERE candidate_id='d'", (version,))
        gate = store.record_gate_evidence_only(campaign_id='c', candidate_id='d', gate_id='SMOKE',
            verdict='PASS', artifact_path=None, artifact_sha256=None, details_json='{}', produced_at_ms=2)
        store.compare_and_swap_transition(campaign_id='c', candidate_id='d', from_state='MINTED',
            to_state='CRIBADO_PASSED', ts_ms=3, actor='owner')
        store.reveal_oos_window(campaign_id='c', candidate_id='d', yaml_sha256=version, ts_ms=4)
        store.bind_oos_verdict(campaign_id='c', candidate_id='d', verdict='PASS', gate_result_id=gate)
        def state():
            return (store.list_strategies(), store.get_strategy_version(version),
                    library.get_strategy_config(store, config), [dict(x) for x in store.list_campaigns()],
                    dict(store.get_campaign_full('c')), dict(store.get_candidate_full('d')),
                    [dict(x) for x in store.list_transitions('d')],
                    [dict(x) for x in store.list_gate_results('d')], store.get_oos_status('c'))
        if case == 'root':
            y.write_bytes(b'[]')
        elif case == 'yaml':
            y.write_bytes(b'not: [yaml')
        elif case == 'invalid-brief':
            brief_path.write_text('{}', encoding='utf-8')
        elif case in ('brief', 'infinity', 'negative', 'overflow'):
            value = {'brief': 'NaN', 'infinity': 'Infinity', 'negative': '-Infinity', 'overflow': '1e999'}[case]
            brief_path.write_text(json.dumps(BRIEF).replace('1000', value), encoding='utf-8')
        command = args(inputs, identity={'identity': '', 'conflict': 'other'}.get(case, 'example'),
                       digest='0' * 64 if case == 'hash' else None)
        wal = db.with_name(db.name + '-wal')
        before_files = (db.read_bytes(), wal.read_bytes(), y.read_bytes(), brief_path.read_bytes())
        before = state()
        result = invoke(*command)
        assert (result.returncode, result.stdout, result.stderr) == (2, '', error + '\n')
        assert (db.read_bytes(), wal.read_bytes(), y.read_bytes(), brief_path.read_bytes()) == before_files
        assert state() == before
        next_gate = store.record_gate_evidence_only(campaign_id='c', candidate_id='d', gate_id='REPLAY',
            verdict='PASS', artifact_path=None, artifact_sha256=None, details_json='{}', produced_at_ms=5)
        store.compare_and_swap_transition(campaign_id='c', candidate_id='d', from_state='CRIBADO_PASSED',
            to_state='REPLAY_PASSED', ts_ms=6, actor='owner')
        assert next_gate == gate + 1
        assert [row['id'] for row in store.list_transitions('d')] == [1, 2]
        assert store.get_oos_status('c') == (True, True)


@pytest.mark.parametrize('value', [5, True, ['5m'], '', ' '])
def test_import_rejects_untyped_timeframe_before_db(inputs, value):
    # The read views require text here; accepting anything else would make every index refuse.
    # (symbol is already refused by the existing supported-symbol check.)
    inputs[1].write_text(json.dumps({**BRIEF, 'timeframe': value}), encoding='utf-8')
    result = invoke(*args(inputs))
    assert (result.returncode, result.stdout) == (2, '')
    assert 'invalid brief' in result.stderr
    assert not inputs[2].exists()


@pytest.mark.parametrize('campaign,candidate', [('a/b', 'd'), ('c', 'a/b'), ('c', 'a\\b'), ('..', 'd'), ('c', '.')])
def test_create_rejects_ids_the_report_routes_cannot_address(inputs, campaign, candidate):
    ids = json.loads(invoke(*args(inputs)).stdout)
    before = inputs[2].read_bytes()
    result = invoke(*create_args(inputs[2], ids['config_id'], campaign, candidate))
    assert (result.returncode, result.stdout, result.stderr) == (
        2, '', 'invalid campaign or candidate identity\n')
    assert inputs[2].read_bytes() == before


def create_args(db, config, campaign='new-campaign', candidate='new-candidate'):
    return ['create', '--config-id', config, '--campaign-id', campaign,
            '--candidate-id', candidate, '--ts-ms', '123', '--db', db]


@pytest.mark.parametrize('campaign,candidate', [('', 'd'), ('  ', 'd'), ('c', ''), ('c', '  ')])
def test_create_rejects_blank_ids_before_open(inputs, campaign, candidate):
    ids = json.loads(invoke(*args(inputs)).stdout)
    db = inputs[2]
    with CampaignStore(str(db)) as store:
        before = (db.read_bytes(), db.with_name('campaign.db-wal').read_bytes())
        result = invoke(*create_args(db, ids['config_id'], campaign, candidate))
        assert (result.returncode, result.stdout, result.stderr) == (2, '', 'invalid campaign or candidate identity\n')
        assert (db.read_bytes(), db.with_name('campaign.db-wal').read_bytes()) == before
        assert store.list_campaigns() == []


def test_create_missing_database_does_not_create_artifacts(inputs):
    before = {p.name: p.read_bytes() for p in inputs[2].parent.iterdir()}
    result = invoke(*create_args(inputs[2], 'missing'))
    assert (result.returncode, result.stdout, result.stderr) == (2, '', 'campaign database not found\n')
    assert {p.name: p.read_bytes() for p in inputs[2].parent.iterdir()} == before


@pytest.mark.parametrize('parameters', [{}, {'period': 7, 'campaign_oos_policy': {'version': 1, 'min_trades': 10, 'min_total_pnl_haircut_exclusive': 0}}])
def test_create_registered_request(inputs, parameters):
    inputs[1].write_text(json.dumps({**BRIEF, 'parameters': parameters}), encoding='utf-8')
    imported = invoke(*args(inputs))
    assert imported.returncode == 0 and imported.stderr == ''
    ids = json.loads(imported.stdout)
    created = invoke(*create_args(inputs[2], ids['config_id']))
    expected = {'campaign_id': 'new-campaign', 'candidate_id': 'new-candidate',
                'config_id': ids['config_id'], 'state': 'IDEA', 'link_status': 'REQUESTED_UNVERIFIED'}
    assert (created.returncode, created.stdout, created.stderr) == (
        0, json.dumps(expected, sort_keys=True, separators=(',', ':')) + '\n', '')
    with CampaignStore(str(inputs[2])) as store:
        candidate = dict(store.get_candidate_full('new-candidate'))
        assert candidate['state'] == 'IDEA' and candidate['yaml_sha256'] is None
        assert candidate['owner_approval_ts_ms'] == (123 if parameters else None)
        assert json.loads(candidate['params_json']) == parameters if parameters else candidate['params_json'] is None
        assert library.get_config_candidate_link(store, ids['config_id'], 'new-candidate') == {
            'campaign_id': 'new-campaign', 'candidate_id': 'new-candidate',
            'config_id': ids['config_id'], 'status': 'REQUESTED_UNVERIFIED'}
        assert store.list_gate_results('new-candidate') == []
        assert store.list_transitions('new-candidate') == []
        assert store.get_oos_status('new-campaign') == (False, False)
        before = (inputs[2].read_bytes(), inputs[2].with_name('campaign.db-wal').read_bytes())
        again = invoke(*create_args(inputs[2], ids['config_id']))
        assert (again.returncode, again.stdout, again.stderr) == (2, '', 'UNIQUE constraint failed: campaigns.campaign_id\n')
        assert (inputs[2].read_bytes(), inputs[2].with_name('campaign.db-wal').read_bytes()) == before


def test_create_failure_rolls_back_link_and_rows(inputs):
    imported = invoke(*args(inputs))
    ids = json.loads(imported.stdout)
    db = inputs[2]
    with CampaignStore(str(db)) as store:
        with sqlite3.connect(str(db)) as conn:
            conn.execute("CREATE TRIGGER link_fault AFTER INSERT ON campaign_strategy_links BEGIN SELECT RAISE(ABORT, 'link fault'); END")
        before = (db.read_bytes(), db.with_name('campaign.db-wal').read_bytes())
        failed = invoke(*create_args(db, ids['config_id']))
        assert (failed.returncode, failed.stdout, failed.stderr) == (2, '', 'link fault\n')
        assert (db.read_bytes(), db.with_name('campaign.db-wal').read_bytes()) == before
        assert store.list_campaigns() == []
        assert store.get_candidate_full('new-candidate') is None
        assert library.list_config_candidate_links(store, ids['config_id']) == []


def test_create_missing_and_corrupt_config(inputs):
    ids = json.loads(invoke(*args(inputs)).stdout)
    db = inputs[2]
    with CampaignStore(str(db)) as store:
        before = (db.read_bytes(), db.with_name('campaign.db-wal').read_bytes())
        missing = invoke(*create_args(db, 'missing'))
        assert (missing.returncode, missing.stdout, missing.stderr) == (2, '', 'strategy configuration not found\n')
        assert (db.read_bytes(), db.with_name('campaign.db-wal').read_bytes()) == before
        with sqlite3.connect(str(db)) as conn:
            conn.execute("UPDATE campaign_strategy_configs SET brief_json='{}' WHERE config_id=?", (ids['config_id'],))
        before = (db.read_bytes(), db.with_name('campaign.db-wal').read_bytes())
        corrupt = invoke(*create_args(db, ids['config_id']))
        assert (corrupt.returncode, corrupt.stdout, corrupt.stderr) == (2, '', 'corrupt strategy configuration\n')
        assert (db.read_bytes(), db.with_name('campaign.db-wal').read_bytes()) == before
        assert store.list_campaigns() == []


def test_create_concurrent_configs_never_retargets(inputs):
    from concurrent.futures import ThreadPoolExecutor
    first = json.loads(invoke(*args(inputs)).stdout)
    inputs[0].write_bytes(YAML + b'# other\n')
    second = json.loads(invoke(*args(inputs)).stdout)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda config: invoke(*create_args(inputs[2], config)),
                                [first['config_id'], second['config_id']]))
    assert sorted(x.returncode for x in results) == [0, 2]
    winner = json.loads(next(x.stdout for x in results if x.returncode == 0))['config_id']
    loser = next(x for x in results if x.returncode == 2)
    assert loser.stdout == '' and loser.stderr == 'UNIQUE constraint failed: campaigns.campaign_id\n'
    with CampaignStore(str(inputs[2])) as store:
        assert library.get_config_candidate_link(store, winner, 'new-candidate')['status'] == 'REQUESTED_UNVERIFIED'
        other = second['config_id'] if winner == first['config_id'] else first['config_id']
        assert library.list_config_candidate_links(store, other) == []
        assert len(store.list_campaigns()) == 1


def test_create_help_and_required_options(inputs):
    usage = ('usage: run_campaign.py create [-h] --config-id CONFIG_ID\n'
             '                              --campaign-id CAMPAIGN_ID\n'
             '                              --candidate-id CANDIDATE_ID --db DB\n'
             '                              --ts-ms TS_MS\n')
    expected = (usage + '\nCreate an IDEA and an unverified request link; no mint, evaluation or\n'
                'financial approval.\n\noptions:\n'
                '  -h, --help            show this help message and exit\n'
                '  --config-id CONFIG_ID\n  --campaign-id CAMPAIGN_ID\n'
                '  --candidate-id CANDIDATE_ID\n  --db DB\n  --ts-ms TS_MS\n')
    before = {p.name: p.read_bytes() for p in inputs[2].parent.iterdir()}
    help_result = invoke('create', '--help')
    assert (help_result.returncode, help_result.stdout, help_result.stderr) == (0, expected, '')
    for option in ('--config-id', '--campaign-id', '--candidate-id', '--db', '--ts-ms'):
        command = list(map(str, create_args(inputs[2], 'config')))
        index = command.index(option)
        del command[index:index + 2]
        result = invoke(*command)
        assert (result.returncode, result.stdout, result.stderr) == (
            2, '', usage + f'run_campaign.py create: error: the following arguments are required: {option}\n')
    assert {p.name: p.read_bytes() for p in inputs[2].parent.iterdir()} == before


def test_create_refusals_preserve_populated_evidence(inputs):
    from backend_nautilus.campaign.authoring import StrategyBrief
    ids = json.loads(invoke(*args(inputs)).stdout)
    db = inputs[2]
    with CampaignStore(str(db)) as store:
        store.create_campaign(campaign_id='c', candidate_id='d', created_at_ms=1, symbol='BTCUSDT',
                              brief_json='{}', is_from=BRIEF['is_from'], is_to=BRIEF['is_to'],
                              oos_from=BRIEF['oos_from'], oos_to=BRIEF['oos_to'])
        with sqlite3.connect(str(db)) as conn:
            conn.execute("UPDATE campaign_candidates SET state='MINTED',yaml_sha256=? WHERE candidate_id='d'", (ids['version_id'],))
        gate = store.record_gate_evidence_only(campaign_id='c', candidate_id='d', gate_id='SMOKE',
            verdict='PASS', artifact_path=None, artifact_sha256=None, details_json='{}', produced_at_ms=2)
        store.compare_and_swap_transition(campaign_id='c', candidate_id='d', from_state='MINTED',
            to_state='CRIBADO_PASSED', ts_ms=3, actor='owner')
        store.reveal_oos_window(campaign_id='c', candidate_id='d', yaml_sha256=ids['version_id'], ts_ms=4)
        store.bind_oos_verdict(campaign_id='c', candidate_id='d', verdict='PASS', gate_result_id=gate)
        def state():
            return (dict(store.get_campaign_full('c')), dict(store.get_candidate_full('d')),
                    [dict(x) for x in store.list_transitions('d')], [dict(x) for x in store.list_gate_results('d')],
                    store.get_oos_status('c'), library.get_strategy_config(store, ids['config_id']))
        wal = db.with_name('campaign.db-wal')
        before, contents = state(), (db.read_bytes(), wal.read_bytes())
        for command, error in [(create_args(db, 'missing'), 'strategy configuration not found'),
                               (create_args(db, ids['config_id'], '', 'd'), 'invalid campaign or candidate identity'),
                               (create_args(db, ids['config_id'], 'c', 'd'), 'UNIQUE constraint failed: campaigns.campaign_id')]:
            result = invoke(*command)
            assert (result.returncode, result.stdout, result.stderr) == (2, '', error + '\n')
            assert state() == before and (db.read_bytes(), wal.read_bytes()) == contents
        with sqlite3.connect(str(db)) as conn:
            conn.execute('UPDATE campaign_strategy_versions SET yaml_bytes=? WHERE version_id=?', (b'corrupt', ids['version_id']))
        contents = (db.read_bytes(), wal.read_bytes())
        result = invoke(*create_args(db, ids['config_id']))
        assert (result.returncode, result.stdout, result.stderr) == (2, '', 'corrupt strategy configuration\n')
        assert (db.read_bytes(), wal.read_bytes()) == contents
        assert (dict(store.get_campaign_full('c')), dict(store.get_candidate_full('d')),
                [dict(x) for x in store.list_transitions('d')], [dict(x) for x in store.list_gate_results('d')],
                store.get_oos_status('c')) == before[:5]
        next_gate = store.record_gate_evidence_only(campaign_id='c', candidate_id='d', gate_id='REPLAY',
            verdict='PASS', artifact_path=None, artifact_sha256=None, details_json='{}', produced_at_ms=5)
        store.compare_and_swap_transition(campaign_id='c', candidate_id='d', from_state='CRIBADO_PASSED',
                                         to_state='REPLAY_PASSED', ts_ms=6, actor='owner')
        assert next_gate == gate + 1
        assert [x['id'] for x in store.list_transitions('d')] == [1, 2]
        assert store.get_oos_status('c') == (True, True)


def test_create_refuses_drift_between_validation_and_transaction(inputs, monkeypatch):
    from backend_nautilus.campaign import intake
    ids = json.loads(invoke(*args(inputs)).stdout)
    db = inputs[2]
    original = CampaignStore.create_campaign
    def drift(store, **kwargs):
        with sqlite3.connect(str(db)) as conn:
            conn.execute('UPDATE campaign_strategy_versions SET yaml_bytes=? WHERE version_id=?',
                         (b'changed', ids['version_id']))
        return original(store, **kwargs)
    monkeypatch.setattr(CampaignStore, 'create_campaign', drift)
    with pytest.raises(ValueError, match='^strategy configuration changed$'):
        intake.create(str(db), ids['config_id'], 'new-campaign', 'new-candidate', 123)
    with CampaignStore(str(db)) as store:
        assert store.list_campaigns() == []
        assert store.get_candidate_full('new-candidate') is None


def test_caller_owned_transaction_survives_begin_failure(inputs):
    from backend_nautilus.campaign.authoring import StrategyBrief, create_campaign
    db = inputs[2]
    with CampaignStore(str(db)) as store:
        store.ensure_schema()
        version = library.import_strategy_version(store, 'example', YAML, hashlib.sha256(YAML).hexdigest())
        brief = StrategyBrief(**BRIEF)
        config = library.register_strategy_config(store, version, brief)
        binding = (config, version, 'example', YAML, brief.to_json())
        store._conn.execute('BEGIN')
        store._conn.execute("INSERT INTO campaigns (campaign_id,created_at_ms,symbol,brief_json,is_from,is_to,oos_from,oos_to) VALUES ('pending',1,'BTCUSDT','{}','a','b','c','d')")
        with pytest.raises(sqlite3.OperationalError, match='cannot start a transaction'):
            create_campaign(store, brief, campaign_id='new', candidate_id='d', ts_ms=1, binding=binding)
        assert store.get_campaign_full('pending') is not None
        store._conn.execute('COMMIT')
        assert store.get_campaign_full('pending') is not None
        assert store.get_campaign_full('new') is None


def test_unlinked_idea_and_duplicate_candidate_are_not_adopted(inputs):
    from backend_nautilus.campaign.authoring import StrategyBrief, create_campaign
    ids = json.loads(invoke(*args(inputs)).stdout)
    db = inputs[2]
    with CampaignStore(str(db)) as store:
        create_campaign(store, StrategyBrief(**BRIEF), campaign_id='old', candidate_id='existing', ts_ms=1)
        before = (db.read_bytes(), db.with_name('campaign.db-wal').read_bytes())
        result = invoke(*create_args(db, ids['config_id'], 'old', 'existing'))
        assert (result.returncode, result.stdout, result.stderr) == (2, '', 'UNIQUE constraint failed: campaigns.campaign_id\n')
        collision = invoke(*create_args(db, ids['config_id'], 'different', 'existing'))
        assert (collision.returncode, collision.stdout, collision.stderr) == (2, '', 'UNIQUE constraint failed: campaign_candidates.candidate_id\n')
        assert (db.read_bytes(), db.with_name('campaign.db-wal').read_bytes()) == before
        assert store.get_campaign_full('different') is None
        assert library.list_config_candidate_links(store, ids['config_id']) == []


# S1/S3/S8: persist the verified input buffers, never reopened paths.
def test_independent_intake_reads_each_input_once(inputs, monkeypatch, capsys):
    import importlib.util

    spec = importlib.util.spec_from_file_location("intake_read_probe", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    y, b, db = inputs
    command = args(inputs)
    original_read = Path.read_bytes
    original_connect = sqlite3.connect
    reads, opens = [], []

    def read_then_replace(path):
        raw = original_read(path)
        if path == y:
            reads.append("yaml")
            path.write_bytes(YAML + b"# replacement\n")
        elif path == b:
            reads.append("brief")
            path.write_text(
                json.dumps({**BRIEF, "parameters": {"replaced": 1}}),
                encoding="utf-8",
            )
        return raw

    def connect_after_reads(*argv, **kwargs):
        opens.append(tuple(reads))
        return original_connect(*argv, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(sys, "argv", ["run_campaign.py", *map(str, command)])
        patch.setattr(Path, "read_bytes", read_then_replace)
        patch.setattr(sqlite3, "connect", connect_after_reads)
        assert module.main() == 0

    output = capsys.readouterr()
    assert output.err == ""
    ids = json.loads(output.out)
    assert reads == ["yaml", "brief"]
    assert opens == [("yaml", "brief")]
    with CampaignStore(str(db)) as store:
        assert store.get_strategy_version(ids["version_id"])["yaml_bytes"] == YAML
        assert library.get_strategy_config(
            store, ids["config_id"]
        )["brief"]["parameters"] == {}


# S1/S8: config failure must not imply a newly created version.
def test_independent_existing_version_config_failure_preserves_bytes(inputs):
    y, brief_path, db = inputs
    version = hashlib.sha256(YAML).hexdigest()
    with CampaignStore(str(db)) as store:
        store.ensure_schema()
        assert library.import_strategy_version(
            store, "example", YAML, version
        ) == version
        with sqlite3.connect(str(db)) as connection:
            connection.execute(
                "CREATE TRIGGER existing_config_fault "
                "BEFORE INSERT ON campaign_strategy_configs BEGIN "
                "SELECT RAISE(ABORT, 'existing-config-fault'); END"
            )
        wal = db.with_name(db.name + "-wal")
        before = (db.read_bytes(), wal.read_bytes())
        failed = invoke(*args(inputs))
        assert (failed.returncode, failed.stdout, failed.stderr) == (
            2, "",
            "configuration registration failed; version exists; "
            "retry with identical inputs: existing-config-fault\n",
        )
        assert (db.read_bytes(), wal.read_bytes()) == before
        assert library.list_strategy_configs(store) == []
        assert store.list_strategy_versions("example") == [
            {"strategy_id": "example", "version_id": version}
        ]


def test_create_timestamp_zero_preserves_existing_state_by_identity(inputs):
    from backend_nautilus.campaign.authoring import StrategyBrief, create_campaign

    imported = invoke(*args(inputs))
    assert imported.returncode == 0 and imported.stderr == ''
    ids = json.loads(imported.stdout)
    db = inputs[2]

    with CampaignStore(str(db)) as store:
        create_campaign(
            store, StrategyBrief(**BRIEF),
            campaign_id='old', candidate_id='old-candidate', ts_ms=1,
        )
        store.mint_candidate(
            campaign_id='old', candidate_id='old-candidate',
            from_state='IDEA', to_state='MINTED',
            yaml_sha256=ids['version_id'], ts_ms=2, actor='fixture',
        )
        gate = store.record_gate_evidence_only(
            campaign_id='old', candidate_id='old-candidate',
            gate_id='OOS', verdict='PASS', artifact_path=None,
            artifact_sha256=None, details_json='{"fixture":true}',
            produced_at_ms=3,
        )
        store.reveal_oos_window(
            campaign_id='old', candidate_id='old-candidate',
            yaml_sha256=ids['version_id'], ts_ms=4,
        )
        store.bind_oos_verdict(
            campaign_id='old', candidate_id='old-candidate',
            verdict='PASS', gate_result_id=gate,
        )

        def existing_state():
            return (
                dict(store.get_campaign_full('old')),
                dict(store.get_candidate_full('old-candidate')),
                [dict(row) for row in store.list_gate_results('old-candidate')],
                [dict(row) for row in store.list_transitions('old-candidate')],
                store.get_oos_status('old'),
                store.get_strategy_version(ids['version_id']),
                library.get_strategy_config(store, ids['config_id']),
                library.get_config_candidate_link(
                    store, ids['config_id'], 'old-candidate'
                ),
            )

        before = existing_state()
        command = create_args(db, ids['config_id'])
        command[command.index('--ts-ms') + 1] = '0'
        created = invoke(*command)
        expected = {
            'campaign_id': 'new-campaign',
            'candidate_id': 'new-candidate',
            'config_id': ids['config_id'],
            'state': 'IDEA',
            'link_status': 'REQUESTED_UNVERIFIED',
        }
        assert (created.returncode, created.stdout, created.stderr) == (
            0, json.dumps(expected, sort_keys=True, separators=(',', ':')) + '\n', ''
        )

        assert existing_state() == before
        assert [row['campaign_id'] for row in store.list_campaigns()] == [
            'new-campaign', 'old'
        ]
        candidate = dict(store.get_candidate_full('new-candidate'))
        assert candidate['created_at_ms'] == 0
        assert candidate['state'] == 'IDEA'
        assert candidate['yaml_sha256'] is None
        assert candidate['params_json'] is None
        assert candidate['owner_approval_ts_ms'] is None
        assert candidate['approved_params_sha256'] is None
        assert store.list_gate_results('new-candidate') == []
        assert store.list_transitions('new-candidate') == []
        assert store.get_oos_status('new-campaign') == (False, False)
        assert library.get_config_candidate_link(
            store, ids['config_id'], 'new-candidate'
        ) == {
            'config_id': ids['config_id'],
            'campaign_id': 'new-campaign',
            'candidate_id': 'new-candidate',
            'status': 'REQUESTED_UNVERIFIED',
        }
