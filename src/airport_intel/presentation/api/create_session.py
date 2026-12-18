from fastapi import APIRouter, Depends

from airport_intel.bootstrap import Services
from airport_intel.presentation.api.deps import services

router = APIRouter(tags=["sessions"])


@router.post("/api/sessions", status_code=201, summary="Start a conversation")
def create_session(svc: Services = Depends(services)) -> dict:
    return {"session_id": str(svc.store.create_session())}
