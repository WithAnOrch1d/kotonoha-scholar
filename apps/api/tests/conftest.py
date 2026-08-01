from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic.config import Config

from alembic import command
from kotonoha_api.db.database import Database
from kotonoha_api.storage.artifact_store import ArtifactStore

API_ROOT = Path(__file__).resolve().parents[1]
REPOSITORY_ROOT = API_ROOT.parents[1]


def alembic_config(database_url: str) -> Config:
    config = Config(str(API_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


@pytest.fixture
def migrated_database(tmp_path: Path) -> Iterator[Database]:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'test.db'}"
    command.upgrade(alembic_config(database_url), "head")
    database = Database(database_url)
    try:
        yield database
    finally:
        database.dispose()


@pytest.fixture
def artifact_store(tmp_path: Path) -> ArtifactStore:
    return ArtifactStore(tmp_path / "artifacts")


@pytest.fixture(scope="session")
def repository_root() -> Path:
    return REPOSITORY_ROOT
