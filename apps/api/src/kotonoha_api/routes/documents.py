from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, File, Form, UploadFile, status
from fastapi.responses import FileResponse

from kotonoha_api.db.repositories import (
    ArtifactRepository,
    DocumentRepository,
    ParseJobRepository,
    ParseResultRepository,
    ProjectRepository,
)
from kotonoha_api.dependencies import (
    ArtifactStoreDependency,
    OwnerIdDependency,
    SessionDependency,
    SettingsDependency,
)
from kotonoha_api.domain.enums import ArtifactRole
from kotonoha_api.domain.errors import ArtifactIntegrityError, ResourceNotFoundError
from kotonoha_api.schemas import (
    ArtifactResponse,
    ContentBlockResponse,
    DocumentAnnotationResponse,
    DocumentParseResponse,
    DocumentResponse,
    DocumentUploadResponse,
    DocumentVersionResponse,
    ParseJobResponse,
    ParseResultResponse,
)
from kotonoha_api.uploads import DocumentUploadService

router = APIRouter(prefix="/projects/{project_id}", tags=["documents"])


def _require_project(session: SessionDependency, owner_id: UUID, project_id: UUID) -> None:
    if ProjectRepository(session).get_owned(owner_id=owner_id, project_id=project_id) is None:
        raise ResourceNotFoundError("project not found")


@router.post(
    "/documents",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def upload_document(
    project_id: UUID,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
    artifact_store: ArtifactStoreDependency,
    settings: SettingsDependency,
    file: Annotated[UploadFile, File()],
    role: Annotated[ArtifactRole, Form()] = ArtifactRole.OTHER,
    title: Annotated[str | None, Form(max_length=500)] = None,
    language_code: Annotated[str | None, Form(max_length=35)] = None,
) -> DocumentUploadResponse:
    _require_project(session, owner_id, project_id)
    ingested = DocumentUploadService(
        artifact_store,
        max_bytes=settings.upload_max_bytes,
    ).ingest(
        session=session,
        owner_id=owner_id,
        project_id=project_id,
        stream=file.file,
        filename=file.filename or "",
        role=role,
        title=title,
        language_code=language_code,
    )
    return DocumentUploadResponse(
        artifact=ArtifactResponse.model_validate(ingested.artifact),
        document=DocumentResponse.model_validate(ingested.document),
        version=DocumentVersionResponse.model_validate(ingested.version),
        job=ParseJobResponse.model_validate(ingested.job),
        artifact_created=ingested.artifact_created,
        document_created=ingested.document_created,
        job_created=ingested.job_created,
    )


@router.get("/artifacts", response_model=list[ArtifactResponse])
def list_artifacts(
    project_id: UUID,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
) -> list[ArtifactResponse]:
    _require_project(session, owner_id, project_id)
    return [
        ArtifactResponse.model_validate(artifact)
        for artifact in ArtifactRepository(session).list_owned(
            owner_id=owner_id,
            project_id=project_id,
        )
    ]


@router.get("/artifacts/{artifact_id}", response_model=ArtifactResponse)
def get_artifact(
    project_id: UUID,
    artifact_id: UUID,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
) -> ArtifactResponse:
    artifact = ArtifactRepository(session).get_owned(
        owner_id=owner_id,
        project_id=project_id,
        artifact_id=artifact_id,
    )
    if artifact is None:
        raise ResourceNotFoundError("artifact not found")
    return ArtifactResponse.model_validate(artifact)


@router.get("/artifacts/{artifact_id}/content", response_class=FileResponse)
def download_artifact(
    project_id: UUID,
    artifact_id: UUID,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
    artifact_store: ArtifactStoreDependency,
) -> FileResponse:
    artifact = ArtifactRepository(session).get_owned(
        owner_id=owner_id,
        project_id=project_id,
        artifact_id=artifact_id,
    )
    if artifact is None:
        raise ResourceNotFoundError("artifact not found")
    try:
        verified = artifact_store.verify(artifact.storage_key)
    except FileNotFoundError as error:
        raise ArtifactIntegrityError("stored artifact is missing") from error
    if verified.sha256 != artifact.sha256 or verified.byte_size != artifact.byte_size:
        raise ArtifactIntegrityError("stored artifact metadata does not match its bytes")
    return FileResponse(
        artifact_store.resolve(artifact.storage_key),
        media_type=artifact.media_type,
        filename=artifact.original_name,
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/documents", response_model=list[DocumentResponse])
def list_documents(
    project_id: UUID,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
) -> list[DocumentResponse]:
    _require_project(session, owner_id, project_id)
    return [
        DocumentResponse.model_validate(document)
        for document in DocumentRepository(session).list_owned(
            owner_id=owner_id,
            project_id=project_id,
        )
    ]


@router.get("/documents/{document_id}", response_model=DocumentResponse)
def get_document(
    project_id: UUID,
    document_id: UUID,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
) -> DocumentResponse:
    document = DocumentRepository(session).get_owned(
        owner_id=owner_id,
        project_id=project_id,
        document_id=document_id,
    )
    if document is None:
        raise ResourceNotFoundError("document not found")
    return DocumentResponse.model_validate(document)


@router.get(
    "/documents/{document_id}/versions",
    response_model=list[DocumentVersionResponse],
)
def list_document_versions(
    project_id: UUID,
    document_id: UUID,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
) -> list[DocumentVersionResponse]:
    document = DocumentRepository(session).get_owned(
        owner_id=owner_id,
        project_id=project_id,
        document_id=document_id,
    )
    if document is None:
        raise ResourceNotFoundError("document not found")
    return [
        DocumentVersionResponse.model_validate(version)
        for version in DocumentRepository(session).list_versions(
            owner_id=owner_id,
            project_id=project_id,
            document_id=document_id,
        )
    ]


@router.get(
    "/documents/{document_id}/versions/{version_id}/parse",
    response_model=ParseResultResponse,
)
def get_parse_result(
    project_id: UUID,
    document_id: UUID,
    version_id: UUID,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
) -> ParseResultResponse:
    repository = ParseResultRepository(session)
    parse = repository.get_owned(
        owner_id=owner_id,
        project_id=project_id,
        document_id=document_id,
        version_id=version_id,
    )
    if parse is None:
        raise ResourceNotFoundError("parse result not found")
    documents = DocumentRepository(session)
    return ParseResultResponse(
        parse=DocumentParseResponse.model_validate(parse),
        blocks=[
            ContentBlockResponse.model_validate(block)
            for block in documents.list_blocks(
                owner_id=owner_id,
                project_id=project_id,
                document_id=document_id,
                version_id=version_id,
            )
        ],
        annotations=[
            DocumentAnnotationResponse.model_validate(annotation)
            for annotation in repository.list_annotations(
                owner_id=owner_id,
                project_id=project_id,
                document_id=document_id,
                version_id=version_id,
            )
        ],
    )


@router.get("/jobs", response_model=list[ParseJobResponse])
def list_jobs(
    project_id: UUID,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
) -> list[ParseJobResponse]:
    _require_project(session, owner_id, project_id)
    return [
        ParseJobResponse.model_validate(job)
        for job in ParseJobRepository(session).list_owned(
            owner_id=owner_id,
            project_id=project_id,
        )
    ]


@router.get("/jobs/{job_id}", response_model=ParseJobResponse)
def get_job(
    project_id: UUID,
    job_id: UUID,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
) -> ParseJobResponse:
    job = ParseJobRepository(session).get_owned(
        owner_id=owner_id,
        project_id=project_id,
        job_id=job_id,
    )
    if job is None:
        raise ResourceNotFoundError("job not found")
    return ParseJobResponse.model_validate(job)


@router.post("/jobs/{job_id}/cancel", response_model=ParseJobResponse)
def cancel_job(
    project_id: UUID,
    job_id: UUID,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
) -> ParseJobResponse:
    job = ParseJobRepository(session).request_cancel(
        owner_id=owner_id,
        project_id=project_id,
        job_id=job_id,
    )
    return ParseJobResponse.model_validate(job)


@router.post("/jobs/{job_id}/retry", response_model=ParseJobResponse)
def retry_job(
    project_id: UUID,
    job_id: UUID,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
) -> ParseJobResponse:
    job = ParseJobRepository(session).retry(
        owner_id=owner_id,
        project_id=project_id,
        job_id=job_id,
    )
    return ParseJobResponse.model_validate(job)
