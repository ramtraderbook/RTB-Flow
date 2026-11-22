import hashlib
from dataclasses import replace

import pytest

from backend.generator.llm_designer.hypothesis_planner import PlannerResult
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database
from backend.tests.generator.test_hypothesis_planner_iterator import setup_iterator


def test_identity_is_stable_and_versioned():
    iterator, _, _, _ = setup_iterator(False, 'off', PlannerResult())
    builder = iterator._prompt_builder
    v1 = builder.system_prompt_identity()
    assert v1 == builder.system_prompt_identity()
    assert v1 == {'system_prompt_version': 'v1', 'system_prompt_sha256': hashlib.sha256(builder._build_system_prompt().encode('utf-8')).hexdigest()}
    iterator._cfg.features = replace(iterator._cfg.features, system_prompt_v2_v1=True)
    v2 = builder.system_prompt_identity()
    assert v2 == {'system_prompt_version': 'v2', 'system_prompt_sha256': hashlib.sha256(builder._build_system_prompt().encode('utf-8')).hexdigest()}
    assert v1['system_prompt_sha256'] != v2['system_prompt_sha256']


@pytest.mark.asyncio
@pytest.mark.parametrize('existing', [False, True])
async def test_iterator_persists_and_preserves_identity(tmp_path, caplog, existing):
    db = Database(str(tmp_path / 'prompt.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        iterator, provider, _, _ = setup_iterator(False, 'off', PlannerResult())
        iterator._storage = storage
        iterator._run.max_iterations = 1
        await storage.save_llm_run(iterator._run)
        old = {'system_prompt_version': 'v2', 'system_prompt_sha256': 'old'}
        if existing:
            await storage.merge_run_config_json(iterator._run.run_id, old)
        summary = await iterator.run(str(tmp_path), str(tmp_path))
        assert summary.total_iterations == 1
        provider.generate.assert_awaited_once()
        config = await storage.get_run_config_dict(iterator._run.run_id)
        expected = old if existing else iterator._prompt_builder.system_prompt_identity()
        assert {k: config[k] for k in old} == expected
        if existing:
            assert 'prompt' in caplog.text.lower() and 'warning' in caplog.text.lower()
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_persistence_failure_does_not_abort(tmp_path, monkeypatch, caplog):
    db = Database(str(tmp_path / 'prompt.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        iterator, provider, _, _ = setup_iterator(False, 'off', PlannerResult())
        iterator._storage = storage
        iterator._run.max_iterations = 1
        await storage.save_llm_run(iterator._run)
        async def fail(*args, **kwargs):
            raise RuntimeError('storage unavailable')
        monkeypatch.setattr(storage, 'merge_run_config_json', fail)
        summary = await iterator.run(str(tmp_path), str(tmp_path))
        assert summary.total_iterations == 1
        provider.generate.assert_awaited_once()
        assert 'storage unavailable' in caplog.text
    finally:
        await db.close()
