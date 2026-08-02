import json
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
from kotonoha_api.assistant.runtime import AssistantRuntime
from kotonoha_api.config import Settings
from kotonoha_api.db.models import (
    ContentBlock,
    Document,
    DocumentParse,
    DocumentVersion,
    EvidenceChunk,
    ModelCall,
    ModelTask,
    ToolInvocation,
    WorkflowRun,
)
from kotonoha_api.domain.enums import (
    BlockKind,
    DocumentFormat,
    ModelAttemptStatus,
    ModelProvider,
)
from kotonoha_api.main import create_app
from kotonoha_api.providers.contracts import (
    ModelProviderClient,
    ProviderAttempt,
    ProviderRequest,
    ProviderResponse,
    ResearchAssistanceResult,
    TokenUsage,
)
from kotonoha_api.providers.registry import ProviderRegistry
from kotonoha_api.retrieval.embeddings import HashingTextEmbedder

APPROVED_CLOUD_INSTRUCTION = "说明论文中的研究对象，并指出证据不足之处"  # noqa: RUF001


class FakeDeepSeekProvider(ModelProviderClient):
    provider = ModelProvider.DEEPSEEK
    configured = True

    def __init__(self) -> None:
        self.requests: list[ProviderRequest] = []

    def generate(self, request: ProviderRequest) -> ProviderResponse:
        self.requests.append(request)
        payload = json.loads(request.user_payload_json)
        chunk_id = payload["materials"][0]["chunk_id"]
        return ProviderResponse(
            result=ResearchAssistanceResult.model_validate(
                {
                    "answer": "合成模型仅根据授权证据回答。",
                    "claims": [
                        {
                            "statement": "材料讨论研究对象。",
                            "classification": "summary",
                            "evidence_chunk_ids": [chunk_id],
                            "confidence": "high",
                            "limitations": "仅限合成材料。",
                        }
                    ],
                    "questions_for_user": [],
                }
            ),
            usage=TokenUsage(
                input_tokens=100,
                cached_input_tokens=0,
                cache_write_input_tokens=0,
                output_tokens=20,
                reasoning_tokens=0,
                total_tokens=120,
            ),
            provider_request_id="fake-deepseek-1",
            latency_ms=10,
            attempts=[
                ProviderAttempt(
                    number=1,
                    status=ModelAttemptStatus.SUCCEEDED,
                    latency_ms=10,
                    http_status=200,
                    provider_request_id="fake-deepseek-1",
                )
            ],
        )

    def close(self) -> None:
        return None


@pytest.fixture
def assistant_client(tmp_path: Path) -> Iterator[tuple[TestClient, Settings, FastAPI]]:
    settings = assistant_settings(tmp_path)
    command.upgrade(alembic_config(settings.database_url), "head")
    app = create_app(settings)
    with TestClient(app) as client:
        yield client, settings, app


def assistant_settings(tmp_path: Path) -> Settings:
    return Settings(
        environment="test",
        database_url=f"sqlite+pysqlite:///{tmp_path / 'assistant.db'}",
        artifact_root=tmp_path / "artifacts",
        workflow_checkpoint_path=tmp_path / "workflow-checkpoints.db",
        assistant_checkpoint_path=tmp_path / "assistant-checkpoints.db",
        workflow_signing_key_path=tmp_path / "workflow.key",
        job_worker_enabled=False,
    )


def create_project(client: TestClient, name: str = "科研助手测试") -> str:
    response = client.post(
        "/api/v1/projects",
        json={"name": name, "kind": "journal_article"},
    )
    assert response.status_code == 201
    return str(response.json()["id"])


def create_thread(client: TestClient, project_id: str) -> str:
    response = client.post(
        f"/api/v1/projects/{project_id}/assistant/threads",
        json={"title": "动态研究对话"},
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def start_turn(
    client: TestClient,
    project_id: str,
    thread_id: str,
    content: str,
    *,
    document_version_ids: list[str] | None = None,
    evidence_chunk_ids: list[str] | None = None,
    use_cloud_model: bool = False,
    model: str | None = None,
    max_output_tokens: int | None = None,
    max_total_tokens: int | None = None,
    max_cost_microusd: int | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "content": content,
        "provider": "deepseek",
        "use_cloud_model": use_cloud_model,
        "document_version_ids": document_version_ids or [],
        "evidence_chunk_ids": evidence_chunk_ids or [],
    }
    if model is not None:
        payload["model"] = model
    if max_output_tokens is not None:
        payload["max_output_tokens"] = max_output_tokens
    if max_total_tokens is not None:
        payload["max_total_tokens"] = max_total_tokens
    if max_cost_microusd is not None:
        payload["max_cost_microusd"] = max_cost_microusd
    response = client.post(
        f"/api/v1/projects/{project_id}/assistant/threads/{thread_id}/turns",
        json=payload,
    )
    assert response.status_code == 201, response.text
    return cast(dict[str, Any], response.json())


def resume(
    client: TestClient,
    project_id: str,
    snapshot: dict[str, Any],
    *,
    decision: str,
    edited_tasks: list[dict[str, Any]] | None = None,
) -> tuple[int, dict[str, Any]]:
    approval = snapshot["current_approval"]
    body: dict[str, Any] = {
        "approval_request_id": approval["id"],
        "payload_sha256": approval["payload_sha256"],
        "decision": decision,
        "comment": "本地合成测试",
    }
    if edited_tasks is not None:
        body["edited_tasks"] = edited_tasks
    response = client.post(
        f"/api/v1/projects/{project_id}/assistant/runs/{snapshot['run']['id']}/resume",
        json=body,
    )
    return response.status_code, cast(dict[str, Any], response.json())


def test_direct_chat_completes_without_plan_gate_or_model_call(
    assistant_client: tuple[TestClient, Settings, FastAPI],
) -> None:
    client, _settings, app = assistant_client
    project_id = create_project(client)
    thread_id = create_thread(client, project_id)

    snapshot = start_turn(client, project_id, thread_id, "你好")

    assert snapshot["run"]["status"] == "succeeded"
    assert snapshot["plan"]["intent"] == "direct_chat"
    assert snapshot["current_approval"] is None
    assert [item["capability"] for item in snapshot["tasks"]] == ["assistant.direct_response"]
    assert [item["verification_status"] for item in snapshot["results"]] == ["passed"]
    thread = client.get(f"/api/v1/projects/{project_id}/assistant/threads/{thread_id}").json()
    assert [item["role"] for item in thread["messages"]] == ["user", "assistant"]
    with app.state.database.session() as session:
        assert session.scalar(select(func.count()).select_from(ModelCall)) == 0


@pytest.mark.parametrize(
    ("content", "intent", "capability"),
    [
        ("分析原作的叙事视角", "text_analysis", "text.prepare_analysis"),
        ("根据导师批注修改论文", "revision", "revision.start_workflow"),
        ("检查投稿匿名化", "submission", "submission.prepare_check"),
    ],
)
def test_research_intents_route_to_distinct_capabilities(
    assistant_client: tuple[TestClient, Settings, FastAPI],
    content: str,
    intent: str,
    capability: str,
) -> None:
    client, _settings, app = assistant_client
    project_id = create_project(client, content)
    thread_id = create_thread(client, project_id)

    document_version_ids: list[str] = []
    if intent == "revision":
        with app.state.database.session() as session:
            document = Document(
                project_id=UUID(project_id),
                title="待修改论文",
                format=DocumentFormat.DOCX,
                language_code="zh",
            )
            session.add(document)
            session.flush()
            version = DocumentVersion(
                project_id=UUID(project_id),
                document_id=document.id,
                version_number=1,
                parent_version_id=None,
                artifact_id=None,
                content_sha256="f" * 64,
                change_summary="synthetic",
            )
            session.add(version)
            session.flush()
            document_version_ids = [str(version.id)]

    snapshot = start_turn(
        client,
        project_id,
        thread_id,
        content,
        document_version_ids=document_version_ids,
    )

    assert snapshot["run"]["status"] == "waiting_for_approval"
    assert snapshot["plan"]["intent"] == intent
    assert snapshot["current_approval"]["approval_type"] == "plan"
    assert [item["capability"] for item in snapshot["tasks"]] == [
        "context.inspect",
        capability,
    ]
    status_code, completed = resume(client, project_id, snapshot, decision="approve")
    assert status_code == 200, completed
    assert completed["run"]["status"] == "succeeded"
    assert {item["status"] for item in completed["tasks"]} == {"succeeded"}
    if intent == "revision":
        child_run_id = completed["results"][-1]["output_manifest"]["child_run_id"]
        with app.state.database.session() as session:
            child = session.get(WorkflowRun, UUID(child_run_id))
            assert child is not None
            assert str(child.parent_workflow_run_id) == completed["run"]["id"]
            assert child.graph_name == "revision_workflow"
            assert child.status.value == "waiting_for_approval"
        recoverable = app.state.workflow_runtime.verify_recoverable(
            owner_id=_settings.local_user_id,
            project_id=UUID(project_id),
            run_id=UUID(child_run_id),
        )
        assert recoverable.current_approval_id is not None


def test_missing_material_clarifies_instead_of_forcing_revision_workflow(
    assistant_client: tuple[TestClient, Settings, FastAPI],
) -> None:
    client, _settings, _app = assistant_client
    project_id = create_project(client)
    thread_id = create_thread(client, project_id)

    snapshot = start_turn(client, project_id, thread_id, "请概括这篇论文")

    assert snapshot["run"]["status"] == "succeeded"
    assert snapshot["plan"] is None
    assert snapshot["approvals"] == []
    assert snapshot["tools"] == []
    messages = client.get(f"/api/v1/projects/{project_id}/assistant/threads/{thread_id}").json()[
        "messages"
    ]
    assert "明确" in messages[-1]["content"]

    revision = start_turn(client, project_id, thread_id, "根据导师批注修改论文")
    assert revision["run"]["status"] == "succeeded"
    assert revision["plan"] is None
    assert revision["tools"] == []


def test_pdf_question_routes_to_read_only_evidence_capability(
    assistant_client: tuple[TestClient, Settings, FastAPI],
) -> None:
    client, _settings, app = assistant_client
    project_id = create_project(client)
    thread_id = create_thread(client, project_id)
    with app.state.database.session() as session:
        document = Document(
            project_id=UUID(project_id),
            title="合成 PDF",
            format=DocumentFormat.PDF,
            language_code="zh",
        )
        session.add(document)
        session.flush()
        version = DocumentVersion(
            project_id=UUID(project_id),
            document_id=document.id,
            version_number=1,
            parent_version_id=None,
            artifact_id=None,
            content_sha256="a" * 64,
            change_summary="synthetic",
        )
        session.add(version)
        session.flush()
        version_id = str(version.id)

    snapshot = start_turn(
        client,
        project_id,
        thread_id,
        "这篇 PDF 如何定义研究对象",
        document_version_ids=[version_id],
    )

    assert snapshot["run"]["status"] == "succeeded"
    assert snapshot["plan"]["intent"] == "document_qa"
    assert snapshot["current_approval"] is None
    assert [item["capability"] for item in snapshot["tasks"]] == ["evidence.present"]
    assert "revision.start_workflow" not in {item["tool_name"] for item in snapshot["tools"]}


def test_explicit_cloud_question_requires_exact_task_approval_before_fake_provider(
    tmp_path: Path,
) -> None:
    settings = assistant_settings(tmp_path)
    command.upgrade(alembic_config(settings.database_url), "head")
    fake = FakeDeepSeekProvider()
    app = create_app(
        settings,
        text_embedder=HashingTextEmbedder(),
        provider_registry=ProviderRegistry({ModelProvider.DEEPSEEK: fake}),
    )
    with TestClient(app) as client:
        project_id = create_project(client)
        thread_id = create_thread(client, project_id)
        with app.state.database.session() as session:
            document = Document(
                project_id=UUID(project_id),
                title="授权材料",
                format=DocumentFormat.PDF,
                language_code="zh",
            )
            session.add(document)
            session.flush()
            version = DocumentVersion(
                project_id=UUID(project_id),
                document_id=document.id,
                version_number=1,
                parent_version_id=None,
                artifact_id=None,
                content_sha256="b" * 64,
                change_summary="synthetic",
            )
            session.add(version)
            session.flush()
            chunk = EvidenceChunk(
                project_id=UUID(project_id),
                document_id=document.id,
                document_version_id=version.id,
                ordinal=0,
                index_version=settings.retrieval_index_version,
                section_path=["第一节"],
                section_text="第一节",
                text="这段合成材料明确讨论研究对象和范围。",
                page_start=1,
                page_end=1,
                locator={"page": 1},
                content_sha256="c" * 64,
            )
            session.add(chunk)
            session.flush()
            version_id, chunk_id = str(version.id), str(chunk.id)

        planned = start_turn(
            client,
            project_id,
            thread_id,
            APPROVED_CLOUD_INSTRUCTION,
            document_version_ids=[version_id],
            evidence_chunk_ids=[chunk_id],
            use_cloud_model=True,
            model="deepseek-stage7c-test",
            max_output_tokens=256,
            max_total_tokens=6000,
            max_cost_microusd=5000,
        )
        assert planned["current_approval"]["approval_type"] == "plan"
        assert fake.requests == []

        status_code, cloud_gate = resume(client, project_id, planned, decision="approve")
        assert status_code == 200, cloud_gate
        assert cloud_gate["run"]["status"] == "waiting_for_approval"
        assert cloud_gate["current_approval"]["approval_type"] == "cloud_scope"
        subject = cloud_gate["current_approval"]["subject_manifest"]
        assert subject["provider"] == "deepseek"
        assert subject["model"] == "deepseek-stage7c-test"
        assert subject["instruction"] == APPROVED_CLOUD_INSTRUCTION
        assert subject["payload_bytes"] > 0
        assert subject["max_output_tokens"] == 256
        assert subject["max_total_tokens"] == 6000
        assert subject["max_cost_microusd"] == 5000
        with app.state.database.session() as session:
            model_task = session.get(ModelTask, UUID(subject["model_task_id"]))
            assert model_task is not None
            assert subject["payload_sha256"] == model_task.payload_sha256
        assert [item["chunk_id"] for item in subject["material_manifest"]] == [chunk_id]
        assert fake.requests == []

        wrong_hash = client.post(
            f"/api/v1/projects/{project_id}/assistant/runs/{planned['run']['id']}/resume",
            json={
                "approval_request_id": cloud_gate["current_approval"]["id"],
                "payload_sha256": "0" * 64,
                "decision": "approve",
            },
        )
        assert wrong_hash.status_code == 409
        assert fake.requests == []

        status_code, completed = resume(client, project_id, cloud_gate, decision="approve")
        assert status_code == 200, completed
        assert completed["run"]["status"] == "succeeded"
        assert len(fake.requests) == 1
        assert fake.requests[0].model == "deepseek-stage7c-test"
        assert completed["results"][-1]["output_manifest"]["answer"] == (
            "合成模型仅根据授权证据回答。"
        )
        thread = client.get(f"/api/v1/projects/{project_id}/assistant/threads/{thread_id}").json()
        assert thread["messages"][-1]["content"] == "合成模型仅根据授权证据回答。"
        replay_status, _replay = resume(client, project_id, cloud_gate, decision="approve")
        assert replay_status == 409
        assert len(fake.requests) == 1


def test_cloud_approval_rechecks_model_task_against_signed_subject(tmp_path: Path) -> None:
    settings = assistant_settings(tmp_path)
    command.upgrade(alembic_config(settings.database_url), "head")
    fake = FakeDeepSeekProvider()
    app = create_app(
        settings,
        text_embedder=HashingTextEmbedder(),
        provider_registry=ProviderRegistry({ModelProvider.DEEPSEEK: fake}),
    )
    with TestClient(app) as client:
        project_id = create_project(client)
        thread_id = create_thread(client, project_id)
        with app.state.database.session() as session:
            document = Document(
                project_id=UUID(project_id),
                title="审批防篡改材料",
                format=DocumentFormat.PDF,
                language_code="zh",
            )
            session.add(document)
            session.flush()
            version = DocumentVersion(
                project_id=UUID(project_id),
                document_id=document.id,
                version_number=1,
                parent_version_id=None,
                artifact_id=None,
                content_sha256="7" * 64,
                change_summary="synthetic",
            )
            session.add(version)
            session.flush()
            chunk = EvidenceChunk(
                project_id=UUID(project_id),
                document_id=document.id,
                document_version_id=version.id,
                ordinal=0,
                index_version=settings.retrieval_index_version,
                section_path=["范围"],
                section_text="范围",
                text="只允许发送这一条合成证据。",
                page_start=1,
                page_end=1,
                locator={"page": 1},
                content_sha256="8" * 64,
            )
            session.add(chunk)
            session.flush()
            version_id, chunk_id = str(version.id), str(chunk.id)

        planned = start_turn(
            client,
            project_id,
            thread_id,
            "请用DeepSeek概括这篇论文",
            document_version_ids=[version_id],
            evidence_chunk_ids=[chunk_id],
        )
        status_code, cloud_gate = resume(client, project_id, planned, decision="approve")
        assert status_code == 200, cloud_gate
        subject = cloud_gate["current_approval"]["subject_manifest"]
        with app.state.database.session() as session:
            model_task = session.get(ModelTask, UUID(subject["model_task_id"]))
            assert model_task is not None
            model_task.model = "tampered-model"

        status_code, failed = resume(client, project_id, cloud_gate, decision="approve")
        assert status_code == 409
        assert failed["detail"]["code"] == "workflow_integrity_error"
        assert fake.requests == []
        current = client.get(
            f"/api/v1/projects/{project_id}/assistant/runs/{planned['run']['id']}"
        ).json()
        assert current["run"]["status"] == "failed"


def test_rejecting_cloud_scope_sends_zero_provider_requests(tmp_path: Path) -> None:
    settings = assistant_settings(tmp_path)
    command.upgrade(alembic_config(settings.database_url), "head")
    fake = FakeDeepSeekProvider()
    app = create_app(
        settings,
        text_embedder=HashingTextEmbedder(),
        provider_registry=ProviderRegistry({ModelProvider.DEEPSEEK: fake}),
    )
    with TestClient(app) as client:
        project_id = create_project(client)
        thread_id = create_thread(client, project_id)
        with app.state.database.session() as session:
            document = Document(
                project_id=UUID(project_id),
                title="拒绝授权材料",
                format=DocumentFormat.PDF,
                language_code="zh",
            )
            session.add(document)
            session.flush()
            version = DocumentVersion(
                project_id=UUID(project_id),
                document_id=document.id,
                version_number=1,
                parent_version_id=None,
                artifact_id=None,
                content_sha256="d" * 64,
                change_summary="synthetic",
            )
            session.add(version)
            session.flush()
            chunk = EvidenceChunk(
                project_id=UUID(project_id),
                document_id=document.id,
                document_version_id=version.id,
                ordinal=0,
                index_version=settings.retrieval_index_version,
                section_path=[],
                section_text="",
                text="不得在未确认时发送的合成材料。",
                page_start=1,
                page_end=1,
                locator={"page": 1},
                content_sha256="e" * 64,
            )
            session.add(chunk)
            session.flush()
            version_id, chunk_id = str(version.id), str(chunk.id)

        planned = start_turn(
            client,
            project_id,
            thread_id,
            "请调用模型总结这篇论文",
            document_version_ids=[version_id],
            evidence_chunk_ids=[chunk_id],
        )
        status_code, cloud_gate = resume(client, project_id, planned, decision="approve")
        assert status_code == 200
        assert cloud_gate["current_approval"]["approval_type"] == "cloud_scope"
        status_code, rejected = resume(client, project_id, cloud_gate, decision="reject")
        assert status_code == 200
        assert rejected["run"]["status"] == "rejected"
        assert fake.requests == []


def test_cloud_question_can_retrieve_indexed_evidence_before_preview(
    tmp_path: Path,
) -> None:
    settings = assistant_settings(tmp_path)
    command.upgrade(alembic_config(settings.database_url), "head")
    fake = FakeDeepSeekProvider()
    app = create_app(
        settings,
        text_embedder=HashingTextEmbedder(),
        provider_registry=ProviderRegistry({ModelProvider.DEEPSEEK: fake}),
    )
    with TestClient(app) as client:
        project_id = create_project(client)
        thread_id = create_thread(client, project_id)
        with app.state.database.session() as session:
            document = Document(
                project_id=UUID(project_id),
                title="可检索材料",
                format=DocumentFormat.PDF,
                language_code="zh",
            )
            session.add(document)
            session.flush()
            version = DocumentVersion(
                project_id=UUID(project_id),
                document_id=document.id,
                version_number=1,
                parent_version_id=None,
                artifact_id=None,
                content_sha256="1" * 64,
                change_summary="synthetic",
            )
            session.add(version)
            session.flush()
            session.add(
                DocumentParse(
                    project_id=UUID(project_id),
                    document_version_id=version.id,
                    source_format=DocumentFormat.PDF,
                    source_sha256=version.content_sha256,
                    parser_version="assistant-test-v1",
                    page_count=1,
                    ocr_pages=[],
                    parse_metadata={},
                    quality={},
                )
            )
            session.add(
                ContentBlock(
                    project_id=UUID(project_id),
                    document_version_id=version.id,
                    ordinal=0,
                    kind=BlockKind.PAGE,
                    text="本文把研究对象定义为跨语言叙事中的边界空间。",
                    page_number=1,
                    locator={"page": 1},
                    content_sha256="2" * 64,
                )
            )
            session.flush()
            document_id, version_id = str(document.id), str(version.id)

        indexed = client.post(
            f"/api/v1/projects/{project_id}/documents/{document_id}/versions/{version_id}/evidence-index"
        )
        assert indexed.status_code == 200, indexed.text
        planned = start_turn(
            client,
            project_id,
            thread_id,
            "请用DeepSeek说明这篇论文如何定义研究对象",
            document_version_ids=[version_id],
        )
        status_code, cloud_gate = resume(client, project_id, planned, decision="approve")
        assert status_code == 200, cloud_gate
        assert cloud_gate["current_approval"]["approval_type"] == "cloud_scope"
        assert [item["tool_name"] for item in cloud_gate["tools"]] == [
            "retrieval.search",
            "model.preview_research",
        ]
        assert cloud_gate["results"][0]["output_manifest"]["hits"]
        assert fake.requests == []
        status_code, rejected = resume(client, project_id, cloud_gate, decision="reject")
        assert status_code == 200
        assert rejected["run"]["status"] == "rejected"
        assert fake.requests == []


def test_plan_can_be_edited_and_risk_fields_are_registry_derived(
    assistant_client: tuple[TestClient, Settings, FastAPI],
) -> None:
    client, _settings, app = assistant_client
    project_id = create_project(client)
    thread_id = create_thread(client, project_id)
    snapshot = start_turn(client, project_id, thread_id, "请做一份文献综述")
    edited = [
        {
            "task_key": "inspect",
            "title": "先检查材料",
            "description": "只检查当前材料数量",
            "capability": "context.inspect",
            "depends_on": [],
        },
        {
            "task_key": "design",
            "title": "改为研究设计",
            "description": "准备研究设计任务",
            "capability": "research.prepare_design",
            "depends_on": ["inspect"],
        },
    ]

    status_code, completed = resume(
        client,
        project_id,
        snapshot,
        decision="edit",
        edited_tasks=edited,
    )

    assert status_code == 200, completed
    assert completed["run"]["status"] == "succeeded"
    assert [item["author"] for item in completed["revisions"]] == ["agent", "user"]
    assert [item["status"] for item in completed["revisions"]] == [
        "superseded",
        "approved",
    ]
    assert all(item["side_effect"] == "none" for item in completed["tasks"])
    assert all(item["network_required"] is False for item in completed["tasks"])
    assert len(completed["dependencies"]) == 1
    with app.state.database.session() as session:
        invocations = list(
            session.scalars(
                select(ToolInvocation).where(
                    ToolInvocation.workflow_run_id == UUID(completed["run"]["id"])
                )
            )
        )
        assert len(invocations) == len({item.idempotency_key for item in invocations})


def test_planned_route_and_edited_plan_preserve_selected_material_scope(
    assistant_client: tuple[TestClient, Settings, FastAPI],
) -> None:
    client, _settings, app = assistant_client
    project_id = create_project(client)
    thread_id = create_thread(client, project_id)
    with app.state.database.session() as session:
        document = Document(
            project_id=UUID(project_id),
            title="计划编辑材料",
            format=DocumentFormat.DOCX,
            language_code="zh",
        )
        session.add(document)
        session.flush()
        version = DocumentVersion(
            project_id=UUID(project_id),
            document_id=document.id,
            version_number=1,
            parent_version_id=None,
            artifact_id=None,
            content_sha256="9" * 64,
            change_summary="synthetic",
        )
        session.add(version)
        session.flush()
        version_id = str(version.id)

    snapshot = start_turn(
        client,
        project_id,
        thread_id,
        "请制定一个完整的跨学科实施流程",
        document_version_ids=[version_id],
    )
    triage = next(item for item in snapshot["nodes"] if item["node_key"] == "triage")
    assert triage["output_summary"]["route"] == "planned"
    assert snapshot["current_approval"]["approval_type"] == "plan"

    status_code, completed = resume(
        client,
        project_id,
        snapshot,
        decision="edit",
        edited_tasks=[
            {
                "task_key": "inspect",
                "title": "检查已选材料",
                "description": "确认编辑后仍使用本轮选择的材料。",
                "capability": "context.inspect",
                "depends_on": [],
            }
        ],
    )

    assert status_code == 200, completed
    assert completed["run"]["status"] == "succeeded"
    assert completed["tasks"][0]["input_manifest"] == {
        "document_version_ids": [version_id],
        "evidence_chunk_ids": [],
    }
    assert completed["results"][0]["output_manifest"] == {
        "document_version_count": 1,
        "evidence_chunk_count": 0,
    }


def test_plan_edit_rejects_dependency_cycle_and_decided_gate_cannot_replay(
    assistant_client: tuple[TestClient, Settings, FastAPI],
) -> None:
    client, _settings, _app = assistant_client
    project_id = create_project(client)
    thread_id = create_thread(client, project_id)
    snapshot = start_turn(client, project_id, thread_id, "请设计研究问题")
    approval = snapshot["current_approval"]
    url = f"/api/v1/projects/{project_id}/assistant/runs/{snapshot['run']['id']}/resume"

    cycle = client.post(
        url,
        json={
            "approval_request_id": approval["id"],
            "payload_sha256": approval["payload_sha256"],
            "decision": "edit",
            "edited_tasks": [
                {
                    "task_key": "first",
                    "title": "第一项",
                    "description": "错误依赖第二项。",
                    "capability": "context.inspect",
                    "depends_on": ["second"],
                },
                {
                    "task_key": "second",
                    "title": "第二项",
                    "description": "错误依赖第一项。",
                    "capability": "research.prepare_design",
                    "depends_on": ["first"],
                },
            ],
        },
    )
    assert cycle.status_code == 409
    waiting = client.get(
        f"/api/v1/projects/{project_id}/assistant/runs/{snapshot['run']['id']}"
    ).json()
    assert waiting["run"]["status"] == "waiting_for_approval"

    decision = {
        "approval_request_id": approval["id"],
        "payload_sha256": approval["payload_sha256"],
        "decision": "approve",
    }
    approved = client.post(url, json=decision)
    assert approved.status_code == 200, approved.text
    assert approved.json()["run"]["status"] == "succeeded"

    replay = client.post(url, json=decision)
    assert replay.status_code == 409
    current = client.get(
        f"/api/v1/projects/{project_id}/assistant/runs/{snapshot['run']['id']}"
    ).json()
    assert current["run"]["status"] == "succeeded"


def test_reject_wrong_hash_and_unregistered_edit_are_blocked(
    assistant_client: tuple[TestClient, Settings, FastAPI],
) -> None:
    client, _settings, _app = assistant_client
    project_id = create_project(client)
    thread_id = create_thread(client, project_id)
    snapshot = start_turn(client, project_id, thread_id, "请做一份文献综述")
    approval = snapshot["current_approval"]
    url = f"/api/v1/projects/{project_id}/assistant/runs/{snapshot['run']['id']}/resume"

    wrong_hash = client.post(
        url,
        json={
            "approval_request_id": approval["id"],
            "payload_sha256": "0" * 64,
            "decision": "approve",
        },
    )
    assert wrong_hash.status_code == 409
    unregistered = client.post(
        url,
        json={
            "approval_request_id": approval["id"],
            "payload_sha256": approval["payload_sha256"],
            "decision": "edit",
            "edited_tasks": [
                {
                    "task_key": "unsafe",
                    "title": "任意命令",
                    "description": "不应执行",
                    "capability": "shell.execute",
                    "depends_on": [],
                }
            ],
        },
    )
    assert unregistered.status_code == 403
    current = client.get(
        f"/api/v1/projects/{project_id}/assistant/runs/{snapshot['run']['id']}"
    ).json()
    assert current["run"]["status"] == "waiting_for_approval"
    assert current["tools"] == []

    next_thread_id = create_thread(client, project_id)
    rejected = start_turn(client, project_id, next_thread_id, "请进行原作分析")
    status_code, stopped = resume(client, project_id, rejected, decision="reject")
    assert status_code == 200
    assert stopped["run"]["status"] == "rejected"
    assert stopped["tools"] == []


def test_checkpoint_is_recoverable_after_runtime_restart(tmp_path: Path) -> None:
    settings = assistant_settings(tmp_path)
    command.upgrade(alembic_config(settings.database_url), "head")
    app = create_app(settings)
    with TestClient(app) as client:
        project_id = create_project(client)
        thread_id = create_thread(client, project_id)
        snapshot = start_turn(client, project_id, thread_id, "请设计研究问题")
        run_id = snapshot["run"]["id"]

    database = app.state.database
    restarted = AssistantRuntime(
        database=database,
        checkpoint_path=settings.assistant_checkpoint_path,
        signing_key_path=settings.workflow_signing_key_path,
        settings=settings,
        providers=app.state.provider_registry,
        embedder=app.state.text_embedder,
        research_registry=app.state.research_registry,
        revision_runtime=app.state.workflow_runtime,
    )
    try:
        run = restarted.verify_recoverable(
            owner_id=settings.local_user_id,
            project_id=UUID(project_id),
            run_id=UUID(run_id),
        )
        assert run.status.value == "waiting_for_approval"
    finally:
        restarted.close()
        database.dispose()


def test_cross_project_thread_is_not_visible(
    assistant_client: tuple[TestClient, Settings, FastAPI],
) -> None:
    client, _settings, _app = assistant_client
    first = create_project(client, "项目一")
    second = create_project(client, "项目二")
    thread_id = create_thread(client, first)

    response = client.post(
        f"/api/v1/projects/{second}/assistant/threads/{thread_id}/turns",
        json={"content": "越权请求"},
    )
    assert response.status_code == 404
    nonexistent = client.get(f"/api/v1/projects/{first}/assistant/runs/{uuid4()}")
    assert nonexistent.status_code == 404


def test_new_turn_cancels_stale_waiting_plan_and_reuses_prior_intent(
    assistant_client: tuple[TestClient, Settings, FastAPI],
) -> None:
    client, _settings, app = assistant_client
    project_id = create_project(client)
    thread_id = create_thread(client, project_id)
    first = start_turn(client, project_id, thread_id, "请做一份文献综述")

    second = start_turn(client, project_id, thread_id, "继续")

    assert second["plan"]["intent"] == "literature_research"
    stale_snapshot = client.get(
        f"/api/v1/projects/{project_id}/assistant/runs/{first['run']['id']}"
    ).json()
    assert stale_snapshot["approvals"][0]["status"] == "rejected"
    assert stale_snapshot["approvals"][0]["decision_comment"] == ("superseded_by_new_turn")
    assert {item["status"] for item in stale_snapshot["tasks"]} == {"cancelled"}
    with app.state.database.session() as session:
        stale = session.get(WorkflowRun, UUID(first["run"]["id"]))
        assert stale is not None
        assert stale.status.value == "cancelled"
