"""Aplicación Lab separable, sin iniciar la captura de Data."""

import os

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.api.lab_routers import available_lab_routers


def create_lab_app():
    generator_enabled = os.environ.get("RTB_LAB_GENERATOR") == "1"
    if generator_enabled:
        from backend.api.lab_generator import generator_lifespan, generator_websocket_router
        from backend.api.generator_routes import router as generator_router
        app = FastAPI(title="RTB-Flow Lab", lifespan=generator_lifespan)
    else:
        app = FastAPI(title="RTB-Flow Lab")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173", "http://localhost:3000"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    for router in available_lab_routers():
        app.include_router(router)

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
    if generator_enabled:
        app.include_router(generator_router)
        app.include_router(generator_websocket_router())

    @app.get("/api/lab/health")
    def health():
        return {"service": "rtb-flow-lab", "status": "ok"}

    return app


app = create_lab_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "backend.lab_app:app", host="127.0.0.1",
        port=int(os.environ.get("RTB_LAB_PORT") or 8001), reload=False, log_level="info",
    )
