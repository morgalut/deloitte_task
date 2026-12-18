from typing import Annotated

from fastapi import APIRouter, Depends, Query

from airport_intel.bootstrap import Services
from airport_intel.presentation.api.deps import services

router = APIRouter(tags=["data"])


@router.get("/api/airports", summary="Airports in the loaded data")
def airports(search: Annotated[str | None, Query(max_length=100)] = None,
             region: Annotated[str | None, Query(max_length=60)] = None,
             svc: Services = Depends(services)) -> dict:
    return {"airports": [vars(a) for a in svc.repo.list_airports(search, region)]}
