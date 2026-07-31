from datetime import datetime

import httpx
import pytest

from kotonoha_api.config import Settings
from kotonoha_api.main import create_app


def make_test_settings() -> Settings:
    return Settings(environment="test", database_url="sqlite+pysqlite:///:memory:")


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_health_endpoint_reports_runtime_status() -> None:
    app = create_app(make_test_settings())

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
    app = create_app(make_test_settings())

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        namespaced_response = await client.get("/api/v1/openapi.json")
        root_response = await client.get("/openapi.json")

    assert namespaced_response.status_code == 200
    assert root_response.status_code == 404


def test_application_wires_database_and_artifact_store() -> None:
    settings = make_test_settings()
    app = create_app(settings)

    assert app.state.database.url == settings.database_url
    assert app.state.artifact_store.root == settings.artifact_root.resolve()
