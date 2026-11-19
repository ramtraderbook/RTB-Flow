"""Optional Generator hosting for the independent Lab process."""

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from backend.api import generator_routes
from backend.api.ws_server import BroadcastQueue, ConnectionManager
from backend.generator.engine import GeneratorEngine
from backend.generator.storage import GeneratorStorage
from backend.registry_bootstrap import build_backtest_registry
from backend.storage.database import Database

logger = logging.getLogger(__name__)


def resolve_lab_db_path():
    raw = os.environ.get("RTB_DB_PATH", "")
    if not raw or not Path(raw).is_absolute():
        raise ValueError("RTB_DB_PATH must be an explicit absolute path for Lab")
    path = Path(raw).resolve()
    if not path.parent.is_dir():
        raise ValueError("RTB_DB_PATH parent directory must exist for Lab")
    return str(path)


def build_lab_generator_registry():
    """Use precisely the same registry construction as the Generator worker."""
    registry, _, _ = build_backtest_registry()
    return registry


def generator_websocket_router():
    router = APIRouter()

    @router.websocket("/ws/lab/generator")
    async def progress(websocket: WebSocket):
        manager = websocket.app.state.generator_broadcaster
        await manager.connect(websocket)
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            manager.disconnect(websocket)

    return router


@asynccontextmanager
async def generator_lifespan(app):
    root = Path(__file__).resolve().parents[2]
    previous_path = os.environ.get("RTB_DB_PATH")
    path = resolve_lab_db_path()
    os.environ["RTB_DB_PATH"] = path
    db = Database(path)
    app.state.generator_db = db
    recovery_task = None
    broadcast_task = None
    try:
        await db.connect_existing()
        registry = build_lab_generator_registry()
        engine = GeneratorEngine(data_dir="data", strategies_dir=str(root / "backend" / "signals" / "strategies"), indicator_registry=registry)
        storage = GeneratorStorage(db)
        await storage.initialize()
        manager = ConnectionManager()
        queue = BroadcastQueue()
        manager.set_broadcast_queue(queue)
        broadcast_task = asyncio.create_task(queue.worker(manager), name="lab-generator-broadcast")
        app.state.generator_broadcaster = manager
        generator_routes.set_generator_components(engine, storage, manager)
        await generator_routes.reconcile_batch_workers(attach=True)
        await generator_routes.run_milestone_recovery_pass(owner="startup-recovery")

        async def recover():
            delay = 1
            while True:
                await asyncio.sleep(delay)
                try:
                    await generator_routes.run_milestone_recovery_pass(owner="background-recovery")
                except Exception:
                    logger.exception("Lab milestone recovery failed; retrying")
                    delay = min(delay * 2, 30)
                else:
                    delay = 1

        recovery_task = asyncio.create_task(recover(), name="milestone-recovery")
        yield
    finally:
        if recovery_task is not None:
            recovery_task.cancel()
            await asyncio.gather(recovery_task, return_exceptions=True)
        if broadcast_task is not None:
            broadcast_task.cancel()
            await asyncio.gather(broadcast_task, return_exceptions=True)
        await generator_routes.cancel_generator_watcher()
        generator_routes.clear_generator_components()
        await db.close()
        if previous_path is None:
            os.environ.pop("RTB_DB_PATH", None)
        else:
            os.environ["RTB_DB_PATH"] = previous_path
