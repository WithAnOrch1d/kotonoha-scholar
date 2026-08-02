from uuid import UUID

from fastapi import APIRouter, status

from kotonoha_api.dependencies import (
    OwnerIdDependency,
    SessionDependency,
    SettingsDependency,
    TextEmbedderDependency,
)
from kotonoha_api.retrieval.service import EvidenceIndexService, RetrievalService, SearchResult
from kotonoha_api.schemas import (
    EvidenceHitResponse,
    EvidenceIndexResponse,
    RetrievalSearchRequest,
    RetrievalSearchResponse,
)

router = APIRouter(prefix="/projects/{project_id}", tags=["retrieval"])


def _search_response(result: SearchResult) -> RetrievalSearchResponse:
    return RetrievalSearchResponse(
        run_id=result.run_id,
        project_id=result.project_id,
        query=result.query,
        mode=result.mode,
        model_id=result.model_id,
        index_version=result.index_version,
        document_version_ids=result.version_ids,
        latency_ms=result.latency_ms,
        hits=[EvidenceHitResponse.model_validate(hit, from_attributes=True) for hit in result.hits],
    )


@router.post(
    "/documents/{document_id}/versions/{version_id}/evidence-index",
    response_model=EvidenceIndexResponse,
    status_code=status.HTTP_200_OK,
)
def index_document_version(
    project_id: UUID,
    document_id: UUID,
    version_id: UUID,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
    settings: SettingsDependency,
    embedder: TextEmbedderDependency,
) -> EvidenceIndexResponse:
    result = EvidenceIndexService(
        session,
        embedder=embedder,
        index_version=settings.retrieval_index_version,
        max_chars=settings.retrieval_chunk_max_chars,
        overlap_chars=settings.retrieval_chunk_overlap_chars,
    ).index_version(
        owner_id=owner_id,
        project_id=project_id,
        document_id=document_id,
        version_id=version_id,
    )
    return EvidenceIndexResponse.model_validate(result, from_attributes=True)


@router.post("/retrieval/search", response_model=RetrievalSearchResponse)
def search_evidence(
    project_id: UUID,
    payload: RetrievalSearchRequest,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
    settings: SettingsDependency,
    embedder: TextEmbedderDependency,
) -> RetrievalSearchResponse:
    result = RetrievalService(
        session,
        embedder=embedder,
        index_version=settings.retrieval_index_version,
        candidate_limit=settings.retrieval_candidate_limit,
        max_query_chars=settings.retrieval_max_query_chars,
    ).search(
        owner_id=owner_id,
        project_id=project_id,
        query=payload.query,
        mode=payload.mode,
        top_k=payload.top_k,
        version_ids=payload.document_version_ids,
    )
    return _search_response(result)


@router.get("/retrieval/runs/{run_id}", response_model=RetrievalSearchResponse)
def get_retrieval_run(
    project_id: UUID,
    run_id: UUID,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
    settings: SettingsDependency,
    embedder: TextEmbedderDependency,
) -> RetrievalSearchResponse:
    result = RetrievalService(
        session,
        embedder=embedder,
        index_version=settings.retrieval_index_version,
        candidate_limit=settings.retrieval_candidate_limit,
        max_query_chars=settings.retrieval_max_query_chars,
    ).get_run(owner_id=owner_id, project_id=project_id, run_id=run_id)
    return _search_response(result)
