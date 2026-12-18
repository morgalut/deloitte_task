from uuid import UUID

from fastapi import APIRouter, Depends

from airport_intel.bootstrap import Services
from airport_intel.presentation.api.deps import RunRequest, plan_of, require_session, services

router = APIRouter(tags=["runs"])


@router.post("/api/sessions/{session_id}/runs", status_code=202,
             summary="Ask a question, or run a calculation directly with tool_request")
def start_run(session_id: UUID, body: RunRequest, svc: Services = Depends(services)) -> dict:
    require_session(svc, session_id)
    plan = plan_of(body.tool_request) if body.tool_request else None
    run_id, state = svc.start_run(session_id, body.message, body.idempotency_key, plan)
    return {"run_id": str(run_id), "state": state}
