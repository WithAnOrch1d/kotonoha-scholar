import hashlib
import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from conftest import alembic_config
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select

from alembic import command
from kotonoha_api.config import Settings
from kotonoha_api.db.models import EvidenceChunk, ModelCall, ModelTask
from kotonoha_api.db.repositories import DocumentRepository, ProjectRepository
from kotonoha_api.domain.enums import (
    DocumentFormat,
    ModelAttemptStatus,
    ModelCallStatus,
    ModelProvider,
    ModelTaskStatus,
    ProjectKind,
)
from kotonoha_api.main import create_app
from kotonoha_api.model_gateway.service import ModelGatewayService
from kotonoha_api.providers.contracts import (
    ModelProviderClient,
    ProviderAttempt,
    ProviderError,
    ProviderRequest,
    ProviderResponse,
    ResearchAssistanceResult,
    TokenUsage,
)
from kotonoha_api.providers.pricing import ModelPrice
from kotonoha_api.providers.registry import ProviderRegistry
from kotonoha_api.retrieval.embeddings import HashingTextEmbedder


class FakeProvider(ModelProviderClient):
    provider = ModelProvider.OPENAI

    def __init__(
        self,
        result_factory: Callable[[ProviderRequest], ResearchAssistanceResult],
        *,
        configured: bool = True,
        usage: TokenUsage | None = None,
    ) -> None:
        self.result_factory = result_factory
        self._configured = configured
        self.usage = usage or TokenUsage(
            input_tokens=100,
            cached_input_tokens=20,
            cache_write_input_tokens=10,
            output_tokens=5,
            reasoning_tokens=2,
            total_tokens=105,
        )
        self.requests: list[ProviderRequest] = []

    @property
    def configured(self) -> bool:
        return self._configured

    def generate(self, request: ProviderRequest) -> ProviderResponse:
        self.requests.append(request)
        return ProviderResponse(
            result=self.result_factory(request),
            usage=self.usage,
            provider_request_id="fake-request-1",
            latency_ms=12.5,
            attempts=[
                ProviderAttempt(
                    number=1,
                    status=ModelAttemptStatus.SUCCEEDED,
                    latency_ms=12.5,
                    http_status=200,
                    provider_request_id="fake-request-1",
                )
            ],
        )

    def close(self) -> None:
        return None


class FailingProvider(FakeProvider):
    def generate(self, request: ProviderRequest) -> ProviderResponse:
        self.requests.append(request)
        raise ProviderError(
            category="availability",
            code="server_error",
            safe_message="provider is temporarily unavailable",
            retryable=False,
            http_status=503,
            attempts=[
                ProviderAttempt(
                    number=1,
                    status=ModelAttemptStatus.RETRYABLE_ERROR,
                    latency_ms=5,
                    retry_delay_ms=100,
                    http_status=503,
                    error_category="availability",
                    error_code="server_error",
                ),
                ProviderAttempt(
                    number=2,
                    status=ModelAttemptStatus.FINAL_ERROR,
                    latency_ms=5,
                    http_status=503,
                    error_category="availability",
                    error_code="server_error",
                ),
            ],
        )


class CrashingProvider(FakeProvider):
    def generate(self, request: ProviderRequest) -> ProviderResponse:
        self.requests.append(request)
        raise RuntimeError("simulated provider-process crash")


def _valid_result(request: ProviderRequest) -> ResearchAssistanceResult:
    payload = json.loads(request.user_payload_json)
    chunk_id = payload["materials"][0]["chunk_id"]
    return ResearchAssistanceResult.model_validate(
        {
            "answer": "仅根据已授权证据形成的概括。",
            "claims": [
                {
                    "statement": "该段材料讨论边界空间。",
                    "classification": "summary",
                    "evidence_chunk_ids": [chunk_id],
                    "confidence": "high",
                    "limitations": "仅使用一个片段。",
                }
            ],
            "questions_for_user": [],
        }
    )


def _price() -> ModelPrice:
    return ModelPrice(
        input_usd_per_million=Decimal("2"),
        cached_input_usd_per_million=Decimal("1"),
        cache_write_usd_per_million=Decimal("3"),
        output_usd_per_million=Decimal("4"),
        snapshot_date="2026-08-01",
        source_url="https://example.test/pricing",
    )


def _app(tmp_path: Path, provider: FakeProvider) -> tuple[Any, Settings]:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'models.db'}"
    command.upgrade(alembic_config(database_url), "head")
    settings = Settings(
        environment="test",
        database_url=database_url,
        artifact_root=tmp_path / "artifacts",
        job_worker_enabled=False,
    )
    registry = ProviderRegistry(
        {ModelProvider.OPENAI: provider},
        {ModelProvider.OPENAI: _price()},
    )
    return create_app(
        settings,
        text_embedder=HashingTextEmbedder(),
        provider_registry=registry,
    ), settings


def _add_project_and_chunks(
    app: Any, settings: Settings, *, selected_text: str, excluded_text: str
) -> tuple[UUID, UUID, UUID]:
    with app.state.database.session() as session:
        project = ProjectRepository(session).create(
            owner_id=settings.local_user_id,
            name="模型隐私测试",
            kind=ProjectKind.JOURNAL_ARTICLE,
        )
        document = DocumentRepository(session).create(
            owner_id=settings.local_user_id,
            project_id=project.id,
            title="synthetic-reference.pdf",
            format=DocumentFormat.PDF,
        )
        version = DocumentRepository(session).append_version(
            owner_id=settings.local_user_id,
            project_id=project.id,
            document_id=document.id,
            content_sha256=hashlib.sha256(b"synthetic").hexdigest(),
        )
        chunks: list[EvidenceChunk] = []
        for ordinal, text in enumerate((selected_text, excluded_text)):
            chunk = EvidenceChunk(
                project_id=project.id,
                document_id=document.id,
                document_version_id=version.id,
                ordinal=ordinal,
                index_version="test-index-v1",
                section_path=["第一节"],
                section_text="第一节",
                text=text,
                page_start=ordinal + 1,
                page_end=ordinal + 1,
                locator={"page": ordinal + 1},
                content_sha256=hashlib.sha256(text.encode()).hexdigest(),
            )
            session.add(chunk)
            chunks.append(chunk)
        session.flush()
        return project.id, chunks[0].id, chunks[1].id


def _preview(client: TestClient, project_id: UUID, chunk_id: UUID) -> dict[str, Any]:
    response = client.post(
        f"/api/v1/projects/{project_id}/model-tasks/preview",
        json={
            "provider": "openai",
            "purpose": "根据参考文献检查论点",
            "instruction": "概括材料并明确证据范围。",
            "evidence_chunk_ids": [str(chunk_id)],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_cloud_task_requires_exact_consent_and_sends_only_selected_material(tmp_path: Path) -> None:
    provider = FakeProvider(_valid_result)
    app, settings = _app(tmp_path, provider)
    selected = "SELECTED-MATERIAL 境界空間についての合成資料。"
    excluded = "EXCLUDED-SENTINEL 未授权的导师私密意见。"
    with TestClient(app) as client:
        project_id, selected_id, _excluded_id = _add_project_and_chunks(
            app,
            settings,
            selected_text=selected,
            excluded_text=excluded,
        )
        preview = _preview(client, project_id, selected_id)
        task = preview["task"]
        task_id = task["id"]
        assert preview["requires_consent"] is True
        assert task["material_manifest"][0]["chunk_id"] == str(selected_id)
        assert "text" not in task["material_manifest"][0]
        assert provider.requests == []

        before_consent = client.post(f"/api/v1/projects/{project_id}/model-tasks/{task_id}/execute")
        assert before_consent.status_code == 409
        assert provider.requests == []

        wrong = client.post(
            f"/api/v1/projects/{project_id}/model-tasks/{task_id}/consent",
            json={"confirmed": True, "payload_sha256": "0" * 64},
        )
        assert wrong.status_code == 409
        assert provider.requests == []

        granted = client.post(
            f"/api/v1/projects/{project_id}/model-tasks/{task_id}/consent",
            json={"confirmed": True, "payload_sha256": task["payload_sha256"]},
        )
        assert granted.status_code == 201
        assert provider.requests == []

        executed = client.post(f"/api/v1/projects/{project_id}/model-tasks/{task_id}/execute")
        assert executed.status_code == 200, executed.text
        call = executed.json()
        assert call["status"] == "succeeded"
        assert call["request_payload_sha256"] == task["payload_sha256"]
        assert call["estimated_cost_microusd"] == 210
        assert len(provider.requests) == 1
        sent = provider.requests[0].user_payload_json
        assert selected in sent
        assert excluded not in sent
        assert str(selected_id) in sent

        repeated = client.post(f"/api/v1/projects/{project_id}/model-tasks/{task_id}/execute")
        assert repeated.status_code == 200
        assert repeated.json()["id"] == call["id"]
        assert len(provider.requests) == 1

        attempts = client.get(f"/api/v1/projects/{project_id}/model-calls/{call['id']}/attempts")
        assert attempts.status_code == 200
        assert attempts.json()[0]["status"] == "succeeded"

        columns = {
            column["name"]
            for table in ("model_tasks", "consent_grants", "model_calls")
            for column in inspect(app.state.database.engine).get_columns(table)
        }
        assert "api_key" not in columns


def test_payload_change_after_consent_stops_before_provider(tmp_path: Path) -> None:
    provider = FakeProvider(_valid_result)
    app, settings = _app(tmp_path, provider)
    with TestClient(app) as client:
        project_id, selected_id, _ = _add_project_and_chunks(
            app,
            settings,
            selected_text="授权片段",
            excluded_text="未授权片段",
        )
        preview = _preview(client, project_id, selected_id)
        task = preview["task"]
        assert (
            client.post(
                f"/api/v1/projects/{project_id}/model-tasks/{task['id']}/consent",
                json={"confirmed": True, "payload_sha256": task["payload_sha256"]},
            ).status_code
            == 201
        )
        with app.state.database.session() as session:
            stored = session.get(ModelTask, UUID(task["id"]))
            assert stored is not None
            stored.instruction = "被改变的任务指令"

        response = client.post(f"/api/v1/projects/{project_id}/model-tasks/{task['id']}/execute")
        assert response.status_code == 409
        assert provider.requests == []


def test_unconfigured_provider_and_revoked_consent_never_send_material(tmp_path: Path) -> None:
    provider = FakeProvider(_valid_result, configured=False)
    app, settings = _app(tmp_path, provider)
    with TestClient(app) as client:
        project_id, selected_id, _ = _add_project_and_chunks(
            app,
            settings,
            selected_text="授权片段",
            excluded_text="未授权片段",
        )
        preview = _preview(client, project_id, selected_id)
        task = preview["task"]
        assert (
            client.post(
                f"/api/v1/projects/{project_id}/model-tasks/{task['id']}/consent",
                json={"confirmed": True, "payload_sha256": task["payload_sha256"]},
            ).status_code
            == 201
        )
        unavailable = client.post(f"/api/v1/projects/{project_id}/model-tasks/{task['id']}/execute")
        assert unavailable.status_code == 503
        assert provider.requests == []

        revoked = client.post(
            f"/api/v1/projects/{project_id}/model-tasks/{task['id']}/consent/revoke"
        )
        assert revoked.status_code == 200
        assert revoked.json()["revoked_at"] is not None
        blocked = client.post(f"/api/v1/projects/{project_id}/model-tasks/{task['id']}/execute")
        assert blocked.status_code == 409
        assert provider.requests == []


def test_cross_project_material_is_hidden_and_out_of_scope_citation_fails(tmp_path: Path) -> None:
    unauthorized_id = uuid4()

    def invalid_result(_request: ProviderRequest) -> ResearchAssistanceResult:
        return ResearchAssistanceResult.model_validate(
            {
                "answer": "错误引用",
                "claims": [
                    {
                        "statement": "越界引用",
                        "classification": "summary",
                        "evidence_chunk_ids": [str(unauthorized_id)],
                        "confidence": "low",
                        "limitations": "引用不在授权范围",
                    }
                ],
                "questions_for_user": [],
            }
        )

    provider = FakeProvider(invalid_result)
    app, settings = _app(tmp_path, provider)
    with TestClient(app) as client:
        first_project, first_chunk, _ = _add_project_and_chunks(
            app,
            settings,
            selected_text="项目一证据",
            excluded_text="项目一其他",
        )
        second_project, second_chunk, _ = _add_project_and_chunks(
            app,
            settings,
            selected_text="项目二证据",
            excluded_text="项目二其他",
        )
        cross_project = client.post(
            f"/api/v1/projects/{first_project}/model-tasks/preview",
            json={
                "provider": "openai",
                "purpose": "越界测试",
                "instruction": "不得读取其他项目",
                "evidence_chunk_ids": [str(second_chunk)],
            },
        )
        assert cross_project.status_code == 404
        preview = _preview(client, first_project, first_chunk)
        task = preview["task"]
        assert (
            client.post(
                f"/api/v1/projects/{first_project}/model-tasks/{task['id']}/consent",
                json={"confirmed": True, "payload_sha256": task["payload_sha256"]},
            ).status_code
            == 201
        )
        executed = client.post(f"/api/v1/projects/{first_project}/model-tasks/{task['id']}/execute")
        assert executed.status_code == 200
        assert executed.json()["status"] == "failed"
        assert executed.json()["error_code"] == "unauthorized_evidence_reference"
        assert executed.json()["result"] is None
        assert executed.json()["total_tokens"] == 105
        assert executed.json()["estimated_cost_microusd"] == 210
        assert len(provider.requests) == 1
        assert str(second_project) not in provider.requests[0].user_payload_json


def test_grounded_claim_without_evidence_reference_fails(tmp_path: Path) -> None:
    def ungrounded_result(_request: ProviderRequest) -> ResearchAssistanceResult:
        return ResearchAssistanceResult.model_validate(
            {
                "answer": "缺少可追溯证据的概括",
                "claims": [
                    {
                        "statement": "这是一条概括。",
                        "classification": "summary",
                        "evidence_chunk_ids": [],
                        "confidence": "low",
                        "limitations": "没有关联证据。",
                    }
                ],
                "questions_for_user": [],
            }
        )

    provider = FakeProvider(ungrounded_result)
    app, settings = _app(tmp_path, provider)
    with TestClient(app) as client:
        project_id, selected_id, _ = _add_project_and_chunks(
            app,
            settings,
            selected_text="应当被引用的授权证据",
            excluded_text="未授权片段",
        )
        preview = _preview(client, project_id, selected_id)
        task = preview["task"]
        assert (
            client.post(
                f"/api/v1/projects/{project_id}/model-tasks/{task['id']}/consent",
                json={"confirmed": True, "payload_sha256": task["payload_sha256"]},
            ).status_code
            == 201
        )

        executed = client.post(f"/api/v1/projects/{project_id}/model-tasks/{task['id']}/execute")
        assert executed.status_code == 200
        assert executed.json()["status"] == "failed"
        assert executed.json()["error_code"] == "missing_evidence_reference"
        assert executed.json()["result"] is None
        assert len(provider.requests) == 1


def test_missing_provider_usage_is_an_auditable_failure(tmp_path: Path) -> None:
    provider = FakeProvider(
        _valid_result,
        usage=TokenUsage(
            input_tokens=0,
            cached_input_tokens=0,
            cache_write_input_tokens=0,
            output_tokens=0,
            reasoning_tokens=0,
            total_tokens=0,
        ),
    )
    app, settings = _app(tmp_path, provider)
    with TestClient(app) as client:
        project_id, selected_id, _ = _add_project_and_chunks(
            app,
            settings,
            selected_text="需要成本审计的授权证据",
            excluded_text="未授权片段",
        )
        preview = _preview(client, project_id, selected_id)
        task = preview["task"]
        assert (
            client.post(
                f"/api/v1/projects/{project_id}/model-tasks/{task['id']}/consent",
                json={"confirmed": True, "payload_sha256": task["payload_sha256"]},
            ).status_code
            == 201
        )

        executed = client.post(f"/api/v1/projects/{project_id}/model-tasks/{task['id']}/execute")
        assert executed.status_code == 200
        assert executed.json()["status"] == "failed"
        assert executed.json()["error_code"] == "invalid_token_usage"
        assert executed.json()["result"] is None
        assert len(provider.requests) == 1


def test_call_intent_is_durable_before_provider_side_effect(tmp_path: Path) -> None:
    provider = CrashingProvider(_valid_result)
    app, settings = _app(tmp_path, provider)
    with TestClient(app) as client:
        project_id, selected_id, _ = _add_project_and_chunks(
            app,
            settings,
            selected_text="用于崩溃恢复测试的授权证据",
            excluded_text="未授权片段",
        )
        preview = _preview(client, project_id, selected_id)
        task = preview["task"]
        assert (
            client.post(
                f"/api/v1/projects/{project_id}/model-tasks/{task['id']}/consent",
                json={"confirmed": True, "payload_sha256": task["payload_sha256"]},
            ).status_code
            == 201
        )

        with pytest.raises(RuntimeError, match="simulated provider-process crash"):
            client.post(f"/api/v1/projects/{project_id}/model-tasks/{task['id']}/execute")

        with app.state.database.session() as session:
            persisted_task = session.get(ModelTask, UUID(task["id"]))
            call = session.scalar(
                select(ModelCall).where(ModelCall.model_task_id == UUID(task["id"]))
            )
            assert persisted_task is not None
            assert persisted_task.status == ModelTaskStatus.RUNNING
            assert call is not None
            assert call.status == ModelCallStatus.RUNNING
            persisted_call_id = str(call.id)

        replay = client.post(f"/api/v1/projects/{project_id}/model-tasks/{task['id']}/execute")
        assert replay.status_code == 200
        assert replay.json()["id"] == persisted_call_id
        assert replay.json()["status"] == "running"
        assert len(provider.requests) == 1


def test_provider_outcome_survives_later_caller_rollback(tmp_path: Path) -> None:
    provider = FailingProvider(_valid_result)
    app, settings = _app(tmp_path, provider)
    with TestClient(app) as client:
        project_id, selected_id, _ = _add_project_and_chunks(
            app,
            settings,
            selected_text="用于失败审计测试的授权证据",
            excluded_text="未授权片段",
        )
        preview = _preview(client, project_id, selected_id)
        task = preview["task"]
        assert (
            client.post(
                f"/api/v1/projects/{project_id}/model-tasks/{task['id']}/consent",
                json={"confirmed": True, "payload_sha256": task["payload_sha256"]},
            ).status_code
            == 201
        )

        with (
            pytest.raises(RuntimeError, match="simulated caller rollback"),
            app.state.database.session() as session,
        ):
            call = ModelGatewayService(
                session,
                settings=settings,
                providers=app.state.provider_registry,
            ).execute(
                owner_id=settings.local_user_id,
                project_id=project_id,
                task_id=UUID(task["id"]),
            )
            assert call.status == ModelCallStatus.FAILED
            raise RuntimeError("simulated caller rollback")

        with app.state.database.session() as session:
            persisted_task = session.get(ModelTask, UUID(task["id"]))
            call = session.scalar(
                select(ModelCall).where(ModelCall.model_task_id == UUID(task["id"]))
            )
            assert persisted_task is not None
            assert persisted_task.status == ModelTaskStatus.FAILED
            assert call is not None
            assert call.status == ModelCallStatus.FAILED
            assert call.error_code == "server_error"
            assert call.attempt_count == 2
        assert len(provider.requests) == 1


def test_preview_enforces_cost_budget_without_calling_provider(tmp_path: Path) -> None:
    provider = FakeProvider(_valid_result)
    app, settings = _app(tmp_path, provider)
    with TestClient(app) as client:
        project_id, selected_id, _ = _add_project_and_chunks(
            app,
            settings,
            selected_text="预算测试片段",
            excluded_text="未授权片段",
        )
        response = client.post(
            f"/api/v1/projects/{project_id}/model-tasks/preview",
            json={
                "provider": "openai",
                "purpose": "预算测试",
                "instruction": "概括证据",
                "evidence_chunk_ids": [str(selected_id)],
                "max_cost_microusd": 1,
            },
        )
        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "model_budget_exceeded"
        assert provider.requests == []
        with app.state.database.session() as session:
            assert session.scalar(select(ModelTask)) is None


def test_provider_failure_degrades_to_auditable_redacted_call(tmp_path: Path) -> None:
    provider = FailingProvider(_valid_result)
    app, settings = _app(tmp_path, provider)
    with TestClient(app) as client:
        project_id, selected_id, _ = _add_project_and_chunks(
            app,
            settings,
            selected_text="PRIVATE-MANUSCRIPT-CONTENT",
            excluded_text="OTHER-PRIVATE-CONTENT",
        )
        preview = _preview(client, project_id, selected_id)
        task = preview["task"]
        assert (
            client.post(
                f"/api/v1/projects/{project_id}/model-tasks/{task['id']}/consent",
                json={"confirmed": True, "payload_sha256": task["payload_sha256"]},
            ).status_code
            == 201
        )
        executed = client.post(f"/api/v1/projects/{project_id}/model-tasks/{task['id']}/execute")
        assert executed.status_code == 200
        call = executed.json()
        assert call["status"] == "failed"
        assert call["attempt_count"] == 2
        assert call["error_code"] == "server_error"
        serialized = json.dumps(call)
        assert "PRIVATE-MANUSCRIPT-CONTENT" not in serialized
        assert "OTHER-PRIVATE-CONTENT" not in serialized
        attempts = client.get(
            f"/api/v1/projects/{project_id}/model-calls/{call['id']}/attempts"
        ).json()
        assert [item["status"] for item in attempts] == [
            "retryable_error",
            "final_error",
        ]
        assert attempts[0]["retry_delay_ms"] == 100
