"""Every error body is {detail: str}; internals stay in the server log."""
from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from airport_intel.bootstrap import Busy
from airport_intel.domain.errors import AnalysisError
from airport_intel.infrastructure.events.run_store import IdempotencyConflict

log = logging.getLogger(__name__)


def _detail(status: int, detail: str) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status)


async def _invalid(_: Request, e: RequestValidationError) -> JSONResponse:
    parts = []
    for err in e.errors():
        where = ".".join(str(p) for p in err["loc"] if p not in ("body", "query", "path", "header"))
        parts.append(f"{where}: {err['msg']}" if where else err["msg"])
    return _detail(422, "; ".join(parts[:5]))


async def _unexpected(_: Request, e: Exception) -> JSONResponse:
    log.exception("unhandled error", exc_info=e)
    return _detail(500, "Internal server error")


def install(app: FastAPI) -> None:
    app.add_exception_handler(RequestValidationError, _invalid)
    app.add_exception_handler(AnalysisError, lambda _, e: _detail(422, str(e)))
    app.add_exception_handler(IdempotencyConflict, lambda _, e: _detail(
        409, "This idempotency key was already used with a different message or request."))
    app.add_exception_handler(Busy, lambda _, e: _detail(503, "Too many questions are waiting. Try again soon."))
    for db_error in (OperationalError, InterfaceError, PoolTimeout):
        app.add_exception_handler(db_error, lambda _, e: _detail(503, "Database unavailable"))
    app.add_exception_handler(Exception, _unexpected)
