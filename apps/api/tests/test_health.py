from datetime import datetime

import httpx
import pytest

from kotonoha_api.config import Settings
from kotonoha_api.main import create_app


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_health_endpoint_reports_runtime_status() -> None:
    app = create_app(Settings(environment="test"))

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["service"] == "Kotonoha Scholar API"
    assert payload["version"] == "0.1.0"
    assert payload["environment"] == "test"
    assert datetime.fromisoformat(payload["checked_at"]).tzinfo is not None


@pytest.mark.anyio
async def test_openapi_is_namespaced() -> None:
    app = create_app(Settings(environment="test"))

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        namespaced_response = await client.get("/api/v1/openapi.json")
        root_response = await client.get("/openapi.json")

    assert namespaced_response.status_code == 200
    assert root_response.status_code == 404
