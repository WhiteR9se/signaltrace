"""FastAPI app + lifespan crash reconciliation (SRS §3.2.1, Phase 1 task 2)."""
from __future__ import annotations

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select

from app import database
from app.config import RECOVERY_ERROR_REASON, get_settings
from app.models import Run
from app.telemetry import get_emitter


async def reconcile_orphaned_runs() -> list[str]:
    """Any QUEUED/RUNNING row at startup has lost its asyncio task -> INTERRUPTED."""
    async with database.session() as s:
        rows = (await s.scalars(select(Run).where(Run.status.in_(("QUEUED", "RUNNING"))))).all()
        ids = [r.id for r in rows]
        for r in rows:
            r.status = "INTERRUPTED"
            r.error_reason = RECOVERY_ERROR_REASON
        await s.commit()
    em = get_emitter()
    for rid in ids:
        await em.emit(
            rid, "SYSTEM", "INFO", "SYSTEM_RECOVERY_RECONCILED",
            "Run was active when the server stopped; marked INTERRUPTED. Resume from last checkpoint.",
            payload={"error_reason": RECOVERY_ERROR_REASON},
        )
    return ids


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    database.init_engine(settings.DATABASE_URL)
    await database.create_all()
    await reconcile_orphaned_runs()
    yield
    from app.agent.orchestrator import get_orchestrator

    await get_orchestrator().shutdown()
    await database.dispose()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="SignalTrace", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "Last-Event-ID", "X-Access-Token"],
    )

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    from app.api.routes import router

    app.include_router(router)

    if settings.STATIC_DIR and os.path.isdir(settings.STATIC_DIR):
        from fastapi.staticfiles import StaticFiles

        app.mount("/", StaticFiles(directory=settings.STATIC_DIR, html=True), name="static")
    return app


app = create_app()
