"""Independent regressions for true-WFO evidence binding."""
import hashlib
import json

import pytest

from backend_nautilus.campaign.true_wfo import pre_mint_base_yaml
from backend_nautilus.tests.test_campaign_true_wfo_wrapper import setup, Runner
from backend_nautilus.tests.test_campaign_true_wfo_checkpoint import env, run, WrapperRunner


def test_followup_base_cannot_be_relabelled_as_no_promotion():
    base, winner = b'base', b'winner'
    base_hash = hashlib.sha256(base).hexdigest()
    winner_hash = hashlib.sha256(winner).hexdigest()

    class Store:
        def _promotion_history(self, candidate_id):
            return [{'campaign_id': 'c', 'candidate_id': 'd',
                     'previous_config_id': 'base', 'config_id': 'winner'}]

        def list_gate_results(self, candidate_id):
            return [{'gate_id': 'optimization', 'verdict': 'PASS',
                     'details_json': json.dumps({'base_config_id': 'winner', 'winner_config_id': 'winner'})}]

        def _promotion_link(self, campaign_id, candidate_id):
            return {'config_id': 'winner'}

        def _get_strategy_config(self, config_id):
            return {'version_id': {'base': base_hash, 'winner': winner_hash}[config_id]}

        def get_strategy_version(self, version_id):
            return {'yaml_bytes': {base_hash: base, winner_hash: winner}[version_id]}

    with pytest.raises(ValueError):
        pre_mint_base_yaml(Store(), 'c', 'd', winner, winner_hash)


def test_verified_forward_trades_are_never_read_twice(tmp_path):
    from pathlib import Path
    from backend_nautilus.campaign import true_wfo
    from backend_nautilus.tests.test_campaign_true_wfo_driver import _stage_fixture, PROVENANCE

    folds = _stage_fixture(tmp_path, forward=18)
    read = lambda path: Path(path).read_bytes()
    base_hash = hashlib.sha256(b'fixture').hexdigest()
    evidence = true_wfo.build_stage_evidence(campaign_id='c', candidate_id='d',
        yaml_sha256=base_hash, plan_sha256='plan', folds=folds, initial_capital=500, read_bytes=read)
    evidence.update(base_yaml_sha256=base_hash, engine_provenance=PROVENANCE)
    expected = {'campaign_id': 'c', 'candidate_id': 'd', 'yaml_sha256': base_hash,
        'base_yaml_sha256': base_hash, 'plan_sha256': 'plan', 'grid_points': folds[0]['points'],
        'shortlist_k': 2, 'shortlist_policy': 'cribado-rank-v2', 'min_trades': 10, 'economics': {},
        'fold_windows': [{'train_window': f['train_window'], 'forward_window': f['forward_window']} for f in folds]}
    target = folds[0]['forward_native']['trades']['path']
    calls = []
    def substituted(path):
        if path == target:
            calls.append(path)
            if len(calls) > 1:
                trades = json.loads(read(path))
                for trade in trades:
                    trade['pnl_net'] = -10000
                return json.dumps(trades).encode()
        return read(path)
    assert true_wfo.verify_stage_evidence(evidence, expected=expected, read_bytes=substituted,
                                          initial_capital=500) == (True, 'PASS', '')
    assert len(calls) == 1


def test_partial_cribado_cannot_advance(setup, monkeypatch):
    from pathlib import Path
    from scripts import run_campaign_true_wfo as wrapper
    monkeypatch.setattr(wrapper, 'parse_strategy_dict', lambda x: x)
    monkeypatch.setattr(wrapper, 'replay_identity', lambda *_: 'identity')
    monkeypatch.setattr(wrapper, 'engine_identity', lambda: {'indicator_engine': {'selection': 'python', 'artifact_sha256': 'python'}, 'cache_code_hash': 'hash', 'nautilus_version': 'test'})

    class PartialRunner(Runner):
        def __call__(self, command):
            result = super().__call__(command)
            if '--use-nautilus-cache' in command:
                path = Path(command[command.index('--output') + 1], 'metrics.json')
                metrics = json.loads(path.read_bytes())
                metrics.update(days_requested=10, days_covered=9, days_missing=['2026-01-03'])
                path.write_text(json.dumps(metrics))
            return result
    runner = PartialRunner()
    wrapper.execute(setup, runner)
    result = json.loads(Path(setup.out_dir, 'true_wfo.json').read_bytes())
    assert result['verdict'] == 'INCONCLUSIVE'
    assert all('--use-nautilus-cache' in command for command in runner.calls)


def test_refused_window_preserves_outputs(setup, monkeypatch, capsys):
    from pathlib import Path
    from backend_nautilus.campaign import store
    from scripts import run_campaign_true_wfo as wrapper

    class Ledger:
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def get_campaign_full(self, campaign):
            return {'is_from': '2026-01-02', 'is_to': '2026-04-30'}
        def get_candidate_full(self, candidate): return {'campaign_id': 'c'}
    monkeypatch.setattr(store, 'CampaignStore', Ledger)
    setup.db_path, setup.campaign_id, setup.candidate_id, setup.timestamp = 'db', 'c', 'd', 1
    out = Path(setup.out_dir)
    out.mkdir()
    artifact, progress = out / 'true_wfo.json', out / 'progress.json'
    artifact.write_bytes(b'old-artifact')
    progress.write_bytes(b'old-progress')
    assert wrapper.execute(setup, Runner()) == 1
    assert 'campaign IS window mismatch' in capsys.readouterr().err
    assert artifact.read_bytes() == b'old-artifact'
    assert progress.read_bytes() == b'old-progress'


def test_report_counts_reconstructed_selection_trials(env):
    from backend_nautilus.campaign.reporting import build_candidate_status_report
    assert run(env, WrapperRunner(), [])['state'] == 'TRUE_WFO_PASSED'
    store = env[2]
    report = build_candidate_status_report(store, campaign_id='c', candidate_id='d')
    panel = next(stage for stage in report.stages if stage.gate_id == 'true_wfo')
    evidence = json.loads(store.list_gate_results('d')[-1]['details_json'])['true_wfo_evidence']
    assert panel.details['selection_trials'] == evidence['dsr']['n_trials'] == 15
    dispatches = store.list_dispatches('c')
    assert sum(row['trial_class'] == 'selection' for row in dispatches) == 15
    assert sum(row['trial_class'] == 'validation' for row in dispatches) == 9
    for fold, projected in zip(evidence['folds'], panel.details['folds']):
        for window in (fold['train_window'], fold['forward_window'], projected['train_window'], projected['forward_window']):
            assert window[1] < '2026-05-01'


def test_report_refuses_changed_reference_capital(env):
    from backend_nautilus.campaign.reporting import build_candidate_status_report
    from backend_nautilus.campaign.errors import ReportIntegrityError
    store = env[2]
    assert run(env, WrapperRunner(), [])['state'] == 'TRUE_WFO_PASSED'
    brief = json.loads(store.get_campaign_full('c')['brief_json'])
    brief['reference_capital'] = 1000
    store._conn.execute('UPDATE campaigns SET brief_json=? WHERE campaign_id=?', (json.dumps(brief), 'c'))
    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id='c', candidate_id='d')


def test_trial_identity_binds_reference_capital(setup, monkeypatch):
    from pathlib import Path
    from backend_nautilus.campaign import store
    from backend_nautilus.campaign.authoring import compute_params_sha256
    from scripts import run_campaign_true_wfo as wrapper
    monkeypatch.setattr(wrapper, 'parse_strategy_dict', lambda x: x)
    monkeypatch.setattr(wrapper, 'replay_identity', lambda *_: 'identity')
    monkeypatch.setattr(wrapper, 'engine_identity', lambda: {'indicator_engine': {'selection': 'python', 'artifact_sha256': 'python'}, 'cache_code_hash': 'hash', 'nautilus_version': 'test'})
    params = json.dumps({'optimization': json.loads(setup.opt_json), 'true_wfo': json.loads(setup.true_wfo_json)})
    identities = []
    class Ledger:
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def _promotion_history(self, candidate): return []
        def list_gate_results(self, candidate): return []
        def get_campaign_full(self, campaign):
            return {'brief_json': json.dumps({'reference_capital': 831, 'execution': {'leverage': 2}}),
                    'is_from': '2026-01-01', 'is_to': '2026-04-30'}
        def get_candidate_full(self, candidate):
            return {'campaign_id': 'c', 'yaml_sha256': hashlib.sha256(Path(setup.yaml).read_bytes()).hexdigest(),
                    'params_json': params, 'approved_params_sha256': compute_params_sha256(params), 'owner_approval_ts_ms': 1}
        def record_dispatch_started(self, campaign, candidate, stage, kind, identity, trial_class, timestamp):
            identities.append(json.loads(identity))
            return len(identities)
        def record_dispatch_outcome(self, *args): pass
        def record_dispatch_output_hashes(self, ident, hashes):
            identities[ident - 1]['output_hashes'] = hashes
    monkeypatch.setattr(store, 'CampaignStore', Ledger)
    import sys
    monkeypatch.setattr(sys.modules[Runner.__module__], 'wrapper', wrapper)
    setup.db_path, setup.campaign_id, setup.candidate_id, setup.timestamp = 'db', 'c', 'd', 1
    assert wrapper.execute(setup, Runner()) == 0
    assert identities and all(identity['execution_config']['capital'] == 831 for identity in identities)


def test_resolved_trial_economics_include_defaults_and_equivalent_briefs():
    from backend_nautilus.campaign.true_wfo import brief_trial_economics, selection_identity
    point = {'yaml_sha256': 'a' * 64}
    window = ['2026-01-01', '2026-01-10']
    defaults = {'capital': 500.0, 'leverage': 5, 'fees_pct': 0.055,
                'maker_fees_pct': 0.02, 'slippage_pct': 0.01}
    omitted = brief_trial_economics({})
    explicit = brief_trial_economics({'reference_capital': 500, 'execution': {
        k: v for k, v in defaults.items() if k != 'capital'}})
    different = brief_trial_economics({'reference_capital': 501})
    assert omitted == explicit == defaults
    assert selection_identity(point, window, omitted, 'cribado') == selection_identity(point, window, explicit, 'cribado')
    assert selection_identity(point, window, omitted, 'cribado') != selection_identity(point, window, different, 'cribado')
    custom = brief_trial_economics({'execution': {'maker_fees_pct': 0.03}})
    assert json.loads(selection_identity(point, window, custom, 'cribado'))['execution_config']['maker_fees_pct'] == 0.02
    assert json.loads(selection_identity(point, window, custom, 'replay'))['execution_config']['maker_fees_pct'] == 0.03


def test_atomic_replace_failure_cleans_temp(tmp_path, monkeypatch):
    from scripts import run_campaign_true_wfo as wrapper
    path = tmp_path / 'progress.json'
    path.write_bytes(b'old')
    def fail(*args):
        raise OSError('replace failed')
    monkeypatch.setattr(wrapper.os, 'replace', fail)
    with pytest.raises(OSError, match='replace failed'):
        wrapper.atomic_json(path, {'new': True})
    assert path.read_bytes() == b'old'
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize('case', ['provenance', 'progress', 'context', 'terminal'])
def test_refusal_preserves_sealed_outputs(setup, monkeypatch, capsys, case):
    import sys
    from pathlib import Path
    from scripts import run_campaign_true_wfo as wrapper
    monkeypatch.setattr(wrapper, 'parse_strategy_dict', lambda x: x)
    monkeypatch.setattr(wrapper, 'replay_identity', lambda *_: 'identity')
    provenance = {'indicator_engine': {'selection': 'python', 'artifact_sha256': 'python'},
                  'cache_code_hash': 'hash', 'nautilus_version': 'test'}
    monkeypatch.setattr(wrapper, 'engine_identity', lambda: dict(provenance))
    monkeypatch.setattr(sys.modules[Runner.__module__], 'wrapper', wrapper)
    runner = Runner()
    assert wrapper.execute(setup, runner) == 0
    artifact = Path(setup.out_dir, 'true_wfo.json')
    progress = Path(setup.out_dir, 'progress.json')
    if case == 'provenance':
        provenance['nautilus_version'] = 'changed'
    elif case == 'progress':
        data = json.loads(progress.read_bytes())
        data['identity'] = 'invalid'
        progress.write_text(json.dumps(data))
    elif case == 'context':
        setup.db_path = 'db'
    before = artifact.read_bytes(), progress.read_bytes()
    runner.calls.clear()
    assert wrapper.execute(setup, runner) == 1
    assert capsys.readouterr().err
    assert (artifact.read_bytes(), progress.read_bytes()) == before
    assert not runner.calls


def test_runner_engine_error_preserves_existing_artifact(setup, monkeypatch, capsys):
    from pathlib import Path
    from scripts import run_campaign_true_wfo as wrapper
    monkeypatch.setattr(wrapper, 'parse_strategy_dict', lambda x: x)
    monkeypatch.setattr(wrapper, 'replay_identity', lambda *_: 'identity')
    monkeypatch.setattr(wrapper, 'engine_identity', lambda: {'indicator_engine': {'selection': 'python', 'artifact_sha256': 'python'}, 'cache_code_hash': 'hash', 'nautilus_version': 'test'})
    async def fail(**kwargs):
        return {'verdict': 'ENGINE_ERROR', 'reason': 'injected failure'}
    monkeypatch.setattr(wrapper, 'run_true_wfo', fail)
    out = Path(setup.out_dir)
    out.mkdir()
    artifact = out / 'true_wfo.json'
    artifact.write_bytes(b'{"status":"pending"}')
    assert wrapper.execute(setup, Runner()) == 1
    assert 'injected failure' in capsys.readouterr().err
    assert artifact.read_bytes() == b'{"status":"pending"}'
    assert not (out / 'progress.json').exists()


def test_forward_outcome_flip_never_changes_train_selection(tmp_path):
    from pathlib import Path
    from backend_nautilus.campaign import true_wfo
    from backend_nautilus.tests.test_campaign_true_wfo_driver import _stage_fixture
    results = []
    for i, forward in enumerate((18, -10)):
        folder = tmp_path / str(i)
        folder.mkdir()
        folds = _stage_fixture(folder, forward=forward)
        evidence = true_wfo.build_stage_evidence(campaign_id='c', candidate_id='d',
            yaml_sha256='hash', plan_sha256='plan', folds=folds, initial_capital=500,
            read_bytes=lambda path: Path(path).read_bytes())
        results.append(evidence)
    assert [f['selection'] for f in results[0]['folds']] == [f['selection'] for f in results[1]['folds']]
    assert (results[0]['verdict'], results[1]['verdict']) == ('PASS', 'FAIL')
    assert all(f[key][1] < '2026-05-01' for result in results for f in result['folds'] for key in ('train_window', 'forward_window'))


def test_combined_tamper_is_refused(env):
    from backend_nautilus.campaign.reporting import build_candidate_status_report
    from backend_nautilus.campaign.errors import ReportIntegrityError
    assert run(env, WrapperRunner(), [])['state'] == 'TRUE_WFO_PASSED'
    store = env[2]
    row = store.list_gate_results('d')[-1]
    details = json.loads(row['details_json'])
    evidence = details['true_wfo_evidence']
    evidence['folds'][0]['selection']['winner']['point_id'] = 'p0000'
    evidence['folds'][0]['forward_native']['sample']['forward_pct'] = 999
    evidence['dsr']['n_trials'] = 9
    store._conn.execute('UPDATE campaign_gate_results SET details_json=? WHERE id=?', (json.dumps(details), row['id']))
    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id='c', candidate_id='d')
