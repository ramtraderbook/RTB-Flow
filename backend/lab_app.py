"""Aplicación Lab separable, sin iniciar la captura de Data."""

import os
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from backend.api.lab_routers import available_lab_routers

LAB_CORS_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173", "http://localhost:3000"]


def create_lab_app():
    generator_enabled = os.environ.get("RTB_LAB_GENERATOR") == "1"
    ai_enabled = os.environ.get("RTB_LAB_AI") == "1"
    if generator_enabled:
        from backend.api.lab_generator import generator_lifespan, generator_websocket_router
        from backend.api.generator_routes import router as generator_router
    if ai_enabled:
        from backend.api.lab_ai import ai_lifespan, lab_ai_data_port
        from backend.ai_analysis.routes import lab_router as ai_router
        lab_ai_data_port()

    @asynccontextmanager
    async def lifespan(app):
        async with AsyncExitStack() as stack:
            if generator_enabled:
                await stack.enter_async_context(generator_lifespan(app))
            if ai_enabled:
                await stack.enter_async_context(ai_lifespan(app))
            yield

    app = FastAPI(title="RTB-Flow Lab", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=LAB_CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    from backend.api.lab_routers import nautilus_campaign_router
    routers = available_lab_routers()
    for router in routers:
        app.include_router(router)

    db_path = os.environ.get("RTB_DB_PATH")
    if nautilus_campaign_router in routers:
        from backend_nautilus.api.campaign_routes import lab_db_path
        from backend.api.campaign_stress_details import router as campaign_stress_details_router
        app.include_router(campaign_stress_details_router)

        @app.middleware("http")
        async def campaign_database_context(request, call_next):
            path = request.url.path
            if (path == '/api/campaigns' or path.startswith('/api/campaigns/')) and (
                not db_path or not Path(db_path).is_absolute()
            ):
                return JSONResponse(
                    status_code=503,
                    content={'detail': 'RTB_DB_PATH must be an explicit absolute path for Lab campaigns'},
                    headers={'Cache-Control': 'no-store'},
                )
            token = lab_db_path.set(db_path)
            try:
                return await call_next(request)
            finally:
                lab_db_path.reset(token)

    from backend.api.research_routes import router as research_router
    lab_research_router = APIRouter()
    lab_research_router.routes.extend(
        route for route in research_router.routes
        if not route.path.startswith('/api/research/live/')
    )
    app.include_router(lab_research_router)
    if "RTB_LAB_RESEARCH_DATA_PORT" in os.environ:
        from backend.api.lab_research_context import create_lab_research_context_router
        app.include_router(create_lab_research_context_router(os.environ["RTB_LAB_RESEARCH_DATA_PORT"]))
    if ai_enabled:
        app.include_router(ai_router)
    if generator_enabled:
        app.include_router(generator_router)
        app.include_router(generator_websocket_router())

    @app.get("/api/lab/health")
    def health():
        return {"service": "rtb-flow-lab", "status": "ok", "instance": os.environ.get("RTB_LAB_INSTANCE_TOKEN")}

    return app


app = create_lab_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "backend.lab_app:app", host="127.0.0.1",
        port=int(os.environ.get("RTB_LAB_PORT") or 8001), reload=False, log_level="info", proxy_headers=False,
    )
