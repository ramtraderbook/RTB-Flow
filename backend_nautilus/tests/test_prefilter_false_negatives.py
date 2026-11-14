import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest


def database(path):
    conn = sqlite3.connect(path)
    conn.executescript('''CREATE TABLE generator_runs (run_id TEXT, config_json TEXT);
    CREATE TABLE generator_strategies (id INTEGER, run_id TEXT, yaml_content TEXT,
      fitness_json TEXT, result_class TEXT);''')
    config = {'date_from': '2026-01-01', 'date_to': '2026-01-03',
              'initial_capital': 1000, 'leverage': 5, 'taker_fee': 0.0004,
              'fitness_targets': {'min_pf': 1.0, 'min_trades': 1, 'min_win_rate': 0}}
    conn.execute('INSERT INTO generator_runs VALUES (?,?)', ('r', json.dumps(config)))
    for i, kind in enumerate(['rejected', 'candidate', 'rejected', 'rejected', 'rejected'], 1):
        evidence = {'screening_evidence': {'financial_prefilter': {'verdict': kind}}}
        yaml = '' if i == 4 else f'name: candidate{i}\n'
        conn.execute('INSERT INTO generator_strategies VALUES (?,?,?,?,?)',
                     (i, 'r', yaml, json.dumps(evidence), 'SCREENING'))
    both = {'screening_evidence': {'financial_prefilter': {'verdict': 'rejected'},
                                    'activity_gate': {'verdict': 'rejected'}}}
    conn.execute('INSERT INTO generator_strategies VALUES (?,?,?,?,?)',
                 (6, 'r', 'name: both', json.dumps(both), 'SCREENING'))
    conn.commit()
    conn.close()


def runner(candidate):
    good = candidate['strategy_id'] in (1, 5)
    return {'metrics': {'total_trades': 2, 'profit_factor': 2 if good else .5,
            'max_drawdown_pct': 1, 'win_rate': 50, 'max_consecutive_losses': 1,
            'avg_trade': 1, 'days_requested': 3, 'days_covered': 3, 'days_missing': []}, 'equity_curve': [{'equity': 1000}, {'equity': 1001}],
            'trades': [], 'nautilus_run_id': 'replay'}


def test_selection_math_and_read_only(tmp_path):
    from backend_nautilus.analysis.prefilter_false_negatives import measure
    db = tmp_path / 'generator.db'
    database(db)
    before = db.read_bytes()
    report = measure(db, 20, 42, runner)
    assert report == measure(db, 20, 42, runner)
    assert db.read_bytes() == before
    assert report['selected_count'] == 4
    assert report['sample_size'] == 3
    assert report['false_negatives'] == 2
    assert report['false_negative_rate'] == pytest.approx(2 / 3)
    assert report['wilson_95'] == pytest.approx([0.20766, 0.93851], abs=0.0001)
    assert {x['strategy_id'] for x in report['candidates']} == {1, 3, 5}
    assert report['skipped'][0]['reason'] == 'missing YAML'
    assert report['candidates'][0]['economics']['fees_pct'] == pytest.approx(.04)
    assert all(x['yaml_sha256'] and x['window']['date_from'] == '2026-01-01' for x in report['candidates'])
    assert len(measure(db, 2, 9, runner)['candidates']) + len(measure(db, 2, 9, runner)['skipped']) == 2
    assert measure(db, 20, 42, runner, runs=['absent'])['sample_size'] == 0
    assert {x['strategy_id']: x['replay_verdict']['verdict'] for x in report['candidates']} == {1: 'APPROVED', 3: 'REJECTED', 5: 'APPROVED'}


def test_missing_window_skipped(tmp_path):
    from backend_nautilus.analysis.prefilter_false_negatives import measure
    db = tmp_path / 'generator.db'
    database(db)
    with sqlite3.connect(db) as conn:
        config = json.loads(conn.execute('SELECT config_json FROM generator_runs').fetchone()[0])
        del config['date_to']
        conn.execute('UPDATE generator_runs SET config_json=?', (json.dumps(config),))
    report = measure(db, 10, 1, runner)
    assert {item['reason'] for item in report['skipped']} == {'missing YAML', 'missing window'}
    assert report['sample_size'] == 0 and report['false_negative_rate'] is None


def test_subprocess_replay_contract(monkeypatch, tmp_path):
    from backend_nautilus.analysis.prefilter_false_negatives import replay_subprocess
    calls = []
    def fake_run(command, **kwargs):
        calls.append(command)
        out = Path(command[command.index('--output') + 1])
        out.mkdir()
        for name, value in [('metrics.json', {}), ('equity.json', []), ('trades.json', [])]:
            (out / name).write_text(json.dumps(value))
        return subprocess.CompletedProcess(command, 0, '', '')
    monkeypatch.setattr(subprocess, 'run', fake_run)
    candidate = {'run_id': 'r', 'strategy_id': 1, 'yaml_content': 'name: x',
                 'window': {'date_from': '2026-01-01', 'date_to': '2026-01-03'},
                 'economics': {'initial_capital': 1000, 'leverage': 5, 'fees_pct': .04,
                               'maker_fees_pct': .02, 'slippage_pct': .01}}
    replay_subprocess(candidate, tmp_path)
    cmd = calls[0]
    assert '--use-nautilus-cache' not in cmd
    assert cmd[cmd.index('--execution-mode') + 1] == 'nautilus_trade_fill'
    assert cmd[cmd.index('--from') + 1] == '2026-01-01'
    assert cmd[cmd.index('--to') + 1] == '2026-01-03'
    assert cmd[cmd.index('--fees-pct') + 1] == '0.04'
    assert cmd[cmd.index('--capital') + 1] == '1000'


def test_partial_replay_is_skipped(tmp_path):
    from backend_nautilus.analysis.prefilter_false_negatives import measure
    db = tmp_path / 'g.db'
    database(db)
    def partial(candidate):
        result = runner(candidate)
        if candidate['strategy_id'] == 1:
            result['metrics'].update(days_covered=1, days_missing=['2026-01-02', '2026-01-03'])
        return result
    report = measure(db, 20, 42, partial)
    assert report['sample_size'] == 2
    assert report['false_negatives'] == 1
    assert any(item['strategy_id'] == 1 and 'coverage' in item['reason'] for item in report['skipped'])


def test_subprocess_strips_fresh_environment(monkeypatch, tmp_path):
    from backend_nautilus.analysis.prefilter_false_negatives import replay_subprocess
    monkeypatch.setenv('RTB_FRESH_ARTIFACT_DIR', str(tmp_path / 'external'))
    monkeypatch.setenv('RTB_FRESH_GENERATION_ID', 'generation')
    def fake(command, **kwargs):
        assert 'RTB_FRESH_ARTIFACT_DIR' not in kwargs['env']
        assert 'RTB_FRESH_GENERATION_ID' not in kwargs['env']
        out = Path(command[command.index('--output') + 1]); out.mkdir()
        for name, value in [('metrics.json', {}), ('equity.json', []), ('trades.json', [])]:
            (out / name).write_text(json.dumps(value))
        return subprocess.CompletedProcess(command, 0, '', '')
    monkeypatch.setattr(subprocess, 'run', fake)
    replay_subprocess({'run_id': 'r', 'strategy_id': 1, 'yaml_content': 'name: x',
        'window': {'date_from': '2026-01-01', 'date_to': '2026-01-03'},
        'economics': {'initial_capital': 1000, 'leverage': 5, 'fees_pct': .04,
                      'maker_fees_pct': .02, 'slippage_pct': .01}}, tmp_path)
    assert not (tmp_path / 'external').exists()


def test_cli_help_and_bad_input(tmp_path):
    script = Path(__file__).resolve().parents[2] / 'scripts/measure_prefilter_false_negatives.py'
    help_result = subprocess.run([sys.executable, '-B', str(script), '--help'], capture_output=True, text=True)
    assert help_result.returncode == 0 and '--sample' in help_result.stdout
    bad = subprocess.run([sys.executable, '-B', str(script), '--db', str(tmp_path / 'absent'),
                          '--sample', '0', '--seed', '1', '--output', str(tmp_path / 'out.json'),
                          '--data-dir', str(tmp_path)], capture_output=True, text=True)
    assert bad.returncode == 2 and not (tmp_path / 'out.json').exists()


def test_cli_success_empty_pool(tmp_path):
    script = Path(__file__).resolve().parents[2] / 'scripts/measure_prefilter_false_negatives.py'
    db = tmp_path / 'g.db'
    database(db)
    out = tmp_path / 'out.json'
    data = tmp_path / 'data'
    data.mkdir()
    result = subprocess.run([sys.executable, '-B', str(script), '--db', str(db), '--sample', '1',
                             '--seed', '3', '--runs', 'absent', '--output', str(out),
                             '--data-dir', str(data)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert json.loads(out.read_text())['sample_size'] == 0


def test_wal_database_creates_no_sidecars(tmp_path):
    """S8: measuring must not create -wal/-shm files next to a WAL-mode source DB."""
    import hashlib
    import sqlite3
    import pytest
    from backend_nautilus.analysis.prefilter_false_negatives import measure

    db = tmp_path / "generator.db"
    conn = sqlite3.connect(db)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript("""
            CREATE TABLE generator_runs(run_id TEXT, config_json TEXT);
            CREATE TABLE generator_strategies(
                id INTEGER, run_id TEXT, yaml_content TEXT,
                fitness_json TEXT, result_class TEXT
            );
        """)
        conn.commit()
    finally:
        conn.close()

    def snapshot():
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in tmp_path.iterdir()}

    before = snapshot()
    report = measure(db, 1, 42, lambda candidate: pytest.fail("empty population"))
    assert report["sample_size"] == 0
    assert snapshot() == before


def test_source_changing_during_copy_fails_closed(tmp_path, monkeypatch):
    """Review R4-001: a DB written while copying is never measured from a torn snapshot."""
    import sqlite3
    import pytest
    import backend_nautilus.analysis.prefilter_false_negatives as mod

    db = tmp_path / "generator.db"
    conn = sqlite3.connect(db)
    conn.executescript("CREATE TABLE generator_runs(run_id TEXT, config_json TEXT);"
                       "CREATE TABLE generator_strategies(id INTEGER, run_id TEXT, yaml_content TEXT,"
                       " fitness_json TEXT, result_class TEXT);")
    conn.commit()
    conn.close()
    real_copy = mod.shutil.copyfile

    def copy_while_writing(src, dst):
        result = real_copy(src, dst)
        with open(db, "ab") as handle:  # simulate a concurrent writer/checkpoint
            handle.write(b"\0")
        return result

    monkeypatch.setattr(mod.shutil, "copyfile", copy_while_writing)
    with pytest.raises(ValueError, match="database changed while copying"):
        mod.measure(db, 1, 42, lambda candidate: pytest.fail("must not run"))
