import pytest
import pytest_asyncio

from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database


@pytest_asyncio.fixture
async def storage(tmp_path):
    db = Database(str(tmp_path / "recovery.db"))
    await db.connect()
    value = GeneratorStorage(db)
    await value.initialize()
    yield value
    await db.close()


@pytest.mark.asyncio
async def test_checkpoint_chain_is_cas_and_partial_generation_cannot_complete(storage):
    generation = await storage.start_fresh_generation("operation-1", "s" * 64)
    first = await storage.append_fresh_checkpoint(
        generation["generation_id"],
        0,
        "2026-01-01",
        "2026-01-02",
        {"trades": 1},
        None,
    )
    with pytest.raises(ValueError, match="previous"):
        await storage.append_fresh_checkpoint(
            generation["generation_id"],
            1,
            "2026-01-02",
            "2026-01-03",
            {"trades": 2},
            "0" * 64,
        )
    assert len(first["checkpoint_sha256"]) == 64
    with pytest.raises(ValueError, match="complete window"):
        await storage.complete_fresh_generation(
            generation["generation_id"], expected_days=2
        )


@pytest.mark.asyncio
async def test_recovery_supersedes_and_restarts_same_sealed_window(storage):
    first = await storage.start_fresh_generation("operation-2", "a" * 64)
    second = await storage.recover_fresh_generation(
        "operation-2",
        sealed_binding_sha256="a" * 64,
    )
    assert second["supersedes_id"] == first["generation_id"]
    assert second["generation_no"] == 2
    with pytest.raises(ValueError, match="sealed"):
        await storage.recover_fresh_generation(
            "operation-2", sealed_binding_sha256="b" * 64
        )
