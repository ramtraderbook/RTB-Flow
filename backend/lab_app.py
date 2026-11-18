"""Aplicación Lab separable, sin iniciar la captura de Data."""

import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.api.lab_routers import available_lab_routers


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

# The private Data producer and this Lab consumer are separately opt-in.
if "RTB_LAB_RESEARCH_DATA_PORT" in os.environ:
    from backend.api.lab_research_context import create_lab_research_context_router

    app.include_router(create_lab_research_context_router(os.environ["RTB_LAB_RESEARCH_DATA_PORT"]))


@app.get("/api/lab/health")
def health():
    return {"service": "rtb-flow-lab", "status": "ok"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "backend.lab_app:app", host="127.0.0.1",
        port=int(os.environ.get("RTB_LAB_PORT") or 8001), reload=False, log_level="info",
    )
