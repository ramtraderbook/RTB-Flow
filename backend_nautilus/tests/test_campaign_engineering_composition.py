"""Synthetic composition of pinned WFO, true WFO, sensitivity, and Monte Carlo.

Not Binance proof and not a paper approval. Pre-mint, mint, and Cribado are
the bounded gap: no public call reaches CRIBADO_PASSED without those gates,
and this file does not stub or relabel them. The candidate is positioned at
CRIBADO_PASSED in a temporary SQLite file, then every later stage uses the
real driver, checkpoint, gates, and read API. Market-data identity and the
true-WFO child process are the only doubles, at that external boundary.

T4 usage::

    evidence = compose_engineering_candidate(tmp_path, monkeypatch)
    monkeypatch.setattr('backend_nautilus.api.campaign_routes._DB_PATH', evidence['db_path'])
    # GET /api/campaigns/{campaign_id}/candidates/{candidate_id}/report
    # GET the same prefix + /run-report and /transitions
    # For performance, pass valid_performance=True and set
    # campaign_actions._RESULTS_ROOT to tmp_path / 'results'. The default
    # retains malformed equity and the public performance endpoint returns 409.
    # Compare evidence['policy'], evidence['true_wfo'], evidence['monte_carlo'],
    # and evidence['history']. evidence['proof_class'] is
    # 'synthetic_engineering_fixture'. The write store is already closed.
"""
import asyncio
import hashlib
import json
from pathlib import Path
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend_nautilus.analysis.wfo.purged_folds import generate_folds
from backend_nautilus.api import campaign_routes as routes
from backend_nautilus.approval import true_wfo_checkpoint as checkpoint
from backend_nautilus.campaign import authoring
from backend_nautilus.campaign.authoring import StrategyBrief
from backend_nautilus.campaign.driver import CampaignDriver, StageInputs
from backend_nautilus.campaign.gates.analysis_gates import SensitivityThresholds
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.campaign.wfo_tf_policy import resolve_wfo_policy
from backend_nautilus.tests.test_campaign_driver import _FakeJobManager
from backend_nautilus.tests.test_campaign_true_wfo_checkpoint import WrapperRunner
from scripts import run_campaign_true_wfo as wrapper

PROOF = 'synthetic_engineering_fixture'
CAMPAIGN, CANDIDATE, STRATEGY = 'eng', 'fixture', 'engineering_fixture'
IS_FROM, IS_TO, OOS_FROM, OOS_TO = '2026-01-01', '2026-04-30', '2026-05-01', '2026-05-31'
YAML = b'name: engineering_fixture\ncooldown_seconds: 300\nmax_daily_trades: 10\n'
PARAMS = {
    'optimization': {'parameters': {'cooldown_seconds': {'step': 1, 'n_steps': 1}},
                     'max_points': 3, 'shortlist_k': 2},
    'true_wfo': {'holding_bound_days': 1, 'purge_days': 1, 'embargo_days': 1, 'budget_margin': 0.1},
    'monte_carlo': {'seed': 7, 'n_sims': 4, 'dropout': 0, 'cost_ranges': {
        'source': 'synthetic-engineering-fixture', 'maker_fee': [0, 0],
        'taker_fee': [0, 0], 'slippage': [0, 0]}},
}
EXECUTION = {'leverage': 5, 'fees_pct': 0.055, 'maker_fees_pct': 0.02, 'slippage_pct': 0.01}


def _flag(args, name):
    return args[args.index(name) + 1]


def _trades(model, count=30, *, valid_performance=False):
    # Fees are the brief rates times notional, so Monte Carlo can name the liquidity side.
    entry_fee = 100 * (EXECUTION['maker_fees_pct'] / 100)
    exit_fee = 110 * (EXECUTION['fees_pct'] / 100)
    row = {'capital_at_entry': 500, 'direction': 'LONG', 'duration_seconds': 3600,
           'entry_fee': entry_fee, 'entry_price': 100, 'entry_time': '2026-01-02T00:00:00Z',
           'exit_fee': exit_fee, 'exit_price': 110, 'exit_reason': 'signal_exit',
           'exit_time': '2026-01-02T01:00:00Z', 'is_partial': False, 'leverage': 5,
           'pnl_gross': 10 + entry_fee + exit_fee, 'pnl_net': 10, 'position_size_usdt': 100}
    rows = [{**row, 'exit_reason': model if index == 0 else 'signal_exit'} for index in range(count)]
    if valid_performance:
        start = datetime(2026, 1, 2, tzinfo=timezone.utc)
        price = (110 + entry_fee) / (1 - EXECUTION['fees_pct'] / 100)
        exit_fee = price * EXECUTION['fees_pct'] / 100
        for index, trade in enumerate(rows):
            entry = start + timedelta(hours=2 * index)
            trade.update(entry_time=entry.isoformat(), exit_time=(entry + timedelta(hours=1)).isoformat(),
                         capital_at_entry=500 + index * 10, exit_price=price, exit_fee=exit_fee,
                         pnl_gross=price - 100, exit_reason='signal_exit')
    return json.dumps(rows, indent=2 if valid_performance and model == 'bar_close_heuristic' else None).encode()


class _BoundaryJobs(_FakeJobManager):
    """Synthetic producer. The driver and gates still verify the bytes."""

    def __init__(self, root, policy, yaml_sha, valid_performance=False):
        super().__init__([])
        self.root, self.policy, self.yaml_sha = root, policy, yaml_sha
        self.valid_performance = valid_performance

    async def spawn(self, *, cli_script, cmd_args, output_filename_prefix, log_label,
                    metadata=None, allow_cache_flag=False):
        args = list(cmd_args)
        self._plan.append(lambda args=args: self._produce(args))
        return await super().spawn(cli_script=cli_script, cmd_args=args,
            output_filename_prefix=output_filename_prefix, log_label=log_label,
            metadata=metadata, allow_cache_flag=allow_cache_flag)

    def _produce(self, args):
        if '--k-folds' in args:
            return self._wfo(args)
        if '--n-trials' in args:
            return self._sensitivity(args)
        return self._replay(args)

    def _replay(self, args):
        model = 'bar_close_heuristic' if '--legacy-bar-exits' in args else 'native_bracket'
        path = self.root / f'replay-{model}'
        path.mkdir(parents=True)
        trades = _trades(model, valid_performance=self.valid_performance)
        if self.valid_performance:
            start = datetime(2026, 1, 2, tzinfo=timezone.utc)
            points = [{'timestamp': start.isoformat(), 'equity': 500}] + [
                {'timestamp': (start + timedelta(hours=2 * i + 1)).isoformat(), 'equity': 510 + 10 * i}
                for i in range(30)]
            equity = json.dumps(points, indent=2 if model == 'bar_close_heuristic' else None).encode()
        else:
            equity = json.dumps([model]).encode()
        metrics = {'strategy': STRATEGY, 'strategy_yaml_sha256': self.yaml_sha,
                   'date_from': _flag(args, '--from'), 'date_to': _flag(args, '--to'),
                   'result_class': 'VALIDATED', 'execution_mode': 'nautilus_trade_fill',
                   'exit_model': model, 'total_trades': 30, 'capital': 500, 'initial_capital': 500,
                   'leverage': 5, 'fees_pct': 0.055, 'maker_fees_pct': 0.02, 'slippage_pct': 0.01,
                   'companion_sha256': {'trades': hashlib.sha256(trades).hexdigest(),
                                        'equity': hashlib.sha256(equity).hexdigest()}}
        if self.valid_performance:
            metrics.update(final_capital=800, total_pnl=300, total_pnl_pct=60,
                           winners=30, losers=0, gross_profit=300, gross_loss=0,
                           win_rate=100, max_drawdown_abs=0, max_drawdown_pct=0)
        (path / 'trades.json').write_bytes(trades)
        (path / 'equity.json').write_bytes(equity)
        (path / 'metrics.json').write_text(json.dumps(metrics), encoding='utf-8')
        return str(path), 'done', None

    def _wfo(self, args):
        policy = self.policy
        assert (_flag(args, '--from'), _flag(args, '--to')) == (policy['usable_from'], policy['usable_to'])
        model = 'bar_close_heuristic' if '--legacy-bar-exits' in args else 'native_bracket'
        folds = generate_folds(policy['usable_from'], policy['usable_to'], k_folds=policy['n_folds'],
            is_days=policy['is_days'], oos_days=policy['oos_days'], purge_days=policy['purge'],
            embargo_days=policy['embargo'])
        payload = {'run': {'strategy': STRATEGY, 'date_from': policy['usable_from'], 'date_to': policy['usable_to']},
                   'strategy_yaml_sha256': self.yaml_sha, 'verdict': 'PASS',
                   'folds': [{'is_window': [fold.is_from, fold.is_to], 'oos_window': [fold.oos_from, fold.oos_to],
                              'is_metrics': {'exit_model': model}, 'oos_metrics': {'exit_model': model}}
                             for fold in folds]}
        path = self.root / f'wfo-{model}.json'
        path.write_text(json.dumps(payload), encoding='utf-8')
        return str(path), 'done', None

    def _sensitivity(self, args):
        payload = {'strategy_yaml_sha256': self.yaml_sha,
                   'run': {'strategy': STRATEGY, 'date_from': IS_FROM, 'date_to': IS_TO,
                           'execution_mode': 'nautilus_trade_fill', 'validation_status': 'VALIDATED'},
                   'bootstrap': {'pnl_ci_low': 1}, 'montecarlo': {'p_value': 0.01},
                   'overfit_stats': {'dsr': 0.9, 'pbo': 0.2, 'n_trials': int(_flag(args, '--n-trials'))}}
        path = self.root / 'robustness.json'
        path.write_text(json.dumps(payload), encoding='utf-8')
        return str(path), 'done', None


def _advance(store, jobs, root):
    driver = CampaignDriver(store, campaign_id=CAMPAIGN, candidate_id=CANDIDATE, strategy_name=STRATEGY,
        strategies_dir=str(root / 'strategies'), results_root=str(root / 'results'),
        logs_dir=str(root / 'logs'), job_manager=jobs)
    result = asyncio.run(driver.advance(now_ms=1, poll_interval_s=0,
        stage_inputs=StageInputs(sensitivity_thresholds=SensitivityThresholds(dsr_min=0.5))))
    assert result.verdict.value == 'PASS', result.to_plain_dict().get('reason') or result.verdict.value
    return result


def _checkpoint(store, db_path, root, sha, runner):
    return checkpoint.run_checkpoint(store=store, db_path=db_path, campaign_id=CAMPAIGN, candidate_id=CANDIDATE,
        config_id='engineering-config', config={'version_id': sha}, base_yaml=YAML,
        staging_root=root / 'staging', results_root=root / 'results', staged_name=STRATEGY,
        runner=runner, timestamp=5, actor='engineering-fixture', preflight=lambda: None,
        claim_run=lambda _digest: (None, (lambda _ok: None)), run_timeout_s=50000)


def compose_engineering_candidate(tmp_path, monkeypatch, *, valid_performance=False):
    """See module docstring for the T4 call shape. Returns a closed-store handle."""
    policy = resolve_wfo_policy('5m', is_from=IS_FROM, is_to=IS_TO, coverage_from=IS_FROM, coverage_to=IS_TO)
    db_path = str(tmp_path / 'engineering.sqlite')
    store = CampaignStore(db_path)
    store.ensure_schema()
    authoring.create_campaign(store, StrategyBrief(
        symbol='BTCUSDT', timeframe='5m', directions='long', reference_capital=500,
        sizing={}, execution=EXECUTION, is_from=IS_FROM, is_to=IS_TO, oos_from=OOS_FROM,
        oos_to=OOS_TO, parameters={**PARAMS, 'campaign_oos_policy': {'version': 1, 'min_trades': 10, 'min_total_pnl_haircut_exclusive': 0}}, logic=PROOF, wfo_policy=policy),
        campaign_id=CAMPAIGN, candidate_id=CANDIDATE, ts_ms=1, wfo_recommendation=policy)
    sha = hashlib.sha256(YAML).hexdigest()
    minted = tmp_path / 'engineering_fixture.yaml'
    minted.write_bytes(YAML)
    # Bounded gap: public mint requires SEMANTIC_VERIFIED, which requires the
    # pre-mint gates this supplemental test does not walk.
    store._conn.execute('UPDATE campaign_candidates SET state=?, yaml_sha256=?, yaml_path=? WHERE candidate_id=?',
                        ('CRIBADO_PASSED', sha, str(minted), CANDIDATE))
    store._conn.commit()
    jobs = _BoundaryJobs(tmp_path, policy, sha, valid_performance=valid_performance)
    _advance(store, jobs, tmp_path)  # sealed dual Replay
    wfo = _advance(store, jobs, tmp_path)  # pinned fixed WFO
    assert wfo.gate_id == 'wfo' and store.get_candidate(CANDIDATE)['state'] == 'WFO_PASSED'
    provenance = {'indicator_engine': {'selection': 'python', 'artifact_sha256': 'python'},
                  'cache_code_hash': 'synthetic', 'nautilus_version': 'test'}
    monkeypatch.setattr(checkpoint, 'replay_identity', lambda *_args: 'e' * 64)
    monkeypatch.setattr('backend_nautilus.campaign.oat_policy.replay_identity', lambda *_args: 'e' * 64)
    monkeypatch.setattr(wrapper, 'replay_identity', lambda *_args: 'e' * 64)
    monkeypatch.setattr(wrapper, 'engine_identity', lambda: provenance)
    monkeypatch.setattr('backend_nautilus.campaign.true_wfo.runtime_engine_provenance', lambda: provenance)
    original = checkpoint.apply_gate_result
    monkeypatch.setattr(checkpoint, 'apply_gate_result', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('interrupted')))
    with pytest.raises(RuntimeError, match='interrupted'):
        _checkpoint(store, db_path, tmp_path, sha, WrapperRunner())
    pending = [row for row in store.list_dispatches(CAMPAIGN) if row['stage'] == 'true_wfo']
    before = len(pending)
    assert before and all(row['outcome'] is None for row in pending)
    store.close()
    monkeypatch.setattr(checkpoint, 'apply_gate_result', original)
    store = CampaignStore(db_path, create=False)
    resumed = _checkpoint(store, db_path, tmp_path, sha, lambda *_a, **_k: pytest.fail('duplicate true WFO dispatch'))
    assert resumed['status'] == 'ADVANCED' and resumed['state'] == 'TRUE_WFO_PASSED'
    finalized = [row for row in store.list_dispatches(CAMPAIGN) if row['stage'] == 'true_wfo']
    assert [row['dispatch_id'] for row in finalized] == [row['dispatch_id'] for row in pending]
    _advance(store, jobs, tmp_path)  # sensitivity
    monte = _advance(store, jobs, tmp_path)  # real Monte Carlo over the sealed Replay bytes
    assert monte.gate_id == 'monte_carlo' and store.get_candidate(CANDIDATE)['state'] == 'MONTE_CARLO_PASSED'
    assert store.get_oos_status(CAMPAIGN) == (False, False)
    history = [(row['from_state'], row['to_state'], row['gate_result_id']) for row in store.list_transitions(CANDIDATE)]
    rows = {row['gate_id']: row for row in store.list_gate_results(CANDIDATE)}
    true_wfo = json.loads(rows['true_wfo']['details_json'])['true_wfo_evidence']
    monte_carlo = json.loads(rows['monte_carlo']['details_json'])['monte_carlo_evidence']
    store.close()
    return {'db_path': db_path, 'campaign_id': CAMPAIGN, 'candidate_id': CANDIDATE,
            'proof_class': PROOF, 'policy': policy, 'true_wfo': true_wfo, 'monte_carlo': monte_carlo,
            'history': history, 'dispatch_count': before, 'resumed_without_dispatch': True,
            'yaml_sha256': sha}


def test_reopened_read_api_matches_composed_synthetic_evidence(tmp_path, monkeypatch):
    evidence = compose_engineering_candidate(tmp_path, monkeypatch)
    db = Path(evidence['db_path'])
    assert db.is_relative_to(tmp_path) and 'rtbflow.db' not in db.name
    monkeypatch.setattr(routes, '_DB_PATH', evidence['db_path'])
    monkeypatch.setattr('backend_nautilus.api.campaign_actions._RESULTS_ROOT', tmp_path / 'results')
    from backend_nautilus.campaign.errors import ReportIntegrityError
    from backend_nautilus.campaign.performance import build_performance
    with CampaignStore(evidence['db_path'], read_only=True) as store:
        with pytest.raises(ReportIntegrityError, match='companion disagrees with replay metrics'):
            build_performance(store, campaign_id=CAMPAIGN, candidate_id=CANDIDATE)
    app = FastAPI()
    app.include_router(routes.router)
    prefix = f"/api/campaigns/{CAMPAIGN}/candidates/{CANDIDATE}"
    before = db.read_bytes()
    with TestClient(app) as client:
        report, run_report, transitions = (client.get(prefix + suffix) for suffix in ('/report', '/run-report', '/transitions'))
        performance = client.get(prefix + '/performance')
    assert performance.status_code == 409
    assert db.read_bytes() == before
    assert report.status_code == 200, report.text
    body = report.json()
    panel = {stage['gate_id']: stage for stage in body['stages']}
    assert body['current_state'] == 'MONTE_CARLO_PASSED'
    published = body['wfo_policy']
    assert {key: published[key] for key in ('version', 'timeframe', 'mode', 'n_folds', 'is_days', 'oos_days',
            'purge', 'embargo', 'usable_from', 'usable_to', 'fallback', 'reason')} == {
        key: evidence['policy'][key] for key in ('version', 'timeframe', 'mode', 'n_folds', 'is_days', 'oos_days',
            'purge', 'embargo', 'usable_from', 'usable_to', 'fallback', 'reason')}
    assert len(published['seal_sha256']) == 64
    assert panel['wfo']['verdict'] == 'PASS' and panel['wfo']['integrity_checked'] is True
    assert panel['true_wfo']['verdict'] == 'PASS' and panel['true_wfo']['integrity_checked'] is True
    assert panel['true_wfo']['details']['rule'] == 'true-wfo-v1'
    assert set(panel['true_wfo']['details']) >= {'verdict', 'folds'}
    assert panel['true_wfo']['details']['verdict'] == evidence['true_wfo']['verdict']
    published_mc = panel['monte_carlo']['details']['monte_carlo']
    assert panel['monte_carlo']['verdict'] == evidence['monte_carlo']['verdict'] == 'PASS'
    assert panel['monte_carlo']['integrity_checked'] is True
    assert published_mc['rule'] == 'mc-v1' and published_mc['seed'] == evidence['monte_carlo']['seed']
    assert {name: published_mc['models'][name]['verdict'] for name in ('native', 'legacy')} == {
        name: evidence['monte_carlo']['models'][name]['verdict'] for name in ('native', 'legacy')}
    assert run_report.status_code == 200 and run_report.json()['oos_status'] == 'reserved'
    assert OOS_FROM not in run_report.text and 'APPROVED_FOR_PAPER' not in report.text
    assert transitions.status_code == 200
    assert [(row['from_state'], row['to_state'], row['gate_result_id']) for row in transitions.json()] == evidence['history']
    assert [row[1] for row in evidence['history']] == [
        'REPLAY_PASSED', 'WFO_PASSED', 'TRUE_WFO_PASSED', 'SENSITIVITY_PASSED', 'MONTE_CARLO_PASSED']
    assert evidence['proof_class'] == PROOF and evidence['resumed_without_dispatch'] is True


def test_valid_performance_on_reopened_synthetic_candidate(tmp_path, monkeypatch):
    evidence = compose_engineering_candidate(tmp_path, monkeypatch, valid_performance=True)
    monkeypatch.setattr(routes, '_DB_PATH', evidence['db_path'])
    monkeypatch.setattr('backend_nautilus.api.campaign_actions._RESULTS_ROOT', tmp_path / 'results')
    from backend_nautilus.campaign.performance import build_performance
    with CampaignStore(evidence['db_path'], read_only=True) as store:
        build_performance(store, campaign_id=CAMPAIGN, candidate_id=CANDIDATE)
    app = FastAPI()
    app.include_router(routes.router)
    prefix = f'/api/campaigns/{CAMPAIGN}/candidates/{CANDIDATE}'
    with TestClient(app) as client:
        performance = client.get(prefix + '/performance')
        history = client.get(prefix + '/transitions')
    assert performance.status_code == 200, performance.text
    assert history.status_code == 200
    assert [(r['from_state'], r['to_state'], r['gate_result_id']) for r in history.json()] == evidence['history']
    body = performance.json()
    assert body['candidate_id'] == CANDIDATE
    replay = body['replay']
    assert {key: replay['metrics'][key] for key in ('initial_capital', 'final_capital', 'total_pnl',
            'total_trades', 'winners', 'losers', 'win_rate', 'max_drawdown_abs')} == {
                'initial_capital': 500, 'final_capital': 800, 'total_pnl': 300,
                'total_trades': 30, 'winners': 30, 'losers': 0, 'win_rate': 100, 'max_drawdown_abs': 0}
    assert replay['equity']['status'] == replay['trades']['status'] == 'snapshot_verified'
    assert len(replay['equity']['points']) == 31
    assert [replay['equity']['points'][i]['equity'] for i in (0, -1)] == [500, 800]
    assert replay['trades']['total'] == 30
    assert [r['pnl_net'] for r in replay['trades']['rows']] == [10] * 30
