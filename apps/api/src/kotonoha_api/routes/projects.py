from uuid import UUID

from fastapi import APIRouter, status

from kotonoha_api.db.repositories import ProjectRepository
from kotonoha_api.dependencies import OwnerIdDependency, SessionDependency
from kotonoha_api.domain.errors import ResourceNotFoundError
from kotonoha_api.schemas import ProjectCreate, ProjectResponse

router = APIRouter(prefix="/projects", tags=["projects"])


@router.post("", response_model=ProjectResponse, status_code=status.HTTP_201_CREATED)
def create_project(
    payload: ProjectCreate,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
) -> ProjectResponse:
    project = ProjectRepository(session).create(
        owner_id=owner_id,
        name=payload.name.strip(),
        kind=payload.kind,
        description=None if payload.description is None else payload.description.strip() or None,
    )
    return ProjectResponse.model_validate(project)


@router.get("", response_model=list[ProjectResponse])
def list_projects(
    session: SessionDependency,
    owner_id: OwnerIdDependency,
) -> list[ProjectResponse]:
    return [
        ProjectResponse.model_validate(project)
        for project in ProjectRepository(session).list_owned(owner_id)
    ]


@router.get("/{project_id}", response_model=ProjectResponse)
def get_project(
    project_id: UUID,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
) -> ProjectResponse:
    project = ProjectRepository(session).get_owned(owner_id=owner_id, project_id=project_id)
    if project is None:
        raise ResourceNotFoundError("project not found")
    return ProjectResponse.model_validate(project)
