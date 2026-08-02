from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from conftest import alembic_config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from alembic import command
from kotonoha_api.config import Settings
from kotonoha_api.db.models import ModelCall, ToolInvocation, WorkflowRun
from kotonoha_api.domain.errors import ToolPermissionError
from kotonoha_api.main import create_app
from kotonoha_api.workflows.contracts import RevisionWorkflowState

APPROVAL_ORDER = [
    "cloud_scope",
    "plan",
    "evidence",
    "academic_claim",
    "citation",
    "structural_change",
    "export",
]


@pytest.fixture
def workflow_client(tmp_path: Path) -> Iterator[tuple[TestClient, Settings, FastAPI]]:
    settings = workflow_settings(tmp_path)
    command.upgrade(alembic_config(settings.database_url), "head")
    app = create_app(settings)
    with TestClient(app) as client:
        yield client, settings, app


def workflow_settings(tmp_path: Path) -> Settings:
    return Settings(
        environment="test",
        database_url=f"sqlite+pysqlite:///{tmp_path / 'workflow.db'}",
        artifact_root=tmp_path / "artifacts",
        workflow_checkpoint_path=tmp_path / "checkpoints.db",
        workflow_signing_key_path=tmp_path / "workflow.key",
        workflow_max_reflections=2,
        job_worker_enabled=False,
    )


def create_project(client: TestClient, name: str = "合成论文") -> str:
    response = client.post(
        "/api/v1/projects",
        json={"name": name, "kind": "journal_article"},
    )
    assert response.status_code == 201
    return str(response.json()["id"])


def start_workflow(client: TestClient, project_id: str) -> dict[str, Any]:
    response = client.post(
        f"/api/v1/projects/{project_id}/workflows",
        json={
            "goal": "只使用合成材料验证论文修改工作流",
            "provider": "deepseek",
            "structural_change_expected": False,
        },
    )
    assert response.status_code == 201, response.text
    return cast(dict[str, Any], response.json())


def resume_current(
    client: TestClient,
    project_id: str,
    snapshot: dict[str, Any],
    *,
    decision: str = "approve",
) -> tuple[int, dict[str, Any]]:
    approval = cast(dict[str, Any], snapshot["current_approval"])
    response = client.post(
        f"/api/v1/projects/{project_id}/workflows/{snapshot['run']['id']}/resume",
        json={
            "approval_request_id": approval["id"],
            "payload_sha256": approval["payload_sha256"],
            "decision": decision,
            "comment": "合成样本验收",
        },
    )
    return response.status_code, cast(dict[str, Any], response.json())


def test_seven_approval_workflow_completes_with_bounded_reflection_and_no_model_call(
    workflow_client: tuple[TestClient, Settings, FastAPI],
) -> None:
    client, _settings, app = workflow_client
    project_id = create_project(client)
    snapshot = start_workflow(client, project_id)

    assert snapshot["run"]["status"] == "waiting_for_approval"
    assert snapshot["current_approval"]["approval_type"] == APPROVAL_ORDER[0]
    assert "payload_hmac" not in snapshot["current_approval"]
    assert [item["tool_name"] for item in snapshot["tools"]] == ["inspect_project_inputs"]

    for expected in APPROVAL_ORDER:
        assert snapshot["current_approval"]["approval_type"] == expected
        status_code, snapshot = resume_current(client, project_id, snapshot)
        assert status_code == 200, snapshot

    assert snapshot["run"]["status"] == "succeeded"
    assert snapshot["current_approval"] is None
    assert [item["approval_type"] for item in snapshot["approvals"]] == APPROVAL_ORDER
    assert {item["status"] for item in snapshot["approvals"]} == {"approved"}
    assert snapshot["run"]["reflection_count"] == 1
    assert len([item for item in snapshot["tools"] if item["node_key"] == "propose"]) == 2
    assert all(item["attempt_count"] == 1 for item in snapshot["tools"])
    assert any(
        item["kind"] == "reflection" and item["content"]["reflection_scheduled"] is True
        for item in snapshot["memories"]
    )

    with app.state.database.session() as session:
        assert session.scalar(select(func.count()).select_from(ModelCall)) == 0
        invocations = list(session.scalars(select(ToolInvocation)))
        assert len(invocations) == len({item.idempotency_key for item in invocations})

    runtime = app.state.workflow_runtime
    run = runtime.store.get_owned_run(
        owner_id=app.state.settings.local_user_id,
        project_id=UUID(project_id),
        run_id=UUID(snapshot["run"]["id"]),
    )
    state = dict(runtime.graph.get_state(runtime._config(run.langgraph_thread_id)).values)
    assert "goal" not in state
    assert "只使用合成材料验证论文修改工作流" not in str(state)


def test_wrong_hash_replay_and_cross_project_ids_are_rejected_before_progress(
    workflow_client: tuple[TestClient, Settings, FastAPI],
) -> None:
    client, _settings, _app = workflow_client
    project_id = create_project(client)
    snapshot = start_workflow(client, project_id)
    approval = snapshot["current_approval"]
    resume_url = f"/api/v1/projects/{project_id}/workflows/{snapshot['run']['id']}/resume"

    wrong = client.post(
        resume_url,
        json={
            "approval_request_id": approval["id"],
            "payload_sha256": "0" * 64,
            "decision": "approve",
        },
    )
    assert wrong.status_code == 409
    unchanged = client.get(
        f"/api/v1/projects/{project_id}/workflows/{snapshot['run']['id']}"
    ).json()
    assert unchanged["current_approval"]["id"] == approval["id"]
    assert unchanged["approvals"][0]["status"] == "pending"

    status_code, next_snapshot = resume_current(client, project_id, snapshot)
    assert status_code == 200
    replay = client.post(
        resume_url,
        json={
            "approval_request_id": approval["id"],
            "payload_sha256": approval["payload_sha256"],
            "decision": "approve",
        },
    )
    assert replay.status_code == 409
    assert next_snapshot["current_approval"]["approval_type"] == "plan"

    other_project_id = create_project(client, "另一个项目")
    foreign = client.post(
        f"/api/v1/projects/{other_project_id}/workflows",
        json={
            "goal": "不得读取其他项目版本",
            "document_version_ids": [str(uuid4())],
            "provider": "deepseek",
        },
    )
    assert foreign.status_code == 404


def test_rejection_stops_before_downstream_tools(
    workflow_client: tuple[TestClient, Settings, FastAPI],
) -> None:
    client, _settings, _app = workflow_client
    project_id = create_project(client)
    snapshot = start_workflow(client, project_id)
    status_code, snapshot = resume_current(client, project_id, snapshot)
    assert status_code == 200
    assert snapshot["current_approval"]["approval_type"] == "plan"

    status_code, snapshot = resume_current(client, project_id, snapshot, decision="reject")
    assert status_code == 200
    assert snapshot["run"]["status"] == "rejected"
    assert snapshot["current_approval"] is None
    assert [item["approval_type"] for item in snapshot["approvals"]] == [
        "cloud_scope",
        "plan",
    ]
    assert [item["node_key"] for item in snapshot["tools"]] == ["intake", "parse", "plan"]


def test_checkpoint_survives_runtime_restart(tmp_path: Path) -> None:
    settings = workflow_settings(tmp_path)
    command.upgrade(alembic_config(settings.database_url), "head")
    first_app = create_app(settings)
    with TestClient(first_app) as client:
        project_id = create_project(client)
        snapshot = start_workflow(client, project_id)
        run_id = snapshot["run"]["id"]

    second_app = create_app(settings)
    with TestClient(second_app) as client:
        recovered = client.get(f"/api/v1/projects/{project_id}/workflows/{run_id}")
        assert recovered.status_code == 200
        snapshot = cast(dict[str, Any], recovered.json())
        assert snapshot["current_approval"]["approval_type"] == "cloud_scope"
        second_app.state.workflow_runtime.verify_recoverable(
            owner_id=settings.local_user_id,
            project_id=UUID(project_id),
            run_id=UUID(run_id),
        )
        status_code, snapshot = resume_current(client, project_id, snapshot)
        assert status_code == 200
        assert snapshot["current_approval"]["approval_type"] == "plan"


def test_checkpoint_hmac_tampering_and_unlisted_tool_are_blocked(
    workflow_client: tuple[TestClient, Settings, FastAPI],
) -> None:
    client, _settings, app = workflow_client
    project_id = create_project(client)
    snapshot = start_workflow(client, project_id)
    run_id = UUID(snapshot["run"]["id"])
    with app.state.database.session() as session:
        run = session.get(WorkflowRun, run_id)
        assert run is not None
        run.checkpoint_hmac = "0" * 64

    status_code, error = resume_current(client, project_id, snapshot)
    assert status_code == 409
    assert error["detail"]["code"] == "workflow_integrity_error"

    invalid_state = RevisionWorkflowState(
        run_id=str(run_id),
        project_id=project_id,
        thread_id=str(uuid4()),
        document_version_ids=[],
        evidence_chunk_ids=[],
        memory_ids=[],
        approval_ids=[],
        reflection_count=0,
        max_reflections=2,
        current_node="parse",
        rejected=False,
        needs_reflection=False,
    )
    with pytest.raises(ToolPermissionError):
        app.state.workflow_runtime.tools.execute(
            invalid_state,
            node_key="parse",
            tool_name="prepare_export",
            permission="workflow_memory:write",
        )
