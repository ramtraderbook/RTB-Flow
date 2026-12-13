"""Persisted composition survives the same reload and iteration restoration as resume."""
from unittest.mock import AsyncMock

import pytest

from backend.generator.llm_designer.prompt_builder import PromptBuilder
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database
from test_generator_rejection_loop import _make_iterator, _prepare, _run


@pytest.mark.asyncio
@pytest.mark.parametrize('exploration', [False, True], ids=['classic', 'milestone'])
async def test_resumed_run_enforces_persisted_composition(tmp_path, monkeypatch, exploration):
    monkeypatch.setenv('BINANCE_API_KEY', 'test-only')
    monkeypatch.setenv('BINANCE_API_SECRET', 'test-only')
    monkeypatch.setenv('RTB_LLM_LOGS_ROOT', str(tmp_path / 'logs'))
    db = Database(str(tmp_path / 'resume.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        iterator = _make_iterator(use_nautilus=True)
        _prepare(iterator, storage, 2, exploration)
        iterator._run.composition = {'required_indicator_patterns': ['missing_*']}
        await storage.save_llm_run(iterator._run)
        await storage.save_rejected_strategy(iterator._run.run_id, 1, 'iter_1', '---',
                                             'parse', 'invalid', 'fail_parse', cost_usd=0.01)
        iterator._run = await storage.get_llm_run_config(iterator._run.run_id)
        iterator._prompt_builder = PromptBuilder(iterator._run, iterator._cfg, use_nautilus=True)
        iterator._eval_via_nautilus_subprocess = AsyncMock()
        del iterator._persist_iteration
        del iterator._persist_rejected
        await _run(iterator)
        rows = await storage.get_run_iterations(iterator._run.run_id)
        assert rows[0]['rejection_layer'] == 'parse'
        assert len(rows) > 1
        assert all(row['rejection_layer'] == 'composition' for row in rows[1:])
        assert 'missing_*' in rows[-1]['rejection_details']['summary']
        assert iterator._eval_via_nautilus_subprocess.await_count == 0
    finally:
        await db.close()
