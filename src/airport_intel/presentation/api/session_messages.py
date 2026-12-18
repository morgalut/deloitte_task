from uuid import UUID

from fastapi import APIRouter, Depends

from airport_intel.bootstrap import Services
from airport_intel.presentation.api.deps import require_session, run_view, services

router = APIRouter(tags=["sessions"])


@router.get("/api/sessions/{session_id}/messages", summary="All runs of a conversation, oldest first")
def session_messages(session_id: UUID, svc: Services = Depends(services)) -> dict:
    require_session(svc, session_id)
    return {"messages": [run_view(r) for r in svc.store.session_runs(session_id)]}
