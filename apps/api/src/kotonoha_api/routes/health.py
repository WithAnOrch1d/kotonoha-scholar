from datetime import UTC, datetime

from fastapi import APIRouter, Request

from kotonoha_api import __version__
from kotonoha_api.config import Settings
from kotonoha_api.schemas import HealthResponse

router = APIRouter(tags=["system"])


@router.get("/health", response_model=HealthResponse)
def health(request: Request) -> HealthResponse:
    settings: Settings = request.app.state.settings
    return HealthResponse(
        status="ok",
        service=settings.app_name,
        version=__version__,
        environment=settings.environment,
        checked_at=datetime.now(UTC),
    )
