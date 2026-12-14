from __future__ import annotations

import asyncio
import json
import os
import hashlib
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio

from backend.generator.milestone_coordinator import (
    DownstreamTransitionRejected,
    MilestoneCoordinator,
)
from backend.generator.milestone_runtime import recover_fresh_attempt
from backend.generator.models import LLMRunConfig
from backend_nautilus.api.fresh_run_artifacts import (
    FreshDispatchOrphaned,
    bind_fresh_process_identity,
    finalize_fresh_artifacts,
    prepare_fresh_artifacts,
    verify_fresh_artifacts,
)
from backend.generator.request_assembler import assemble_strategy_request
from backend.generator.screening_priority import (
    build_screening_evidence,
    canonical_yaml_sha256,
    diversity_fingerprint,
)
from backend.generator.storage import GeneratorStorage
from backend.generator.strategy_intent import StrategyIntent
from backend.storage.database import Database


def _run(run_id: str) -> LLMRunConfig:
    return LLMRunConfig(
        run_id=run_id,
        source="web",
        strategy_brief="Generate order-flow candidates",
        direction="BOTH",
        trigger_timeframes=["5m"],
        context_timeframes=["1h"],
        backtest_mode="precise",
        date_from="2026-01-01",
        date_to="2026-01-03",
        max_iterations=3,
        initial_capital=1000.0,
        leverage=2,
        slippage_pct=0.01,
        taker_fee=0.00055,
        maker_fee=0.0002,
        indicator_filters={"modules": ["orderflow"]},
        status="completed",
    )


@pytest_asyncio.fixture
async def prepared_storage(tmp_path):
    db = Database(str(tmp_path / "coordinator.db"))
    await db.connect()
    storage = GeneratorStorage(db)
    await storage.initialize()
    run = _run("milestone_run")
    intent = StrategyIntent.seal(
        assemble_strategy_request(
            run_id=run.run_id, strategy_brief=run.strategy_brief, run_config=run
        )
    )
    await storage.admit_screening_milestone(run, intent, {"designer": {}})
    conn = db._conn
    assert conn is not None
    evidence = build_screening_evidence(
        {
            "result_class": "SCREENING",
            "eval_clean": True,
            "coverage_observed": 2,
            "coverage_expected": 2,
            "total_trades": 3,
        },
        semantic_valid=True,
        indicators_supported=True,
    )
    for index, indicator in enumerate(("cvd", "imbalance"), start=1):
        yaml_content = (
            f"name: candidate_{index}\ndirection: LONG\n"
            f"entry: {{all: [{{indicator: {indicator}}}]}}\n"
        )
        await conn.execute(
            """INSERT INTO generator_strategies (
                   run_id, strategy_name, direction, yaml_content, passes_filters,
                   fitness_json, created_at, result_class
               ) VALUES (?, ?, 'LONG', ?, 1, ?, '2026-01-01T00:00:00+00:00', 'SCREENING')""",
            (
                run.run_id,
                f"candidate_{index}",
                yaml_content,
                json.dumps({"screening_evidence": evidence}),
            ),
        )
    await conn.commit()
    yield storage, intent, tmp_path
    await db.close()


@pytest.mark.asyncio
async def test_missing_ledger_advances_each_rank_under_recovery_guard(prepared_storage, monkeypatch):
    from backend.generator import milestone_runtime
    storage, _, root = prepared_storage
    monkeypatch.setattr(milestone_runtime, 'fidelity_summary_sha256', lambda _: 'a' * 64)
    coordinator = milestone_runtime.build_productive_coordinator(storage, root)
    state = await milestone_runtime.advance_owned_milestone(coordinator, storage, 'milestone_run', 'test')
    assert state['state'] == 'SHORTLISTED' and state['next_rank'] == 3
    state = await milestone_runtime.advance_owned_milestone(coordinator, storage, 'milestone_run', 'test')
    assert state['state'] == 'COMPLETED_NO_VALIDATED_CANDIDATE'
    assert state['terminal_reason'] == 'shortlist_exhausted'
    assert len(await storage.get_validation_attempts('milestone_run')) == 2


@pytest.mark.asyncio
async def test_milestone_admission_persists_design_worker_window(prepared_storage, monkeypatch, tmp_path):
    from backend.tests.generator.holdout_oi_test_helpers import seed_holdout_oi
    seed_holdout_oi(monkeypatch, tmp_path / 'holdout', '2026-10-12')
    from unittest.mock import AsyncMock, MagicMock
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from backend.api import generator_routes as routes

    storage, _, _ = prepared_storage
    app = FastAPI()
    app.include_router(routes.router)
    monkeypatch.setattr(routes, '_storage', storage)
    monkeypatch.setattr(routes, '_engine', MagicMock())
    monkeypatch.setattr(routes, '_milestone_coordinator', object())
    monkeypatch.setattr(routes, '_fidelity_gate_ready', lambda: True)
    monkeypatch.setattr(routes, '_current_run_id', None)
    monkeypatch.setattr(routes, '_current_process', None)
    monkeypatch.setattr(routes, '_guard_unresolved_classic', AsyncMock())
    monkeypatch.setattr(routes, '_get_nautilus_venv_python', lambda: 'python')
    coverage = MagicMock()
    monkeypatch.setattr(routes, '_ensure_nautilus_cache_coverage_or_400', coverage)
    def populate(config, *args, **kwargs):
        config.catalog_snapshot['allowed_catalog'] = {'orderflow': []}
        return {}
    monkeypatch.setattr(routes, '_populate_runtime_catalog', populate)
    monkeypatch.setattr(routes, '_resolve_llm_logs_root', lambda: str(tmp_path))
    process = MagicMock(pid=12345)
    process.poll.return_value = None
    monkeypatch.setattr(routes.subprocess, 'Popen', lambda *a, **k: process)
    monkeypatch.setattr(routes, 'wait_for_generator_worker', AsyncMock(return_value=0))
    monkeypatch.setattr(routes, 'run_milestone_recovery_pass', AsyncMock())
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        response = await client.post('/api/generator/llm/milestones', json={
            'strategy_brief': 'scalp', 'run_config': {
                'date_from': '2026-09-02', 'date_to': '2026-10-12'}})
    assert response.status_code == 200, response.text
    run_id = response.json()['run_id']
    config = await storage.get_llm_run_config(run_id)
    persisted = await storage.get_run_config_dict(run_id)
    assert (config.date_from, config.date_to) == ('2026-09-02', '2026-10-05')
    assert persisted['design_window'] == {'date_from': '2026-09-02', 'date_to': '2026-10-05'}
    assert persisted['holdout_window'] == {'date_from': '2026-10-06', 'date_to': '2026-10-12'}
    intent = await storage.get_strategy_intent(run_id)
    assert intent.date_window.date_to.isoformat() == '2026-10-12'
    coverage.assert_called_once_with('2026-09-02', '2026-10-05', imbalance_warmup_days=0)
    from backend.generator.llm_designer.prompt_builder import PromptBuilder
    designer = routes._build_designer_config(routes.MilestoneRunBody(
        strategy_brief='scalp', generator_features={'system_prompt_v2_v1': True}))
    prompt = PromptBuilder(config, designer, strategy_intent=intent).build_request(1, [])
    model_text = prompt.system_prompt + ''.join(message.content for message in prompt.messages)
    assert 'Screening window 34 days' in model_text
    assert '2026-10-05' in model_text
    assert '2026-10-06' not in model_text and '2026-10-12' not in model_text
    # The worker reconstructs this same config from the stored row.
    raw = await storage.get_run_detail(run_id)
    worker_config = LLMRunConfig.from_db_row(raw)
    assert (worker_config.date_from, worker_config.date_to) == ('2026-09-02', '2026-10-05')
    from types import SimpleNamespace
    from backend.generator.llm_designer.iterator import StrategyIterator
    staged = AsyncMock(side_effect=RuntimeError('capture batch config before spawn'))
    iterator = StrategyIterator.__new__(StrategyIterator)
    iterator._run = worker_config
    iterator._storage = SimpleNamespace(save_manual_run_config=staged)
    _, _, staging_error, _ = await iterator._eval_via_nautilus_subprocess(
        {'name': 'candidate'}, 'candidate', 1, str(tmp_path))
    assert 'capture batch config' in staging_error
    batch = json.loads(staged.await_args.kwargs['config_json'])
    assert (batch['date_from'], batch['date_to']) == ('2026-09-02', '2026-10-05')
    monkeypatch.setattr(routes, '_current_run_id', run_id)
    monkeypatch.setattr(routes, '_current_process', process)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        status = (await client.get(f'/api/generator/llm/runs/{run_id}/status')).json()
        assert status['design_window'] == persisted['design_window']
        assert status['holdout_window'] == persisted['holdout_window']
        monkeypatch.setattr(routes, '_current_run_id', 'milestone_run')
        legacy = (await client.get('/api/generator/llm/runs/milestone_run/status')).json()
        assert 'design_window' not in legacy and 'holdout_window' not in legacy

    from datetime import date, timedelta
    from backend.generator.fresh_window import select_fixed_holdout_window
    from backend_nautilus.api.fresh_run_artifacts import append_fresh_daily_checkpoint, ArtifactVerificationError
    yaml_content = 'name: test\ndirection: LONG\n'
    holdout = persisted['holdout_window']
    sealed = select_fixed_holdout_window(ledger={'observations': [{'timestamp_ms': 1791158400000}]},
        holdout=holdout, coverage_start=date(2026, 10, 6), coverage_exclusive_end=date(2026, 10, 13))
    binding = {'yaml_sha256': canonical_yaml_sha256(yaml_content), 'date_from': sealed['date_from'],
        'date_to': sealed['date_to'], 'window_semantics': 'exclusive_end',
        'purpose': 'BOUNDED_EXECUTABILITY_FIDELITY', 'selector': sealed['selector'],
        'holdout_window': holdout, 'sealed_window': sealed,
        'sealed_binding_sha256': sealed['sealed_window_sha256'], 'generation_id': 'freshgen_test',
        'fidelity_gate_sha256': 'f' * 64}
    directory = prepare_fresh_artifacts(result_root=tmp_path / 'artifacts', nautilus_run_id='naut_holdout',
        expected_binding=binding, yaml_content=yaml_content, argv=['python', 'replay'],
        process_identity={'pid': 1, 'started_at_ns': 2})
    previous = None
    for index in range(7):
        start = date(2026, 10, 6) + timedelta(days=index)
        checkpoint = append_fresh_daily_checkpoint(directory, generation_id='freshgen_test', day_index=index,
            interval_from=start.isoformat(), interval_to=(start + timedelta(days=1)).isoformat(),
            progress={'trades': 1}, previous_sha256=previous)
        previous = checkpoint['checkpoint_sha256']
    bind_fresh_process_identity(directory, pid=1, started_at_ns=2)
    def finalize(date_from, date_to):
        finalize_fresh_artifacts(directory, status='done', metrics={'result_class': 'VALIDATED',
            'execution_mode': 'nautilus_trade_fill', 'total_trades': 1,
            'profit_factor': 1.03, 'profit_factor_haircut': 0.99,
            'date_from': date_from, 'date_to': date_to},
            fidelity_gate={'sha256': 'f' * 64, 'status': 'passed'},
            process_identity={'pid': 1, 'started_at_ns': 2})
    finalize('2026-10-06', '2026-10-12')
    verified = verify_fresh_artifacts(directory, binding)
    assert verified['accepted'] is True
    assert verified['metrics']['profit_factor_haircut'] == 0.99
    with pytest.raises(ArtifactVerificationError, match='expected binding mismatch'):
        verify_fresh_artifacts(directory, {**binding, 'date_from': '2026-10-05'})
    finalize('2026-10-05', '2026-10-11')
    with pytest.raises(ArtifactVerificationError, match='metrics date window'):
        verify_fresh_artifacts(directory, binding)


def test_productive_preflight_uses_admitted_holdout(monkeypatch, tmp_path):
    from backend.generator import milestone_runtime
    from backend_nautilus.data import price_evidence
    from backend_nautilus.execution import economics

    run = _run('new_run')
    run.date_from, run.date_to = '2026-09-02', '2026-10-12'
    intent = StrategyIntent.seal(assemble_strategy_request(
        run_id=run.run_id, strategy_brief=run.strategy_brief, run_config=run))
    monkeypatch.setattr(milestone_runtime, 'fidelity_summary_sha256', lambda _: 'a' * 64)
    observed = {}
    def evidence(*args, **kwargs):
        observed.update(kwargs)
        return {'date_from': '2026-10-06', 'date_to': '2026-10-13',
                'min_price': '100000', 'max_price': '110000'}
    monkeypatch.setattr(price_evidence, 'build_price_evidence', evidence)
    monkeypatch.setattr(price_evidence, 'verify_price_evidence', lambda *a, **k: None)
    monkeypatch.setattr(economics, 'check_executable_order_interval', lambda **k: {'accepted': True})
    monkeypatch.setattr(economics, 'verify_executable_order_receipt', lambda *a: None)
    row = {'yaml_sha256': 'x', 'yaml_content': 'name: s',
           'evidence': {'signal_ledger': {'strategy_yaml_sha256': 'x',
               'observations': [{'timestamp_ms': 1791158400000}]}}}
    config = {'design_window': {'date_from': '2026-09-02', 'date_to': '2026-10-05'},
              'holdout_window': {'date_from': '2026-10-06', 'date_to': '2026-10-12'}}
    coordinator = milestone_runtime.build_productive_coordinator(None, tmp_path)
    result = coordinator._bounded_preflight(row, intent, config)
    assert (result['sealed_window']['date_from'], result['sealed_window']['date_to']) == ('2026-10-06', '2026-10-13')
    assert observed['date_from'].isoformat() == '2026-10-06'
    assert observed['date_to'].isoformat() == '2026-10-13'
    row['evidence']['signal_ledger']['observations'] = [{'timestamp_ms': 1791244800000}]
    with pytest.raises(ValueError, match='design'):
        coordinator._bounded_preflight(row, intent, config)


def _productive_preflight(milestone_runtime, storage, root, yaml_content=None):
    coordinator = milestone_runtime.build_productive_coordinator(storage, root)
    preflight = coordinator._bounded_preflight
    def with_ledger(row, intent):
        row['evidence']['signal_ledger'] = {'strategy_yaml_sha256': row['yaml_sha256']}
        if yaml_content is not None:
            row['yaml_content'] = yaml_content
        return preflight(row, intent)
    coordinator._bounded_preflight = with_ledger
    return coordinator


@pytest.mark.asyncio
@pytest.mark.parametrize('yaml_content', ['name: s\nposition_size: unknown\n', '- not\n- a mapping\n',
                                          'name: s\nposition_size: false\n', 'name: s\nposition_size: 0\n',
                                          "name: s\nposition_size: ''\n", 'name: s\nposition_sizing: false\n'])
async def test_non_mapping_sizing_rejects_one_rank(prepared_storage, monkeypatch, yaml_content):
    from backend.generator import fresh_window, milestone_runtime
    from backend_nautilus.data import price_evidence

    storage, _, root = prepared_storage
    monkeypatch.setattr(milestone_runtime, 'fidelity_summary_sha256', lambda _: 'a' * 64)
    monkeypatch.setattr(fresh_window, 'select_bounded_fresh_window', lambda **_: {
        'date_from': '2026-01-01', 'date_to': '2026-01-08'})
    monkeypatch.setattr(fresh_window, 'verify_sealed_window', lambda *a, **k: None)
    monkeypatch.setattr(price_evidence, 'build_price_evidence', lambda *a, **k: {
        'date_from': '2026-01-01', 'date_to': '2026-01-08'})
    monkeypatch.setattr(price_evidence, 'verify_price_evidence', lambda *a, **k: None)
    coordinator = _productive_preflight(milestone_runtime, storage, root, yaml_content)
    await coordinator.tick('milestone_run')
    state = await coordinator.tick('milestone_run')
    assert state['state'] == 'SHORTLISTED' and state['next_rank'] == 2
    attempts = await storage.get_validation_attempts('milestone_run')
    assert len(attempts) == 1
    assert attempts[0]['receipt']['reason'] == 'bounded_preflight_rejected'
    assert attempts[0]['receipt']['error'] == 'ValueError'


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['build', 'verify'])
async def test_symlink_loop_in_price_evidence_uses_retry_budget(prepared_storage, monkeypatch, stage):
    from backend.generator import fresh_window, milestone_coordinator, milestone_runtime
    from backend_nautilus.data import price_evidence

    storage, _, root = prepared_storage
    monkeypatch.setattr(milestone_coordinator, 'PREFLIGHT_RETRY_MAX_ATTEMPTS', 2, raising=False)
    monkeypatch.setattr(milestone_runtime, 'fidelity_summary_sha256', lambda _: 'a' * 64)
    monkeypatch.setattr(fresh_window, 'select_bounded_fresh_window', lambda **_: {
        'date_from': '2026-01-01', 'date_to': '2026-01-08'})
    def loop(*a, **k):
        raise RuntimeError('Symlink loop from data/BTCUSDT/aggTrades/x.parquet')
    monkeypatch.setattr(price_evidence, 'build_price_evidence', loop if stage == 'build' else (lambda *a, **k: {}))
    monkeypatch.setattr(price_evidence, 'verify_price_evidence', loop if stage == 'verify' else (lambda *a, **k: None))
    coordinator = _productive_preflight(milestone_runtime, storage, root)
    await coordinator.tick('milestone_run')
    with pytest.raises(milestone_runtime.TransientPriceEvidenceError):
        await coordinator.tick('milestone_run')
    state = await coordinator.tick('milestone_run')
    assert state['next_rank'] == 2
    attempts = await storage.get_validation_attempts('milestone_run')
    assert len(attempts) == 1
    assert attempts[0]['receipt']['reason'] == 'bounded_preflight_retry_exhausted'
    assert 'Symlink loop' in attempts[0]['receipt']['message']


@pytest.mark.asyncio
async def test_real_symlink_loop_on_a_raw_file_is_transient(prepared_storage, monkeypatch, tmp_path):
    import os
    from backend.generator import fresh_window, milestone_coordinator, milestone_runtime

    raw = tmp_path / 'data' / 'BTCUSDT' / 'aggTrades'
    raw.mkdir(parents=True)
    loop_a, loop_b = raw / 'BTCUSDT-aggTrades-2026-01-01.parquet', raw / 'loop-b'
    try:
        os.symlink(loop_b, loop_a)
        os.symlink(loop_a, loop_b)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f'symlinks unavailable: {exc}')
    storage, _, root = prepared_storage
    monkeypatch.setenv('RTB_NAUTILUS_DATA_ROOT', str(tmp_path / 'data'))
    monkeypatch.setattr(milestone_coordinator, 'PREFLIGHT_RETRY_MAX_ATTEMPTS', 2, raising=False)
    monkeypatch.setattr(milestone_runtime, 'fidelity_summary_sha256', lambda _: 'a' * 64)
    monkeypatch.setattr(fresh_window, 'select_bounded_fresh_window', lambda **_: {
        'date_from': '2026-01-01', 'date_to': '2026-01-08'})
    coordinator = _productive_preflight(milestone_runtime, storage, root)
    await coordinator.tick('milestone_run')
    with pytest.raises(OSError):
        await coordinator.tick('milestone_run')
    assert (await storage.get_milestone('milestone_run'))['next_rank'] == 1
    state = await coordinator.tick('milestone_run')
    assert state['next_rank'] == 2
    attempts = await storage.get_validation_attempts('milestone_run')
    assert attempts[0]['receipt']['reason'] == 'bounded_preflight_retry_exhausted'


@pytest.mark.asyncio
async def test_changed_price_evidence_retries_without_burning_rank(prepared_storage, monkeypatch):
    from backend.generator import fresh_window, milestone_runtime
    from backend_nautilus.data import price_evidence

    storage, _, root = prepared_storage
    monkeypatch.setattr(milestone_runtime, 'fidelity_summary_sha256', lambda _: 'a' * 64)
    monkeypatch.setattr(fresh_window, 'select_bounded_fresh_window', lambda **_: {
        'date_from': '2026-01-01', 'date_to': '2026-01-08',
    })
    monkeypatch.setattr(price_evidence, 'build_price_evidence', lambda *args, **kwargs: {})
    def changed(*args, **kwargs):
        raise ValueError('price evidence file hash mismatch')
    monkeypatch.setattr(price_evidence, 'verify_price_evidence', changed)
    coordinator = milestone_runtime.build_productive_coordinator(storage, root)
    preflight = coordinator._bounded_preflight
    def with_ledger(row, intent):
        row['evidence']['signal_ledger'] = {'strategy_yaml_sha256': row['yaml_sha256']}
        return preflight(row, intent)
    coordinator._bounded_preflight = with_ledger
    await coordinator.tick('milestone_run')
    with pytest.raises(milestone_runtime.TransientPriceEvidenceError):
        await coordinator.tick('milestone_run')
    state = await storage.get_milestone('milestone_run')
    assert state['state'] == 'SHORTLISTED' and state['next_rank'] == 1
    assert await storage.get_validation_attempts('milestone_run') == []


@pytest.mark.asyncio
async def test_preflight_io_failure_does_not_advance(prepared_storage):
    storage, _, _ = prepared_storage
    def fail(row, intent):
        raise OSError('temporary IO error')
    coordinator = MilestoneCoordinator(storage, launcher=None, verifier=None,
        bounded_profile=True, bounded_preflight=fail)
    await coordinator.tick('milestone_run')
    with pytest.raises(OSError):
        await coordinator.tick('milestone_run')
    assert (await storage.get_milestone('milestone_run'))['next_rank'] == 1
    assert await storage.get_validation_attempts('milestone_run') == []


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', [FileNotFoundError('missing raw root'), OSError('read failed'), RuntimeError('price evidence mismatch')])
async def test_preflight_transient_budget_advances_one_rank(prepared_storage, monkeypatch, failure):
    from backend.generator import milestone_coordinator, milestone_runtime
    if isinstance(failure, RuntimeError):
        failure = milestone_runtime.TransientPriceEvidenceError(str(failure))
    monkeypatch.setattr(milestone_coordinator, 'PREFLIGHT_RETRY_MAX_ATTEMPTS', 2, raising=False)
    storage, _, _ = prepared_storage
    failures = iter([OSError('different transient failure on first attempt'), failure])
    def fail(*_):
        raise next(failures)
    coordinator = MilestoneCoordinator(storage, launcher=None, verifier=None, bounded_profile=True, bounded_preflight=fail)
    await coordinator.tick('milestone_run')
    with pytest.raises(OSError, match='different transient failure'):
        await coordinator.tick('milestone_run')
    state = await coordinator.tick('milestone_run')
    assert state['next_rank'] == 2
    attempts = await storage.get_validation_attempts('milestone_run')
    assert len(attempts) == 1 and attempts[0]['receipt']['reason'] == 'bounded_preflight_retry_exhausted'
    assert attempts[0]['receipt']['message'] == str(failure)


@pytest.mark.asyncio
async def test_preflight_arithmetic_error_rejects_one_rank(prepared_storage):
    from decimal import InvalidOperation
    storage, _, _ = prepared_storage
    def fail(*_):
        raise InvalidOperation('invalid sizing')
    coordinator = MilestoneCoordinator(storage, launcher=None, verifier=None, bounded_profile=True, bounded_preflight=fail)
    await coordinator.tick('milestone_run')
    assert (await coordinator.tick('milestone_run'))['next_rank'] == 2
    attempts = await storage.get_validation_attempts('milestone_run')
    assert attempts[0]['receipt']['reason'] == 'bounded_preflight_rejected'


def test_out_of_range_timestamp_is_deterministic():
    from datetime import date
    from backend.generator.fresh_window import select_bounded_fresh_window
    with pytest.raises(ValueError, match='timestamp'):
        select_bounded_fresh_window(ledger={'observations': [{'timestamp_ms': 10**20}]},
            is_start=date(2026, 1, 1), is_exclusive_end=date(2026, 2, 1),
            coverage_start=date(2026, 1, 1), coverage_exclusive_end=date(2026, 2, 1))


@pytest.mark.asyncio
async def test_preflight_success_resets_budget(prepared_storage, monkeypatch):
    from backend.generator import milestone_coordinator
    monkeypatch.setattr(milestone_coordinator, 'PREFLIGHT_RETRY_MAX_ATTEMPTS', 2, raising=False)
    storage, _, _ = prepared_storage
    calls = 0
    async def preflight(*_):
        nonlocal calls
        calls += 1
        if calls != 2:
            raise FileNotFoundError('missing raw root')
        return await _bounded_dispatch(*_)
    async def unavailable_claim(*args, **kwargs):
        raise RuntimeError('database is locked')
    coordinator = MilestoneCoordinator(storage, launcher=None, verifier=None, bounded_profile=True, bounded_preflight=preflight)
    await coordinator.tick('milestone_run')
    with pytest.raises(FileNotFoundError):
        await coordinator.tick('milestone_run')
    monkeypatch.setattr(storage, 'claim_validation_dispatch', unavailable_claim)
    with pytest.raises(RuntimeError, match='database is locked'):
        await coordinator.tick('milestone_run')
    with pytest.raises(FileNotFoundError):
        await coordinator.tick('milestone_run')
    assert (await storage.get_milestone('milestone_run'))['next_rank'] == 1
    assert await storage.get_validation_attempts('milestone_run') == []


@pytest.mark.asyncio
async def test_productive_preflight_rejects_mismatched_ledger(prepared_storage, monkeypatch):
    from backend.generator import milestone_runtime
    storage, _, root = prepared_storage
    monkeypatch.setattr(milestone_runtime, 'fidelity_summary_sha256', lambda _: 'a' * 64)
    coordinator = milestone_runtime.build_productive_coordinator(storage, root)
    await coordinator.tick('milestone_run')
    rows = await storage.get_shortlist('milestone_run')
    row = rows[0]
    row['evidence']['signal_ledger'] = {'strategy_yaml_sha256': 'b' * 64, 'observations': []}
    with pytest.raises(milestone_runtime.MissingSignalLedgerError):
        coordinator._bounded_preflight(row, await storage.get_strategy_intent('milestone_run'))


@pytest.mark.asyncio
async def test_bounded_preflight_rejection_advances_one_rank(prepared_storage):
    storage, _, _ = prepared_storage
    def reject(row, intent):
        raise ValueError('selected Fresh interval must contain exactly seven IS days')
    coordinator = MilestoneCoordinator(storage, launcher=None, verifier=None,
        bounded_profile=True, bounded_preflight=reject)
    await coordinator.tick('milestone_run')
    state = await coordinator.tick('milestone_run')
    assert state['state'] == 'SHORTLISTED' and state['next_rank'] == 2
    attempts = await storage.get_validation_attempts('milestone_run')
    assert attempts[0]['status'] == 'REJECTED'
    assert attempts[0]['receipt']['reason'] == 'bounded_preflight_rejected'


@pytest.mark.asyncio
async def test_shortlist_is_durable_and_restart_does_not_duplicate_dispatch(prepared_storage):
    storage, _, tmp_path = prepared_storage
    launches: list[int] = []

    async def launcher(binding, yaml_content):
        launches.append(binding["strategy_id"])
        return {"nautilus_run_id": "naut_pending_1", "artifact_dir": str(tmp_path / "pending")}

    coordinator = MilestoneCoordinator(storage, launcher=launcher, verifier=lambda *_: None)
    first = await coordinator.tick("milestone_run")
    assert first["state"] == "SHORTLISTED"
    assert [row["rank"] for row in await storage.get_shortlist("milestone_run")] == [1, 2]

    second = await coordinator.tick("milestone_run")
    assert second["state"] == "VALIDATING"
    assert launches == [second["strategy_id"]]

    restarted = MilestoneCoordinator(storage, launcher=launcher, verifier=lambda *_: None)
    third = await restarted.tick("milestone_run")
    assert third["state"] == "VALIDATING"
    assert launches == [second["strategy_id"]]


@pytest.mark.asyncio
async def test_coordinator_requires_two_distinct_durable_yamls_before_screening(
    prepared_storage,
):
    storage, _, _ = prepared_storage
    conn = storage._db._conn
    assert conn is not None
    await conn.execute(
        "UPDATE generator_strategies SET yaml_content=? WHERE run_id=? AND strategy_name=?",
        (
            "direction: LONG\nentry: {all: [{indicator: cvd}]}\nname: candidate_1\n",
            "milestone_run",
            "candidate_2",
        ),
    )
    await conn.commit()

    result = await MilestoneCoordinator(storage, launcher=None, verifier=None).tick(
        "milestone_run"
    )

    assert result["state"] == "COMPLETED_NO_VALIDATED_CANDIDATE"
    assert result["terminal_reason"] == "insufficient_distinct_canonical_yamls"
    assert await storage.get_shortlist("milestone_run") == []


@pytest.mark.asyncio
async def test_first_valid_receipt_commits_one_candidate_and_stops(prepared_storage):
    storage, _, tmp_path = prepared_storage

    async def launcher(binding, yaml_content):
        return {"nautilus_run_id": "naut_done_1", "artifact_dir": str(tmp_path / "done")}

    receipt = {"accepted": True, "result_class": "VALIDATED", "receipt_sha256": "a" * 64, "metrics": {"profit_factor": 1.2, "total_trades": 100}}
    coordinator = MilestoneCoordinator(storage, launcher=launcher, verifier=lambda *_: receipt)
    await coordinator.tick("milestone_run")
    await coordinator.tick("milestone_run")
    terminal = await coordinator.tick("milestone_run")

    assert terminal["state"] == "VALIDATED"
    candidate = await storage.get_validated_candidate("milestone_run")
    assert candidate["status"] == "VALIDATED"
    assert candidate["strategy_id"] == terminal["strategy_id"]
    assert len(await storage.get_validation_attempts("milestone_run")) == 1


@pytest.mark.asyncio
async def test_lease_contention_and_forbidden_transition_fail_closed(prepared_storage):
    storage, _, _ = prepared_storage
    assert await storage.claim_milestone("milestone_run", "owner-a", lease_seconds=30) is True
    assert await storage.claim_milestone("milestone_run", "owner-b", lease_seconds=30) is False

    coordinator = MilestoneCoordinator(storage, launcher=None, verifier=None)
    with pytest.raises(DownstreamTransitionRejected):
        await coordinator.reject_downstream_transition("milestone_run", "MAINNET")
    audit = await storage.get_milestone_audit("milestone_run")
    assert audit[-1]["event"] == "DOWNSTREAM_TRANSITION_REJECTED"
    assert audit[-1]["details"]["transition"] == "MAINNET"


@pytest.mark.asyncio
async def test_generating_worker_error_becomes_durable_exhaustion(prepared_storage):
    storage, _, _ = prepared_storage
    await storage._db._conn.execute(
        "UPDATE generator_runs SET status='error' WHERE run_id='milestone_run'"
    )
    await storage._db._conn.commit()
    result = await MilestoneCoordinator(storage, launcher=None, verifier=None).tick(
        "milestone_run"
    )
    assert result["state"] == "COMPLETED_NO_VALIDATED_CANDIDATE"
    assert result["terminal_reason"] == "generator_error"


@pytest.mark.asyncio
async def test_rejected_attempts_advance_sequentially_to_durable_exhaustion(prepared_storage):
    storage, _, tmp_path = prepared_storage
    launches = 0

    async def launcher(binding, yaml_content):
        nonlocal launches
        launches += 1
        return {
            "nautilus_run_id": f"naut_rejected_{launches}",
            "artifact_dir": str(tmp_path / f"rejected-{launches}"),
        }

    coordinator = MilestoneCoordinator(
        storage,
        launcher=launcher,
        verifier=lambda *_: {"accepted": False, "result_class": "SCREENING"},
    )
    states = []
    for _ in range(7):
        states.append((await coordinator.tick("milestone_run"))["state"])

    assert states[-1] == "COMPLETED_NO_VALIDATED_CANDIDATE"
    assert launches == 2
    assert len(await storage.get_validation_attempts("milestone_run")) == 2


@pytest.mark.asyncio
async def test_bounded_profile_seals_preflight_and_generation_before_launch(prepared_storage):
    storage, _, tmp_path = prepared_storage
    bindings = []
    async def launcher(binding, _yaml):
        bindings.append(binding)
        return {"nautilus_run_id": "naut_bounded", "artifact_dir": str(tmp_path / "bounded")}
    async def bounded(_row, _intent):
        return {
            "sealed_window": {
                "selector": "screening-signal-trailing-7d/v1", "date_from": "2026-01-01",
                "date_to": "2026-01-03", "sealed_window_sha256": "s" * 64,
            },
            "price_evidence": {"evidence_sha256": "p" * 64},
            "economics_preflight": {"accepted": True, "receipt_sha256": "e" * 64},
        }
    coordinator = MilestoneCoordinator(
        storage, launcher=launcher, verifier=lambda *_: None,
        bounded_profile=True, bounded_preflight=bounded,
    )
    await coordinator.tick("milestone_run")
    result = await coordinator.tick("milestone_run")
    assert result["state"] == "VALIDATING"
    assert bindings[0]["purpose"] == "BOUNDED_EXECUTABILITY_FIDELITY"
    assert bindings[0]["window_semantics"] == "exclusive_end"
    assert bindings[0]["generation_id"].startswith("freshgen_")


@pytest.mark.asyncio
async def test_interrupted_bounded_replay_retries_same_rank_with_new_generation(prepared_storage):
    from backend_nautilus.api.fresh_run_artifacts import FreshReplayInterrupted

    storage, _, tmp_path = prepared_storage
    generations = []
    async def launcher(binding, _yaml):
        generations.append(binding["generation_id"])
        return {"nautilus_run_id": f"naut_{len(generations)}", "artifact_dir": str(tmp_path / str(len(generations)))}
    async def bounded(_row, _intent):
        return {
            "sealed_window": {"selector": "screening-signal-trailing-7d/v1", "date_from": "2026-01-01", "date_to": "2026-01-03", "sealed_window_sha256": "s" * 64},
            "price_evidence": {"evidence_sha256": "p" * 64},
            "economics_preflight": {"accepted": True, "receipt_sha256": "e" * 64},
        }
    coordinator = MilestoneCoordinator(
        storage, launcher=launcher,
        verifier=lambda *_: (_ for _ in ()).throw(FreshReplayInterrupted("stopped")),
        bounded_profile=True, bounded_preflight=bounded,
    )
    await coordinator.tick("milestone_run")
    await coordinator.tick("milestone_run")
    interrupted = await coordinator.tick("milestone_run")
    assert interrupted["state"] == "SHORTLISTED" and interrupted["next_rank"] == 1
    await coordinator.tick("milestone_run")
    assert len(generations) == 2 and generations[0] != generations[1]


@pytest.mark.asyncio
async def test_bounded_verifier_checkpoints_are_persisted_before_generation_completion(prepared_storage):
    import hashlib

    storage, _, tmp_path = prepared_storage
    binding_seen = {}

    async def launcher(binding, _yaml):
        binding_seen.update(binding)
        return {"nautilus_run_id": "naut_complete", "artifact_dir": str(tmp_path / "complete")}

    async def bounded(_row, _intent):
        return {
            "sealed_window": {"selector": "screening-signal-trailing-7d/v1", "date_from": "2026-01-01", "date_to": "2026-01-03", "sealed_window_sha256": "s" * 64},
            "price_evidence": {"evidence_sha256": "p" * 64},
            "economics_preflight": {"accepted": True, "receipt_sha256": "e" * 64},
        }

    def checkpoint(day_index, start, end, previous):
        body = {"generation_id": binding_seen["generation_id"], "day_index": day_index, "interval_from": start, "interval_to": end, "progress": {"completed_day_count": day_index + 1}, "previous_sha256": previous}
        digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        return body | {"checkpoint_sha256": digest}

    def verifier(*_):
        first = checkpoint(0, "2026-01-01", "2026-01-02", None)
        second = checkpoint(1, "2026-01-02", "2026-01-03", first["checkpoint_sha256"])
        return {"accepted": True, "result_class": "VALIDATED", "checkpoint_count": 2, "checkpoints": [first, second], "receipt_sha256": "r" * 64, "metrics": {"profit_factor": 1.2, "total_trades": 100}}

    coordinator = MilestoneCoordinator(storage, launcher=launcher, verifier=verifier, bounded_profile=True, bounded_preflight=bounded)
    await coordinator.tick("milestone_run")
    await coordinator.tick("milestone_run")
    terminal = await coordinator.tick("milestone_run")

    assert terminal["state"] == "VALIDATED"
    generation = await storage._db._conn.execute_fetchall(
        "SELECT status FROM fresh_replay_generations WHERE generation_id=?", (binding_seen["generation_id"],)
    )
    assert generation[0][0] == "COMPLETE"


def test_binding_uses_exact_identity_and_nonfinancial_economics():
    # Pure identity behavior is covered here without starting a process.
    yaml_content = "name: a\ndirection: LONG\nentry: {all: [{indicator: cvd}]}\n"
    assert len(canonical_yaml_sha256(yaml_content)) == 64
    assert len(diversity_fingerprint(yaml_content)) == 64


async def _bounded_dispatch(_row, _intent):
    return {
        "sealed_window": {
            "selector": "screening-signal-trailing-7d/v1",
            "date_from": "2026-01-13",
            "date_to": "2026-01-20",
            "sealed_window_sha256": "s" * 64,
        },
        "price_evidence": {"evidence_sha256": "p" * 64},
        "economics_preflight": {"accepted": True, "receipt_sha256": "e" * 64},
    }


@pytest.mark.asyncio
async def test_dispatch_crash_before_spawn_reclaims_same_durable_attempt(prepared_storage):
    storage, _, tmp_path = prepared_storage
    await MilestoneCoordinator(storage, launcher=None, verifier=None).tick("milestone_run")
    launches = 0
    original_claim = storage.claim_validation_dispatch

    async def crash_after_claim(*args, **kwargs):
        await original_claim(*args, **kwargs)
        raise RuntimeError("crash-after-claim")

    storage.claim_validation_dispatch = crash_after_claim
    coordinator = MilestoneCoordinator(
        storage,
        launcher=lambda *_: None,
        verifier=None,
        bounded_profile=True,
        bounded_preflight=_bounded_dispatch,
        dispatch_owner="crashed-owner",
        dispatch_lease_seconds=0,
    )
    with pytest.raises(RuntimeError, match="crash-after-claim"):
        await coordinator.tick("milestone_run")
    attempts = await storage.get_validation_attempts("milestone_run")
    assert len(attempts) == 1 and attempts[0]["status"] == "DISPATCHING"
    assert attempts[0]["expected_binding"]["generation_id"].startswith("freshgen_")
    assert attempts[0]["expected_binding"]["dispatch_id"] == attempts[0]["dispatch_id"]

    storage.claim_validation_dispatch = original_claim

    async def launcher(binding, _yaml):
        nonlocal launches
        launches += 1
        return {
            "nautilus_run_id": f"naut_{binding['dispatch_id']}",
            "artifact_dir": str(tmp_path / binding["dispatch_id"]),
        }

    restarted = MilestoneCoordinator(
        storage,
        launcher=launcher,
        verifier=None,
        dispatch_owner="restart-owner",
        dispatch_lease_seconds=0,
    )
    state = await restarted.tick("milestone_run")
    assert state["state"] == "VALIDATING" and launches == 1
    assert len(await storage.get_validation_attempts("milestone_run")) == 1


@pytest.mark.asyncio
async def test_post_spawn_pre_record_crash_recovers_identity_without_second_process(
    prepared_storage,
):
    storage, _, tmp_path = prepared_storage
    await MilestoneCoordinator(storage, launcher=None, verifier=None).tick("milestone_run")
    actual_spawns: set[str] = set()

    async def idempotent_launcher(binding, _yaml):
        actual_spawns.add(binding["dispatch_id"])
        return {
            "nautilus_run_id": f"naut_{binding['dispatch_id']}",
            "artifact_dir": str(tmp_path / binding["dispatch_id"]),
        }

    original_record = storage.record_attempt_dispatch
    record_calls = 0

    async def crash_first_record(*args, **kwargs):
        nonlocal record_calls
        record_calls += 1
        if record_calls == 1:
            raise RuntimeError("crash-after-spawn")
        return await original_record(*args, **kwargs)

    storage.record_attempt_dispatch = crash_first_record
    first = MilestoneCoordinator(
        storage,
        launcher=idempotent_launcher,
        verifier=None,
        bounded_profile=True,
        bounded_preflight=_bounded_dispatch,
        dispatch_owner="first-owner",
        dispatch_lease_seconds=0,
    )
    with pytest.raises(RuntimeError, match="crash-after-spawn"):
        await first.tick("milestone_run")

    restarted = MilestoneCoordinator(
        storage,
        launcher=idempotent_launcher,
        verifier=None,
        dispatch_owner="restart-owner",
        dispatch_lease_seconds=0,
    )
    state = await restarted.tick("milestone_run")
    attempts = await storage.get_validation_attempts("milestone_run")
    assert state["state"] == "VALIDATING"
    assert len(actual_spawns) == 1 and len(attempts) == 1
    assert attempts[0]["nautilus_run_id"] == f"naut_{attempts[0]['dispatch_id']}"


@pytest.mark.asyncio
async def test_concurrent_ticks_dispatch_only_one_external_process(prepared_storage):
    storage, _, tmp_path = prepared_storage
    await MilestoneCoordinator(storage, launcher=None, verifier=None).tick("milestone_run")
    entered = asyncio.Event()
    release = asyncio.Event()
    launches = 0

    async def launcher(binding, _yaml):
        nonlocal launches
        launches += 1
        entered.set()
        await release.wait()
        return {
            "nautilus_run_id": f"naut_{binding['dispatch_id']}",
            "artifact_dir": str(tmp_path / binding["dispatch_id"]),
        }

    coordinator = MilestoneCoordinator(
        storage,
        launcher=launcher,
        verifier=None,
        bounded_profile=True,
        bounded_preflight=_bounded_dispatch,
        dispatch_owner="concurrent-owner",
        dispatch_lease_seconds=30,
    )
    first = asyncio.create_task(coordinator.tick("milestone_run"))
    await entered.wait()
    second = await coordinator.tick("milestone_run")
    assert second["state"] == "DISPATCHING" and launches == 1
    release.set()
    assert (await first)["state"] == "VALIDATING"
    assert len(await storage.get_validation_attempts("milestone_run")) == 1


@pytest.mark.asyncio
async def test_concurrent_preflights_seal_one_generation_and_attempt(prepared_storage):
    storage, _, tmp_path = prepared_storage
    await MilestoneCoordinator(storage, launcher=None, verifier=None).tick("milestone_run")
    preflights = 0
    both_ready = asyncio.Event()
    launches = 0

    async def bounded(row, intent):
        nonlocal preflights
        preflights += 1
        if preflights == 2:
            both_ready.set()
        await both_ready.wait()
        return await _bounded_dispatch(row, intent)

    async def launcher(binding, _yaml):
        nonlocal launches
        launches += 1
        return {
            "nautilus_run_id": f"naut_{binding['dispatch_id']}",
            "artifact_dir": str(tmp_path / binding["dispatch_id"]),
        }

    first = MilestoneCoordinator(
        storage,
        launcher=launcher,
        verifier=None,
        bounded_profile=True,
        bounded_preflight=bounded,
        dispatch_owner="preflight-a",
    )
    second = MilestoneCoordinator(
        storage,
        launcher=launcher,
        verifier=None,
        bounded_profile=True,
        bounded_preflight=bounded,
        dispatch_owner="preflight-b",
    )
    await asyncio.gather(
        first.tick("milestone_run"),
        second.tick("milestone_run"),
    )
    generations = await storage._db._conn.execute_fetchall(
        "SELECT generation_id,status FROM fresh_replay_generations"
    )
    assert preflights == 2
    assert launches == 1
    assert len(await storage.get_validation_attempts("milestone_run")) == 1
    assert len(generations) == 1 and generations[0][1] == "RUNNING"


@pytest.mark.asyncio
async def test_launcher_exception_rejects_dispatch_claim_without_duplicate(prepared_storage):
    storage, _, _ = prepared_storage
    await MilestoneCoordinator(storage, launcher=None, verifier=None).tick("milestone_run")

    async def launcher(*_):
        raise OSError("launcher unavailable")

    coordinator = MilestoneCoordinator(
        storage,
        launcher=launcher,
        verifier=None,
        bounded_profile=True,
        bounded_preflight=_bounded_dispatch,
        dispatch_owner="launcher-error-owner",
    )
    state = await coordinator.tick("milestone_run")
    attempts = await storage.get_validation_attempts("milestone_run")
    generations = await storage._db._conn.execute_fetchall(
        "SELECT generation_id,status FROM fresh_replay_generations"
    )
    assert state["state"] == "SHORTLISTED"
    assert len(attempts) == 1 and attempts[0]["status"] == "REJECTED"
    assert attempts[0]["receipt"]["error"] == "OSError"
    assert len(generations) == 1 and generations[0][1] == "SUPERSEDED"


@pytest.mark.asyncio
async def test_live_pending_reconcile(prepared_storage):
    storage, _, tmp_path = prepared_storage
    launches = 0
    verifier_calls = 0

    async def launcher(_binding, _yaml):
        nonlocal launches
        launches += 1
        return {"nautilus_run_id": "naut_live", "artifact_dir": str(tmp_path / "live")}

    first = MilestoneCoordinator(storage, launcher=launcher, verifier=lambda *_: None)
    await first.tick("milestone_run")
    await first.tick("milestone_run")
    before = (await storage.get_active_validation_attempt("milestone_run"))["expected_binding"]

    def live_recovery(attempt):
        assert attempt["expected_binding"] == before
        return {"terminal": False, "artifact_dir": attempt["artifact_dir"]}

    def verifier(*_):
        nonlocal verifier_calls
        verifier_calls += 1
        return {"accepted": True, "result_class": "VALIDATED", "receipt_sha256": "r" * 64, "metrics": {"profit_factor": 1.2, "total_trades": 100}}

    recovered = MilestoneCoordinator(
        storage, launcher=launcher, verifier=verifier, recovery=live_recovery
    )
    live = await recovered.tick("milestone_run")
    assert live["state"] == "VALIDATING"
    assert launches == 1 and verifier_calls == 0
    assert (await storage.get_active_validation_attempt("milestone_run"))["expected_binding"] == before

    recovered._recovery = lambda _attempt: {"terminal": True}
    terminal = await recovered.tick("milestone_run")
    assert terminal["state"] == "VALIDATED"
    assert verifier_calls == 1


@pytest.mark.skipif(os.name != "nt", reason="Windows process API")
@pytest.mark.asyncio
async def test_restart_access_denied_preserves_durable_attempt(prepared_storage, monkeypatch):
    from backend_nautilus.api import fresh_run_artifacts as artifacts

    storage, _, tmp_path = prepared_storage
    launcher = AsyncMock(return_value={
        "nautilus_run_id": "naut_access_denied",
        "artifact_dir": str(tmp_path / "fresh" / "naut_access_denied"),
    })
    first = MilestoneCoordinator(storage, launcher=launcher, verifier=None)
    await first.tick("milestone_run")
    assert (await first.tick("milestone_run"))["state"] == "VALIDATING"
    attempt = await storage.get_active_validation_attempt("milestone_run")
    run_dir = prepare_fresh_artifacts(
        result_root=tmp_path / "fresh", nautilus_run_id=attempt["nautilus_run_id"],
        expected_binding=attempt["expected_binding"],
        yaml_content=(await storage.get_shortlist("milestone_run"))[0]["yaml_content"],
        argv=["nautilus", "fresh"], process_identity={"pid": 8123, "started_at_ns": 4567},
    )
    before_hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in run_dir.iterdir()}
    before_attempts = await storage.get_validation_attempts("milestone_run")
    launcher.reset_mock()
    verifier = MagicMock()
    opened = []
    def denied(pid):
        opened.append(pid)
        return None, 5
    monkeypatch.setattr(artifacts, "_open_windows_process", denied)
    restarted = MilestoneCoordinator(storage, launcher=launcher, verifier=verifier, recovery=recover_fresh_attempt)
    for _ in range(2):
        assert (await restarted.tick("milestone_run"))["state"] == "VALIDATING"
        assert await storage.get_validation_attempts("milestone_run") == before_attempts
        assert {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in run_dir.iterdir()} == before_hashes
    assert opened == [8123, 8123]
    launcher.assert_not_called()
    verifier.assert_not_called()


@pytest.mark.asyncio
async def test_late_terminal_fresh_artifacts_are_reconciled_without_relaunch(
    prepared_storage,
):
    """A dead Fresh child may publish terminal artifacts after a restart begins."""
    storage, _, tmp_path = prepared_storage
    launches = 0

    async def launcher(_binding, _yaml):
        nonlocal launches
        launches += 1
        return {
            "nautilus_run_id": "naut_late_terminal",
            "artifact_dir": str(tmp_path / "fresh-artifacts" / "naut_late_terminal"),
        }

    coordinator = MilestoneCoordinator(storage, launcher=launcher, verifier=lambda *_: None)
    await coordinator.tick("milestone_run")
    await coordinator.tick("milestone_run")
    attempt = await storage.get_active_validation_attempt("milestone_run")
    assert attempt is not None and attempt["status"] == "RUNNING"

    run_dir = prepare_fresh_artifacts(
        result_root=tmp_path / "fresh-artifacts",
        nautilus_run_id=attempt["nautilus_run_id"],
        expected_binding=attempt["expected_binding"],
        yaml_content=(await storage.get_shortlist("milestone_run"))[0]["yaml_content"],
        argv=["nautilus", "fresh"],
        process_identity={"pid": 8123, "started_at_ns": 4567},
    )
    bind_fresh_process_identity(run_dir, pid=8123, started_at_ns=4567)
    finalize_fresh_artifacts(
        run_dir,
        status="done",
        metrics={"result_class": "VALIDATED", "profit_factor": 1.2, "total_trades": 100},
        fidelity_gate={
            "sha256": attempt["expected_binding"]["fidelity_gate_sha256"],
            "status": "passed",
        },
        process_identity={"pid": 8123, "started_at_ns": 4567},
    )

    restarted = MilestoneCoordinator(
        storage,
        launcher=launcher,
        verifier=verify_fresh_artifacts,
        recovery=recover_fresh_attempt,
    )
    state = await restarted.tick("milestone_run")

    assert state["state"] == "VALIDATED"
    assert launches == 1
    assert (await storage.get_active_validation_attempt("milestone_run")) is None


def test_stale_fidelity_preflight_reports_config_error(monkeypatch):
    from backend.api import generator_routes as routes
    from backend.generator.models import LLMRunConfig
    from unittest.mock import MagicMock

    monkeypatch.setattr(routes, "_get_nautilus_venv_python", lambda: "python")
    monkeypatch.setattr(routes, "_fidelity_gate_ready", lambda: False, raising=False)
    monkeypatch.setattr(routes, "_milestone_coordinator", MagicMock())
    monkeypatch.setattr(LLMRunConfig, "validate", lambda self: [])
    body = routes.LLMRunBody(strategy_brief="Order-flow scalping", run_config={"date_from": "2026-03-01", "date_to": "2026-03-10"})
    result = routes._preflight_launch_checks(body)
    assert "Fidelity gates summary stale/untested; run scripts/run_fidelity_gates.py" in result["config_errors"]


@pytest.mark.asyncio
async def test_stale_fidelity_public_preflight_is_not_ready(monkeypatch):
    from backend.api import generator_routes as routes
    from backend.generator.models import LLMRunConfig
    from backend.llm import factory
    monkeypatch.setattr(routes, "_get_nautilus_venv_python", lambda: "python")
    monkeypatch.setattr(routes, "_fidelity_gate_ready", lambda: False)
    monkeypatch.setattr(routes, "_ensure_nautilus_cache_coverage_or_400", lambda *a, **k: None)
    monkeypatch.setattr(routes, "_milestone_coordinator", object())
    monkeypatch.setattr(routes, "_engine", None)
    monkeypatch.setattr(LLMRunConfig, "validate", lambda self: [])
    monkeypatch.setattr(factory, "list_available_providers", lambda: [{"provider": "opencode_zen", "configured": True}])
    body = routes.LLMRunBody(strategy_brief="Order-flow scalping", run_config={"date_from": "2026-03-01", "date_to": "2026-03-10"}, designer={"provider": "opencode_zen", "model": "gpt-6.1-sol"})
    result = await routes._llm_launch_preflight_route(body)
    assert result["ready"] is False
    assert "Fidelity gates summary stale/untested; run scripts/run_fidelity_gates.py" in result["launch"]["config_errors"]


@pytest.mark.asyncio
async def test_retry_validated_after_restart_commits_once(prepared_storage):
    storage, _, tmp_path = prepared_storage
    launches = 0
    async def launcher(_binding, _yaml):
        nonlocal launches
        launches += 1
        return {"nautilus_run_id": f"naut_{launches}", "artifact_dir": str(tmp_path / str(launches))}
    def interrupted(_attempt):
        raise FreshDispatchOrphaned("process died")
    coordinator = MilestoneCoordinator(storage, launcher=launcher, verifier=None, recovery=interrupted)
    await coordinator.tick("milestone_run")
    await coordinator.tick("milestone_run")
    await coordinator.tick("milestone_run")
    receipt = {"accepted": True, "result_class": "VALIDATED", "receipt_sha256": "a" * 64, "metrics": {"profit_factor": 1.2, "total_trades": 100}}
    restarted = MilestoneCoordinator(storage, launcher=launcher, verifier=lambda *_: receipt)
    await restarted.tick("milestone_run")
    state = await restarted.tick("milestone_run")
    candidate = await storage.get_validated_candidate("milestone_run")
    assert state["state"] == "VALIDATED" and candidate is not None
    assert (await restarted.tick("milestone_run"))["validated_candidate_id"] == candidate["candidate_id"]
    assert launches == 2
    assert len([a for a in await storage.get_validation_attempts("milestone_run") if a["status"] == "ACCEPTED"]) == 1


@pytest.mark.asyncio
async def test_stale_fidelity_launch_rejected_before_admission(monkeypatch):
    from backend.api import generator_routes as routes
    from fastapi import HTTPException
    monkeypatch.setattr(routes, "_milestone_coordinator", object())
    monkeypatch.setattr(routes, "_fidelity_gate_ready", lambda: False)
    with pytest.raises(HTTPException) as exc:
        await routes.start_screening_milestone(routes.MilestoneRunBody(strategy_brief="Order-flow scalping"))
    assert exc.value.status_code == 400
    assert exc.value.detail == "Fidelity gates summary stale/untested; run scripts/run_fidelity_gates.py"


@pytest.mark.asyncio
@pytest.mark.parametrize("warning", ["gate_summary_stale: expired", ""])
async def test_stale_fidelity_completion_stops_without_relaunch(prepared_storage, warning):
    storage, _, tmp_path = prepared_storage
    launches = 0

    async def launcher(_binding, _yaml):
        nonlocal launches
        launches += 1
        return {"nautilus_run_id": "naut_stale", "artifact_dir": str(tmp_path / "fresh" / "naut_stale")}

    coordinator = MilestoneCoordinator(storage, launcher=launcher, verifier=verify_fresh_artifacts)
    await coordinator.tick("milestone_run")
    await coordinator.tick("milestone_run")
    attempt = await storage.get_active_validation_attempt("milestone_run")
    run_dir = prepare_fresh_artifacts(
        result_root=tmp_path / "fresh", nautilus_run_id=attempt["nautilus_run_id"],
        expected_binding=attempt["expected_binding"],
        yaml_content=(await storage.get_shortlist("milestone_run"))[0]["yaml_content"],
        argv=["nautilus", "fresh"], process_identity={"pid": 8123, "started_at_ns": 4567},
    )
    bind_fresh_process_identity(run_dir, pid=8123, started_at_ns=4567)
    finalize_fresh_artifacts(
        run_dir, status="done", metrics={"result_class": "EXPERIMENTAL", "gate_status": "untested",
            "gate_metadata": {"gate_status": "untested", "warning": warning}},
        fidelity_gate={"sha256": attempt["expected_binding"]["fidelity_gate_sha256"], "status": "passed"},
        process_identity={"pid": 8123, "started_at_ns": 4567},
    )
    state = await coordinator.tick("milestone_run")
    assert state["state"] in {"FAILED", "BLOCKED"}
    assert state["terminal_reason"] == "fidelity_gates_stale"
    assert state["next_rank"] == 1
    assert await storage.get_validated_candidate("milestone_run") is None
    await coordinator.tick("milestone_run")
    assert launches == 1


@pytest.mark.asyncio
async def test_orphan_retries_are_bounded_across_coordinator_restart(prepared_storage):
    storage, _, tmp_path = prepared_storage
    launches = 0

    async def launcher(_binding, _yaml):
        nonlocal launches
        launches += 1
        return {"nautilus_run_id": f"naut_{launches}", "artifact_dir": str(tmp_path / str(launches))}

    def orphaned(_attempt):
        raise FreshDispatchOrphaned("process died")

    coordinator = MilestoneCoordinator(storage, launcher=launcher, verifier=None, recovery=orphaned)
    await coordinator.tick("milestone_run")
    for _ in range(3):
        await coordinator.tick("milestone_run")
        coordinator = MilestoneCoordinator(storage, launcher=launcher, verifier=None, recovery=orphaned)
        state = await coordinator.tick("milestone_run")
    assert state["state"] in {"FAILED", "BLOCKED"}
    assert state["terminal_reason"] == "validation_retries_exhausted"
    assert state["next_rank"] == 1
    assert await storage.get_validated_candidate("milestone_run") is None
    await coordinator.tick("milestone_run")
    assert launches == 3


@pytest.mark.asyncio
@pytest.mark.parametrize('pf,haircut,trades,expected_reason', [
    (0.17, None, 13, 'fresh_replay_below_targets: PF 0.17 < 1.00'),
    (1.20, None, 4, 'fresh_replay_below_targets: trades 4 < 5'),
    (1.00, None, 5, None),
    (1.03, 0.99, 24, 'fresh_replay_below_targets: PF 0.99 < 1.00'),
])
async def test_fresh_replay_targets_control_milestone(prepared_storage, monkeypatch, pf, haircut, trades, expected_reason):
    storage, _, tmp_path = prepared_storage
    original = storage.get_llm_run_config
    async def config(run_id):
        run = await original(run_id)
        run.date_from, run.date_to = '2026-01-01', '2026-02-10'
        run.fitness_targets = {'min_pf': 1.0, 'min_trades': 10}
        return run
    monkeypatch.setattr(storage, 'get_llm_run_config', config)
    launches = []
    async def launcher(binding, _yaml):
        launches.append(binding['strategy_id'])
        return {'nautilus_run_id': f'naut_{len(launches)}', 'artifact_dir': str(tmp_path / str(len(launches)))}
    receipt = {'accepted': True, 'result_class': 'VALIDATED', 'receipt_sha256': 'a' * 64,
               'metrics': {'profit_factor': pf, 'total_trades': trades}}
    if haircut is not None:
        receipt['metrics']['profit_factor_haircut'] = haircut
    coordinator = MilestoneCoordinator(storage, launcher=launcher, verifier=lambda *_: receipt)
    await coordinator.tick('milestone_run')
    await coordinator.tick('milestone_run')
    state = await coordinator.tick('milestone_run')
    attempts = await storage.get_validation_attempts('milestone_run')
    if expected_reason:
        assert state['state'] == 'SHORTLISTED' and state['next_rank'] == 2
        assert attempts[0]['status'] == 'REJECTED'
        assert attempts[0]['receipt']['reason'] == expected_reason
        assert await storage.get_validated_candidate('milestone_run') is None
        await coordinator.tick('milestone_run')
        assert len(launches) == 2 and launches[0] != launches[1]
    else:
        assert state['state'] == 'VALIDATED'
        assert attempts[0]['status'] == 'ACCEPTED'
        assert await storage.get_validated_candidate('milestone_run') is not None


@pytest.mark.asyncio
@pytest.mark.parametrize('configured,trades,expected', [(0, 4, 5), (60, 10, 11), (60, 11, None)])
async def test_fresh_activity_floor_scales_run_target(prepared_storage, monkeypatch, configured, trades, expected):
    storage, _, tmp_path = prepared_storage
    original = storage.get_llm_run_config
    async def config(run_id):
        run = await original(run_id)
        run.date_from, run.date_to = '2026-01-01', '2026-02-10'
        run.fitness_targets = {'min_trades': configured}
        return run
    monkeypatch.setattr(storage, 'get_llm_run_config', config)
    async def launcher(*_):
        return {'nautilus_run_id': 'naut_floor', 'artifact_dir': str(tmp_path / 'floor')}
    receipt = {'accepted': True, 'result_class': 'VALIDATED', 'receipt_sha256': 'a' * 64,
               'metrics': {'profit_factor': 1.0, 'total_trades': trades}}
    coordinator = MilestoneCoordinator(storage, launcher=launcher, verifier=lambda *_: receipt)
    await coordinator.tick('milestone_run')
    await coordinator.tick('milestone_run')
    state = await coordinator.tick('milestone_run')
    if expected is None:
        assert state['state'] == 'VALIDATED'
    else:
        assert state['state'] == 'SHORTLISTED' and state['next_rank'] == 2
        attempt, = await storage.get_validation_attempts('milestone_run')
        assert attempt['receipt']['reason'] == f'fresh_replay_below_targets: trades {trades} < {expected}'
        assert attempt['receipt']['verified_receipt'] == receipt


@pytest.mark.asyncio
async def test_low_pf_explicit_rejection_still_advances_rank(prepared_storage):
    storage, _, tmp_path = prepared_storage
    async def launcher(_binding, _yaml):
        return {'nautilus_run_id': 'naut_low_pf', 'artifact_dir': str(tmp_path / 'low-pf')}
    receipt = {'accepted': False, 'result_class': 'EXPERIMENTAL', 'profit_factor': 0.17}
    coordinator = MilestoneCoordinator(storage, launcher=launcher, verifier=lambda *_: receipt)
    await coordinator.tick('milestone_run')
    await coordinator.tick('milestone_run')
    state = await coordinator.tick('milestone_run')
    attempt, = await storage.get_validation_attempts('milestone_run')
    assert state['state'] == 'SHORTLISTED' and state['next_rank'] == 2
    assert attempt['status'] == 'REJECTED' and attempt['receipt'] == receipt
    assert await storage.get_validated_candidate('milestone_run') is None


@pytest.mark.asyncio
async def test_unrelated_dispatch_http_conflict_still_rejects(prepared_storage, monkeypatch):
    from fastapi import HTTPException
    from backend.generator import milestone_runtime
    storage, _, _ = prepared_storage
    async def conflict(*_args, **_kwargs):
        raise HTTPException(status_code=409, detail='Fresh dispatch identity conflict')
    monkeypatch.setattr(milestone_runtime, 'run_backtest', conflict)
    coordinator = MilestoneCoordinator(storage, launcher=milestone_runtime.launch_fresh, verifier=None)
    await coordinator.tick('milestone_run')
    state = await coordinator.tick('milestone_run')
    attempt, = await storage.get_validation_attempts('milestone_run')
    assert state['state'] == 'SHORTLISTED' and state['next_rank'] == 2
    assert attempt['status'] == 'REJECTED'


@pytest.mark.asyncio
async def test_dispatch_orphan_is_a_bounded_durable_retry(prepared_storage, monkeypatch):
    from backend.generator.milestone_runtime import launch_fresh
    from backend_nautilus.api import backtest_routes as api, fresh_run_artifacts as art

    storage, _, _ = prepared_storage
    def orphan(*args, **kwargs):
        raise art.FreshDispatchOrphaned('dead child')
    monkeypatch.setattr(art, 'recover_fresh_dispatch', orphan)
    monkeypatch.setattr(api, '_check_data_available', lambda *args: ['day'])
    monkeypatch.setattr(api, '_validate_yaml_content_static', lambda *args: {'valid': True, 'strategy_name': 'test'})
    coordinator = MilestoneCoordinator(storage, launcher=launch_fresh, verifier=None)
    await coordinator.tick('milestone_run')
    for number in range(1, 4):
        state = await coordinator.tick('milestone_run')
        attempts = await storage.get_validation_attempts('milestone_run')
        assert len(attempts) == number
        assert attempts[-1]['status'] == 'INTERRUPTED'
        assert attempts[-1]['receipt'] == {'interrupted': True, 'message': 'dead child'}
        assert state['next_rank'] == 1
        assert state['state'] == ('FAILED' if number == 3 else 'SHORTLISTED')
        coordinator = MilestoneCoordinator(storage, launcher=launch_fresh, verifier=None)
    assert state['terminal_reason'] == 'validation_retries_exhausted'
    assert await storage.get_validated_candidate('milestone_run') is None


@pytest.mark.asyncio
async def test_orphaned_fresh_recovery_replays_the_same_bound_candidate(prepared_storage):
    storage, _, tmp_path = prepared_storage

    async def launcher(_binding, _yaml):
        return {"nautilus_run_id": "naut_orphan", "artifact_dir": str(tmp_path / "orphan")}

    first = MilestoneCoordinator(storage, launcher=launcher, verifier=None)
    await first.tick("milestone_run")
    await first.tick("milestone_run")
    binding = (await storage.get_active_validation_attempt("milestone_run"))["expected_binding"]

    def orphaned(_attempt):
        raise FreshDispatchOrphaned("durable process identity is no longer live")

    recovered = MilestoneCoordinator(
        storage, launcher=launcher, verifier=None, recovery=orphaned
    )
    assert (await recovered.tick("milestone_run"))["state"] == "SHORTLISTED"
    assert (await recovered.tick("milestone_run"))["state"] == "VALIDATING"
    replay = await storage.get_active_validation_attempt("milestone_run")
    assert replay["expected_binding"] | {"dispatch_id": None} == binding | {"dispatch_id": None}
    assert replay["expected_binding"]["dispatch_id"] != binding["dispatch_id"]



@pytest.mark.asyncio
async def test_stale_evidence_reconciles_but_never_claims_fresh(prepared_storage):
    storage, _, _ = prepared_storage
    ready = False
    launcher = AsyncMock(return_value={"nautilus_run_id": "r", "artifact_dir": "a"})
    coordinator = MilestoneCoordinator(storage, launcher=launcher, verifier=None, fresh_ready=lambda: ready)
    # Completed Generator can build a shortlist even while evidence is stale.
    assert (await coordinator.tick("milestone_run"))["state"] == "SHORTLISTED"
    before = await storage.get_milestone("milestone_run")
    for _ in range(3):
        assert await coordinator.tick("milestone_run") == before
    assert await storage.get_validation_attempts("milestone_run") == []
    launcher.assert_not_called()
    ready = True
    await coordinator.tick("milestone_run")
    launcher.assert_awaited_once()


@pytest.mark.asyncio
async def test_stale_evidence_does_not_claim_dispatching_attempt():
    storage = MagicMock()
    storage.get_milestone = AsyncMock(return_value={"state": "DISPATCHING"})
    storage.claim_active_validation_dispatch = AsyncMock()
    coordinator = MilestoneCoordinator(storage, launcher=AsyncMock(), verifier=None, fresh_ready=lambda: False)
    assert (await coordinator.tick("r"))["state"] == "DISPATCHING"
    storage.claim_active_validation_dispatch.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("completed,dead", [(False, False), (True, False), (False, True)])
async def test_stale_dispatch_recovers_existing_artifacts(prepared_storage, monkeypatch, completed, dead):
    from backend_nautilus.api import backtest_routes, fresh_run_artifacts as artifacts

    storage, _, tmp_path = prepared_storage
    monkeypatch.setattr(backtest_routes, "_RESULTS_DIR", tmp_path)
    monkeypatch.setattr(artifacts, "_pid_is_alive", lambda *args, **kwargs: artifacts.ProcessLiveness.DEAD if dead else artifacts.ProcessLiveness.ALIVE)
    await MilestoneCoordinator(storage, launcher=None, verifier=None).tick("milestone_run")
    async def spawned(binding, yaml_content):
        run_id = f"naut_{binding['dispatch_id']}"
        run_dir = prepare_fresh_artifacts(
            result_root=tmp_path / "fresh-artifacts", nautilus_run_id=run_id,
            expected_binding=binding, yaml_content=yaml_content, argv=["fresh"],
            process_identity={"pid": 8123, "started_at_ns": 4567},
        )
        if completed:
            finalize_fresh_artifacts(run_dir, status="done", metrics={},
                fidelity_gate={"sha256": binding["fidelity_gate_sha256"], "status": "passed"},
                process_identity={"pid": 8123, "started_at_ns": 4567})
        return {"nautilus_run_id": run_id, "artifact_dir": str(run_dir)}
    original_record = storage.record_attempt_dispatch
    storage.record_attempt_dispatch = AsyncMock(side_effect=RuntimeError("crash"))
    first = MilestoneCoordinator(storage, launcher=spawned, verifier=None, dispatch_lease_seconds=0)
    with pytest.raises(RuntimeError, match="crash"):
        await first.tick("milestone_run")
    storage.record_attempt_dispatch = original_record
    launcher = AsyncMock()
    verifier = MagicMock(return_value=None)
    restarted = MilestoneCoordinator(storage, launcher=launcher, verifier=verifier,
        recovery=recover_fresh_attempt, fresh_ready=lambda: False, dispatch_lease_seconds=0)
    state = await restarted.tick("milestone_run")
    attempts = await storage.get_validation_attempts("milestone_run")
    if dead:
        assert state["state"] == "SHORTLISTED"
        assert len(attempts) == 1 and attempts[0]["status"] == "INTERRUPTED"
        launcher.assert_not_awaited()
        return
    assert state["state"] == "VALIDATING"
    assert len(attempts) == 1 and attempts[0]["status"] == "RUNNING"
    assert (await restarted.tick("milestone_run"))["state"] == "VALIDATING"
    assert verifier.call_count == int(completed)
    launcher.assert_not_awaited()


@pytest.mark.asyncio
async def test_stale_dispatch_without_artifacts_waits(prepared_storage, monkeypatch):
    from backend_nautilus.api import backtest_routes
    storage, _, tmp_path = prepared_storage
    monkeypatch.setattr(backtest_routes, "_RESULTS_DIR", tmp_path)
    await MilestoneCoordinator(storage, launcher=None, verifier=None).tick("milestone_run")
    storage.record_attempt_dispatch = AsyncMock(side_effect=RuntimeError("crash"))
    first = MilestoneCoordinator(storage, launcher=AsyncMock(return_value={"nautilus_run_id": "r", "artifact_dir": "a"}), verifier=None, dispatch_lease_seconds=0)
    with pytest.raises(RuntimeError, match="crash"):
        await first.tick("milestone_run")
    before = await storage.get_validation_attempts("milestone_run")
    launcher = AsyncMock()
    restarted = MilestoneCoordinator(storage, launcher=launcher, verifier=None,
        recovery=recover_fresh_attempt, fresh_ready=lambda: False, dispatch_lease_seconds=0)
    assert (await restarted.tick("milestone_run"))["state"] == "DISPATCHING"
    assert await storage.get_validation_attempts("milestone_run") == before
    launcher.assert_not_awaited()


@pytest.mark.asyncio
async def test_stale_evidence_reconciles_failed_generator():
    from types import SimpleNamespace
    storage = MagicMock()
    storage.get_milestone = AsyncMock(side_effect=[{"state": "GENERATING"}, {"state": "EXHAUSTED"}])
    storage.get_llm_run_config = AsyncMock(return_value=SimpleNamespace(status="error"))
    storage.mark_milestone_exhausted = AsyncMock()
    launcher = AsyncMock()
    coordinator = MilestoneCoordinator(storage, launcher=launcher, verifier=None, fresh_ready=lambda: False)
    assert (await coordinator.tick("r"))["state"] == "EXHAUSTED"
    storage.mark_milestone_exhausted.assert_awaited_once_with("r", "generator_error")
    launcher.assert_not_called()
