from collections.abc import Iterator
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from kotonoha_api.assistant.runtime import AssistantRuntime
from kotonoha_api.config import Settings
from kotonoha_api.db.database import Database
from kotonoha_api.providers.registry import ProviderRegistry
from kotonoha_api.research.clients import ResearchRegistry
from kotonoha_api.research.downloads import SafePdfDownloader
from kotonoha_api.retrieval.embeddings import TextEmbedder
from kotonoha_api.storage.artifact_store import ArtifactStore
from kotonoha_api.workflows.integrity import IntegritySigner
from kotonoha_api.workflows.runtime import WorkflowRuntime


def get_database(request: Request) -> Database:
    return request.app.state.database


def get_artifact_store(request: Request) -> ArtifactStore:
    return request.app.state.artifact_store


def get_settings_from_app(request: Request) -> Settings:
    return request.app.state.settings


def get_text_embedder(request: Request) -> TextEmbedder:
    return request.app.state.text_embedder  # type: ignore[no-any-return]


def get_provider_registry(request: Request) -> ProviderRegistry:
    return request.app.state.provider_registry  # type: ignore[no-any-return]


def get_workflow_runtime(request: Request) -> WorkflowRuntime:
    return request.app.state.workflow_runtime  # type: ignore[no-any-return]


def get_assistant_runtime(request: Request) -> AssistantRuntime:
    return request.app.state.assistant_runtime  # type: ignore[no-any-return]


def get_research_registry(request: Request) -> ResearchRegistry:
    return request.app.state.research_registry  # type: ignore[no-any-return]


def get_pdf_downloader(request: Request) -> SafePdfDownloader:
    return request.app.state.pdf_downloader  # type: ignore[no-any-return]


def get_integrity_signer(request: Request) -> IntegritySigner:
    return request.app.state.integrity_signer  # type: ignore[no-any-return]


def get_session(database: Annotated[Database, Depends(get_database)]) -> Iterator[Session]:
    with database.session() as session:
        yield session


def get_owner_id(settings: Annotated[Settings, Depends(get_settings_from_app)]) -> UUID:
    # The first local release has no client-selectable identity. Authentication replaces this.
    return settings.local_user_id


SessionDependency = Annotated[Session, Depends(get_session)]
OwnerIdDependency = Annotated[UUID, Depends(get_owner_id)]
ArtifactStoreDependency = Annotated[ArtifactStore, Depends(get_artifact_store)]
SettingsDependency = Annotated[Settings, Depends(get_settings_from_app)]
TextEmbedderDependency = Annotated[TextEmbedder, Depends(get_text_embedder)]
ProviderRegistryDependency = Annotated[ProviderRegistry, Depends(get_provider_registry)]
WorkflowRuntimeDependency = Annotated[WorkflowRuntime, Depends(get_workflow_runtime)]
AssistantRuntimeDependency = Annotated[AssistantRuntime, Depends(get_assistant_runtime)]
ResearchRegistryDependency = Annotated[ResearchRegistry, Depends(get_research_registry)]
PdfDownloaderDependency = Annotated[SafePdfDownloader, Depends(get_pdf_downloader)]
IntegritySignerDependency = Annotated[IntegritySigner, Depends(get_integrity_signer)]
