from fastapi.testclient import TestClient

from airport_intel.presentation.api.main import create_app


def test_health():
    assert TestClient(create_app()).get("/health").json() == {"status": "ok"}
