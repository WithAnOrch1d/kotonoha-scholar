from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from kotonoha_api import __version__
from kotonoha_api.config import Settings, get_settings
from kotonoha_api.db.database import Database
from kotonoha_api.db.repositories import UserRepository
from kotonoha_api.domain.errors import (
    ArtifactIntegrityError,
    DomainError,
    JobStateConflictError,
    ResourceNotFoundError,
    UnsafeUploadError,
    UploadTooLargeError,
)
from kotonoha_api.jobs.executor import IsolatedParseExecutor, IsolationLimits
from kotonoha_api.jobs.runner import JobWorker, JobWorkerLoop
from kotonoha_api.middleware import UploadBodyLimitMiddleware
from kotonoha_api.routes.documents import router as documents_router
from kotonoha_api.routes.health import router as health_router
from kotonoha_api.routes.projects import router as projects_router
from kotonoha_api.storage.artifact_store import ArtifactStore


def create_app(settings: Settings | None = None) -> FastAPI:
    runtime_settings = settings or get_settings()
    database = Database(runtime_settings.database_url)
    artifact_store = ArtifactStore(runtime_settings.artifact_root)
    job_loop: JobWorkerLoop | None = None
    if runtime_settings.job_worker_enabled:
        repository_root = Path(__file__).resolve().parents[4]
        executor = IsolatedParseExecutor(
            project_root=repository_root,
            limits=IsolationLimits(
                memory_bytes=runtime_settings.parse_memory_limit_bytes,
                swap_bytes=runtime_settings.parse_swap_limit_bytes,
                output_bytes=runtime_settings.parse_output_limit_bytes,
                task_count=runtime_settings.parse_task_limit,
                timeout_seconds=runtime_settings.parse_timeout_seconds,
            ),
        )
        job_loop = JobWorkerLoop(
            JobWorker(
                database=database,
                artifact_store=artifact_store,
                executor=executor,
                owner_id=runtime_settings.local_user_id,
                lease_seconds=runtime_settings.job_lease_seconds,
            ),
            poll_interval_seconds=runtime_settings.job_poll_interval_seconds,
        )

    @asynccontextmanager
    async def lifespan(_application: FastAPI) -> AsyncIterator[None]:
        with database.session() as session:
            UserRepository(session).ensure(
                user_id=runtime_settings.local_user_id,
                display_name=runtime_settings.local_user_display_name,
            )
        if job_loop is not None:
            job_loop.start()
        try:
            yield
        finally:
            if job_loop is not None:
                job_loop.stop()
            database.dispose()

    application = FastAPI(
        title=runtime_settings.app_name,
        version=__version__,
        docs_url=f"{runtime_settings.api_prefix}/docs",
        openapi_url=f"{runtime_settings.api_prefix}/openapi.json",
        redoc_url=None,
        lifespan=lifespan,
    )
    application.state.settings = runtime_settings
    application.state.database = database
    application.state.artifact_store = artifact_store
    application.state.job_worker_loop = job_loop
    application.add_middleware(
        UploadBodyLimitMiddleware,
        api_prefix=runtime_settings.api_prefix,
        upload_max_bytes=runtime_settings.upload_max_bytes,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=runtime_settings.allowed_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.include_router(health_router, prefix=runtime_settings.api_prefix)
    application.include_router(projects_router, prefix=runtime_settings.api_prefix)
    application.include_router(documents_router, prefix=runtime_settings.api_prefix)

    @application.exception_handler(DomainError)
    async def domain_error_handler(_request: Request, error: DomainError) -> JSONResponse:
        if isinstance(error, ResourceNotFoundError):
            return JSONResponse(
                status_code=404,
                content={
                    "detail": {
                        "code": "resource_not_found",
                        "message": "resource not found",
                    }
                },
            )
        if isinstance(error, UploadTooLargeError):
            status_code, code = 413, "upload_too_large"
        elif isinstance(error, UnsafeUploadError):
            status_code, code = 415, "unsafe_upload"
        elif isinstance(error, (JobStateConflictError, ArtifactIntegrityError)):
            status_code, code = 409, "state_conflict"
        else:
            status_code, code = 400, "domain_error"
        return JSONResponse(
            status_code=status_code,
            content={"detail": {"code": code, "message": str(error)}},
        )

    return application


app = create_app()
