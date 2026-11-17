"""DB stop/pause watcher used by `auto-run --resume` (same flags the web writes)."""
import asyncio

import pytest

from backend.generator.models import LLMRunConfig
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database


class FakeEngine:
    def __init__(self):
        self.is_paused = False
        self.calls = []

    def request_stop(self):
        self.calls.append('stop')

    def request_pause(self):
        self.calls.append('pause')
        self.is_paused = True

    def request_resume(self):
        self.calls.append('resume')
        self.is_paused = False


@pytest.mark.asyncio
async def test_watcher_follows_pause_resume_and_stop_flags(tmp_path):
    from backend.generator.run_control_watcher import watch_run_control

    db = Database(str(tmp_path / 'w.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        await storage.save_llm_run(LLMRunConfig(run_id='r', strategy_brief='b', date_from='2026-01-01',
                                                date_to='2026-01-02', indicator_filters={'modules': ['general']}))
        engine = FakeEngine()
        task = asyncio.create_task(watch_run_control(db._conn, 'r', engine, interval=0.01))

        async def set_flags(stop, pause):
            await db._conn.execute('UPDATE generator_runs SET stop_requested=?, pause_requested=? WHERE run_id=?',
                                   (stop, pause, 'r'))
            await db._conn.commit()
            await asyncio.sleep(0.05)
        await set_flags(0, 1)
        await set_flags(0, 0)
        await set_flags(1, 0)
        await asyncio.wait_for(task, timeout=1)  # returns once stop is requested
        assert engine.calls == ['pause', 'resume', 'stop']
    finally:
        await db.close()
