from fastapi import APIRouter, Depends

from airport_intel.bootstrap import Services
from airport_intel.presentation.api.deps import services

router = APIRouter(tags=["data"])


@router.get("/api/data/status", summary="Loaded snapshot, its coverage, and whether the AI model is configured")
def data_status(svc: Services = Depends(services)) -> dict:
    status = svc.repo.snapshot_status() or {}
    snapshot = status.get("snapshot_id")
    return {"snapshot_id": str(snapshot) if snapshot else None, "created_at": status.get("created_at"),
            "coverage": status.get("coverage"), "model_available": svc.model_available}
