"""Starts the web API: `uv run uvicorn airport_intel.main:app --port 8000`. Interactive docs: /docs."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from airport_intel.bootstrap import Services, build_services
from airport_intel.config import Settings
from airport_intel.presentation.api import (
    airports,
    create_session,
    data_status,
    errors,
    get_run,
    health,
    ready,
    run_events,
    session_messages,
    start_run,
)

# Readable INFO logs, e.g. one "llm call started/completed/failed" line per model call.
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s  %(message)s",
                    datefmt="%H:%M:%S")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger(__name__)
ENDPOINTS = (health, ready, create_session, start_run, get_run, run_events, session_messages, airports,
             data_status)


def create_app(settings: Settings | None = None, services: Services | None = None) -> FastAPI:
    settings = settings or Settings()
    svc = services or build_services(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Announce this process as a live run owner first, then fail only runs whose owner stopped beating:
        # runs another live server is answering are left alone.
        svc.store.start_heartbeat()
        try:
            if count := svc.store.fail_interrupted():
                log.warning("%d runs of servers that are no longer running were marked FAILED", count)
        except Exception:
            log.warning("database unavailable at startup; interrupted runs were not checked")
        yield
        svc.close()

    app = FastAPI(title="Airport Investment Intelligence", lifespan=lifespan)
    app.state.services = svc
    app.add_middleware(CORSMiddleware, allow_origins=[settings.frontend_origin], allow_methods=["GET", "POST"],
                       allow_headers=["Content-Type", "Last-Event-ID"])
    errors.install(app)
    for endpoint in ENDPOINTS:
        app.include_router(endpoint.router)
    return app


app = create_app()
