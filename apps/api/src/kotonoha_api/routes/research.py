from uuid import UUID

from fastapi import APIRouter, status

from kotonoha_api.dependencies import (
    ArtifactStoreDependency,
    IntegritySignerDependency,
    OwnerIdDependency,
    PdfDownloaderDependency,
    ResearchRegistryDependency,
    SessionDependency,
    SettingsDependency,
)
from kotonoha_api.research.downloads import OpenAccessDownloadService
from kotonoha_api.research.service import LiteratureService, SearchExecutionResult
from kotonoha_api.schemas import (
    DownloadCandidateResponse,
    DownloadExecuteRequest,
    DownloadExecutionResponse,
    DownloadPreviewRequest,
    ExternalSearchExecuteRequest,
    ExternalSearchHitResponse,
    ExternalSearchPreviewRequest,
    ExternalSearchResponse,
    ExternalSearchRunResponse,
    LiteratureRecordResponse,
    ResearchProviderStatusResponse,
    ZoteroSyncRequest,
    ZoteroSyncResponse,
    ZoteroSyncStateResponse,
)

router = APIRouter(tags=["research"])


def _literature_service(
    session: SessionDependency,
    registry: ResearchRegistryDependency,
    signer: IntegritySignerDependency,
    settings: SettingsDependency,
) -> LiteratureService:
    return LiteratureService(
        session,
        registry=registry,
        signer=signer,
        search_max_results=settings.research_search_max_results,
    )


def _search_response(
    result: SearchExecutionResult, *, requires_confirmation: bool = False
) -> ExternalSearchResponse:
    return ExternalSearchResponse(
        run=ExternalSearchRunResponse.model_validate(result.run),
        hits=[ExternalSearchHitResponse.model_validate(hit) for hit in result.hits],
        requires_confirmation=requires_confirmation,
    )


@router.get("/research-providers", response_model=list[ResearchProviderStatusResponse])
def list_research_providers(
    registry: ResearchRegistryDependency,
) -> list[ResearchProviderStatusResponse]:
    return [
        ResearchProviderStatusResponse.model_validate(item, from_attributes=True)
        for item in registry.statuses()
    ]


@router.post(
    "/projects/{project_id}/literature/zotero/sync",
    response_model=ZoteroSyncResponse,
)
def sync_zotero(
    project_id: UUID,
    payload: ZoteroSyncRequest,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
    settings: SettingsDependency,
    registry: ResearchRegistryDependency,
    signer: IntegritySignerDependency,
) -> ZoteroSyncResponse:
    result = _literature_service(session, registry, signer, settings).sync_zotero(
        owner_id=owner_id,
        project_id=project_id,
        max_items=settings.zotero_sync_max_items,
        full=payload.full,
    )
    return ZoteroSyncResponse(
        state=ZoteroSyncStateResponse.model_validate(result.state),
        imported=result.imported,
        updated=result.updated,
        deleted=result.deleted,
    )


@router.get(
    "/projects/{project_id}/literature",
    response_model=list[LiteratureRecordResponse],
)
def list_literature(
    project_id: UUID,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
    settings: SettingsDependency,
    registry: ResearchRegistryDependency,
    signer: IntegritySignerDependency,
    include_deleted: bool = False,
) -> list[LiteratureRecordResponse]:
    records = _literature_service(session, registry, signer, settings).list_records(
        owner_id=owner_id,
        project_id=project_id,
        include_deleted=include_deleted,
    )
    return [LiteratureRecordResponse.model_validate(item) for item in records]


@router.post(
    "/projects/{project_id}/research/search/preview",
    response_model=ExternalSearchResponse,
    status_code=status.HTTP_201_CREATED,
)
def preview_external_search(
    project_id: UUID,
    payload: ExternalSearchPreviewRequest,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
    settings: SettingsDependency,
    registry: ResearchRegistryDependency,
    signer: IntegritySignerDependency,
) -> ExternalSearchResponse:
    service = _literature_service(session, registry, signer, settings)
    run = service.preview_search(
        owner_id=owner_id,
        project_id=project_id,
        provider=payload.provider,
        query=payload.query,
        limit=payload.limit,
    )
    return _search_response(SearchExecutionResult(run=run, hits=()), requires_confirmation=True)


@router.post(
    "/projects/{project_id}/research/searches/{run_id}/execute",
    response_model=ExternalSearchResponse,
)
def execute_external_search(
    project_id: UUID,
    run_id: UUID,
    payload: ExternalSearchExecuteRequest,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
    settings: SettingsDependency,
    registry: ResearchRegistryDependency,
    signer: IntegritySignerDependency,
) -> ExternalSearchResponse:
    result = _literature_service(session, registry, signer, settings).execute_search(
        owner_id=owner_id,
        project_id=project_id,
        run_id=run_id,
        request_sha256=payload.request_sha256,
    )
    return _search_response(result)


@router.get(
    "/projects/{project_id}/research/searches/{run_id}",
    response_model=ExternalSearchResponse,
)
def get_external_search(
    project_id: UUID,
    run_id: UUID,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
    settings: SettingsDependency,
    registry: ResearchRegistryDependency,
    signer: IntegritySignerDependency,
) -> ExternalSearchResponse:
    result = _literature_service(session, registry, signer, settings).get_search(
        owner_id=owner_id,
        project_id=project_id,
        run_id=run_id,
    )
    return _search_response(result)


@router.post(
    "/projects/{project_id}/downloads/preview",
    response_model=DownloadCandidateResponse,
    status_code=status.HTTP_201_CREATED,
)
def preview_open_access_download(
    project_id: UUID,
    payload: DownloadPreviewRequest,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
    settings: SettingsDependency,
    signer: IntegritySignerDependency,
    downloader: PdfDownloaderDependency,
    artifact_store: ArtifactStoreDependency,
) -> DownloadCandidateResponse:
    candidate = OpenAccessDownloadService(
        session,
        signer=signer,
        downloader=downloader,
        artifact_store=artifact_store,
        max_bytes=settings.research_download_max_bytes,
    ).preview(
        owner_id=owner_id,
        project_id=project_id,
        literature_record_id=payload.literature_record_id,
        source_url=payload.source_url,
    )
    return DownloadCandidateResponse.model_validate(candidate)


@router.post(
    "/projects/{project_id}/downloads/{candidate_id}/execute",
    response_model=DownloadExecutionResponse,
)
def execute_open_access_download(
    project_id: UUID,
    candidate_id: UUID,
    payload: DownloadExecuteRequest,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
    settings: SettingsDependency,
    signer: IntegritySignerDependency,
    downloader: PdfDownloaderDependency,
    artifact_store: ArtifactStoreDependency,
) -> DownloadExecutionResponse:
    result = OpenAccessDownloadService(
        session,
        signer=signer,
        downloader=downloader,
        artifact_store=artifact_store,
        max_bytes=settings.research_download_max_bytes,
    ).execute(
        owner_id=owner_id,
        project_id=project_id,
        candidate_id=candidate_id,
        payload_sha256=payload.payload_sha256,
    )
    return DownloadExecutionResponse(
        candidate=DownloadCandidateResponse.model_validate(result.candidate),
        document_id=None if result.ingested is None else result.ingested.document.id,
        parse_job_id=None if result.ingested is None else result.ingested.job.id,
    )


@router.get(
    "/projects/{project_id}/downloads/{candidate_id}",
    response_model=DownloadCandidateResponse,
)
def get_open_access_download(
    project_id: UUID,
    candidate_id: UUID,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
    settings: SettingsDependency,
    signer: IntegritySignerDependency,
    downloader: PdfDownloaderDependency,
    artifact_store: ArtifactStoreDependency,
) -> DownloadCandidateResponse:
    candidate = OpenAccessDownloadService(
        session,
        signer=signer,
        downloader=downloader,
        artifact_store=artifact_store,
        max_bytes=settings.research_download_max_bytes,
    ).get(
        owner_id=owner_id,
        project_id=project_id,
        candidate_id=candidate_id,
    )
    return DownloadCandidateResponse.model_validate(candidate)
