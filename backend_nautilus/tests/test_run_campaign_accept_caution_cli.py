"""Public campaign CLI scenarios acceptance wiring, without executing a campaign."""
import gc
import json
import sqlite3
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest

from backend_nautilus.approval import library_execution
from scripts import run_campaign


def test_run_candidate_defaults_missing_caution_attribute(monkeypatch):
    seen = []

    async def execute_library(**kwargs):
        seen.append(kwargs['stage_inputs'].accept_scenarios_caution)
        return {'status': 'OK'}

    monkeypatch.setattr(library_execution, 'execute_library', execute_library)
    args = SimpleNamespace(
        ts_ms=1, max_steps=1, cribado_results_dir=None, replay_results_dir=None,
        oos_results_dir=None, wfo_json_path=None, robustness_json_path=None,
        sensitivity_n_trials=None, dsr_min=None, results_root='unused',
        scenarios_results_root=None, latency_results_root=None, db='unused',
        config_id='c', campaign_id='c', candidate_id='d', staging_root='stage',
        examples='examples', smoke_from='2026-01-01', smoke_to='2026-01-02',
        run_timeout_s=1, cleanup_timeout_s=1, actor='operator',
    )
    assert run_campaign.run_candidate(args) == {'status': 'OK'}
    assert seen == [False]


@pytest.mark.parametrize('enabled', [False, True])
def test_run_forwards_explicit_caution_acceptance(monkeypatch, capsys, enabled):
    seen = []

    async def execute_library(**kwargs):
        seen.append(kwargs['stage_inputs'].accept_scenarios_caution)
        return {'status': 'OK'}

    monkeypatch.setattr(library_execution, 'execute_library', execute_library)
    argv = ['run_campaign.py', 'run', '--db', 'unused', '--config-id', 'c',
            '--campaign-id', 'c', '--candidate-id', 'd', '--staging-root', 'stage',
            '--examples', 'examples', '--smoke-from', '2026-01-01', '--smoke-to', '2026-01-02',
            '--actor', 'operator', '--run-timeout-s', '1', '--cleanup-timeout-s', '1',
            '--max-steps', '1']
    if enabled:
        argv.append('--accept-scenarios-caution')
    monkeypatch.setattr(sys, 'argv', argv)
    assert run_campaign.main() == 0
    assert seen == [enabled]
    output = capsys.readouterr()
    assert output.out == '{"status":"OK"}\n'
    assert output.err == ''


@pytest.mark.parametrize('spelling', [
    '--accept', '--accept-s', '--accept-scenarios-cautio',
    '--accept=1', '--accept-scenarios-cautio=1',
])
def test_caution_opt_in_rejects_abbreviations(monkeypatch, capsys, tmp_path, spelling):
    db = tmp_path / 'campaign.db'
    with sqlite3.connect(db) as connection:
        connection.execute('CREATE TABLE state (value TEXT)')
        connection.execute("INSERT INTO state VALUES ('unchanged')")
    before_db = db.read_bytes()
    receipt = tmp_path / 'receipt.json'
    receipt.write_bytes(b'{"verdict":"CAUTION"}')
    before_receipt = receipt.read_bytes()

    async def execute_library(**kwargs):
        pytest.fail('A partial opt-in reached campaign execution')

    monkeypatch.setattr(library_execution, 'execute_library', execute_library)
    monkeypatch.setattr(sys, 'argv', [
        'run_campaign.py', 'run', '--db', str(db), '--config-id', 'c',
        '--campaign-id', 'c', '--candidate-id', 'd', '--staging-root', 'stage',
        '--examples', 'examples', '--smoke-from', '2026-01-01', '--smoke-to', '2026-01-02',
        '--actor', 'operator', '--run-timeout-s', '1', '--cleanup-timeout-s', '1',
        '--max-steps', '1', spelling,
    ])
    with pytest.raises(SystemExit) as exc:
        run_campaign.main()
    assert exc.value.code == 2
    output = capsys.readouterr()
    assert output.out == ''
    assert output.err.splitlines()[-1].endswith(f'error: unrecognized arguments: {spelling}')
    assert db.read_bytes() == before_db
    assert receipt.read_bytes() == before_receipt
    with sqlite3.connect(db) as connection:
        assert connection.execute('SELECT value FROM state').fetchall() == [('unchanged',)]


def test_run_preserves_other_option_abbreviation(monkeypatch, capsys):
    seen = []

    async def execute_library(**kwargs):
        seen.append((kwargs['max_steps'], kwargs['stage_inputs'].accept_scenarios_caution))
        return {'status': 'OK'}

    monkeypatch.setattr(library_execution, 'execute_library', execute_library)
    monkeypatch.setattr(sys, 'argv', [
        'run_campaign.py', 'run', '--db', 'unused', '--config-id', 'c',
        '--campaign-id', 'c', '--candidate-id', 'd', '--staging-root', 'stage',
        '--examples', 'examples', '--smoke-from', '2026-01-01', '--smoke-to', '2026-01-02',
        '--actor', 'operator', '--run-timeout-s', '1', '--cleanup-timeout-s', '1',
        '--max-st', '1',
    ])
    assert run_campaign.main() == 0
    assert seen == [(1, False)]
    output = capsys.readouterr()
    assert output.out == '{"status":"OK"}\n'
    assert output.err == ''


def test_run_help_lists_caution_flag(monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'run', '--help'])
    with pytest.raises(SystemExit) as exc:
        run_campaign.main()
    output = capsys.readouterr()
    assert exc.value.code == 0
    assert '--accept-scenarios-caution' in output.out
    assert output.err == ''


@pytest.mark.parametrize(('receipt', 'enabled', 'expected'), [
    ('CAUTION', False, 'FAIL'),
    ('CAUTION', True, 'PASS'),
    ('REJECT', True, 'FAIL'),
    ('INCONCLUSIVE', True, 'FAIL'),
])
def test_cli_scenarios_caution_gate(monkeypatch, capsys, receipt, enabled, expected):
    from backend_nautilus.tests.test_campaign_driver import (
        _FakeJobManager, _IS_FROM, _NOW_MS, _make_driver, _make_store,
        _seed_campaign, _seed_post_replay, _write_scenarios,
    )

    with TemporaryDirectory() as scratch:
        root = Path(scratch)
        db, store = _make_store(root)
        try:
            _seed_campaign(db, 'camp1')
            _seed_post_replay(store, root, db, 'camp1', 'cand1', 'SENSITIVITY_PASSED')
            results = root / 'receipts'
            _write_scenarios(results, promotion_gate=receipt)
            receipt_path = next(results.glob('scenarios_*/scenarios.json'))
            before = receipt_path.read_bytes()
            jobs = _FakeJobManager([])
            driver = _make_driver(store, root, job_manager=jobs)

            async def execute_library(**kwargs):
                result = await driver.advance(now_ms=_NOW_MS, stage_inputs=kwargs['stage_inputs'])
                return {'gate_id': result.gate_id, 'verdict': result.verdict.value,
                        'details': result.to_plain_dict()}

            monkeypatch.setattr(library_execution, 'execute_library', execute_library)
            argv = ['run_campaign.py', 'run', '--db', db, '--config-id', 'config',
                    '--campaign-id', 'camp1', '--candidate-id', 'cand1',
                    '--staging-root', str(root / 'stage'), '--examples', str(root / 'examples'),
                    '--smoke-from', _IS_FROM, '--smoke-to', _IS_FROM, '--actor', 'operator',
                    '--run-timeout-s', '1', '--cleanup-timeout-s', '1', '--max-steps', '1',
                    '--scenarios-results-root', str(results)]
            if enabled:
                argv.append('--accept-scenarios-caution')
            monkeypatch.setattr(sys, 'argv', argv)
            assert run_campaign.main() == 0
            output = capsys.readouterr()
            payload = json.loads(output.out)
            assert payload['gate_id'] == 'scenarios'
            assert payload['verdict'] == expected
            assert payload['details']['accept_caution_opt_in'] is enabled
            assert receipt_path.read_bytes() == before
            assert jobs.spawn_calls == []
            assert output.err == ''
        finally:
            store.close()
            # Fixture helpers use sqlite connection context managers, which commit
            # but do not close; collect those cycles before Windows temp cleanup.
            gc.collect()
