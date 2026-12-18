from fastapi import APIRouter

router = APIRouter(tags=["system"])


@router.get("/health", summary="The process is up (does not touch the database)")
def health() -> dict:
    return {"status": "ok"}
