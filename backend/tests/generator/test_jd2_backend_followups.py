from types import SimpleNamespace

import pytest

from backend.generator.llm_designer.models import IterationOutcome, IterationResult
from backend.generator.llm_designer.prompt_builder import PromptBuilder
from backend.generator.nautilus_indicator_gate import find_unsupported_nautilus_indicators


@pytest.mark.parametrize('timeframe', ['123', '[1, 2]', '{bad: value}'])
def test_gate_accepts_non_string_timeframe(timeframe):
    text = f'required_conditions:\n  - module: orderflow\n    indicator: delta\n    timeframe: {timeframe}\n'
    assert find_unsupported_nautilus_indicators(text) == []


def test_disabled_average_pnl_is_not_prompted():
    builder = object.__new__(PromptBuilder)
    builder._run = SimpleNamespace(fitness_targets={'min_avg_pnl': 0, 'min_avg_pnl_enabled': False, 'min_pf': 1})
    output = builder._format_fitness_targets()
    assert 'PnL promedio' not in output
    assert 'Profit Factor' in output


def test_worker_receives_resolved_cache_path(monkeypatch, tmp_path):
    from unittest.mock import MagicMock
    from backend.api import generator_routes as routes
    monkeypatch.setenv('NAUTILUS_CACHE_DIR', 'custom_cache')
    monkeypatch.setattr(routes, '_resolve_llm_logs_root', lambda: str(tmp_path))
    popen = MagicMock()
    monkeypatch.setattr(routes.subprocess, 'Popen', popen)
    routes._launch_nautilus_worker('python', 'run', 'db', 'nonce')
    cmd = popen.call_args.args[0]
    assert cmd[cmd.index('--cache-dir') + 1] == 'custom_cache'


@pytest.mark.parametrize('model,kwargs', [
    ('auto', {'mode': 'auto', 'date_from': '2026-03-01', 'date_to': '2026-03-02', 'min_trades': 0}),
    ('llm', {'date_from': '2026-03-01', 'date_to': '2026-03-02', 'fitness_targets': {'min_trades': 0}}),
])
def test_impossible_activity_window_rejected(model, kwargs):
    from backend.api.generator_routes import RunBody, LLMRunConfigBody
    constructor = RunBody if model == 'auto' else LLMRunConfigBody
    with pytest.raises(ValueError, match='minimum.*maximum'):
        constructor(**kwargs, screening_gates={'max_trades_per_day': 1})
    with pytest.raises(ValueError):
        constructor(**kwargs, screening_gates={'max_trades_per_day': 0})


def test_archetypes_do_not_recommend_depth():
    from backend.generator.llm_designer.archetypes import list_archetypes, get_archetype
    for name in list_archetypes():
        archetype = get_archetype(name)
        assert 'optional: `depth_' not in archetype.logic_markdown
        assert all(not family.family.startswith('depth_') for family in archetype.recommended_families)


def test_failure_streak_resets_after_valid_rejection():
    from backend.generator.llm_designer.iterator import next_consecutive_failures
    def result(outcome, transient=False):
        return IterationResult(iteration=1, outcome=outcome, passed=outcome == IterationOutcome.PASS, transient_provider_error=transient)
    streak = 0
    for outcome in (IterationOutcome.FAIL_PARSE, IterationOutcome.FAIL_FITNESS, IterationOutcome.FAIL_VALIDATE):
        streak = next_consecutive_failures(streak, result(outcome))
    assert streak == 1
    assert next_consecutive_failures(2, result(IterationOutcome.SKIPPED)) == 2
    assert next_consecutive_failures(2, result(IterationOutcome.FAIL_PROVIDER, True)) == 2
    assert next_consecutive_failures(2, result(IterationOutcome.FAIL_FITNESS, True)) == 2
    assert next_consecutive_failures(2, result(IterationOutcome.PASS)) == 0


@pytest.mark.asyncio
async def test_llm_iteration_worker_receives_resolved_cache_path(monkeypatch, tmp_path):
    import subprocess
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from backend.generator.llm_designer.iterator import StrategyIterator
    from backend.generator.models import LLMRunConfig
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('NAUTILUS_VENV_PATH', 'venv-python')
    monkeypatch.setenv('NAUTILUS_CACHE_DIR', 'custom_cache')
    seen = {}

    def fake_popen(cmd, **kwargs):
        seen['cmd'] = cmd
        raise RuntimeError('stop before spawning')

    monkeypatch.setattr(subprocess, 'Popen', fake_popen)
    iterator = object.__new__(StrategyIterator)
    iterator._run = LLMRunConfig(run_id='run_1', strategy_brief='x', date_from='2026-03-01', date_to='2026-03-10',
                                 indicator_filters={'modules': ['orderflow']})
    iterator._storage = SimpleNamespace(save_manual_run_config=AsyncMock(), _db=SimpleNamespace(_path='db.sqlite'))
    result = await iterator._eval_via_nautilus_subprocess({}, 'probe', 1, str(tmp_path))
    assert 'Failed to spawn Nautilus worker' in result[2]
    assert seen['cmd'][seen['cmd'].index('--cache-dir') + 1] == 'custom_cache'


def test_impossible_activity_window_is_a_public_422_with_no_side_effects():
    from unittest.mock import MagicMock
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.api import generator_routes as routes
    storage, engine = MagicMock(), MagicMock()
    routes.set_generator_components(engine, storage, ws_manager=None)
    app = FastAPI()
    app.include_router(routes.router)
    body = {'strategy_brief': 'x', 'run_config': {'date_from': '2026-03-01', 'date_to': '2026-03-02',
            'screening_gates': {'max_trades_per_day': 1}}}
    with TestClient(app) as client:
        response = client.post('/api/generator/llm/preflight', json=body)
        auto = client.post('/api/generator/run', json={'mode': 'auto', 'date_from': '2026-03-01',
                           'date_to': '2026-03-02', 'min_trades': 0, 'screening_gates': {'max_trades_per_day': 0}})
    assert response.status_code == 422
    assert 'maximum' in response.text
    assert auto.status_code == 422
    assert not storage.mock_calls and not engine.mock_calls
