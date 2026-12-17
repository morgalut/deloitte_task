from __future__ import annotations

from fastapi import FastAPI, Response
from sqlalchemy import create_engine, text

from airport_intel.config import Settings


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    app = FastAPI(title="Airport Investment Intelligence")

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/ready")
    def ready(response: Response) -> dict:
        try:
            with engine.connect() as c:
                snap = c.execute(text("SELECT snapshot_id FROM analytics.snapshot WHERE is_current")).scalar()
        except Exception:
            response.status_code = 503
            return {"database": False, "snapshot": None}
        if snap is None:
            response.status_code = 503
        return {"database": True, "snapshot": str(snap) if snap else None}

    return app


app = create_app()
