"""Integración SQLite de evidencia de Cribado hacia el historial LLM."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiosqlite
import pytest
import yaml

from backend.generator.llm_designer.iterator import StrategyIterator
from backend.generator.llm_designer.models import DesignerConfig
from backend.generator.models import LLMRunConfig
from backend.generator.storage import GeneratorStorage
from backend.llm.base import LLMResponse, LLMUsage
from backend_nautilus.generator.nautilus_batch_worker import _run
from backend_nautilus.tests.test_nautilus_batch_worker import _mock_metrics, _valid_stub_yaml


@pytest.mark.asyncio
@pytest.mark.parametrize('bad_trade', [None, {'entry_time': 'malformed'}, {'entry_price': None}, {'pnl_net': []}, {'exit_reason': 'bad\ud800json'}])
async def test_micro_worker_to_public_llm_history(tmp_path, monkeypatch, bad_trade):
    monkeypatch.chdir(tmp_path)
    db_path = str(tmp_path / 'history.db')
    conn = await aiosqlite.connect(db_path)
    conn.row_factory = aiosqlite.Row
    await conn.execute('PRAGMA foreign_keys=ON')
    storage = GeneratorStorage(SimpleNamespace(_conn=conn, _path=db_path))
    await storage.initialize()
    run = LLMRunConfig(run_id='llm_history', run_type='llm', source='cli', strategy_brief='Prueba aislada', indicator_filters={'modules': ['general']}, direction='LONG',
        trigger_timeframes=['5m'], context_timeframes=['4h'], backtest_mode='precise',
        date_from='2026-03-10', date_to='2026-03-11', max_iterations=3,
        initial_capital=500.0, leverage=5, slippage_pct=0.01, taker_fee=0.00055, maker_fee=0.00020,
        catalog_snapshot={'allowed_catalog': {'general': [{'name': 'price_above_vwap_session',
            'module': 'general', 'type': 'bool', 'description': 'test'}]},
            'allowed_modules': ['general'], 'backtest_mode': 'precise'})
    provider = MagicMock()
    draft = yaml.safe_load(_valid_stub_yaml('strat_0'))
    draft['exit_config'] = {
        'max_hold_seconds': 7200,
        'tp1_close_pct': 100.0,
        'stop_loss': {'type': 'fixed_pct', 'value': 0.5},
        'take_profit': {'type': 'rr_ratio', 'value': 2.0},
        'context_invalidation': False,
        'exit_on_exhaustion': False,
    }
    provider.generate = AsyncMock(return_value=LLMResponse(content=yaml.safe_dump(draft), model='mock', provider='mock',
        usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15), finish_reason='stop', raw_response={}))
    provider.count_tokens.return_value = 1
    iterator = StrategyIterator(run_config=run, designer_config=DesignerConfig(provider='anthropic', dry_run=False),
        storage=storage, provider=provider, use_nautilus=True)
    iterator._validate_strategy = lambda *_args, **_kwargs: []
    iterator._run_semantic_validation_with_retry = AsyncMock(side_effect=lambda **kw: (kw['yaml_dict'], kw['result'], False))
    trade = {'id': 1, 'strategy_name': 'strat_0', 'direction': 'LONG', 'entry_time': 1700000000000,
        'exit_time': 1700000300000, 'entry_price': 50000.0, 'exit_price': 49900.0,
        'exit_reason': 'stop_loss', 'pnl_gross': -2.0, 'pnl_net': -3.0, 'pnl_pct': -0.6,
        'duration_seconds': 300, 'position_size_usdt': 500.0, 'leverage': 5,
        'entry_fee': 0.0, 'exit_fee': 1.0, 'is_partial': False}
    if bad_trade is not None:
        trade.update(bad_trade)
    curve = [{'equity': 500.0}, {'equity': 497.0}]
    breakdown = {'stop_loss': {'count': 1}}
    metrics = _mock_metrics()
    metrics.update(total_pnl=-3.0, profit_factor=0.0, max_drawdown_pct=0.6,
                   max_drawdown_abs=3.0, total_trades=1, win_rate=0.0,
                   avg_trade=-3.0, max_consecutive_losses=1, avg_win=0.0,
                   avg_loss=-3.0, sharpe_ratio=0.0, sortino_ratio=0.0,
                   avg_duration_seconds=300, by_exit_reason=breakdown)
    strategy = SimpleNamespace(_sim=SimpleNamespace(equity_curve=curve))
    observed = {}
    original_delete = storage.delete_run
    async def capture_delete(run_id):
        if run_id.endswith('__iter1'):
            observed['micro'] = await storage.get_first_strategy_row(run_id)
        return await original_delete(run_id)
    storage.delete_run = capture_delete
    class Process:
        pid = 123
        def wait(self):
            _run('llm_history__iter1', db_path, str(tmp_path / 'cache'))
            return 0
    try:
        await storage.save_llm_run(run)
        import backend.config as config_module
        with patch.dict(config_module.__dict__, {'NAUTILUS_VENV_PATH': 'fake'}), \
             patch('subprocess.Popen', return_value=Process()), \
             patch('backend_nautilus.backtest.nautilus_cache_evaluator.batch_evaluate_from_nautilus_cache',
                   return_value={'strat_0': ([trade], metrics, strategy)}), \
             patch('backend.signals.strategy_validator.autocorrect_modules_from_catalog', return_value=([], [])), \
             patch.object(iterator, '_detect_fire_rate_antipatterns', return_value=[]), \
             patch('backend.generator.llm_designer.iterator.find_unsupported_nautilus_indicators', return_value=[]):
            result = await iterator._run_iteration(1, None, 'data', 'results')
        assert observed.get('micro') is not None, result.error_msg
        assert json.loads(observed['micro']['fitness_json'])['_llm_evidence_v1']['trades'] == [trade]
        assert await storage.get_first_strategy_row('llm_history__iter1') is None
        row = await storage.get_first_strategy_row('llm_history')
        assert row is not None
        detail = await storage.get_strategy_detail(row['id'])
        assert detail['exit_breakdown'] == breakdown
        assert detail['equity_curve_json'] == curve
        trades, total = await storage.list_strategy_trades(row['id'])
        if bad_trade is None:
            assert total == 1 and trades[0]['exit_reason'] == 'stop_loss'
            assert trades[0]['fees'] == 1.0
        else:
            assert total == 0 and trades == []
        iterations = await storage.get_run_iterations('llm_history')
        assert iterations[0]['outcome'] != 'backtesting'
        assert await storage.delete_run('llm_history')
        assert await storage.get_strategy_detail(row['id']) is None
        with pytest.raises(KeyError) as exc_info:
            await storage.list_strategy_trades(row['id'])
        assert exc_info.value.args == (f"Estrategia {row['id']} no encontrada",)
    finally:
        await conn.close()
