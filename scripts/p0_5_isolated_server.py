"""Minimal local API host for the P0-5 real-data vertical harness.

It deliberately exposes only generator routes and takes every mutable path from
the process environment prepared by ``verify_p0_5_screening_milestone.py``.
"""

from __future__ import annotations

import argparse
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI


def _build_indicator_registry():
    from backend.indicators.base import IndicatorRegistry
    from backend.indicators.general import GeneralModule
    from backend.indicators.orderflow import OrderFlowModule

    registry = IndicatorRegistry()
    registry.register_module(GeneralModule(None))
    registry.register_module(OrderFlowModule(registry=registry))
    return registry


@asynccontextmanager
async def _lifespan(app: FastAPI):
    from backend.api.generator_routes import set_generator_components
    from backend.generator.engine import GeneratorEngine
    from backend.generator.storage import GeneratorStorage
    from backend.storage.database import Database

    db_path = os.environ["RTB_DB_PATH"]
    data_root = Path(os.environ["RTB_NAUTILUS_DATA_ROOT"])
    database = Database(db_path)
    await database.connect()
    storage = GeneratorStorage(database)
    await storage.initialize()
    engine = GeneratorEngine(
        data_dir=str(data_root),
        strategies_dir="backend/signals/strategies",
        indicator_registry=_build_indicator_registry(),
    )
    set_generator_components(engine, storage, None)
    app.state.isolated_database_path = db_path
    app.state.isolated_data_root = str(data_root)
    try:
        yield
    finally:
        set_generator_components(None, None, None)
        await database.close()


def create_app() -> FastAPI:
    from backend.api.generator_routes import router as generator_router

    app = FastAPI(title="P0-5 isolated vertical API", lifespan=_lifespan)
    app.include_router(generator_router)
    return app


def main() -> int:
    parser = argparse.ArgumentParser(description="Serve the isolated P0-5 vertical API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    import uvicorn

    uvicorn.run(create_app(), host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
