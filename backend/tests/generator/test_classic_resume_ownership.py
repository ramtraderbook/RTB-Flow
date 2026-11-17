"""Owner-bound CLI resume claims and the existing recovery endpoint."""
import pytest
from fastapi import HTTPException

from backend.api import generator_routes
from backend.generator.models import LLMRunConfig
from backend.generator.run_recovery import create_lease
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database


@pytest.mark.asyncio
async def test_claim_finalize_stale_release_and_live_recovery(tmp_path, monkeypatch):
    db = Database(str(tmp_path / 'ownership.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        await storage.save_llm_run(LLMRunConfig(run_id='r', strategy_brief='b', date_from='2026-01-01', date_to='2026-01-10', indicator_filters={'modules': ['general']}))
        await db._conn.execute("UPDATE generator_runs SET status='completed' WHERE run_id='r'")
        await db._conn.commit()
        a, b = 'a' * 32, 'b' * 32
        lease_a = create_lease(db._path, a)
        try:
            assert await storage.claim_classic_resume('r', a)
            assert not await storage.claim_classic_resume('r', b)
            monkeypatch.setattr(generator_routes, '_get_storage', lambda: storage)
            monkeypatch.setattr(generator_routes, '_current_run_id', None)
            with pytest.raises(HTTPException) as exc:
                await generator_routes.resolve_interrupted_classic('r')
            assert exc.value.status_code == 409 and 'Live worker lease held' in exc.value.detail
            assert (await storage.get_run_detail('r'))['status'] == 'in_progress'
            await storage.mark_run_completed('r', final_status='completed', best_fitness=0, passed_count=0, failed_count=0)
            assert await storage.clear_terminal_worker_lease('r', a)
            lease_b = create_lease(db._path, b)
            try:
                assert await storage.claim_classic_resume('r', b)
                assert not await storage.release_classic_resume('r', a)
                assert (await storage.get_run_detail('r'))['worker_nonce'] == b
                assert not await storage.claim_classic_resume('r', 'c' * 32)
            finally:
                lease_b.close()
            # Once the owner dies, the same operator endpoint may resolve it.
            assert await generator_routes.resolve_interrupted_classic('r') == {'run_id': 'r', 'status': 'interrupted'}
        finally:
            lease_a.close()
    finally:
        await db.close()
