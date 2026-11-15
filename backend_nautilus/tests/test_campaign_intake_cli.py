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
