import hashlib
import json
from pathlib import Path
import sqlite3

import pytest
from backend_nautilus.campaign import driver as mod
from backend_nautilus.campaign.driver import StageInputs, StageRunBusy
from backend_nautilus.campaign.funnel import FunnelStore, NonDecisive
from backend_nautilus.campaign.reporting import build_candidate_status_report
from backend_nautilus.campaign.search_cost import SearchCostStore
from backend_nautilus.tests import test_campaign_driver as h

TAGS = ('native_bracket', 'bar_close_heuristic')
DUAL = hasattr(mod, 'verified_dual_replay')


def setup(p, state='CRIBADO_PASSED'):
    db, store = h._make_store(p)
    h._seed_campaign(db, 'camp1')
    h._seed_candidate_at(db, 'camp1', 'cand1', state)
    with sqlite3.connect(db) as con:
        con.execute('UPDATE campaigns SET brief_json=?', ('{"min_trades":10}',))
    return db, store


def replay(p, tag, **overrides):
    data = {n: json.dumps([tag, n]).encode() for n in ('equity', 'trades')}
    h._write_metrics(p, dict(date_from=h._IS_FROM, date_to=h._IS_TO,
        result_class='VALIDATED', execution_mode='nautilus_trade_fill', total_trades=20,
        exit_model=tag, capital=1000, leverage=5, slippage_pct=0.02, fees_pct=0.05, companion_sha256={k: sha(v) for k,v in data.items()}) | overrides)
    for key, raw in data.items():
        (p / (key + '.json')).write_bytes(raw)
    return str(p), 'done', None


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def advance(p, store, fns, **kw):
    jobs = h._FakeJobManager(fns)
    drv = h._make_driver(store, p, job_manager=jobs)
    r = h._run(drv.advance(now_ms=h._NOW_MS, poll_interval_s=0, **kw))
    return r, [x['cmd_args'] for x in jobs.spawn_calls]


def argv_pair(calls):
    assert len(calls) == 2 and calls[1].count('--legacy-bar-exits') == 1
    assert calls[0] == [x for x in calls[1] if x != '--legacy-bar-exits']


def mutate(path, other, action):
    if action == 'delete':
        path.unlink()
    else:
        path.write_bytes(other.read_bytes() if action == 'swap' else b'{}')


@pytest.mark.parametrize('point', ['source', 'snapshot'])
@pytest.mark.parametrize('artifact', ['metrics', 'equity', 'trades'])
@pytest.mark.parametrize('action', ['swap', 'tamper', 'delete'])
def test_replay_artifact_matrix(tmp_path, point, artifact, action):
    db, store = setup(tmp_path)
    a, b = [tmp_path / tag for tag in TAGS]
    def legacy():
        out = replay(b, TAGS[1])
        if point == 'source':
            mutate(b / (artifact+'.json'), a / (artifact+'.json'), action)
        return out
    r, args = advance(tmp_path, store, [lambda: replay(a, TAGS[0]), legacy])
    argv_pair(args)
    if point == 'source':
        assert r.verdict.value == 'ENGINE_ERROR' and 'legacy exit model failed' in r.details['reason']
        assert store.get_candidate('cand1')['state'] == 'CRIBADO_PASSED'
        return
    assert r.verdict.value == 'PASS'
    def path(name):
        m = r.details['exit_models'][name]
        return Path(m['artifact_path'] if artifact == 'metrics' else m['companion_artifacts'][artifact]['path'])
    mutate(path('legacy'), path('native'), action)
    before = sha(Path(db).read_bytes())
    with pytest.raises(StageRunBusy, match='dual_replay_required'):
        advance(tmp_path, store, [])
    assert sha(Path(db).read_bytes()) == before


@pytest.mark.parametrize('bad', ['native','legacy','settings','unsealed'])
def test_replay_failure(tmp_path, bad):
    _, store = setup(tmp_path)
    def emit(i):
        name = ('native', 'legacy')[i]
        changes = {'total_trades': 1} if bad == name else {}
        if i and bad == 'settings':
            changes['leverage'] = 7
        p = tmp_path / name
        out = replay(p, TAGS[i], **changes)
        if i and bad == 'unsealed':
            m = p/'metrics.json'
            data = json.loads(m.read_bytes()); del data['companion_sha256']
            m.write_text(json.dumps(data), encoding='utf-8')
            (p/'equity.json').write_bytes((tmp_path/'native'/'equity.json').read_bytes())
        return out
    r, args = advance(tmp_path, store, [lambda: emit(0), lambda: emit(1)])
    argv_pair(args)
    assert (r.verdict.value, r.details.get('reason',''))[0] == ('FAIL' if bad in ('native','legacy') else 'ENGINE_ERROR'), r.to_plain_dict()
    assert (bad if bad in ('native','legacy') else 'pair' if bad == 'settings' else 'legacy') + ' exit model failed' in r.details['reason']


def test_tamper_after_snapshot_before_replay_verdict(tmp_path, monkeypatch):
    _, store = setup(tmp_path)
    apply = mod.apply_gate_result
    def corrupt(store, result, **kw):
        if 'exit_models' in result.details:
            Path(result.details['exit_models']['legacy']['companion_artifacts']['equity']['path']).unlink()
        return apply(store, result, **kw)
    monkeypatch.setattr(mod, 'apply_gate_result', corrupt)
    r, _ = advance(tmp_path, store, [lambda: replay(tmp_path/TAGS[0], TAGS[0]), lambda: replay(tmp_path/TAGS[1], TAGS[1])])
    assert store.get_candidate('cand1')['state'] == 'CRIBADO_PASSED', r.verdict.value


def test_stripped_receipt_funnel_and_historical_view(tmp_path, monkeypatch):
    db, store = setup(tmp_path, 'MINTED')
    funnel = FunnelStore(db)
    funnel.open_funnel('camp1', 1)
    def screen():
        p = tmp_path/'s'; h._write_metrics(p, dict(date_from=h._IS_FROM, date_to=h._IS_TO,
            result_class='SCREENING', execution_mode='nautilus_cache', total_trades=20, capital=1000, leverage=5, slippage_pct=0.02, fees_pct=0.05))
        return str(p), 'done', None
    assert advance(tmp_path, store, [screen])[0].verdict.value == 'PASS'
    with monkeypatch.context() as mp:
        mp.setattr(FunnelStore, 'record_attempt', lambda *args: None)
        r, _ = advance(tmp_path, store, [lambda tag=tag: replay(tmp_path/tag, tag) for tag in TAGS])
    assert r.verdict.value == 'PASS'
    with sqlite3.connect(db) as con:
        key, raw = con.execute("SELECT id,details_json FROM campaign_gate_results WHERE gate_id='replay'").fetchone()
        d = json.loads(raw); d.pop('exit_models', None)
        con.execute('UPDATE campaign_gate_results SET details_json=? WHERE id=?', (json.dumps(d),key))
        con.execute("DELETE FROM campaign_stage_runs WHERE stage='replay'")
    before = sha(Path(db).read_bytes())
    report = build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
    assert next(x for x in report.stages if x.gate_id == 'replay').verdict == 'PASS'
    assert sha(Path(db).read_bytes()) == before
    with pytest.raises(NonDecisive, match='dual replay proof required'):
        funnel.record_attempt('camp1', key, h._NOW_MS+1)
    assert funnel.status('camp1')['funnel']['winner_candidate_id'] is None
    with pytest.raises(StageRunBusy, match='dual_replay_required'):
        advance(tmp_path, store, [])
    assert sha(Path(db).read_bytes()) == before


def wfo(path, i, bad):
    tag = TAGS[i]
    h._write_wfo(path, verdict='FAIL' if bad == ('native','legacy')[i] else 'PASS', folds=[{
        'is_window': [h._IS_FROM, '2026-01-03' if i and bad == 'windows' else '2026-01-02'],
        'oos_window': [h._IS_TO, h._IS_TO], 'is_metrics': {'exit_model': tag},
        'oos_metrics': {'exit_model': TAGS[0] if i and bad == 'model' else tag}}])
    if i and bad == 'run':
        d = json.loads(path.read_bytes()); d['run']['capital'] = 2500
        path.write_text(json.dumps(d), encoding='utf-8')
    return str(path), 'done', None


@pytest.mark.parametrize('bad', ['none','native','legacy','run','windows','model'])
def test_wfo_pair(tmp_path, bad):
    _, store = setup(tmp_path)
    assert advance(tmp_path, store, [lambda tag=tag: replay(tmp_path/tag, tag) for tag in TAGS])[0].verdict.value == 'PASS'
    fns = [lambda i=i: wfo(tmp_path/f'wfo{i}.json', i, bad) for i in range(2)]
    r, args = advance(tmp_path, store, fns, stage_inputs=StageInputs(wfo_workers=2))
    argv_pair(args)
    expected = {'none': 'PASS', 'native': 'FAIL', 'legacy': 'FAIL'}.get(bad, 'ENGINE_ERROR')
    assert r.verdict.value == expected, r.to_plain_dict()
    assert (store.get_candidate('cand1')['state'] == 'WFO_PASSED') == (expected == 'PASS')
    if bad != 'none':
        culprit = 'pair' if bad in ('run', 'windows') else 'legacy' if bad == 'model' else bad
        assert r.details['reason'].startswith(culprit + ' exit model failed:')
    if bad == 'legacy':
        report = build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
        assert next(x for x in report.stages if x.gate_id == 'wfo').verdict == 'FAIL'


def test_parallel_folds_use_flag_and_reject_wrong_model(tmp_path, monkeypatch):
    from backend_nautilus.analysis.wfo.fold_runner import run_folds
    from backend_nautilus.analysis.wfo.contracts import WfoError
    from backend_nautilus.tests.test_wfo_runner import (_fold_spec, _default_run_fold_kwargs,
        _write_synthetic_outputs_matching_argv)
    calls = []
    class Child:
        def __init__(self, argv, **kwargs):
            calls.append(argv)
            tag = TAGS[0] if bad and argv[argv.index('--output')+1].endswith('_oos') else TAGS[1]
            _write_synthetic_outputs_matching_argv(argv, extra_metrics={'exit_model': tag})
        def __enter__(self):
            return self
        def __exit__(self, *exc):
            return False
        def communicate(self, **kw):
            return '', ''
        def poll(self):
            return 0
    monkeypatch.setattr('scripts.run_replays_parallel.available_memory_gib', lambda: (16,16))
    monkeypatch.setattr('backend_nautilus.analysis.wfo.fold_runner.subprocess.Popen', Child)
    kw = _default_run_fold_kwargs(tmp_path)
    bad = False
    assert len(run_folds([_fold_spec()], workers=2, legacy_bar_exits=True, **kw)) == 1
    assert len(calls) == 2 and all('--legacy-bar-exits' in x for x in calls)
    bad = True
    with pytest.raises(WfoError, match='exit_model'):
        run_folds([_fold_spec()], workers=2, legacy_bar_exits=True, **kw)


@pytest.mark.parametrize('bad', ['none', 'tamper', 'delete', 'windows'])
def test_wfo_recovery(tmp_path, bad):
    from backend_nautilus.campaign.process_identity import ProcessIdentity
    from backend_nautilus.campaign.stage_runs import StageRunError, StageRunStore
    from backend_nautilus.tests.test_campaign_stage_runs import Probe
    probe = Probe()
    runs = StageRunStore(str(tmp_path/'recover.db'), lambda: 100, probe)
    first = runs.claim('camp', 'cand', 'wfo', 'plan', 'deadbeefcafebabe', 'owner', 100)
    runs.mark_spawned(first.run['run_id'], 'owner', 20, 2.0)
    refs = {}
    for i, name in enumerate(('native', 'legacy')):
        path = tmp_path / (name + '.json')
        wfo(path, i, bad)
        refs[name] = dict(artifact_path=str(path), artifact_sha256=sha(path.read_bytes()), source_path=str(path))
    probe.states[10] = ProcessIdentity(False, None)
    try:
        runs.set_dual_wfo_output(first.run['run_id'], 'owner', refs)
    except StageRunError:
        assert bad == 'windows'
    if bad == 'tamper':
        path.write_text('{}', encoding='utf-8')
    if bad == 'delete':
        path.unlink()
    recovered = runs.claim('camp', 'cand', 'wfo', 'plan', 'deadbeefcafebabe', 'new', 100)
    assert recovered.reason == ('recovered_dual_wfo' if bad == 'none' else 'acquired')


def test_baseline_wfo_failure_report(tmp_path):
    if DUAL:
        pytest.skip('baseline control')
    _, store = setup(tmp_path, 'REPLAY_PASSED')
    r, args = advance(tmp_path, store, [lambda: wfo(tmp_path/'native.json', 0, 'native')])
    assert len(args) == 1 and r.verdict.value == 'FAIL'
    report = build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
    assert next(x for x in report.stages if x.gate_id == 'wfo').verdict == 'FAIL'


def test_downstream_differential(tmp_path):
    p = tmp_path
    _, store = setup(p, 'MINTED')
    def screen():
        path = p/'screen'
        h._write_metrics(path, dict(date_from=h._IS_FROM, date_to=h._IS_TO,
            result_class='SCREENING', execution_mode='nautilus_cache', total_trades=20,
            capital=1000, leverage=5, slippage_pct=0.02, fees_pct=0.05))
        return str(path), 'done', None
    outcomes = []
    def run(fns, **kw):
        r, args = advance(p, store, fns, **kw)
        normalized = [[x.replace(str(p), '<case>') for x in call] for call in args]
        outcomes.append([r.gate_id, r.verdict.value, normalized])
        assert r.verdict.value == 'PASS', r.to_plain_dict()
    run([screen]); n = 2 if DUAL else 1
    run([lambda tag=tag: replay(p/tag, tag) for tag in TAGS[:n]])
    run([lambda i=i: wfo(p/f'W{i}.json', i, 'none') for i in range(n)])
    def sens():
        path = p/'robustness.json'; h._write_robustness(path)
        return str(path), 'done', None
    run([sens], stage_inputs=StageInputs(sensitivity_n_trials=25, sensitivity_thresholds=h.SensitivityThresholds(dsr_min=h.DSR_MIN)))
    h._write_scenarios(p); h._write_latency(p)
    run([], stage_inputs=StageInputs(results_root=str(p)))
    run([], stage_inputs=StageInputs(latency_results_root=str(p)))
    run([lambda: replay(p/'oos', TAGS[0], date_from=h._OOS_FROM, date_to=h._OOS_TO)])
    outcomes = [x for x in outcomes if x[0] not in ('replay','wfo')]
    path = tmp_path / ('candidate-stages.json' if DUAL else 'baseline-stages.json')
    path.write_text(json.dumps(outcomes, indent=2), encoding='utf-8')


def test_search_cost_with_producer_metadata(tmp_path):
    db, store = setup(tmp_path, 'MINTED')
    fns = [lambda: replay(tmp_path/'screen', None, result_class='SCREENING', execution_mode='nautilus_cache')]
    assert advance(tmp_path, store, fns)[0].verdict.value == 'PASS'
    assert advance(tmp_path, store, [lambda tag=tag: replay(tmp_path/tag, tag) for tag in TAGS[:2 if DUAL else 1]])[0].verdict.value == 'PASS'
    summary = SearchCostStore(db).summary('camp1')
    assert summary == {'trials':1, 'by_stage_family':{'cribado':1,'replay':1}}


@pytest.mark.parametrize('stage', ['replay', 'wfo'])
@pytest.mark.parametrize('boundary', ['before_commit', 'after_commit'])
def test_crash_at_atomic_verdict_boundaries(tmp_path, monkeypatch, stage, boundary):
    db, store = setup(tmp_path)
    reps = [lambda tag=tag: replay(tmp_path/tag, tag) for tag in TAGS]
    wfos = [lambda i=i: wfo(tmp_path/f'W{i}.json', i, 'none') for i in range(2)]
    if stage == 'wfo':
        assert advance(tmp_path, store, reps)[0].verdict.value == 'PASS'
    pre, post = (('CRIBADO_PASSED', 'REPLAY_PASSED') if stage == 'replay'
                 else ('REPLAY_PASSED', 'WFO_PASSED'))
    apply = store.apply_gate_evidence_and_transition
    def interrupted(**kwargs):
        if boundary == 'before_commit':
            callback = kwargs['before_commit']
            def crash_in_transaction(conn, result_id):
                callback(conn, result_id)
                raise KeyboardInterrupt('simulated crash')
            kwargs['before_commit'] = crash_in_transaction
        result = apply(**kwargs)
        raise KeyboardInterrupt('simulated crash')
    with monkeypatch.context() as mp:
        mp.setattr(store, 'apply_gate_evidence_and_transition', interrupted)
        with pytest.raises(KeyboardInterrupt, match='simulated crash'):
            advance(tmp_path, store, reps if stage == 'replay' else wfos)
    with sqlite3.connect(db) as con:
        verdicts = con.execute('SELECT verdict FROM campaign_gate_results WHERE candidate_id=? AND gate_id=?', ('cand1', stage)).fetchall()
        statuses = con.execute('SELECT status FROM campaign_stage_runs WHERE candidate_id=? AND stage=?', ('cand1', stage)).fetchall()
    assert statuses
    assert store.get_candidate('cand1')['state'] == (pre if boundary == 'before_commit' else post)
    assert verdicts == ([] if boundary == 'before_commit' else [('PASS',)])
    assert (statuses[-1][0] == 'COMPLETE') == (boundary == 'after_commit')
    if boundary == 'before_commit':
        r, calls = advance(tmp_path, store, reps if stage == 'replay' else wfos)
        assert r.verdict.value == 'PASS' and r.gate_id == stage
        assert len(calls) in (0, 2)
        assert store.get_candidate('cand1')['state'] == post
    if stage == 'replay':
        r, calls = advance(tmp_path, store, wfos)
        assert r.gate_id == 'wfo' and len(calls) == 2
    else:
        path = tmp_path/'sensitivity.json'; h._write_robustness(path)
        r, calls = advance(tmp_path, store, [], stage_inputs=StageInputs(robustness_json_path=str(path),
            sensitivity_thresholds=h.SensitivityThresholds(dsr_min=h.DSR_MIN)))
        assert r.gate_id == 'sensitivity' and calls == []
    assert r.verdict.value == 'PASS'


def test_historical_wfo_is_read_only_not_dual(tmp_path):
    from backend_nautilus.campaign.gates.analysis_gates import WfoGate
    from backend_nautilus.campaign.gates.base import GateContext
    db, store = setup(tmp_path, 'REPLAY_PASSED')
    path = tmp_path/'old.json'; wfo(path, 0, 'none')
    ctx = GateContext(campaign_id='camp1', candidate_id='cand1', strategy_name=h._STRATEGY,
                      minted_yaml_sha256='deadbeefcafebabe', results_root=str(tmp_path), now_ms=h._NOW_MS)
    r = WfoGate(store, accept_warning=False).evaluate(ctx, wfo_json_path=str(path))
    mod.apply_gate_result(store, r, ts_ms=h._NOW_MS)
    before = sha(Path(db).read_bytes())
    report = build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
    assert next(x for x in report.stages if x.gate_id == 'wfo').verdict == 'PASS'
    assert sha(Path(db).read_bytes()) == before
    if DUAL:
        assert not mod.verified_dual_wfo(store, 'camp1', 'cand1')


@pytest.mark.parametrize('point', ['source', 'snapshot'])
@pytest.mark.parametrize('action', ['swap', 'tamper', 'delete'])
def test_wfo_artifact_matrix(tmp_path, point, action):
    db, store = setup(tmp_path)
    reps = [lambda tag=tag: replay(tmp_path/tag, tag) for tag in TAGS]
    assert advance(tmp_path, store, reps)[0].verdict.value == 'PASS'
    a, b = [tmp_path / f'{x}.json' for x in ('a', 'b')]
    def legacy():
        out = wfo(b, 1, 'none')
        if point == 'source':
            mutate(b, a, action)
        return out
    r, args = advance(tmp_path, store, [lambda: wfo(a, 0, 'none'), legacy])
    argv_pair(args)
    if point == 'source':
        assert r.verdict.value == 'ENGINE_ERROR' and 'legacy exit model failed' in r.details['reason']
        assert store.get_candidate('cand1')['state'] == 'REPLAY_PASSED'
    else:
        assert r.verdict.value == 'PASS'
        models = r.details['exit_models']
        mutate(Path(models['legacy']['artifact_path']), Path(models['native']['artifact_path']), action)
        before = sha(Path(db).read_bytes())
        with pytest.raises(StageRunBusy, match='dual_wfo_required'):
            advance(tmp_path, store, [])
        assert sha(Path(db).read_bytes()) == before
