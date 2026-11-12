"""Pin activity controls through real isolated SQLite and iteration staging."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.api import generator_routes as routes
from backend.generator.llm_designer.iterator import StrategyIterator
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database


@pytest.mark.asyncio
@pytest.mark.parametrize('gates', [
    {}, {'min_trades_floor': 0}, {'min_trades_per_day': 0},
    {'max_trades_per_day': 1}, {'min_active_bucket_pct': 0},
    {'min_active_bucket_pct': 1},
    {'min_trades_floor': 2, 'min_trades_per_day': 0.4},
])
async def test_partial_gates_survive_sqlite_and_iteration_staging(tmp_path, gates):
    body = routes.LLMRunBody(
        strategy_brief='Order flow scalping',
        run_config={
            'date_from': '2026-03-01', 'date_to': '2026-03-10',
            'indicator_filters': {'modules': ['general', 'orderflow']},
            'screening_gates': gates,
        },
        designer={'provider': 'opencode_zen', 'model': 'gpt-6.1-sol'},
    )
    config = routes._build_llm_run_config(body, 'independent')
    assert config.screening_gates == gates
    db = Database(str(tmp_path / 'isolated.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        await storage.save_llm_run(config)
        restored = await storage.get_llm_run_config(config.run_id)
        assert restored.screening_gates == gates
        capture = AsyncMock(side_effect=RuntimeError('probe stops before subprocess'))
        iterator = object.__new__(StrategyIterator)
        iterator._run = restored
        iterator._storage = SimpleNamespace(save_manual_run_config=capture)
        result = await iterator._eval_via_nautilus_subprocess({}, 'probe', 1, str(tmp_path))
        assert result[2] == ('Error staging micro-run independent__iter1: '
                             'probe stops before subprocess')
        staged = json.loads(capture.call_args.kwargs['config_json'])
        assert staged['screening_gates'] == {
            **gates, 'enabled': True, 'min_trades': 10, 'financial_prefilter': True,
        }
    finally:
        await db.close()
