import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest
from conftest import alembic_config
from fastapi import FastAPI
from fastapi.testclient import TestClient

from alembic import command
from kotonoha_api.config import Settings
from kotonoha_api.db.repositories import ProjectRepository, UserRepository
from kotonoha_api.domain.enums import ProjectKind
from kotonoha_api.main import create_app

REPOSITORY = Path(__file__).parents[3]
DOCX_SOURCE = REPOSITORY / "fixtures/synthetic_kirikou/input/c_journal_with_feedback.docx"


@pytest.fixture
def workspace_client(tmp_path: Path) -> Iterator[tuple[TestClient, Settings]]:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'api.db'}"
    command.upgrade(alembic_config(database_url), "head")
    settings = Settings(
        environment="test",
        database_url=database_url,
        artifact_root=tmp_path / "artifacts",
        job_worker_enabled=False,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        yield client, settings


def create_project(client: TestClient, name: str = "C刊论文") -> str:
    response = client.post(
        "/api/v1/projects",
        json={"name": name, "kind": "journal_article", "description": "修改闭环"},
    )
    assert response.status_code == 201
    return str(response.json()["id"])


def upload_docx(client: TestClient, project_id: str) -> dict[str, Any]:
    response = client.post(
        f"/api/v1/projects/{project_id}/documents",
        files={
            "file": (
                "论文初稿.docx",
                DOCX_SOURCE.read_bytes(),
                "application/octet-stream",
            )
        },
        data={"role": "manuscript", "title": "雾乡的边界表象", "language_code": "zh-CN"},
    )
    assert response.status_code == 202
    payload: dict[str, Any] = response.json()
    return payload


def test_project_and_document_upload_api_is_idempotent_and_downloads_exact_bytes(
    workspace_client: tuple[TestClient, Settings],
) -> None:
    client, settings = workspace_client
    project_id = create_project(client)

    first = upload_docx(client, project_id)
    duplicate = upload_docx(client, project_id)

    assert first["artifact_created"] is True
    assert first["document_created"] is True
    assert first["job_created"] is True
    assert duplicate["artifact_created"] is False
    assert duplicate["document_created"] is False
    assert duplicate["job_created"] is False
    assert duplicate["artifact"] == first["artifact"]
    assert duplicate["document"] == first["document"]
    assert duplicate["version"] == first["version"]
    assert duplicate["job"] == first["job"]

    artifacts = client.get(f"/api/v1/projects/{project_id}/artifacts").json()
    documents = client.get(f"/api/v1/projects/{project_id}/documents").json()
    jobs = client.get(f"/api/v1/projects/{project_id}/jobs").json()
    assert len(artifacts) == len(documents) == len(jobs) == 1
    assert "storage_key" not in artifacts[0]
    assert "lease_owner" not in jobs[0]
    assert artifacts[0]["media_type"].endswith("wordprocessingml.document")

    artifact_id = str(artifacts[0]["id"])
    download = client.get(f"/api/v1/projects/{project_id}/artifacts/{artifact_id}/content")
    assert download.status_code == 200
    assert download.content == DOCX_SOURCE.read_bytes()
    assert download.headers["cache-control"] == "private, no-store"
    assert download.headers["x-content-type-options"] == "nosniff"
    assert settings.local_user_id == UUID("00000000-0000-0000-0000-000000000001")


def test_upload_rejects_spoofed_unsupported_unsafe_and_oversized_files(
    tmp_path: Path,
) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'limited.db'}"
    command.upgrade(alembic_config(database_url), "head")
    settings = Settings(
        environment="test",
        database_url=database_url,
        artifact_root=tmp_path / "artifacts",
        upload_max_bytes=16,
        job_worker_enabled=False,
    )
    with TestClient(create_app(settings)) as client:
        project_id = create_project(client)
        cases = [
            ("spoofed.docx", b"not a zip", 415),
            ("notes.exe", b"plain text", 415),
            ("../notes.txt", b"plain text", 415),
            ("large.txt", b"x" * 17, 413),
            ("request-too-large.txt", b"x" * (2 * 1024 * 1024), 413),
        ]
        for filename, content, expected_status in cases:
            response = client.post(
                f"/api/v1/projects/{project_id}/documents",
                files={"file": (filename, content, "application/octet-stream")},
            )
            assert response.status_code == expected_status, filename

        assert client.get(f"/api/v1/projects/{project_id}/artifacts").json() == []
        stored_files = [
            path
            for path in settings.artifact_root.rglob("*")
            if path.is_file() and ".tmp" not in path.parts
        ]
        assert stored_files == []


def test_server_identity_and_project_scope_hide_foreign_resources(
    workspace_client: tuple[TestClient, Settings],
) -> None:
    client, _settings = workspace_client
    own_project_id = create_project(client, "自己的项目")
    upload = upload_docx(client, own_project_id)
    artifact_id = str(dict(upload["artifact"])["id"])
    document_id = str(dict(upload["document"])["id"])
    job_id = str(dict(upload["job"])["id"])

    other_project_id = create_project(client, "另一个项目")
    protected_paths = [
        f"/api/v1/projects/{other_project_id}/artifacts/{artifact_id}",
        f"/api/v1/projects/{other_project_id}/artifacts/{artifact_id}/content",
        f"/api/v1/projects/{other_project_id}/documents/{document_id}",
        f"/api/v1/projects/{other_project_id}/jobs/{job_id}",
    ]
    for path in protected_paths:
        response = client.get(path)
        assert response.status_code == 404
        assert response.json()["detail"]["message"] == "resource not found"

    app = cast(FastAPI, client.app)
    with app.state.database.session() as session:
        foreign_user = UserRepository(session).create("其他研究者")
        foreign_project = ProjectRepository(session).create(
            owner_id=foreign_user.id,
            name="不可见项目",
            kind=ProjectKind.THESIS,
        )
    assert client.get(f"/api/v1/projects/{foreign_project.id}").status_code == 404


def test_queued_job_cancel_retry_and_invalid_transition_contract(
    workspace_client: tuple[TestClient, Settings],
) -> None:
    client, _settings = workspace_client
    project_id = create_project(client)
    upload = upload_docx(client, project_id)
    job_id = str(dict(upload["job"])["id"])

    cancelled = client.post(f"/api/v1/projects/{project_id}/jobs/{job_id}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["finished_at"] is not None
    assert client.post(f"/api/v1/projects/{project_id}/jobs/{job_id}/cancel").status_code == 200

    retried = client.post(f"/api/v1/projects/{project_id}/jobs/{job_id}/retry")
    assert retried.status_code == 200
    assert retried.json()["status"] == "queued"
    assert retried.json()["attempt"] == 0

    conflict = client.post(f"/api/v1/projects/{project_id}/jobs/{job_id}/retry")
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "state_conflict"

    document_id = str(dict(upload["document"])["id"])
    version_id = str(dict(upload["version"])["id"])
    result = client.get(
        f"/api/v1/projects/{project_id}/documents/{document_id}/versions/{version_id}/parse"
    )
    assert result.status_code == 404


@pytest.mark.system_cgroup
def test_application_lifecycle_processes_upload_with_real_isolated_worker(
    tmp_path: Path,
) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'live-worker.db'}"
    command.upgrade(alembic_config(database_url), "head")
    settings = Settings(
        environment="test",
        database_url=database_url,
        artifact_root=tmp_path / "artifacts",
        job_worker_enabled=True,
        job_poll_interval_seconds=0.05,
        job_lease_seconds=60,
        parse_timeout_seconds=30,
        parse_memory_limit_bytes=512 * 1024 * 1024,
        parse_swap_limit_bytes=64 * 1024 * 1024,
        parse_output_limit_bytes=8 * 1024 * 1024,
        parse_task_limit=32,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        project_id = create_project(client)
        upload = client.post(
            f"/api/v1/projects/{project_id}/documents",
            files={"file": ("teacher-chat.txt", "请补充先行研究。".encode(), "text/plain")},
            data={"role": "feedback"},
        )
        assert upload.status_code == 202
        payload = upload.json()
        job_id = payload["job"]["id"]
        deadline = time.monotonic() + 5
        job: dict[str, Any] = payload["job"]
        while job["status"] not in {"succeeded", "failed", "cancelled"}:
            assert time.monotonic() < deadline
            time.sleep(0.05)
            job = client.get(f"/api/v1/projects/{project_id}/jobs/{job_id}").json()

        assert job["status"] == "succeeded"
        document_id = payload["document"]["id"]
        version_id = payload["version"]["id"]
        parsed = client.get(
            f"/api/v1/projects/{project_id}/documents/{document_id}/versions/{version_id}/parse"
        )
        assert parsed.status_code == 200
        assert parsed.json()["blocks"][0]["text"] == "请补充先行研究。"
    assert app.state.job_worker_loop.is_alive is False
