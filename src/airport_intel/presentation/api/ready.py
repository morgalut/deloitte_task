from fastapi import APIRouter, Depends, Response

from airport_intel.bootstrap import Services
from airport_intel.presentation.api.deps import services

router = APIRouter(tags=["system"])


@router.get("/ready", summary="The database answers and a data snapshot is loaded")
def ready(response: Response, svc: Services = Depends(services)) -> dict:
    try:
        snapshot = svc.repo.current_snapshot_id()
    except Exception:
        response.status_code = 503
        return {"database": False, "snapshot": None}
    if snapshot is None:
        response.status_code = 503
    return {"database": True, "snapshot": str(snapshot) if snapshot else None}
