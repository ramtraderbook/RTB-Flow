import asyncio
import hashlib
import json
import sqlite3
import sys
import subprocess
from pathlib import Path

import pytest

from backend_nautilus.campaign.driver import StageRunBusy
from backend_nautilus.campaign.stage_runs import StageRunStore
from backend_nautilus.tests.test_campaign_driver import _FakeJobManager, _make_driver, _make_store, _seed_campaign, _seed_candidate_at, _NOW_MS
from backend_nautilus.tests.test_campaign_driver_stage_runs import Probe
from backend_nautilus.tests.test_campaign_library_execution import inputs
from backend_nautilus.tests.test_campaign_evidence_ingest import evidence, ingest, count


def test_pre_events_database_read_commands_are_non_migrating(monkeypatch, capsys):
    from tempfile import TemporaryDirectory
    from contextlib import closing
    from scripts import run_campaign
    from backend_nautilus.api import campaign_actions, campaign_routes
    from backend_nautilus.campaign.schema import CAMPAIGN_TABLES_DDL, CREATE_CAMPAIGN_EVENTS
    with TemporaryDirectory() as tmp:
        db = str(Path(tmp) / 'old.db')
        with closing(sqlite3.connect(db)) as conn, conn:
            for ddl in CAMPAIGN_TABLES_DDL:
                if ddl != CREATE_CAMPAIGN_EVENTS:
                    conn.execute(ddl)
            conn.execute("INSERT INTO campaigns (campaign_id,created_at_ms,symbol,brief_json,is_from,is_to,oos_from,oos_to) VALUES ('c',1,'BTCUSDT','{}','2024-01-01','2024-02-01','2024-03-01','2024-04-01')")
            conn.execute("INSERT INTO campaign_stage_runs (run_id,campaign_id,candidate_id,stage,plan_sha256,input_sha256,status,owner_id,owner_pid,owner_created_at,heartbeat_at_ms,lease_expires_at_ms,attempt,created_at_ms) VALUES ('r','c','d','replay','p','i','RUNNING','owner',1,1,100,105,1,100)")
        note = 'absent (database predates campaign events)'
        monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'events', '--db', db, '--campaign-id', 'c'])
        assert run_campaign.main() == 0
        assert json.loads(capsys.readouterr().out) == {'events': [], 'events_table': note}
        monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'watchdog', '--db', db, '--campaign-id', 'c', '--now-ms', '105'])
        assert run_campaign.main() == 0
        result = json.loads(capsys.readouterr().out)
        assert result['recorded'] is False and result['events_table'] == note
        assert result['alerts'][0]['reasons'] == ['lease_expired']
        monkeypatch.setattr(campaign_actions, '_now_ms', lambda: 105)
        token = campaign_routes.lab_db_path.set(db)
        try:
            response = campaign_actions.campaign_observability('c')
        finally:
            campaign_routes.lab_db_path.reset(token)
        assert response['events'] == [] and response['recorded'] is False and response['events_table'] == note
        assert response['open_alerts'][0]['reasons'] == ['lease_expired']
        with closing(sqlite3.connect(db)) as conn:
            assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='campaign_events'").fetchone() is None
        from backend_nautilus.campaign.store import CampaignStore
        with CampaignStore(db, create=False) as store:
            store.record_gate_evidence_only(campaign_id='c', candidate_id='d', gate_id='replay',
                verdict='ENGINE_ERROR', artifact_path=None, artifact_sha256=None, details_json='{}', produced_at_ms=106)
            assert store._has_events_table()
            assert store.list_events('c')[0]['kind'] == 'engine_error'


def test_watchdog_and_events_commands(monkeypatch, capsys):
    from tempfile import TemporaryDirectory
    from scripts import run_campaign
    from backend_nautilus.campaign.store import CampaignStore
    with TemporaryDirectory() as tmp:
        db = str(Path(tmp) / 'campaign.db')
        runs = StageRunStore(db, lambda: 100, Probe())
        runs.claim('campaign', 'candidate', 'replay', 'plan', 'input', 'owner', 5)
        monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'watchdog', '--db', db, '--campaign-id', 'campaign', '--now-ms', '105'])
        assert run_campaign.main() == 0
        result = json.loads(capsys.readouterr().out)
        assert result[0]['status'] == 'stalled' and 'lease_expired' in result[0]['reasons']
        monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'events', '--db', db, '--campaign-id', 'campaign'])
        assert run_campaign.main() == 0
        assert [x['kind'] for x in json.loads(capsys.readouterr().out)] == ['stage_started', 'stall_detected']


def test_recommend_wfo_read_only_with_injected_coverage(tmp_path, monkeypatch, capsys):
    from scripts import run_campaign
    from backend_nautilus.campaign import preflight
    brief = tmp_path / 'brief.json'
    brief.write_text(json.dumps({'timeframe': '5m', 'is_from': '2026-07-01', 'is_to': '2026-08-31'}))
    monkeypatch.setattr(preflight, '_coverage', lambda a, b: {'complete': True, 'missing_days': []})
    monkeypatch.setattr(preflight, '_oi_coverage', lambda a, b: ['2026-07-01'])
    monkeypatch.setattr(preflight, '_cache', lambda a, b: {'uncovered_dates': ['2026-07-02']})
    monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'recommend-wfo', '--brief', str(brief)])
    assert run_campaign.main() == 0
    out = capsys.readouterr()
    result = json.loads(out.out)
    assert out.err == ''
    assert result['usable_from'] == '2026-07-03'
    assert result['usable_to'] == '2026-08-31'
    assert result['usable_is_days'] == 60 and result['n_folds'] == 6
    assert sorted(p.name for p in tmp_path.iterdir()) == ['brief.json']


def test_recommend_wfo_reports_cold_cribado_and_replay(monkeypatch):
    from types import SimpleNamespace
    from backend_nautilus.campaign import preflight
    from backend_nautilus.backtest import cache, actor_planner
    monkeypatch.setattr(actor_planner, 'native_engine_selection', lambda: set())
    monkeypatch.setattr(cache, 'resolve_nautilus_cache_context', lambda **kw: SimpleNamespace(code_hash='abc'))
    monkeypatch.setattr(preflight, '_coverage', lambda a, b: {'complete': True, 'missing_days': []})
    monkeypatch.setattr(preflight, '_oi_coverage', lambda a, b: [])
    monkeypatch.setattr(preflight, '_cache', lambda a, b: {'uncovered_dates': [], 'warmup_by_day': {
        '2026-07-01': {'warmup_days_requested': 60, 'warmup_days_achieved': 59, 'warmup_degraded': True, 'chunk_start_day': '2026-05-02'},
        '2026-07-02': {'warmup_days_requested': 60, 'warmup_days_achieved': 60, 'warmup_degraded': False, 'chunk_start_day': '2026-05-03'}}})
    monkeypatch.setattr(preflight, '_kline_seed_coverage', lambda start: {'available_from': '2026-06-01', 'exists': True}, raising=False)
    result = preflight.recommend_wfo({'timeframe': '5m', 'is_from': '2026-07-01', 'is_to': '2026-07-02'})
    assert result['usable_from'] == '2026-07-01'
    warmup = result['warmup']
    assert warmup['replay']['aggtrades_preroll_days'] == 0
    assert warmup['replay']['ok'] is False
    assert warmup['cribado']['ok'] is False
    assert '2026-07-01' in warmup['cribado']['gaps']
    assert warmup['cribado']['days']['2026-07-02']['warmup_days_achieved'] == 60
    assert warmup['ok'] is False


def test_recommend_wfo_aggregates_stale_and_identifies_engine(monkeypatch, caplog):
    import logging
    from types import SimpleNamespace
    from scripts import run_campaign
    from backend_nautilus.campaign import preflight
    from backend_nautilus.backtest import cache, actor_planner
    monkeypatch.setattr(actor_planner, 'native_engine_selection', lambda: set())
    monkeypatch.setattr(cache, 'resolve_nautilus_cache_context', lambda **kw: SimpleNamespace(code_hash='deadbeef'))
    monkeypatch.setattr(preflight, '_coverage', lambda a, b: {'complete': True, 'missing_days': []})
    monkeypatch.setattr(preflight, '_oi_coverage', lambda a, b: [])
    def stale(a, b):
        log = logging.getLogger(cache.__name__)
        for day in ('2026-07-01', '2026-07-02'):
            log.warning("Stale cache artifact rejected for nautilus_native: date=%s cache_dir=x stale_fields=['code_hash']", day)
        return {'uncovered_dates': ['2026-07-01', '2026-07-02']}
    monkeypatch.setattr(preflight, '_cache', stale)
    with caplog.at_level(logging.WARNING):
        result = run_campaign.recommend_wfo({'timeframe': '5m', 'is_from': '2026-07-01', 'is_to': '2026-07-02'})
    assert result['cribado_engine_selection'] == []
    assert result['cribado_code_hash'] == 'deadbeef'
    assert 'cribado cache stale' in result['reason'] and 'RTB_NATIVE_ENGINE' in result['reason']
    assert len(caplog.records) == 1 and '2' in caplog.records[0].getMessage()


def test_recommend_wfo_missing_cache_does_not_claim_stale(monkeypatch, caplog):
    from types import SimpleNamespace
    from scripts import run_campaign
    from backend_nautilus.campaign import preflight
    from backend_nautilus.backtest import cache, actor_planner
    monkeypatch.setattr(actor_planner, 'native_engine_selection', lambda: {'vwap'})
    monkeypatch.setattr(cache, 'resolve_nautilus_cache_context', lambda **kw: SimpleNamespace(code_hash='abcdef'))
    monkeypatch.setattr(preflight, '_coverage', lambda a, b: {'complete': True, 'missing_days': []})
    monkeypatch.setattr(preflight, '_oi_coverage', lambda a, b: [])
    monkeypatch.setattr(preflight, '_cache', lambda a, b: {'uncovered_dates': ['2026-07-01']})
    result = run_campaign.recommend_wfo({'timeframe': '5m', 'is_from': '2026-07-01', 'is_to': '2026-07-01'})
    assert result['cribado_engine_selection'] == ['vwap'] and result['cribado_code_hash'] == 'abcdef'
    assert result['reason'] == 'insufficient validated IS coverage'
    assert not caplog.records


@pytest.mark.parametrize('choice', ['accept', 'override', 'reject', 'unpinned'])
def test_wfo_pin_creation_through_cli(tmp_path, monkeypatch, capsys, choice):
    from types import SimpleNamespace
    from scripts import run_campaign
    from backend_nautilus.backtest import cache, actor_planner
    from backend_nautilus.campaign import preflight
    from backend_nautilus.tests.test_campaign_intake_cli import BRIEF, YAML
    monkeypatch.setattr(actor_planner, 'native_engine_selection', lambda: set())
    monkeypatch.setattr(cache, 'resolve_nautilus_cache_context', lambda **kw: SimpleNamespace(code_hash='deadbeef'))
    monkeypatch.setattr(preflight, '_coverage', lambda a, b: {'complete': True, 'missing_days': []})
    monkeypatch.setattr(preflight, '_oi_coverage', lambda a, b: [])
    monkeypatch.setattr(preflight, '_cache', lambda a, b: {'uncovered_dates': []})
    recommendation = preflight.recommend_wfo(BRIEF)
    brief = dict(BRIEF)
    if choice != 'unpinned':
        policy = dict(recommendation)
        if choice in ('override', 'reject'):
            policy['n_folds'] -= 1
        if choice == 'override':
            policy['override_reason'] = 'operator requests fewer folds'
        brief['wfo_policy'] = policy
    yaml_path, brief_path, db = (tmp_path / 'strategy.yaml', tmp_path / 'brief.json', tmp_path / 'campaign.db')
    yaml_path.write_bytes(YAML)
    brief_path.write_text(json.dumps(brief), encoding='utf-8')
    monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'import-yaml', '--yaml', str(yaml_path), '--brief', str(brief_path),
                                     '--expected-sha256', hashlib.sha256(YAML).hexdigest(), '--strategy-id', 'example', '--db', str(db)])
    assert run_campaign.main() == 0
    imported = capsys.readouterr()
    assert imported.err == ''
    config = json.loads(imported.out)['config_id']
    with sqlite3.connect(db) as conn:
        before = tuple(conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                       for table in ('campaigns', 'campaign_candidates', 'campaign_strategy_links'))
    if choice == 'unpinned':
        monkeypatch.setattr(preflight, 'recommend_wfo', lambda _: pytest.fail('unpinned creation read coverage'))
    monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'create', '--db', str(db), '--config-id', config,
                                     '--campaign-id', 'camp', '--candidate-id', 'candidate', '--ts-ms', '1'])
    code = run_campaign.main()
    output = capsys.readouterr()
    with sqlite3.connect(db) as conn:
        row = conn.execute('SELECT brief_json FROM campaigns WHERE campaign_id=?', ('camp',)).fetchone()
        counts = tuple(conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                       for table in ('campaigns', 'campaign_candidates', 'campaign_strategy_links'))
    if choice == 'reject':
        assert (code, output.out, output.err) == (2, '', 'WFO policy override requires a reason\n')
        assert row is None and counts == before
    else:
        assert code == 0 and output.err == '' and json.loads(output.out)['state'] == 'IDEA'
        assert counts == tuple(n + 1 for n in before)
        stored = json.loads(row[0])
        if choice == 'unpinned':
            assert row[0] == json.dumps({**BRIEF, 'min_trades': None}, sort_keys=True)
            assert 'wfo_policy' not in stored
        else:
            assert stored['wfo_policy'] == policy


def test_evidence_cli_ingest_list_and_refusal(evidence, monkeypatch, capsys):
    from scripts import run_campaign
    db, session, replay, snapshot, root = evidence
    common = ['--db', str(db), '--campaign-id', 'c', '--candidate-id', 'd']
    from backend_nautilus.campaign.evidence_signing import sign_snapshot
    sign_snapshot(session / 'snapshot.json')
    monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'ingest-evidence', *common, '--kind', 'paper', '--session-dir', str(session), '--replay-dir', str(replay), '--evidence-root', str(root), '--ts-ms', '1704067400000'])
    assert run_campaign.main() == 0
    out = capsys.readouterr()
    assert out.err == '' and json.loads(out.out)['session_id'] == 's1'
    monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'evidence', 'list', *common, '--kind', 'paper'])
    assert run_campaign.main() == 0
    out = capsys.readouterr()
    assert out.err == '' and len(json.loads(out.out)) == 1
    snapshot['candidate_id'] = 'wrong'
    (session / 'snapshot.json').write_text(json.dumps(snapshot), encoding='utf-8')
    sign_snapshot(session / 'snapshot.json')
    monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'ingest-evidence', *common, '--kind', 'paper', '--session-dir', str(session), '--replay-dir', str(replay), '--evidence-root', str(root)])
    assert run_campaign.main() == 2
    out = capsys.readouterr()
    assert out.out == '' and out.err == 'snapshot identity mismatch\n' and count(db) == 1


def test_run_uses_ingested_paper_and_refuses_external(evidence, monkeypatch, capsys):
    from backend_nautilus.approval import library_execution as driver
    from scripts import run_campaign
    db, _, _, _, root = evidence
    row = ingest(evidence)
    seen = []
    class FakeDriver:
        def __init__(self, *args, **kwargs): pass
        async def resume(self, *, now_ms, actor, stage_inputs):
            from types import SimpleNamespace
            from backend_nautilus.campaign.contracts import Verdict
            seen.append(stage_inputs)
            return SimpleNamespace(verdict=Verdict.PASS)
    monkeypatch.setattr(driver, 'CampaignDriver', FakeDriver)
    with sqlite3.connect(db) as conn:
        config = conn.execute('SELECT config_id FROM campaign_strategy_links').fetchone()[0]
    args = ['run_campaign.py', 'run', '--db', str(db), '--config-id', config, '--campaign-id', 'c', '--candidate-id', 'd', '--staging-root', str(root), '--results-root', str(root), '--examples', str(db.parent / 'examples.json'), '--smoke-from', '2024-01-01', '--smoke-to', '2024-01-01', '--actor', 'test', '--ts-ms', '1704067400000', '--run-timeout-s', '1', '--cleanup-timeout-s', '1', '--max-steps', '1']
    monkeypatch.setattr(sys, 'argv', args)
    assert run_campaign.main() == 0
    assert capsys.readouterr().err == ''
    assert seen[0].paper_session_snapshot_path == row['snapshot_copy_path']
    assert seen[0].paper_replay_results_dir == row['replay_copy_dir']
    monkeypatch.setattr(sys, 'argv', args + ['--paper-session-snapshot-path', 'external'])
    with pytest.raises(SystemExit) as exc:
        run_campaign.main()
    output = capsys.readouterr()
    assert exc.value.code == 2 and output.out == '' and 'unrecognized arguments' in output.err


def test_run_uses_ingested_testnet_and_explicit_policy(evidence, monkeypatch, capsys):
    from backend_nautilus.approval import library_execution as driver
    from scripts import run_campaign
    db, session, _, snapshot, root = evidence
    snapshot['mode'] = 'testnet'
    (session / 'snapshot.json').write_text(json.dumps(snapshot), encoding='utf-8')
    ingest(evidence, 'testnet', False)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE campaign_candidates SET state='PAPER_PASSED'")
        config = conn.execute('SELECT config_id FROM campaign_strategy_links').fetchone()[0]
    seen = []
    class FakeDriver:
        def __init__(self, *args, **kwargs): pass
        async def resume(self, *, now_ms, actor, stage_inputs):
            from types import SimpleNamespace
            from backend_nautilus.campaign.contracts import Verdict
            seen.append(stage_inputs)
            return SimpleNamespace(verdict=Verdict.PASS)
    monkeypatch.setattr(driver, 'CampaignDriver', FakeDriver)
    args = ['run_campaign.py', 'run', '--db', str(db), '--config-id', config, '--campaign-id', 'c', '--candidate-id', 'd', '--staging-root', str(root), '--results-root', str(root), '--examples', str(db.parent / 'examples.json'), '--smoke-from', '2024-01-01', '--smoke-to', '2024-01-01', '--actor', 'test', '--ts-ms', '1704067400000', '--run-timeout-s', '1', '--cleanup-timeout-s', '1', '--max-steps', '1', '--testnet-min-sessions', '20', '--testnet-max-age-days', '30']
    monkeypatch.setattr(sys, 'argv', args)
    assert run_campaign.main() == 0
    assert capsys.readouterr().err == ''
    stage = seen[0]
    assert stage.testnet_min_sessions == 20 and stage.testnet_max_age_days == 30
    assert len(json.loads(Path(stage.candidate_evidence_path).read_text())['sessions']) == 1
    assert stage.sessions_root == str(root)
    monkeypatch.setattr(sys, 'argv', args + ['--candidate-evidence-path', 'external'])
    with pytest.raises(SystemExit) as exc:
        run_campaign.main()
    out = capsys.readouterr()
    assert exc.value.code == 2 and out.out == '' and 'unrecognized arguments' in out.err


def test_funnel_cli_commands(tmp_path, monkeypatch, capsys):
    from scripts import run_campaign
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    def invoke(*args):
        monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'funnel', *args, '--db', db, '--campaign-id', 'camp1'])
        code = run_campaign.main()
        output = capsys.readouterr()
        return code, output.out, output.err
    code, out, err = invoke('open', '--k', '2')
    assert code == 0 and err == '' and json.loads(out)['funnel']['status'] == 'OPEN'
    code, out, err = invoke('freeze')
    assert code == 2 and out == '' and 'Cribado pending' in err
    code, out, err = invoke('status')
    assert code == 0 and err == '' and json.loads(out)['funnel']['status'] == 'OPEN'
    code, out, err = invoke('open', '--k', '3')
    assert code == 2 and out == '' and 'shortlist_k differs' in err
    artifact = tmp_path / 'cribado.json'
    data = b'{"total_trades":2}'
    artifact.write_bytes(data)
    store.record_gate_evidence_only(campaign_id='camp1', candidate_id='cand1', gate_id='cribado',
        verdict='PASS', artifact_path=str(artifact), artifact_sha256=hashlib.sha256(data).hexdigest(),
        details_json='{"total_trades":2}', produced_at_ms=1)
    code, out, err = invoke('freeze')
    assert code == 0 and err == '' and json.loads(out)['funnel']['status'] == 'FROZEN'


def test_funnel_discard_cli(tmp_path, monkeypatch, capsys):
    from scripts import run_campaign
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    def invoke(*args):
        monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'funnel', *args, '--db', db, '--campaign-id', 'camp1'])
        code = run_campaign.main()
        result = capsys.readouterr()
        return code, result.out, result.err
    assert invoke('open')[0] == 0
    code, out, err = invoke('discard', '--candidate-id', 'cand1', '--reason', 'depth preflight')
    assert code == 0 and err == '' and json.loads(out)['discards'][0]['reason'] == 'depth preflight'
    assert invoke('freeze')[0] == 0
    before = store._conn.execute('SELECT COUNT(*) FROM campaign_funnel_discards').fetchone()[0]
    code, out, err = invoke('discard', '--candidate-id', 'cand1', '--reason', 'again')
    assert (code, out, err) == (2, '', 'discard requires an open funnel\n')
    assert store._conn.execute('SELECT COUNT(*) FROM campaign_funnel_discards').fetchone()[0] == before


@pytest.mark.parametrize('subcommand', ['', 'open', 'freeze', 'status', 'discard'])
def test_funnel_help_snapshot(tmp_path, subcommand):
    root = Path(__file__).resolve().parents[2]
    args = [sys.executable, '-B', str(root / 'scripts/run_campaign.py'), 'funnel']
    if subcommand:
        args.append(subcommand)
    result = subprocess.run([*args, '--help'], cwd=tmp_path, capture_output=True, text=True, timeout=20)
    name = 'funnel' + ('-' + subcommand if subcommand else '') + '.txt'
    expected = (Path(__file__).parent / 'fixtures/campaign_cli_help' / name).read_text(encoding='utf-8')
    assert (result.returncode, result.stdout, result.stderr) == (0, expected, '')
    assert list(tmp_path.iterdir()) == []


def test_funnel_busy_passes_library_and_cli(inputs, monkeypatch, capsys):
    import sqlite3
    from backend_nautilus.approval import library_execution
    from backend_nautilus.campaign.driver import StageInputs
    from backend_nautilus.campaign.library import get_strategy_config
    from backend_nautilus.campaign.store import CampaignStore
    from scripts import run_campaign
    with CampaignStore(str(inputs['db_path']), read_only=True) as store:
        version = get_strategy_config(store, inputs['config_id'])['version_id']
    with sqlite3.connect(inputs['db_path']) as db:
        db.execute("UPDATE campaign_candidates SET state='CRIBADO_PASSED', yaml_sha256=? WHERE candidate_id='d'", (version,))
    class Driver:
        def __init__(self, *args, **kwargs):
            pass
        async def resume(self, **kwargs):
            raise StageRunBusy('funnel_out_of_order', None)
    monkeypatch.setattr(library_execution, 'CampaignDriver', Driver)
    inputs['stage_inputs'] = StageInputs(replay_results_dir=str(inputs['results_root']))
    result = asyncio.run(library_execution.execute_library(**inputs))
    assert result == {'status': 'BUSY', 'reason': 'funnel_out_of_order', 'run_id': None, 'stage': None, 'advisories': []}
    monkeypatch.setattr(run_campaign, 'run_candidate', lambda args: result)
    monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'run', '--db', 'db', '--config-id', 'config', '--campaign-id', 'c', '--candidate-id', 'd', '--staging-root', 'stage', '--results-root', 'results', '--examples', 'examples', '--smoke-from', '2024-01-01', '--smoke-to', '2024-01-01', '--actor', 'test', '--ts-ms', '1', '--run-timeout-s', '1', '--cleanup-timeout-s', '1', '--max-steps', '1'])
    assert run_campaign.main() == 3
    out = capsys.readouterr()
    assert json.loads(out.out) == result and out.err == ''


def test_add_variant_help_snapshot(tmp_path):
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run([sys.executable, '-B', str(root / 'scripts/run_campaign.py'), 'add-variant', '--help'],
                            cwd=tmp_path, capture_output=True, text=True, timeout=20)
    expected = (Path(__file__).parent / 'fixtures/campaign_cli_help/add-variant.txt').read_text(encoding='utf-8')
    assert (result.returncode, result.stdout, result.stderr) == (0, expected, '')
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize('ok,exit_code', [(True, 0), (False, 4)])
def test_preflight_cli_json_and_exit(monkeypatch, capsys, ok, exit_code):
    from backend_nautilus.campaign import preflight
    from scripts import run_campaign
    report = {'ok': ok, 'items': []}
    monkeypatch.setattr(preflight, 'run_preflight', lambda *a, **kw: report)
    monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'preflight', '--db', 'db', '--campaign-id', 'c', '--candidate-id', 'd'])
    assert run_campaign.main() == exit_code
    out = capsys.readouterr()
    assert json.loads(out.out) == report and out.err == ''


def test_jobs_and_release_run(tmp_path, monkeypatch, capsys):
    from scripts import run_campaign
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    runs = StageRunStore(db, lambda: 100, Probe())
    held = runs.claim('camp1', 'cand1', 'cribado', 'plan', 'input', 'owner', 1000)
    monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'jobs', '--db', db, '--candidate-id', 'cand1'])
    assert run_campaign.main() == 0
    captured = capsys.readouterr()
    rows = json.loads(captured.out)
    assert captured.err == '' and len(rows) == 1 and rows[0]['run_id'] == held.run['run_id']
    assert rows[0]['heartbeat_age_ms'] >= 0
    monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'release-run', '--db', db, '--run-id', 'unknown', '--confirm-no-child'])
    assert run_campaign.main() == 2
    captured = capsys.readouterr()
    assert not captured.out and captured.err
    assert runs.list_runs()[0]['status'] == 'SPAWNING'


@pytest.mark.parametrize('observation,expected_error', [('dead', None), ('alive', 'owner still alive'), ('error', 'owner identity unknown')])
def test_release_run_proof_and_refusals(tmp_path, monkeypatch, capsys, observation, expected_error):
    from backend_nautilus.campaign.process_identity import ProcessIdentity, ProbeError
    from backend_nautilus.campaign import process_identity
    from scripts import run_campaign
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    runs = StageRunStore(db, lambda: 100, Probe())
    held = runs.claim('camp1', 'cand1', 'cribado', 'plan', 'input', 'owner', 1000)
    before = runs.list_runs()[0]
    class ReleaseProbe(Probe):
        def identity(self, pid):
            if observation == 'error':
                raise ProbeError('probe failed')
            return ProcessIdentity(observation == 'alive', 1.0 if observation == 'alive' else None)
    monkeypatch.setattr(process_identity, 'SystemProcessProbe', ReleaseProbe)
    monkeypatch.setattr(run_campaign.time, 'time', lambda: 0.2)
    monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'release-run', '--db', db, '--run-id', held.run['run_id'], '--confirm-no-child'])
    code = run_campaign.main()
    output = capsys.readouterr()
    after = runs.list_runs()[0]
    if expected_error:
        assert (code, output.out, output.err) == (2, '', expected_error + '\n')
        assert after == before
    else:
        assert (code, output.out, output.err) == (0, json.dumps({'run_id': held.run['run_id'], 'status': 'ABANDONED'}, sort_keys=True, separators=(',', ':')) + '\n', '')
        assert after == {**before, 'status': 'ABANDONED', 'completed_at_ms': 200,
                         'recovery_proof_json': json.dumps({'operator_asserted_no_child': True, 'at_ms': 200}, sort_keys=True)}


@pytest.mark.parametrize('args,parts', [
    (['--help'], ('jobs', 'release-run')),
    (['run', '--help'], ('Exit 3 means a stage run is BUSY.',)),
    (['jobs', '--help'], ('--candidate-id', '--db')),
    (['release-run', '--help'], ('--run-id', '--confirm-no-child')),
])
def test_durable_commands_help(monkeypatch, capsys, args, parts):
    from scripts import run_campaign
    monkeypatch.setattr(sys, 'argv', ['run_campaign.py', *args])
    with pytest.raises(SystemExit) as exc:
        run_campaign.main()
    output = capsys.readouterr()
    assert exc.value.code == 0 and output.err == ''
    assert all(part in output.out for part in parts)


def test_run_busy_exit_with_held_claim(tmp_path, monkeypatch, capsys):
    from backend_nautilus.approval import library_execution
    from scripts import run_campaign
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    runs = StageRunStore(db, lambda: 100, Probe())
    held = runs.claim('camp1', 'cand1', 'cribado', 'plan', 'input', 'foreign', 1000)
    driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
    driver._stage_runs = runs
    async def execute_library(**kwargs):
        try:
            await driver.advance(now_ms=_NOW_MS)
        except StageRunBusy as exc:
            return {'status': 'BUSY', 'reason': exc.reason, 'run_id': exc.run['run_id'], 'stage': exc.run['stage']}
        raise AssertionError('claim must prevent execution')
    monkeypatch.setattr(library_execution, 'execute_library', execute_library)
    monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'run', '--db', db, '--config-id', 'config', '--campaign-id', 'camp1', '--candidate-id', 'cand1', '--staging-root', str(tmp_path), '--results-root', str(tmp_path), '--examples', str(tmp_path / 'examples'), '--smoke-from', '2026-01-01', '--smoke-to', '2026-01-02', '--actor', 'test', '--ts-ms', '1', '--run-timeout-s', '1', '--cleanup-timeout-s', '1', '--max-steps', '1'])
    assert run_campaign.main() == 3
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {'status': 'BUSY', 'reason': 'in_progress', 'run_id': held.run['run_id'], 'stage': 'cribado'}
    assert captured.err == ''
