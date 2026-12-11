"""Synthetic fresh-output publication through the real milestone decision."""
import json

import pytest

from backend.tests.generator.test_p0_5_coordinator import prepared_storage  # noqa: F401
from backend.generator.milestone_coordinator import MilestoneCoordinator
from backend_nautilus.api.fresh_run_artifacts import (
    ArtifactVerificationError, prepare_fresh_artifacts,
    publish_fresh_completion_from_output, verify_fresh_artifacts,
)


@pytest.mark.asyncio
@pytest.mark.parametrize('case,expected', [
    ('loss_free', None),
    ('missing_pf', 'missing or invalid PF/trades'),
    ('zero_trades', 'trades 0 <'),
    ('finite_low', 'PF 0.50 <'),
    ('finite_pass', None),
    ('tampered', 'artifact hash mismatch: metrics.json'),
])
async def test_real_fresh_publication_and_coordinator(prepared_storage, monkeypatch, case, expected):
    storage, _, tmp_path = prepared_storage
    original = storage.get_llm_run_config

    async def config(run_id):
        run = await original(run_id)
        run.date_from, run.date_to = '2026-01-01', '2026-02-10'
        run.fitness_targets = {'min_pf': 1.0, 'min_trades': 10}
        return run

    monkeypatch.setattr(storage, 'get_llm_run_config', config)

    async def launcher(*_):
        return {'nautilus_run_id': 'naut_proof', 'artifact_dir': str(tmp_path / 'fresh' / 'naut_proof')}

    coordinator = MilestoneCoordinator(storage, launcher=launcher, verifier=verify_fresh_artifacts)
    await coordinator.tick('milestone_run')
    await coordinator.tick('milestone_run')
    attempt = await storage.get_active_validation_attempt('milestone_run')
    binding = attempt['expected_binding']
    yaml = (await storage.get_shortlist('milestone_run'))[0]['yaml_content']
    run_dir = prepare_fresh_artifacts(
        result_root=tmp_path / 'fresh', nautilus_run_id='naut_proof',
        expected_binding=binding, yaml_content=yaml, argv=['synthetic-replay'],
        process_identity={'pid': 8123, 'started_at_ns': 4567},
    )
    metrics = {
        'result_class': 'VALIDATED', 'execution_mode': 'nautilus_trade_fill',
        'date_from': binding['date_from'], 'date_to': binding['date_to'],
        'initial_capital': 1000.0, 'final_capital': 1010.0, 'total_pnl': 10.0,
        'total_pnl_pct': 1.0, 'total_trades': 10, 'winners': 10, 'losers': 0,
        'win_rate': 100.0, 'gross_profit': 10.0, 'gross_loss': 0.0,
        'profit_factor': 2.0, 'profit_factor_haircut': 1.5,
        'sortino_ratio': 1.0, 'sortino_ratio_compound': 1.0, 'calmar_ratio': 1.0,
        'max_drawdown_pct': 0.0, 'max_drawdown_abs': 0.0,
    }
    if case == 'loss_free':
        metrics.update(profit_factor=float('inf'), profit_factor_haircut=float('inf'),
                       sortino_ratio=float('inf'), sortino_ratio_compound=float('inf'),
                       calmar_ratio=float('inf'))
    elif case == 'missing_pf':
        del metrics['profit_factor'], metrics['profit_factor_haircut']
    elif case == 'zero_trades':
        metrics['total_trades'] = 0
    elif case == 'finite_low':
        metrics['profit_factor_haircut'] = 0.5

    output = tmp_path / 'output'
    output.mkdir()
    (output / 'metrics.json').write_text(json.dumps(metrics), encoding='utf-8')
    publish_fresh_completion_from_output(
        run_dir, output, fidelity_gate={'status': 'passed', 'sha256': binding['fidelity_gate_sha256']},
    )
    on_disk = json.loads((run_dir / 'metrics.json').read_text(encoding='utf-8'),
                         parse_constant=lambda value: pytest.fail('non-standard JSON: ' + value))
    if case == 'loss_free':
        assert on_disk['profit_factor_haircut'] == 'Infinity'
    if case == 'tampered':
        (run_dir / 'metrics.json').write_text(json.dumps(on_disk | {'total_trades': 999}), encoding='utf-8')
        with pytest.raises(ArtifactVerificationError, match='artifact hash mismatch: metrics.json'):
            verify_fresh_artifacts(run_dir, binding)
    else:
        receipt = verify_fresh_artifacts(run_dir, binding)
        assert receipt['accepted'] is True
        assert receipt['metrics']['total_trades'] == metrics['total_trades']
        if case == 'loss_free':
            assert receipt['metrics']['profit_factor_haircut'] == 'Infinity'

    state = await coordinator.tick('milestone_run')
    attempts = await storage.get_validation_attempts('milestone_run')
    if expected is None:
        assert state['state'] == 'VALIDATED'
        assert attempts[0]['status'] == 'ACCEPTED'
        assert await storage.get_validated_candidate('milestone_run') is not None
    else:
        assert attempts[0]['status'] == 'REJECTED'
        assert expected in str(attempts[0]['receipt'])
        assert await storage.get_validated_candidate('milestone_run') is None
