from uuid import UUID

from fastapi import APIRouter, Depends

from airport_intel.bootstrap import Services
from airport_intel.presentation.api.deps import run_view, services

router = APIRouter(tags=["runs"])


@router.get("/api/runs/{run_id}", summary="State and answer of one run")
def get_run(run_id: UUID, svc: Services = Depends(services)) -> dict:
    return run_view(svc.store.get_run(run_id))
