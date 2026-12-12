import importlib.util
import json
from pathlib import Path
from urllib.error import HTTPError

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'tests/fixtures/generator_ab'
spec = importlib.util.spec_from_file_location('generator_ab', ROOT / 'scripts/generator_ab.py')
ab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ab)


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding='utf-8'))


def test_corpus_and_plan():
    corpus, digest = ab.load_corpus()
    assert digest == '71c4d98bf3abe446c3857d4c6620e8c0376cafff870f955b0d38c48982f3f49f'
    assert len(corpus) == 12 and sum(x['direction'] == 'LONG' for x in corpus) == 6
    assert len({x['archetype'] for x in corpus}) == 4
    assert sum(x.get('contradictory', False) for x in corpus) == 1
    assert sum('exit_constraints' in x for x in corpus) == 1
    plan = ab.make_plan('exp1', corpus)
    assert len(plan) == 48 and [p['arm'] for p in plan[:6]] == ['v1','v2','v2','v1','v2','v1']
    assert len(ab.make_plan('exp2', corpus)) == 24


def test_exp3_plan_budgets_and_bodies():
    corpus, _ = ab.load_corpus()
    plan = ab.make_plan('exp3', corpus)
    arms = ['zen_deepseek', 'openai_sol', 'claude_sonnet', 'claude_haiku', 'claude_opus']
    assert len(plan) == 60
    assert [p['arm'] for p in plan[:5]] == arms
    assert [p['arm'] for p in plan[5:10]] == arms[1:] + arms[:1]
    expected = {'zen_deepseek': ('opencode_zen', 'deepseek-v4.1-flash', .30), 'openai_sol': ('openai', 'gpt-6.1-sol', 2.28), 'claude_sonnet': ('anthropic', 'claude-sonnet-5-5', 2.28), 'claude_haiku': ('anthropic', 'claude-haiku-5-5', .12), 'claude_opus': ('anthropic', 'claude-opus-5-5', 4.56)}
    from decimal import Decimal, ROUND_CEILING
    import yaml
    catalog = yaml.safe_load((ROOT / 'backend/llm/catalog.yaml').read_text(encoding='utf-8'))
    for item in plan[:5]:
        provider, model, budget = expected[item['arm']]
        entry = next(m for m in catalog['providers'][provider]['models'] if m['id'] == model)
        reservation = (Decimal(16) * (16000 * Decimal(str(entry['input_price_per_1m'])) + 8192 * Decimal(str(entry['output_price_per_1m']))) / 1000000 * Decimal('1.25')).quantize(Decimal('.01'), rounding=ROUND_CEILING)
        assert ab.arm_budget(item['arm']) == budget == float(reservation)
        body = ab.run_body(item, budget)
        assert (body['designer']['provider'], body['designer']['model'], body['designer']['provider_fallback']) == (provider, model, 'none')
        assert 'generator_features' not in body
    assert ab.run_body(ab.make_plan('exp1', corpus)[0], .15)['designer']['provider_fallback'] == 'none'


@pytest.mark.parametrize('failure', ['reason'])  # a recovered fail_provider row alone no longer halts
def test_provider_failure_stops_and_survives_resume(tmp_path, failure, capsys):
    corpus, _ = ab.load_corpus()
    class Failed(FakeAPI):
        def request(self, method, path, body=None):
            if path.endswith('/status') and failure == 'reason':
                return {**fixture('status_classic.json'), 'stop_reason': 'provider_unavailable'}
            if path.endswith('/iterations') and failure == 'iteration':
                rows = fixture('iterations_classic.json'); rows[0]['outcome'] = 'fail_provider'; return rows
            return super().request(method, path, body)
    api = Failed(); plan = ab.make_plan('exp1', corpus)[:2]
    records = ab.execute(plan, api, tmp_path, max_total_usd=10, poll_seconds=0)
    assert api.launches == 1 and records[0]['provider_failure'] is True
    assert records[0]['metrics']['candidates'] == 'unknown'
    assert 'credits' in capsys.readouterr().err.lower()
    ab.execute(plan, api, tmp_path, max_total_usd=10, poll_seconds=0)
    assert api.launches == 1


def test_sol_reservation_covers_eight_design_repair_pairs():
    assert ab.arm_budget('openai_sol') >= 8 * 2 * (16000 * 2 + 7500 * 10) / 1_000_000


@pytest.mark.parametrize('experiment', ['exp3', 'exp3b'])
def test_single_arm_summary(experiment):
    corpus, _ = ab.load_corpus()
    plan = ab.make_plan(experiment, corpus)[:1]
    result = ab.summary(plan, [])
    assert list(result['arms']) == [plan[0]['arm']]


def test_exp3_descriptive_summary():
    corpus, _ = ab.load_corpus(); plan = ab.make_plan('exp3', corpus)
    metrics = ab.compute_metrics(fixture('iterations_classic.json'))
    records = [{**{k: item[k] for k in ('experiment', 'brief_id', 'arm', 'rep')}, 'metrics': metrics} for item in plan]
    result = ab.summary(plan, records)
    assert result['verdict'] == 'descriptive'
    assert len(result['arms']) == 5 and len(result['brief_ranks']) == 12
    assert result['arms']['zen_deepseek']['sums']['candidates'] == 12
    assert result['arms']['zen_deepseek']['means']['candidates'] == 1


def test_real_metrics():
    rows, status, run = (fixture(x) for x in ('iterations_classic.json', 'status_classic.json', 'run_classic.json'))
    m = ab.compute_metrics(rows, status, run)
    assert m['iterations'] == 2
    assert m['valid_final'] == 1 and m['first_pass_valid'] == 'unknown'
    assert m['cribado_reached'] == 1 and m['cribado_pct'] == 50
    assert m['candidates'] == 1
    assert m['rejections'] == {'parse': 0, 'semantic': 0, 'exit_bounds': 0, 'fire_rate': 1, 'duplicate': 0, 'other': 0}
    assert m['copied_exit_share'] == 1
    assert m['cost_usd'] == pytest.approx(.0130653)
    assert m['tokens'] == 33093
    assert m['usd_per_candidate'] == pytest.approx(.0130653)


def _pairs(n, base, treat, arms=('v1', 'v2'), experiment='exp1'):
    return [{'brief_id': f'b{i}', arms[0]: base, arms[1]: treat, 'verdict': ab.compare_pair(experiment, base, treat)} for i in range(n)]


def test_verdict_boundaries_on_paired_totals():
    base = {'candidates': 10, 'diversity': 2, 'exit_bounds': 2, 'copied_exit_share': .5, 'cost_usd': 1}
    ok = {'candidates': 9, 'diversity': 2, 'exit_bounds': 1, 'copied_exit_share': .4, 'cost_usd': 1.5}
    assert ab.decide('exp1', _pairs(12, base, ok), ('v1', 'v2')) == 'pass'          # exactly -10 % candidates
    assert ab.decide('exp1', _pairs(12, base, {**ok, 'candidates': 8.999}), ('v1', 'v2')) == 'fail'
    assert ab.decide('exp1', _pairs(12, base, {**ok, 'exit_bounds': 2}), ('v1', 'v2')) == 'fail'   # must lower
    # Ties per brief no longer force a fail: zero exit rejections in both arms of some briefs.
    zero = {**base, 'exit_bounds': 0}
    mixed = _pairs(6, base, ok) + _pairs(6, zero, {**ok, 'exit_bounds': 0})
    assert ab.decide('exp1', mixed, ('v1', 'v2')) == 'pass'
    arms2 = ('milestone', 'classic_v3')
    m_ok = {**ok, 'candidates': 11, 'diversity': 3, 'cost_usd': 1.5}
    assert ab.decide('exp2', _pairs(12, base, m_ok, arms2, 'exp2'), arms2) == 'pass'           # exactly 1.5x cost
    assert ab.decide('exp2', _pairs(12, base, {**m_ok, 'cost_usd': 1.51}, arms2, 'exp2'), arms2) == 'fail'


def test_unknown_evidence_excludes_briefs_and_needs_ten_usable():
    base = {'candidates': 10, 'diversity': 2, 'exit_bounds': 2, 'copied_exit_share': .5, 'cost_usd': 1}
    ok = {'candidates': 10, 'diversity': 2, 'exit_bounds': 1, 'copied_exit_share': .4, 'cost_usd': 1}
    unknown = {**ok, 'copied_exit_share': 'unknown'}
    assert ab.compare_pair('exp1', base, unknown) == 'inconclusive'
    assert ab.decide('exp1', _pairs(10, base, ok) + _pairs(2, base, unknown), ('v1', 'v2')) == 'inconclusive'
    assert ab.decide('exp1', _pairs(9, base, ok) + _pairs(3, base, unknown), ('v1', 'v2')) == 'inconclusive'


def test_cribado_gate_and_yaml_diversity():
    text = 'name: test\nrequired_conditions: []\n'
    rows = [{'outcome': 'fail_backtest', 'rejection_layer': 'cribado_gate', 'yaml_content': text, 'hypothesis_card': {'fingerprint': 'planner1'}, 'cost_usd': 0},
            {'outcome': 'fail_backtest', 'rejection_layer': 'cribado_gate', 'yaml_content': text, 'hypothesis_card': {'fingerprint': 'planner2'}, 'cost_usd': 0}]
    metrics = ab.compute_metrics(rows)
    assert metrics['cribado_reached'] == 0 and metrics['cribado_pct'] == 0
    assert metrics['diversity'] == 1


def test_empty_iterations_cost_unknown():
    assert ab.compute_metrics([])['cost_usd'] == 'unknown'


def test_missing_session_refuses_resume(tmp_path):
    (tmp_path / 'results.jsonl').write_text('', encoding='utf-8')
    with pytest.raises(RuntimeError, match='session'):
        ab.execute([], FakeAPI(), tmp_path)


def test_http_500_reconciles_committed_run(tmp_path):
    corpus, _ = ab.load_corpus()
    class Committed(FakeAPI):
        def request(self, method, path, body=None):
            if method == 'POST' and not path.split('?')[0].endswith('/preflight'):
                self.launches += 1
                self.runs = [{'run_id': 'llm_acaffc755c6a', 'created_at': '9999-01-01T00:00:00+00:00', 'config_json': json.dumps({'label': body['run_config']['label']})},
                             {'run_id': 'old', 'created_at': '2000-01-01T00:00:00+00:00'}]
                raise HTTPError(path, 500, 'boom', None, None)
            if '/api/generator/runs?' in path:
                return self.runs
            return super().request(method, path, body)
    api = Committed()
    records = ab.execute(ab.make_plan('exp1', corpus)[:1], api, tmp_path, poll_seconds=0)
    assert len(records) == 1 and api.launches == 1
    events = [json.loads(x) for x in (tmp_path / 'results.jsonl').read_text().splitlines()]
    assert events[0]['launching_at'] and events[1]['reconciled'] is True


def test_reservation_margin(tmp_path):
    corpus, _ = ab.load_corpus()
    api = FakeAPI()
    assert not ab.execute(ab.make_plan('exp1', corpus)[:1], api, tmp_path, max_total_usd=.15, run_budget=.15, poll_seconds=0)
    assert api.launches == 0


class FakeAPI:
    def __init__(self, state='VALIDATED', interrupt=False, missing=False, ready=True):
        self.state, self.interrupt, self.missing, self.ready = state, interrupt, missing, ready
        self.launches = 0
        self.polls = 0
    def request(self, method, path, body=None):
        if path.split('?')[0].endswith('/preflight'):
            return {'ready': self.ready, 'cache': {'ready': self.ready}, 'provider': {'configured': self.ready, 'model_available': self.ready}}
        if method == 'POST':
            self.launches += 1
            self.bodies = getattr(self, 'bodies', []) + [body]
            if getattr(self, 'post_error', None): raise HTTPError(path, self.post_error, 'boom', None, None)
            if getattr(self, 'post_drop', False): raise ConnectionError('response lost')
            return {'run_id': 'llm_acaffc755c6a'}
        if '/api/generator/runs?' in path:
            return getattr(self, 'runs', []) + [{'run_id': 'old', 'created_at': '2000-01-01T00:00:00+00:00'}]
        if getattr(self, 'runs', None) and path.startswith('/api/generator/runs/'):
            match = [r for r in self.runs if path.endswith(r['run_id'])]
            if match and 'config_json' in match[0] and not path.endswith('/iterations'): return match[0]
        if path.endswith('/status'):
            self.polls += 1
            if self.interrupt: raise ConnectionError('interrupted')
            if self.missing: raise HTTPError(path, 404, 'missing', None, None)
            return fixture('status_classic.json')
        if '/milestones/' in path:
            return {'run_id': 'llm_acaffc755c6a', 'state': self.state, 'shortlist': [], 'attempts': [], 'candidate': None, 'downstream_calls': 0}
        if path.endswith('/iterations'): return fixture('iterations_classic.json')
        return fixture('run_classic.json')


def test_resume_launched_and_budget(tmp_path):
    corpus, _ = ab.load_corpus()
    plan = ab.make_plan('exp1', corpus)[:2]
    client = FakeAPI(interrupt=True)
    with pytest.raises(ConnectionError): ab.execute(plan, client, tmp_path, max_total_usd=.15, poll_seconds=0, reserve_margin_usd=0)
    events = [json.loads(x) for x in (tmp_path / 'results.jsonl').read_text().splitlines()]
    assert events[-1]['event'] == 'launched' and events[-1]['run_id'] == 'llm_acaffc755c6a' and events[-1]['launched_at']
    client.interrupt = False
    records = ab.execute(plan, client, tmp_path, max_total_usd=.15, poll_seconds=0, reserve_margin_usd=0)
    assert client.launches == 1 and len(records) == 1
    assert records[0]['metrics']['cost_usd'] == pytest.approx(.0130653)
    ab.execute(plan, client, tmp_path, max_total_usd=.15, poll_seconds=0, reserve_margin_usd=0)
    assert client.launches == 1


def test_vanished_launched_run_is_lost_not_retried(tmp_path):
    corpus, _ = ab.load_corpus()
    plan = ab.make_plan('exp1', corpus)[:1]
    api = FakeAPI(interrupt=True)
    with pytest.raises(ConnectionError): ab.execute(plan, api, tmp_path, poll_seconds=0)
    api.interrupt, api.missing = False, True
    ab.execute(plan, api, tmp_path, poll_seconds=0)
    assert json.loads((tmp_path / 'results.jsonl').read_text().splitlines()[-1])['event'] == 'lost'
    api.missing = False
    ab.execute(plan, api, tmp_path, poll_seconds=0)
    ab.execute(plan, api, tmp_path, poll_seconds=0, retry_failed=True)
    assert api.launches == 1  # a created run is never relaunched


@pytest.mark.parametrize('state', ['VALIDATED', 'COMPLETED_NO_VALIDATED_CANDIDATE', 'FAILED'])
def test_milestone_terminal_states(tmp_path, state):
    corpus, _ = ab.load_corpus()
    plan = ab.make_plan('exp2', corpus)[:1]
    api = FakeAPI(state=state)
    records = ab.execute(plan, api, tmp_path, poll_seconds=0)
    assert len(records) == 1 and api.polls == 2  # one poll + the final status read after the terminal state
    assert records[0]['milestone_state'] == state


@pytest.mark.parametrize(('arm', 'suffix'), [('classic_v3', '?lane=classic'), ('milestone', '')])
def test_cli_preflight_selects_lane(monkeypatch, tmp_path, capsys, arm, suffix):
    import sys
    class LaneAPI(FakeAPI):
        def request(self, method, path, body=None):
            if '/preflight' in path:
                self.preflight = (method, path, body)
                return {'ready': False, 'cache': {'ready': False}, 'provider': {'configured': True, 'model_available': True}}
            return super().request(method, path, body)
    api = LaneAPI()
    monkeypatch.setattr(ab, 'Client', lambda _: api)
    monkeypatch.setattr(sys, 'argv', ['generator_ab', '--experiment', 'exp2', '--out', str(tmp_path / 'out'), '--only', f'S05:{arm}'])
    ab.main()
    out = capsys.readouterr()
    assert out.out == 'Verdict: inconclusive\n'
    assert 'preflight not ready' in out.err
    assert api.preflight[0:2] == ('POST', '/api/generator/llm/preflight' + suffix)
    assert api.preflight[2]['strategy_brief']
    assert api.launches == 0
    assert not (tmp_path / 'out' / 'results.jsonl').exists()


def test_preflight_stops(tmp_path):
    corpus, _ = ab.load_corpus()
    api = FakeAPI(ready=False)
    assert not ab.execute(ab.make_plan('exp1', corpus)[:1], api, tmp_path, poll_seconds=0)
    assert api.launches == 0


def test_launch_http_error_is_launch_failed_and_label_is_unique(tmp_path):
    corpus, digest = ab.load_corpus()
    plan = ab.make_plan('exp1', corpus)[:1]
    api = FakeAPI(); api.post_error = 409
    assert not ab.execute(plan, api, tmp_path, poll_seconds=0)
    last = json.loads((tmp_path / 'results.jsonl').read_text().splitlines()[-1])
    assert last['event'] == 'launch_failed' and last['reason'] == 'http_409'
    nonce = json.loads((tmp_path / 'session.json').read_text())['nonce']
    assert api.bodies[0]['run_config']['label'] == f"ab:{nonce[:8]}:{digest[:8]}:exp1:{plan[0]['brief_id']}:{plan[0]['arm']}:{plan[0]['rep']}"


def test_ambiguous_launch_is_reconciled_by_label(tmp_path):
    corpus, digest = ab.load_corpus()
    plan = ab.make_plan('exp1', corpus)[:1]
    api = FakeAPI(); api.post_drop = True
    old_request = api.request
    def interrupted(method, path, body=None):
        if '/api/generator/runs?' in path: raise ConnectionError()
        return old_request(method, path, body)
    api.request = interrupted
    with pytest.raises(RuntimeError): ab.execute(plan, api, tmp_path, poll_seconds=0)
    api.request = old_request
    api.post_drop = False
    label = api.bodies[0]['run_config']['label']
    api.runs = [{'run_id': 'llm_acaffc755c6a', 'created_at': '9999-01-01T00:00:00+00:00', 'config_json': json.dumps({'label': label})}]
    records = ab.execute(plan, api, tmp_path, poll_seconds=0)
    assert api.launches == 1 and len(records) == 1 and records[0]['run_id'] == 'llm_acaffc755c6a'


def test_ambiguous_launch_not_created_is_never_auto_retried(tmp_path):
    corpus, _ = ab.load_corpus()
    plan = ab.make_plan('exp1', corpus)[:1]
    api = FakeAPI(); api.post_drop = True
    assert not ab.execute(plan, api, tmp_path, poll_seconds=0)
    assert json.loads((tmp_path / 'results.jsonl').read_text().splitlines()[-1])['reason'] == 'transport'
    api.post_drop = False
    ab.execute(plan, api, tmp_path, poll_seconds=0, retry_failed=True)
    assert api.launches == 1  # could have committed late: manual review only


def _launching_plan(tmp_path):
    corpus, _ = ab.load_corpus()
    return ab.make_plan('exp1', corpus)[:1]


def test_empty_iterations_stop_further_launches(tmp_path):
    corpus, _ = ab.load_corpus()
    class Empty(FakeAPI):
        def request(self, method, path, body=None):
            if path.endswith('/iterations'): return []
            return super().request(method, path, body)
    api = Empty()
    records = ab.execute(ab.make_plan('exp1', corpus)[:2], api, tmp_path, max_total_usd=10, run_budget=.15, poll_seconds=0)
    assert api.launches == 1 and records[0]['metrics']['cost_usd'] == 'unknown'


def test_invalid_iteration_cost_stops_further_launches(tmp_path):
    corpus, _ = ab.load_corpus()
    class BadCost(FakeAPI):
        def request(self, method, path, body=None):
            if path.endswith('/iterations'):
                rows = fixture('iterations_classic.json'); rows[0]['cost_usd'] = None; return rows
            return super().request(method, path, body)
    api = BadCost()
    ab.execute(ab.make_plan('exp1', corpus)[:2], api, tmp_path, max_total_usd=10, run_budget=.15, poll_seconds=0)
    assert api.launches == 1


def test_copied_exit_denominator_excludes_pre_cribado_rows():
    rows = fixture('iterations_classic.json')
    gate = {'outcome': 'fail_backtest', 'rejection_layer': 'cribado_gate', 'cost_usd': 0,
            'yaml_content': 'name: x\nexit_config:\n  stop_loss: {type: pct_from_entry, value: 1.0}\n  tp1_rr: 3\n'}
    assert ab.compute_metrics(rows + [gate])['copied_exit_share'] == ab.compute_metrics(rows)['copied_exit_share']


class _ListAPI(FakeAPI):
    def __init__(self, runs, **kw):
        super().__init__(**kw); self.listing = runs
    def request(self, method, path, body=None):
        if '/api/generator/runs?' in path: return self.listing
        if path.startswith('/api/generator/runs/') and not path.endswith(('/iterations', '/status')):
            match = [r for r in self.listing if path.endswith(r['run_id'])]
            if match: return match[0]
        return super().request(method, path, body)


def test_reconcile_short_complete_history_means_not_created():
    api = _ListAPI([{'run_id': 'r1', 'created_at': '9999-01-01T00:00:00+00:00', 'config_json': json.dumps({'label': 'other'})}])
    assert ab._find_run_by_label(api, 'mine', '2026-11-22T00:00:00+00:00') is None


def test_reconcile_full_page_without_older_run_requires_manual():
    runs = [{'run_id': f'r{i}', 'created_at': '9999-01-01T00:00:00+00:00', 'config_json': '{}'} for i in range(200)]
    with pytest.raises(RuntimeError, match='manual'):
        ab._find_run_by_label(_ListAPI(runs), 'mine', '2026-11-22T00:00:00+00:00')


def test_reconcile_multiple_matches_requires_manual():
    runs = [{'run_id': f'r{i}', 'created_at': '9999-01-01T00:00:00+00:00', 'config_json': json.dumps({'label': 'mine'})} for i in range(2)]
    with pytest.raises(RuntimeError, match='manual'):
        ab._find_run_by_label(_ListAPI(runs), 'mine', '2026-11-22T00:00:00+00:00')


def test_reconcile_stops_at_runs_older_than_launch():
    runs = [{'run_id': 'new', 'created_at': '2026-11-22T00:01:00+00:00', 'config_json': json.dumps({'label': 'other'})},
            {'run_id': 'old_match', 'created_at': '2026-11-21T00:00:00+00:00', 'config_json': json.dumps({'label': 'mine'})}]
    assert ab._find_run_by_label(_ListAPI(runs), 'mine', '2026-11-22T00:00:00+00:00') is None


def test_diversity_agrees_for_raw_and_normalized_yaml():
    from backend.generator.llm_designer.response_parser import ResponseParser
    raw = "---\nname: test\ndirection: LONG\nprimary_timeframe: 5m\n---\nnote: extra\n"
    parsed = ResponseParser()._finalize_yaml(raw, "", "")
    assert parsed.success
    row = {"outcome": "duplicate", "cost_usd": .01}
    for text in (parsed.yaml_raw, parsed.yaml_content):
        assert ab.compute_metrics([{**row, "yaml_content": text}])["diversity"] == 1


def test_reconciliation_uses_supported_history_query(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.api import generator_routes as routes

    class Storage:
        async def get_runs(self, limit):
            return [{"run_id": "paid", "created_at": "2026-11-22T00:00:01+00:00"}]

    monkeypatch.setattr(routes, "_get_storage", Storage)
    app = FastAPI()
    app.include_router(routes.router)

    class API:
        def request(self, method, path, body=None):
            if path == "/api/generator/runs/paid":
                return {"config_json": {"label": "mine"}}
            response = TestClient(app).request(method, path)
            response.raise_for_status()
            return response.json()

    assert ab._find_run_by_label(API(), "mine", "2026-11-22T00:00:00+00:00") == "paid"


def test_lost_run_is_never_relaunched_even_with_retry_flag(tmp_path):
    corpus, _ = ab.load_corpus()
    plan = ab.make_plan('exp1', corpus)[:2]
    api = FakeAPI(missing=True)
    ab.execute(plan, api, tmp_path, poll_seconds=0)
    assert json.loads((tmp_path / 'results.jsonl').read_text().splitlines()[-1])['event'] == 'lost'
    api.missing = False
    ab.execute(plan, api, tmp_path, poll_seconds=0, retry_failed=True)
    assert api.launches == 1


def test_s5_timeout_before_commit_does_not_repost(tmp_path):
    corpus, _ = ab.load_corpus()
    plan = ab.make_plan('exp1', corpus)[:1]
    api = FakeAPI()
    api.post_drop = True
    ab.execute(plan, api, tmp_path, poll_seconds=0)   # POST lost, nothing found yet -> launch_failed
    api.post_drop = False
    api.runs = [{'run_id': 'llm_acaffc755c6a', 'created_at': '9999-01-01T00:00:00+00:00',
                 'config_json': json.dumps({'label': api.bodies[0]['run_config']['label']})}]
    ab.execute(plan, api, tmp_path, poll_seconds=0, retry_failed=True)
    assert api.launches == 1


def test_s5_legacy_not_found_record_is_never_retried(tmp_path):
    corpus, digest = ab.load_corpus()
    plan = ab.make_plan('exp1', corpus)[:1]
    (tmp_path / 'session.json').write_text(json.dumps({'nonce': 'a' * 32}))
    key = {k: plan[0][k] for k in ('experiment', 'brief_id', 'arm', 'rep')}
    (tmp_path / 'results.jsonl').write_text(json.dumps({**key, 'event': 'launch_failed', 'run_id': 'llm_old',
                                                         'reason': 'not_found', 'manifest_sha256': digest}) + '\n')
    api = FakeAPI()
    ab.execute(plan, api, tmp_path, poll_seconds=0, retry_failed=True)
    assert api.launches == 0


def test_s5_other_experiment_cannot_launch_during_milestone_replay(tmp_path, monkeypatch):
    corpus, _ = ab.load_corpus()
    api = FakeAPI(state='VALIDATING')
    def interrupt(_seconds): raise KeyboardInterrupt
    monkeypatch.setattr(ab.time, 'sleep', interrupt)
    with pytest.raises(KeyboardInterrupt):
        ab.execute(ab.make_plan('exp2', corpus)[:1], api, tmp_path, poll_seconds=0)
    ab.execute(ab.make_plan('exp1', corpus)[:1], api, tmp_path, poll_seconds=0)
    assert api.launches == 1



def test_definitive_4xx_rejection_can_be_retried_explicitly(tmp_path):
    corpus, _ = ab.load_corpus()
    plan = ab.make_plan('exp1', corpus)[:1]
    api = FakeAPI(); api.post_error = 422
    ab.execute(plan, api, tmp_path, poll_seconds=0)
    api.post_error = None
    ab.execute(plan, api, tmp_path, poll_seconds=0)
    assert api.launches == 1
    ab.execute(plan, api, tmp_path, poll_seconds=0, retry_failed=True)
    assert api.launches == 2


def test_5xx_rejection_is_not_auto_retried(tmp_path):
    corpus, _ = ab.load_corpus()
    plan = ab.make_plan('exp1', corpus)[:1]
    api = FakeAPI(); api.post_error = 503
    ab.execute(plan, api, tmp_path, poll_seconds=0)
    api.post_error = None
    ab.execute(plan, api, tmp_path, poll_seconds=0, retry_failed=True)
    assert api.launches == 1


def test_unresolved_launch_of_other_key_blocks_other_experiment(tmp_path):
    corpus, _ = ab.load_corpus()
    api = FakeAPI(); api.post_drop = True
    ab.execute(ab.make_plan('exp2', corpus)[:1], api, tmp_path, poll_seconds=0)   # ambiguous -> launch_failed transport/not_created
    api.post_drop = False
    ab.execute(ab.make_plan('exp1', corpus)[:1], api, tmp_path, poll_seconds=0)
    assert api.launches == 1


def test_lock_prevents_concurrent_invocations(tmp_path):
    corpus, _ = ab.load_corpus()
    (tmp_path / '.lock').write_text('')
    api = FakeAPI()
    with pytest.raises(RuntimeError, match='lock'):
        ab.execute(ab.make_plan('exp1', corpus)[:1], api, tmp_path, poll_seconds=0)
    assert api.launches == 0
    (tmp_path / '.lock').unlink()
    ab.execute(ab.make_plan('exp1', corpus)[:1], api, tmp_path, poll_seconds=0)
    assert not (tmp_path / '.lock').exists() and api.launches == 1


@pytest.mark.parametrize("event", ["launching", "launch_failed"])
def test_s5_ambiguous_journal_record_never_reposts(tmp_path, event):
    corpus, digest = ab.load_corpus()
    plan = ab.make_plan("exp1", corpus)[:1]
    identity = {k: plan[0][k] for k in ("experiment", "brief_id", "arm", "rep")}
    record = {**identity, "event": event, "manifest_sha256": digest}
    if event == "launching":
        record["launching_at"] = "2026-11-22T00:00:00+00:00"
    else:
        record["reason"] = "http_409"  # legacy: no timestamp or run ID
    (tmp_path / "session.json").write_text(json.dumps({"nonce": "a" * 32}))
    (tmp_path / "results.jsonl").write_text(json.dumps(record) + "\n")
    api = FakeAPI()
    ab.execute(plan, api, tmp_path, retry_failed=True, poll_seconds=0)
    ab.execute(plan, api, tmp_path, retry_failed=True, poll_seconds=0)
    assert api.launches == 0


def test_s5_launch_intent_is_fsynced_before_post(tmp_path, monkeypatch):
    journal = tmp_path / "results.jsonl"
    synced = []
    real_fsync = ab.os.fsync

    def track_fsync(fd):
        real_fsync(fd)
        if journal.exists():
            synced.append(json.loads(journal.read_text().splitlines()[-1])["event"])

    class API(FakeAPI):
        def request(self, method, path, body=None):
            if method == "POST" and path.endswith("/llm/runs"):
                assert synced and synced[-1] == "launching"
            return super().request(method, path, body)

    monkeypatch.setattr(ab.os, "fsync", track_fsync)
    corpus, _ = ab.load_corpus()
    api = API()
    ab.execute(ab.make_plan("exp1", corpus)[:1], api, tmp_path, poll_seconds=0)
    assert api.launches == 1


def test_recovered_provider_error_does_not_halt_experiment(tmp_path):
    class Recovered(FakeAPI):
        def request(self, method, path, body=None):
            if path.endswith('/status'):
                return {'status': 'completed', 'stop_reason': 'target_reached'}
            if path.endswith('/iterations'):
                rows = fixture('iterations_classic.json')
                return [{**rows[0], 'outcome': 'fail_provider'}] + rows
            return super().request(method, path, body)
    corpus, _ = ab.load_corpus()
    api = Recovered()
    records = ab.execute(ab.make_plan('exp1', corpus)[:2], api, tmp_path, max_total_usd=10, poll_seconds=0)
    assert api.launches == 2
    assert not any(record.get('provider_failure') for record in records)


@pytest.mark.parametrize('experiment', ['exp1', 'exp3'])
def test_pass_target_cannot_shorten_eight_iteration_comparison(experiment):
    corpus, _ = ab.load_corpus()
    for item in ab.make_plan(experiment, corpus):
        body = ab.run_body(item, ab.arm_budget(item['arm']) if experiment == 'exp3' else .15)
        assert body['run_config']['max_iterations'] == 8
        assert body['designer']['target_passed'] >= 8


def test_exp2_keeps_equal_pass_target_for_both_lanes():
    corpus, _ = ab.load_corpus()
    targets = {ab.run_body(i, .15)['designer']['target_passed'] for i in ab.make_plan('exp2', corpus)}
    assert targets == {3}


def test_milestone_terminal_poll_cannot_miss_provider_stop(tmp_path):
    class FinishingMilestone(FakeAPI):
        terminal = False
        def request(self, method, path, body=None):
            if path.endswith("/status"):
                if not self.terminal:
                    return {"status": "in_progress", "stop_reason": None}
                return {"status": "completed", "stop_reason": "provider_unavailable"}
            if "/milestones/" in path and method == "GET":
                self.terminal = True
                return {"state": "COMPLETED_NO_VALIDATED_CANDIDATE"}
            return super().request(method, path, body)
    corpus, _ = ab.load_corpus()
    api = FinishingMilestone()
    plan = ab.make_plan("exp2", corpus)[:2]
    result = ab.execute(plan, api, tmp_path, max_total_usd=10, poll_seconds=0)
    assert api.launches == 1
    assert result[0]["provider_failure"] is True
    ab.execute(plan, api, tmp_path, max_total_usd=10, poll_seconds=0)
    assert api.launches == 1


def test_exp3b_plan_budgets_and_bodies():
    corpus, _ = ab.load_corpus()
    plan = ab.make_plan('exp3b', corpus)
    arms = ['openai_sol62', 'openai_terra', 'zen_glm53', 'zen_glm53_flash']
    assert len(plan) == 48
    assert [p['arm'] for p in plan[:4]] == arms
    assert [p['arm'] for p in plan[4:8]] == arms[1:] + arms[:1]
    # GLM 5.3 reasons past 8192 output tokens (live smoke 2026-11-23): those arms get 32768.
    expected = {'openai_sol62': ('openai', 'gpt-6.2-sol', 2.28, 8192), 'openai_terra': ('openai', 'gpt-6.1-terra', 1.14, 8192), 'zen_glm53': ('opencode_zen', 'glm-5.3', 3.34, 32768), 'zen_glm53_flash': ('opencode_zen', 'glm-5.3-flash', .38, 32768)}
    for item in plan[:4]:
        provider, model, budget, max_tokens = expected[item['arm']]
        assert ab.arm_budget(item['arm']) == budget
        body = ab.run_body(item, budget)
        assert (body['designer']['provider'], body['designer']['model'], body['designer']['provider_fallback']) == (provider, model, 'none')
        assert body['designer']['target_passed'] == 8
        assert body['designer']['max_tokens'] == max_tokens
    # exp3 itself is unchanged by the extra arms
    assert [p['arm'] for p in ab.make_plan('exp3', corpus)[:5]] == ['zen_deepseek', 'openai_sol', 'claude_sonnet', 'claude_haiku', 'claude_opus']
    assert {ab.run_body(p, 1.0)['designer']['max_tokens'] for p in ab.make_plan('exp3', corpus)} == {8192}
    assert {ab.run_body(p, .15)['designer']['max_tokens'] for p in ab.make_plan('exp1', corpus)} == {8192}


def test_exp3b_descriptive_summary_uses_its_own_arms():
    corpus, _ = ab.load_corpus(); plan = ab.make_plan('exp3b', corpus)
    metrics = ab.compute_metrics(fixture('iterations_classic.json'))
    records = [{**{k: item[k] for k in ('experiment', 'brief_id', 'arm', 'rep')}, 'metrics': metrics} for item in plan]
    result = ab.summary(plan, records)
    assert result['experiment'] == 'exp3b' and result['verdict'] == 'descriptive'
    assert sorted(result['arms']) == sorted(['openai_sol62', 'openai_terra', 'zen_glm53', 'zen_glm53_flash'])
    assert result['arms']['zen_glm53']['sums']['candidates'] == 12


def test_resume_finishes_pending_run_then_keeps_launching(tmp_path):
    # Live exp3b 2026-11-24: after the Lab restart, the resumed harness closed the pending run and
    # then stopped silently because its in-memory journal still saw that run as 'launched'.
    corpus, _ = ab.load_corpus()
    plan = ab.make_plan('exp1', corpus)[:2]
    client = FakeAPI(interrupt=True)
    with pytest.raises(ConnectionError): ab.execute(plan, client, tmp_path, max_total_usd=1, poll_seconds=0, reserve_margin_usd=0)
    client.interrupt = False
    records = ab.execute(plan, client, tmp_path, max_total_usd=1, poll_seconds=0, reserve_margin_usd=0)
    assert client.launches == 2 and len(records) == 2


def test_preflight_and_cap_stops_say_why(tmp_path, capsys):
    corpus, _ = ab.load_corpus()
    plan = ab.make_plan('exp1', corpus)[:1]
    ab.execute(plan, FakeAPI(ready=False), tmp_path / 'a', poll_seconds=0)
    assert 'preflight not ready' in capsys.readouterr().err
    ab.execute(plan, FakeAPI(), tmp_path / 'b', max_total_usd=.01, poll_seconds=0)
    assert 'spending cap' in capsys.readouterr().err


def _timeout_rows():
    rows = fixture('iterations_classic.json')
    rows[0] = {**rows[0], 'cost_usd': None, 'outcome': 'fail_provider'}
    return rows


class TimeoutOnce(FakeAPI):
    """First run has one costless provider-error row (a timeout); later runs are normal."""
    def request(self, method, path, body=None):
        if path.endswith('/iterations') and self.launches == 1: return _timeout_rows()
        return super().request(method, path, body)


def test_unknown_cost_run_is_charged_twice_its_reservation_and_does_not_block(tmp_path, capsys):
    # Live exp3b 2026-11-24: a GLM run hit a provider timeout, so one iteration has no cost and the
    # run's cost_usd is 'unknown'. Charge known cost + 3 maximum calls (25% margin) and keep going.
    corpus, _ = ab.load_corpus()
    plan = ab.make_plan('exp3b', corpus)[:2]
    client = TimeoutOnce()
    records = ab.execute(plan, client, tmp_path, max_total_usd=10, poll_seconds=0, reserve_margin_usd=0)
    assert client.launches == 2 and len(records) == 2
    first = [json.loads(x) for x in (tmp_path / 'results.jsonl').read_text().splitlines() if '"done"' in x][0]
    assert first['metrics']['cost_usd'] == 'unknown'
    known = 0.005958300000000001
    expected = round(known + 3 * ab._max_call_cost(plan[0]['arm']) * 1.25, 4)
    assert first['charged_cost_usd'] == pytest.approx(expected)
    assert expected > ab.arm_budget(plan[0]['arm']) / 4  # several retried max calls, not a token amount
    assert 'charging' in capsys.readouterr().err
    # Resume accepts the charged record instead of refusing.
    ab.execute(plan, client, tmp_path, max_total_usd=10, poll_seconds=0, reserve_margin_usd=0)
    assert client.launches == 2


def test_unknown_cost_charge_counts_against_the_cap(tmp_path, capsys):
    corpus, _ = ab.load_corpus()
    plan = ab.make_plan('exp3b', corpus)[:2]
    class AllTimeouts(FakeAPI):
        def request(self, method, path, body=None):
            if path.endswith('/iterations'):
                return [{**row, 'cost_usd': None, 'outcome': 'fail_provider'} for row in fixture('iterations_classic.json')]
            return super().request(method, path, body)
    client = AllTimeouts()
    # Arm 1 (reservation 2.28) fits a 2.28 cap; its charge of 2 retried max calls (~1.57) leaves
    # no room for arm 2 (1.14).
    ab.execute(plan, client, tmp_path, max_total_usd=2.28, poll_seconds=0, reserve_margin_usd=0)
    assert client.launches == 1
    assert 'spending cap' in capsys.readouterr().err


def test_legacy_unknown_cost_record_is_reconciled_from_its_rows(tmp_path):
    corpus, _ = ab.load_corpus()
    plan = ab.make_plan('exp3b', corpus)[:2]
    class AlwaysTimeoutRows(FakeAPI):
        def request(self, method, path, body=None):
            if path.endswith('/iterations'): return _timeout_rows()
            return super().request(method, path, body)
    client = AlwaysTimeoutRows()
    item = plan[0]
    (tmp_path / 'session.json').write_text(json.dumps({'nonce': 'n'}))
    _, digest = ab.load_corpus()
    legacy = {**{k: item[k] for k in ('experiment', 'brief_id', 'arm', 'rep')}, 'event': 'done', 'run_id': 'llm_acaffc755c6a', 'status': 'completed', 'manifest_sha256': digest, 'metrics': {'cost_usd': 'unknown'}}
    (tmp_path / 'results.jsonl').write_text(json.dumps(legacy) + chr(10))
    ab.execute(plan, client, tmp_path, max_total_usd=10, poll_seconds=0, reserve_margin_usd=0)
    assert client.launches == 1
    events = [json.loads(x) for x in (tmp_path / 'results.jsonl').read_text().splitlines()]
    expected = round(0.005958300000000001 + 3 * ab._max_call_cost(item['arm']) * 1.25, 4)
    assert events[1]['reconciled_charge'] is True and events[1]['charged_cost_usd'] == pytest.approx(expected)


def test_timeout_charge_over_the_cap_is_reported(tmp_path, capsys):
    # The cap is a launch check: a run can finish above it. That must be visible, never silent.
    corpus, _ = ab.load_corpus()
    class AllTimeouts(FakeAPI):
        def request(self, method, path, body=None):
            if path.endswith('/iterations'):
                return [{**row, 'cost_usd': None, 'outcome': 'fail_provider'} for row in fixture('iterations_classic.json')]
            return super().request(method, path, body)
    records = ab.execute(ab.make_plan('exp1', corpus)[:2], AllTimeouts(), tmp_path, max_total_usd=.20, run_budget=.10, reserve_margin_usd=.10, poll_seconds=0)
    assert len(records) == 1 and records[0]['charged_cost_usd'] > .20
    assert 'exceeds the cap' in capsys.readouterr().err


@pytest.mark.parametrize('cost', [float('nan'), -.01, True, 'x'])
def test_invalid_provider_cost_is_not_a_timeout_charge(tmp_path, cost):
    class InvalidCost(FakeAPI):
        def request(self, method, path, body=None):
            if path.endswith('/iterations'):
                return [{'outcome': 'fail_provider', 'cost_usd': cost}]
            return super().request(method, path, body)
    corpus, _ = ab.load_corpus()
    api = InvalidCost()
    records = ab.execute(ab.make_plan('exp1', corpus)[:2], api, tmp_path, max_total_usd=10, poll_seconds=0)
    assert api.launches == 1
    assert 'charged_cost_usd' not in records[0]


@pytest.mark.parametrize('cost', [float('nan'), -1.0])
def test_invalid_historical_cost_refuses_resume(tmp_path, cost):
    corpus, _ = ab.load_corpus()
    plan = ab.make_plan('exp1', corpus)[:2]
    item = plan[0]
    _, digest = ab.load_corpus()
    (tmp_path / 'session.json').write_text(json.dumps({'nonce': 'n'}))
    bad = {**{k: item[k] for k in ('experiment', 'brief_id', 'arm', 'rep')}, 'event': 'done', 'run_id': 'r', 'status': 'completed', 'manifest_sha256': digest, 'metrics': {'cost_usd': cost}}
    (tmp_path / 'results.jsonl').write_text(json.dumps(bad) + chr(10))
    api = FakeAPI()
    with pytest.raises(RuntimeError, match='Unknown historical cost'):
        ab.execute(plan, api, tmp_path, max_total_usd=10, poll_seconds=0)
    assert api.launches == 0


def test_terminal_provider_stop_also_warns_on_cap_overage(tmp_path, capsys):
    class ProviderStop(FakeAPI):
        def request(self, method, path, body=None):
            if path.endswith('/status'):
                return {'status': 'completed', 'stop_reason': 'provider_unavailable'}
            if path.endswith('/iterations'):
                return [{'outcome': 'fail_provider', 'cost_usd': .25}]
            return super().request(method, path, body)
    corpus, _ = ab.load_corpus()
    api = ProviderStop()
    ab.execute(ab.make_plan('exp1', corpus)[:2], api, tmp_path, max_total_usd=.20, run_budget=.10, reserve_margin_usd=.10, poll_seconds=0)
    assert api.launches == 1
    assert 'accounted spend 0.2500 exceeds the cap 0.20' in capsys.readouterr().err


def _write_timeout_charge_journal(out, item, digest, charge):
    (out / 'session.json').write_text('{"nonce":"test"}', encoding='utf-8')
    journal = out / 'results.jsonl'
    row = {k: item[k] for k in ('experiment', 'brief_id', 'arm', 'rep')}
    row.update(event='done', run_id='historic', manifest_sha256=digest, metrics={'cost_usd': 'unknown'}, charged_cost_usd=charge)
    journal.write_text(json.dumps(row) + chr(10), encoding='utf-8')
    return journal


@pytest.mark.parametrize('charge', [-.01, float('nan')])
def test_invalid_historical_timeout_charge_refuses_resume(tmp_path, charge):
    class Reconcilable(FakeAPI):
        def request(self, method, path, body=None):
            if path.endswith('/historic/iterations'):
                return [{'outcome': 'fail_provider', 'cost_usd': None}]
            return super().request(method, path, body)
    corpus, digest = ab.load_corpus()
    plan = ab.make_plan('exp3b', corpus)[:2]
    journal = _write_timeout_charge_journal(tmp_path, plan[0], digest, charge)
    before = journal.read_bytes()
    api = Reconcilable()
    with pytest.raises(RuntimeError, match='Unknown historical cost'):
        ab.execute(plan, api, tmp_path, max_total_usd=17, poll_seconds=0)
    assert api.launches == 0
    assert journal.read_bytes() == before


def test_resume_reprices_older_smaller_charge_before_launch(tmp_path):
    class HistoricalRows(FakeAPI):
        def request(self, method, path, body=None):
            if path.endswith('/historic/iterations'):
                return [{'outcome': 'fail_provider', 'cost_usd': None}] * 6 + [{'outcome': 'pass', 'cost_usd': .10}] * 2
            return super().request(method, path, body)
    corpus, digest = ab.load_corpus()
    plan = ab.make_plan('exp3b', corpus)[:2]
    _write_timeout_charge_journal(tmp_path, plan[0], digest, 4.56)
    api = HistoricalRows()
    records = ab.execute(plan, api, tmp_path, max_total_usd=5.80, reserve_margin_usd=0, poll_seconds=0)
    assert api.launches == 0
    assert records[0]['charged_cost_usd'] == pytest.approx(4.9232)


def test_sibling_journal_reprices_older_smaller_charge_before_launch(tmp_path):
    class HistoricalRows(FakeAPI):
        def request(self, method, path, body=None):
            if path.endswith('/historic/iterations'):
                return [{'outcome': 'fail_provider', 'cost_usd': None}] * 6 + [{'outcome': 'pass', 'cost_usd': .10}] * 2
            return super().request(method, path, body)
    corpus, digest = ab.load_corpus()
    plan = ab.make_plan('exp3b', corpus)[:2]
    sibling = tmp_path / 'original'
    sibling.mkdir()
    _write_timeout_charge_journal(sibling, plan[0], digest, 4.56)
    before = (sibling / 'results.jsonl').read_bytes()
    api = HistoricalRows()
    ab.execute(plan[1:], api, tmp_path / 'retry', max_total_usd=5.80, reserve_margin_usd=0, poll_seconds=0, shared_budget=True)
    assert api.launches == 0
    assert (sibling / 'results.jsonl').read_bytes() == before


def test_resume_keeps_an_older_larger_charge(tmp_path):
    class HistoricalRows(FakeAPI):
        def request(self, method, path, body=None):
            if path.endswith('/historic/iterations'):
                return [{'outcome': 'fail_provider', 'cost_usd': None}, {'outcome': 'pass', 'cost_usd': .01}]
            return super().request(method, path, body)
    corpus, digest = ab.load_corpus()
    plan = ab.make_plan('exp3b', corpus)[:2]
    journal = _write_timeout_charge_journal(tmp_path, plan[0], digest, 3.0)
    before = journal.read_bytes()
    ab.execute(plan, HistoricalRows(), tmp_path, max_total_usd=3.5, reserve_margin_usd=0, poll_seconds=0)
    assert journal.read_bytes().startswith(before)
    assert '"reconciled_charge"' not in journal.read_text()


def test_semantic_repair_timeout_adds_estimate_to_known_cost(monkeypatch):
    monkeypatch.setattr(ab, '_max_call_cost', lambda _: 0.04)
    rows = [{'outcome': 'fail_validate', 'cost_usd': 0.02, 'unpriced_repair_timeouts': 1}]
    assert ab.compute_metrics(rows)['cost_usd'] == ab.UNKNOWN
    assert ab._timeout_charge(rows, 'milestone') == pytest.approx(0.17)
    assert ab._timeout_charge([{**rows[0], 'unpriced_repair_timeouts': True}], 'milestone') is None


def test_filter_plan_keeps_only_named_items():
    corpus, _ = ab.load_corpus()
    plan = ab.make_plan('exp2', corpus)
    assert ab.filter_plan(plan, []) == plan
    picked = ab.filter_plan(plan, ['S05:milestone'])
    assert [(p['brief_id'], p['arm']) for p in picked] == [('S05', 'milestone')]


@pytest.mark.parametrize(('selector', 'error'), [('S05:nope', 'matches no plan item'), ('S05:milestone:1', 'expected BRIEF:ARM'), ('S05', 'expected BRIEF:ARM'), ('S05:', 'expected BRIEF:ARM')])
def test_cli_rejects_each_invalid_selector_even_with_a_valid_one(monkeypatch, tmp_path, capsys, selector, error):
    out = tmp_path / 'out'
    monkeypatch.setattr('sys.argv', ['generator_ab', '--experiment', 'exp2', '--out', str(out), '--dry-plan', '--only', 'S05:milestone', '--only', selector])
    with pytest.raises(SystemExit) as exc:
        ab.main()
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ''
    assert f"--only {selector!r}: {error}" in captured.err
    assert not out.exists()


@pytest.mark.parametrize('event', ['done', 'launched'])
def test_sibling_journal_blocks_launch_over_shared_cap_or_unresolved(monkeypatch, tmp_path, capsys, event):
    corpus, digest = ab.load_corpus()
    plan = ab.filter_plan(ab.make_plan('exp2', corpus), ['S05:milestone'])
    peer = tmp_path / 'main'
    peer.mkdir()
    record = dict(experiment='exp2', brief_id='S01', arm='milestone', rep=1,
                  event=event, manifest_sha256=digest, run_id='old', metrics={'cost_usd': 0.90})
    journal = peer / 'results.jsonl'
    journal.write_text(json.dumps(record) + chr(10), encoding='utf-8')
    before = journal.read_bytes()

    class NoHTTP:
        def request(self, *args):
            pytest.fail(f'Unexpected HTTP: {args}')

    monkeypatch.setattr(ab, 'Client', lambda _: NoHTTP())
    out = tmp_path / 'retry'
    monkeypatch.setattr('sys.argv', ['generator_ab', '--experiment', 'exp2', '--out', str(out), '--only', 'S05:milestone', '--max-total-usd', '1'])
    ab.main()
    captured = capsys.readouterr()
    assert captured.out == 'Verdict: inconclusive' + chr(10)
    expected = 'spent 0.9000 + reservation 0.25 exceeds the spending cap 1.00.' if event == 'done' else 'unresolved run in sibling journal'
    assert expected in captured.err
    assert journal.read_bytes() == before
    assert not (out / 'results.jsonl').exists()


def test_unresolved_sibling_does_not_prevent_polling_existing_run(tmp_path):
    corpus, digest = ab.load_corpus()
    plan = ab.filter_plan(ab.make_plan('exp2', corpus), ['S05:classic_v3'])
    dirs = [tmp_path / 'main', tmp_path / 'retry']
    for out in dirs:
        out.mkdir()
        (out / 'session.json').write_text(json.dumps({'nonce': out.name}), encoding='utf-8')
        record = dict(experiment='exp2', brief_id='S05', arm='classic_v3', rep=1,
                      event='launched', manifest_sha256=digest, run_id=out.name)
        (out / 'results.jsonl').write_text(json.dumps(record) + chr(10), encoding='utf-8')
    api = FakeAPI()
    for out in dirs:
        done = ab.execute(plan, api, out, poll_seconds=0, shared_budget=True)
        assert [(r['event'], r['run_id']) for r in done] == [('done', out.name)]
    assert (api.polls, api.launches) == (2, 0)


def test_filtered_cli_keeps_full_summary(monkeypatch, tmp_path, capsys):
    for suffix in ('json', 'md'):
        (tmp_path / f'summary.{suffix}').write_bytes(b'full summary')
    monkeypatch.setattr(ab, 'execute', lambda *args, **kwargs: [])
    monkeypatch.setattr('sys.argv', ['generator_ab', '--experiment', 'exp2', '--out', str(tmp_path), '--only', 'S05:milestone'])
    ab.main()
    for suffix in ('json', 'md'):
        assert (tmp_path / f'summary.{suffix}').read_bytes() == b'full summary'
        assert (tmp_path / f'summary.only.{suffix}').stat().st_size > 0
    captured = capsys.readouterr()
    assert captured.out.startswith('Verdict: ')
    assert captured.err == ''
