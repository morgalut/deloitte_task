from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from sqlalchemy.exc import SQLAlchemyError

from airport_intel.bootstrap import Services
from airport_intel.infrastructure.events.run_store import TERMINAL, TERMINAL_EVENTS
from airport_intel.presentation.api.deps import run_view, services

router = APIRouter(tags=["runs"])
log = logging.getLogger(__name__)
POLL_SECONDS, HEARTBEAT_SECONDS = 0.25, 15.0


def _frame(event: dict) -> str:
    data = json.dumps({**event, "event_id": str(event["event_id"]), "run_id": str(event["run_id"]),
                       "ts": event["ts"].isoformat()})
    return f"id: {event['sequence']}\nevent: run_event\ndata: {data}\n\n"


@router.get("/api/runs/{run_id}/events", summary="Live run events (SSE); replays stored events after Last-Event-ID",
            response_class=StreamingResponse)
async def run_events(run_id: UUID, request: Request, svc: Services = Depends(services),
                     last_event_id: Annotated[int | None, Header(ge=0, le=2**31 - 1)] = None):
    run_view(await run_in_threadpool(svc.store.get_run, run_id))

    async def stream():
        last, beat = last_event_id or 0, time.monotonic()
        while not await request.is_disconnected():
            try:
                # Read the state first: once it is final, the terminal event is already stored.
                finished = (await run_in_threadpool(svc.store.get_run, run_id))["state"] in TERMINAL
                events = await run_in_threadpool(svc.store.events_after, run_id, last)
            except SQLAlchemyError:
                log.warning("event stream of run %s stopped: database error", run_id)
                return  # the client reconnects with Last-Event-ID
            for event in events:
                yield _frame(event)
                last = event["sequence"]
                if event["event_type"] in TERMINAL_EVENTS:
                    return
            if finished:
                return  # e.g. a reconnect after the terminal event was already delivered
            if events:
                beat = time.monotonic()
            elif time.monotonic() - beat >= HEARTBEAT_SECONDS:
                beat = time.monotonic()
                yield ": heartbeat\n\n"
            await asyncio.sleep(POLL_SECONDS)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
