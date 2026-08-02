from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from kotonoha_api import __version__
from kotonoha_api.assistant.runtime import AssistantRuntime
from kotonoha_api.config import Settings, get_settings
from kotonoha_api.db.database import Database
from kotonoha_api.db.repositories import UserRepository
from kotonoha_api.domain.errors import (
    ArtifactIntegrityError,
    ConsentRequiredError,
    DomainError,
    ExternalActionConflictError,
    InvalidResearchRequestError,
    JobStateConflictError,
    ModelBudgetExceededError,
    ModelTaskConflictError,
    ProviderUnavailableError,
    ResearchProviderError,
    ResourceNotFoundError,
    ToolPermissionError,
    UnsafeExternalResourceError,
    UnsafeUploadError,
    UploadTooLargeError,
    WorkflowConflictError,
    WorkflowIntegrityError,
)
from kotonoha_api.jobs.executor import IsolatedParseExecutor, IsolationLimits
from kotonoha_api.jobs.runner import JobWorker, JobWorkerLoop
from kotonoha_api.middleware import UploadBodyLimitMiddleware
from kotonoha_api.providers.registry import ProviderRegistry
from kotonoha_api.research.clients import ResearchClientRegistry, ResearchRegistry
from kotonoha_api.research.downloads import SafePdfDownloader
from kotonoha_api.retrieval.embeddings import FastEmbedTextEmbedder, TextEmbedder
from kotonoha_api.routes.assistant import router as assistant_router
from kotonoha_api.routes.documents import router as documents_router
from kotonoha_api.routes.health import router as health_router
from kotonoha_api.routes.models import router as models_router
from kotonoha_api.routes.projects import router as projects_router
from kotonoha_api.routes.research import router as research_router
from kotonoha_api.routes.retrieval import router as retrieval_router
from kotonoha_api.routes.workflows import router as workflows_router
from kotonoha_api.storage.artifact_store import ArtifactStore
from kotonoha_api.workflows.integrity import IntegritySigner
from kotonoha_api.workflows.runtime import WorkflowRuntime


def create_app(
    settings: Settings | None = None,
    *,
    text_embedder: TextEmbedder | None = None,
    provider_registry: ProviderRegistry | None = None,
    research_registry: ResearchRegistry | None = None,
    pdf_downloader: SafePdfDownloader | None = None,
) -> FastAPI:
    runtime_settings = settings or get_settings()
    database = Database(runtime_settings.database_url)
    artifact_store = ArtifactStore(runtime_settings.artifact_root)
    runtime_embedder = text_embedder or FastEmbedTextEmbedder(
        model_id=runtime_settings.retrieval_embedding_model,
        cache_dir=runtime_settings.retrieval_model_cache,
        threads=runtime_settings.retrieval_embedding_threads,
    )
    runtime_providers = provider_registry or ProviderRegistry.from_settings(runtime_settings)
    runtime_research = research_registry or ResearchClientRegistry(runtime_settings)
    runtime_pdf_downloader = pdf_downloader or SafePdfDownloader(
        timeout_seconds=runtime_settings.research_request_timeout_seconds,
        connect_timeout_seconds=runtime_settings.research_connect_timeout_seconds,
        max_bytes=runtime_settings.research_download_max_bytes,
        max_redirects=runtime_settings.research_download_max_redirects,
    )
    integrity_signer = IntegritySigner.from_file(runtime_settings.workflow_signing_key_path)
    workflow_runtime = WorkflowRuntime(
        database=database,
        checkpoint_path=runtime_settings.workflow_checkpoint_path,
        signing_key_path=runtime_settings.workflow_signing_key_path,
        max_reflections=runtime_settings.workflow_max_reflections,
    )
    assistant_runtime = AssistantRuntime(
        database=database,
        checkpoint_path=runtime_settings.assistant_checkpoint_path,
        signing_key_path=runtime_settings.workflow_signing_key_path,
        settings=runtime_settings,
        providers=runtime_providers,
        embedder=runtime_embedder,
        research_registry=runtime_research,
        revision_runtime=workflow_runtime,
    )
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
            runtime_providers.close()
            runtime_research.close()
            runtime_pdf_downloader.close()
            assistant_runtime.close()
            workflow_runtime.close()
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
    application.state.text_embedder = runtime_embedder
    application.state.provider_registry = runtime_providers
    application.state.workflow_runtime = workflow_runtime
    application.state.assistant_runtime = assistant_runtime
    application.state.research_registry = runtime_research
    application.state.pdf_downloader = runtime_pdf_downloader
    application.state.integrity_signer = integrity_signer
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
    application.include_router(retrieval_router, prefix=runtime_settings.api_prefix)
    application.include_router(research_router, prefix=runtime_settings.api_prefix)
    application.include_router(models_router, prefix=runtime_settings.api_prefix)
    application.include_router(workflows_router, prefix=runtime_settings.api_prefix)
    application.include_router(assistant_router, prefix=runtime_settings.api_prefix)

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
        elif isinstance(error, WorkflowIntegrityError):
            status_code, code = 409, "workflow_integrity_error"
        elif isinstance(
            error,
            (
                JobStateConflictError,
                ArtifactIntegrityError,
                ModelTaskConflictError,
                ConsentRequiredError,
                ExternalActionConflictError,
                WorkflowConflictError,
            ),
        ):
            status_code, code = 409, "state_conflict"
        elif isinstance(error, ToolPermissionError):
            status_code, code = 403, "tool_not_allowed"
        elif isinstance(error, ModelBudgetExceededError):
            status_code, code = 422, "model_budget_exceeded"
        elif isinstance(error, ProviderUnavailableError):
            status_code, code = 503, "provider_unavailable"
        elif isinstance(error, InvalidResearchRequestError):
            status_code, code = 422, "invalid_research_request"
        elif isinstance(error, ResearchProviderError):
            status_code, code = 502, "research_provider_error"
        elif isinstance(error, UnsafeExternalResourceError):
            status_code, code = 422, "unsafe_external_resource"
        else:
            status_code, code = 400, "domain_error"
        return JSONResponse(
            status_code=status_code,
            content={"detail": {"code": code, "message": str(error)}},
        )

    return application


app = create_app()
