from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from kotonoha_api import __version__
from kotonoha_api.config import Settings, get_settings
from kotonoha_api.routes.health import router as health_router


def create_app(settings: Settings | None = None) -> FastAPI:
    runtime_settings = settings or get_settings()
    application = FastAPI(
        title=runtime_settings.app_name,
        version=__version__,
        docs_url=f"{runtime_settings.api_prefix}/docs",
        openapi_url=f"{runtime_settings.api_prefix}/openapi.json",
        redoc_url=None,
    )
    application.state.settings = runtime_settings
    application.add_middleware(
        CORSMiddleware,
        allow_origins=runtime_settings.allowed_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.include_router(health_router, prefix=runtime_settings.api_prefix)
    return application


app = create_app()
