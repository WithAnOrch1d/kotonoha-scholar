from collections.abc import Iterator
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from kotonoha_api.config import Settings
from kotonoha_api.db.database import Database
from kotonoha_api.storage.artifact_store import ArtifactStore


def get_database(request: Request) -> Database:
    return request.app.state.database


def get_artifact_store(request: Request) -> ArtifactStore:
    return request.app.state.artifact_store


def get_settings_from_app(request: Request) -> Settings:
    return request.app.state.settings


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
