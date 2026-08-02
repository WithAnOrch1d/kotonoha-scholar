from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import select

from kotonoha_api.config import Settings
from kotonoha_api.db.database import Database
from kotonoha_api.db.models import (
    AgentTask,
    ConversationMessage,
    EvidenceChunk,
    ResearchProject,
    TaskDependency,
    TaskResult,
    WorkflowRun,
)
from kotonoha_api.domain.enums import (
    ApprovalType,
    ExternalRunStatus,
    LiteratureProvider,
    ModelCallStatus,
    ModelProvider,
    RetrievalMode,
    TaskSideEffect,
)
from kotonoha_api.domain.errors import (
    ModelTaskConflictError,
    ResearchProviderError,
    ResourceNotFoundError,
    ToolPermissionError,
    WorkflowIntegrityError,
)
from kotonoha_api.model_gateway.service import ModelGatewayService
from kotonoha_api.providers.registry import ProviderRegistry
from kotonoha_api.research.clients import ResearchRegistry
from kotonoha_api.research.service import LiteratureService
from kotonoha_api.retrieval.embeddings import TextEmbedder
from kotonoha_api.retrieval.service import RetrievalService
from kotonoha_api.workflows.integrity import IntegritySigner
from kotonoha_api.workflows.runtime import WorkflowRuntime

CapabilityHandler = Callable[[WorkflowRun, ConversationMessage, AgentTask], dict[str, Any]]


@dataclass(frozen=True, slots=True)
class CapabilitySpec:
    name: str
    permission: str
    side_effect: TaskSideEffect
    network_required: bool
    cloud_required: bool
    approvals: tuple[ApprovalType, ...]
    required_output_keys: tuple[str, ...]
    handler: CapabilityHandler


class CapabilityRegistry:
    def __init__(
        self,
        database: Database,
        *,
        settings: Settings,
        providers: ProviderRegistry,
        embedder: TextEmbedder,
        research_registry: ResearchRegistry,
        signer: IntegritySigner,
        revision_runtime: WorkflowRuntime,
    ) -> None:
        self.database = database
        self.settings = settings
        self.providers = providers
        self.embedder = embedder
        self.research_registry = research_registry
        self.signer = signer
        self.revision_runtime = revision_runtime
        self._specs = {
            "context.inspect": self._spec(
                "context.inspect",
                "project:read",
                self._inspect_context,
                ("document_version_count", "evidence_chunk_count"),
            ),
            "assistant.direct_response": self._spec(
                "assistant.direct_response",
                "conversation:write",
                self._direct_response,
                ("response",),
            ),
            "evidence.present": self._spec(
                "evidence.present",
                "evidence:read",
                self._present_evidence,
                ("response", "evidence"),
            ),
            "retrieval.search": self._spec(
                "retrieval.search",
                "evidence:search",
                self._search_evidence,
                ("retrieval_run_id", "hits"),
                side_effect=TaskSideEffect.PROJECT_WRITE,
            ),
            "model.preview_research": self._spec(
                "model.preview_research",
                "model:preview",
                self._preview_model_task,
                ("model_task_id", "payload_sha256", "material_manifest"),
                side_effect=TaskSideEffect.PROJECT_WRITE,
            ),
            "model.execute_research": self._spec(
                "model.execute_research",
                "model:execute",
                self._execute_model_task,
                ("model_call_id", "answer", "claims"),
                side_effect=TaskSideEffect.EXTERNAL_NETWORK,
                network_required=True,
                cloud_required=True,
                approvals=(ApprovalType.CLOUD_SCOPE,),
            ),
            "literature.preview_search": self._spec(
                "literature.preview_search",
                "literature:search-preview",
                self._preview_literature_search,
                ("external_search_run_id", "request_sha256", "provider", "query"),
                side_effect=TaskSideEffect.PROJECT_WRITE,
            ),
            "literature.execute_search": self._spec(
                "literature.execute_search",
                "literature:external-search",
                self._execute_literature_search,
                ("external_search_run_id", "hits", "response"),
                side_effect=TaskSideEffect.EXTERNAL_NETWORK,
                network_required=True,
            ),
            "document.prepare_reading": self._preparation_spec(
                "document.prepare_reading", "document_reading_workflow"
            ),
            "text.prepare_analysis": self._preparation_spec(
                "text.prepare_analysis", "text_analysis_workflow"
            ),
            "research.prepare_design": self._preparation_spec(
                "research.prepare_design", "research_design_workflow"
            ),
            "writing.prepare_outline": self._preparation_spec(
                "writing.prepare_outline", "outline_writing_workflow"
            ),
            "revision.start_workflow": self._spec(
                "revision.start_workflow",
                "workflow:start",
                self._start_revision_workflow,
                ("child_run_id", "child_status"),
                side_effect=TaskSideEffect.PROJECT_WRITE,
            ),
            "submission.prepare_check": self._preparation_spec(
                "submission.prepare_check", "submission_workflow"
            ),
            "research.prepare_general": self._preparation_spec(
                "research.prepare_general", "dynamic_research_workflow"
            ),
        }

    def get(self, name: str) -> CapabilitySpec:
        spec = self._specs.get(name)
        if spec is None:
            raise ToolPermissionError("assistant capability is not registered")
        return spec

    def validate_task(self, task: AgentTask) -> CapabilitySpec:
        spec = self.get(task.capability)
        if (
            task.side_effect != spec.side_effect
            or task.network_required != spec.network_required
            or task.cloud_required != spec.cloud_required
            or set(task.required_approvals) != {item.value for item in spec.approvals}
        ):
            raise ToolPermissionError(
                "task risk declaration does not match the capability registry"
            )
        return spec

    def execute(
        self,
        *,
        run: WorkflowRun,
        message: ConversationMessage,
        task: AgentTask,
    ) -> dict[str, Any]:
        return self.validate_task(task).handler(run, message, task)

    def known_names(self) -> set[str]:
        return set(self._specs)

    @staticmethod
    def _spec(
        name: str,
        permission: str,
        handler: CapabilityHandler,
        required_output_keys: tuple[str, ...],
        *,
        side_effect: TaskSideEffect = TaskSideEffect.NONE,
        network_required: bool = False,
        cloud_required: bool = False,
        approvals: tuple[ApprovalType, ...] = (),
    ) -> CapabilitySpec:
        return CapabilitySpec(
            name=name,
            permission=permission,
            side_effect=side_effect,
            network_required=network_required,
            cloud_required=cloud_required,
            approvals=approvals,
            required_output_keys=required_output_keys,
            handler=handler,
        )

    def _preparation_spec(self, name: str, workflow: str) -> CapabilitySpec:
        def prepare(
            _run: WorkflowRun,
            _message: ConversationMessage,
            task: AgentTask,
        ) -> dict[str, Any]:
            return {
                "workflow": workflow,
                "prepared": True,
                "material_scope": task.input_manifest,
                "implementation_stage": "7C" if workflow == "revision_workflow" else "later",
            }

        return self._spec(name, "workflow:prepare", prepare, ("workflow", "prepared"))

    def _search_evidence(
        self,
        run: WorkflowRun,
        message: ConversationMessage,
        task: AgentTask,
    ) -> dict[str, Any]:
        raw_ids = task.input_manifest.get("document_version_ids", [])
        version_ids = [UUID(str(item)) for item in raw_ids] if isinstance(raw_ids, list) else []
        owner_id = self._owner_id(run.project_id)
        with self.database.session() as session:
            result = RetrievalService(
                session,
                embedder=self.embedder,
                index_version=self.settings.retrieval_index_version,
                candidate_limit=self.settings.retrieval_candidate_limit,
                max_query_chars=self.settings.retrieval_max_query_chars,
            ).search(
                owner_id=owner_id,
                project_id=run.project_id,
                query=message.content,
                mode=RetrievalMode.HYBRID,
                top_k=5,
                version_ids=version_ids or None,
            )
            return {
                "retrieval_run_id": str(result.run_id),
                "hits": [
                    {
                        "chunk_id": str(item.chunk_id),
                        "document_version_id": str(item.document_version_id),
                        "rank": item.rank,
                        "text": item.text,
                        "page_start": item.page_start,
                        "page_end": item.page_end,
                        "content_sha256": item.content_sha256,
                    }
                    for item in result.hits
                ],
            }

    def _preview_literature_search(
        self,
        run: WorkflowRun,
        message: ConversationMessage,
        task: AgentTask,
    ) -> dict[str, Any]:
        preferred = LiteratureProvider(str(task.input_manifest.get("provider", "openalex")))
        configured = {item.provider: item.configured for item in self.research_registry.statuses()}
        provider = preferred
        if not configured.get(preferred, False):
            if preferred is LiteratureProvider.OPENALEX and configured.get(
                LiteratureProvider.CROSSREF, False
            ):
                provider = LiteratureProvider.CROSSREF
            else:
                raise ResearchProviderError(
                    f"{preferred.value} research provider is not configured"
                )
        with self.database.session() as session:
            preview = LiteratureService(
                session,
                registry=self.research_registry,
                signer=self.signer,
                search_max_results=self.settings.research_search_max_results,
            ).preview_search(
                owner_id=self._owner_id(run.project_id),
                project_id=run.project_id,
                provider=provider,
                query=message.content,
                limit=min(20, self.settings.research_search_max_results),
            )
            return {
                "external_search_run_id": str(preview.id),
                "request_sha256": preview.request_sha256,
                "provider": preview.provider.value,
                "query": preview.query,
                "limit": preview.limit_count,
            }

    def _execute_literature_search(
        self,
        run: WorkflowRun,
        _message: ConversationMessage,
        task: AgentTask,
    ) -> dict[str, Any]:
        preview = self._dependency_output(task, "external_search_run_id")
        with self.database.session() as session:
            result = LiteratureService(
                session,
                registry=self.research_registry,
                signer=self.signer,
                search_max_results=self.settings.research_search_max_results,
            ).execute_search(
                owner_id=self._owner_id(run.project_id),
                project_id=run.project_id,
                run_id=UUID(str(preview["external_search_run_id"])),
                request_sha256=str(preview["request_sha256"]),
            )
            if result.run.status is not ExternalRunStatus.SUCCEEDED:
                raise ResearchProviderError(
                    result.run.error_message or "assistant literature search failed"
                )
            hits = [
                {
                    "id": str(item.id),
                    "literature_record_id": (
                        None
                        if item.literature_record_id is None
                        else str(item.literature_record_id)
                    ),
                    "title": item.title,
                    "url": item.url,
                    "snippet": item.snippet,
                    "source_name": item.source_name,
                    "published_date": item.published_date,
                }
                for item in result.hits
            ]
            lines = [
                f"{index}. {item['title']}"
                + (f" ({item['published_date']})" if item["published_date"] else "")
                for index, item in enumerate(hits, start=1)
            ]
            response = f"已通过 {result.run.provider.value} 找到并保存 {len(hits)} 条结果。" + (
                "\n" + "\n".join(lines) if lines else ""
            )
            return {
                "external_search_run_id": str(result.run.id),
                "provider": result.run.provider.value,
                "hits": hits,
                "response": response,
            }

    def _preview_model_task(
        self,
        run: WorkflowRun,
        message: ConversationMessage,
        task: AgentTask,
    ) -> dict[str, Any]:
        chunk_ids = self._evidence_ids_for_task(task)
        cloud = run.input_manifest.get("cloud", {})
        if not isinstance(cloud, dict):
            raise WorkflowIntegrityError("assistant cloud configuration is malformed")
        provider = ModelProvider(str(cloud.get("provider")))
        model = str(cloud.get("model", "")).strip()
        if not model:
            raise WorkflowIntegrityError("assistant cloud model is missing")
        max_output_tokens = self._optional_cloud_budget(cloud, "max_output_tokens")
        max_total_tokens = self._optional_cloud_budget(cloud, "max_total_tokens")
        max_cost_microusd = self._optional_cloud_budget(cloud, "max_cost_microusd")
        with self.database.session() as session:
            preview = ModelGatewayService(
                session,
                settings=self.settings,
                providers=self.providers,
            ).create_preview(
                owner_id=self._owner_id(run.project_id),
                project_id=run.project_id,
                provider=provider,
                model=model,
                purpose="assistant_document_question",
                instruction=message.content,
                evidence_chunk_ids=chunk_ids,
                max_output_tokens=max_output_tokens,
                max_total_tokens=max_total_tokens,
                max_cost_microusd=max_cost_microusd,
            )
            return {
                "model_task_id": str(preview.task.id),
                "payload_sha256": preview.task.payload_sha256,
                "provider": preview.task.provider.value,
                "model": preview.task.model,
                "purpose": preview.task.purpose,
                "material_manifest": preview.task.material_manifest,
                "estimated_input_tokens": preview.task.estimated_input_tokens,
                "estimated_cost_microusd": preview.task.estimated_cost_microusd,
            }

    @staticmethod
    def _optional_cloud_budget(cloud: dict[str, Any], key: str) -> int | None:
        value = cloud.get(key)
        if value is None:
            return None
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise WorkflowIntegrityError(f"assistant cloud {key} is malformed")
        return value

    def _execute_model_task(
        self,
        run: WorkflowRun,
        _message: ConversationMessage,
        task: AgentTask,
    ) -> dict[str, Any]:
        preview_output = self._dependency_output(task, "model_task_id")
        model_task_id = UUID(str(preview_output["model_task_id"]))
        payload_sha256 = str(preview_output["payload_sha256"])
        owner_id = self._owner_id(run.project_id)
        with self.database.session() as session:
            service = ModelGatewayService(
                session,
                settings=self.settings,
                providers=self.providers,
            )
            service.grant_consent(
                owner_id=owner_id,
                project_id=run.project_id,
                task_id=model_task_id,
                payload_sha256=payload_sha256,
            )
            call = service.execute(
                owner_id=owner_id,
                project_id=run.project_id,
                task_id=model_task_id,
            )
            if call.status != ModelCallStatus.SUCCEEDED or call.result is None:
                raise ModelTaskConflictError("authorized assistant model call did not succeed")
            return {
                "model_task_id": str(model_task_id),
                "model_call_id": str(call.id),
                "answer": str(call.result["answer"]),
                "claims": list(call.result["claims"]),
                "questions_for_user": list(call.result["questions_for_user"]),
            }

    def _start_revision_workflow(
        self,
        run: WorkflowRun,
        message: ConversationMessage,
        task: AgentTask,
    ) -> dict[str, Any]:
        document_version_ids = [
            UUID(str(item)) for item in task.input_manifest.get("document_version_ids", [])
        ]
        evidence_chunk_ids = [
            UUID(str(item)) for item in task.input_manifest.get("evidence_chunk_ids", [])
        ]
        cloud = run.input_manifest.get("cloud", {})
        if not isinstance(cloud, dict):
            raise WorkflowIntegrityError("assistant cloud configuration is malformed")
        child = self.revision_runtime.start(
            owner_id=self._owner_id(run.project_id),
            project_id=run.project_id,
            goal=message.content,
            document_version_ids=document_version_ids,
            evidence_chunk_ids=evidence_chunk_ids,
            provider=str(cloud.get("provider")),
            model=str(cloud.get("model")),
            structural_change_expected=False,
            parent_run_id=run.id,
        )
        return {
            "child_run_id": str(child.id),
            "child_status": child.status.value,
            "child_graph_name": child.graph_name,
            "current_approval_id": (
                None if child.current_approval_id is None else str(child.current_approval_id)
            ),
        }

    def _evidence_ids_for_task(self, task: AgentTask) -> list[UUID]:
        raw_ids = task.input_manifest.get("evidence_chunk_ids", [])
        explicit = [UUID(str(item)) for item in raw_ids] if isinstance(raw_ids, list) else []
        if explicit:
            return explicit
        output = self._dependency_output(task, "hits")
        hits = output.get("hits")
        if not isinstance(hits, list):
            raise WorkflowIntegrityError("retrieval dependency output is malformed")
        return [UUID(str(item["chunk_id"])) for item in hits if isinstance(item, dict)]

    def _dependency_output(self, task: AgentTask, required_key: str) -> dict[str, Any]:
        with self.database.session() as session:
            results = list(
                session.scalars(
                    select(TaskResult)
                    .join(
                        TaskDependency,
                        TaskResult.task_id == TaskDependency.depends_on_task_id,
                    )
                    .where(TaskDependency.task_id == task.id)
                    .order_by(TaskResult.created_at.desc())
                )
            )
            for result in results:
                if required_key in result.output_manifest:
                    return dict(result.output_manifest)
        raise WorkflowIntegrityError(f"assistant dependency output does not contain {required_key}")

    def _owner_id(self, project_id: UUID) -> UUID:
        with self.database.session() as session:
            project = session.get(ResearchProject, project_id)
            if project is None:
                raise ResourceNotFoundError("project not found")
            return project.owner_id

    @staticmethod
    def _inspect_context(
        _run: WorkflowRun,
        _message: ConversationMessage,
        task: AgentTask,
    ) -> dict[str, Any]:
        return {
            "document_version_count": len(task.input_manifest.get("document_version_ids", [])),
            "evidence_chunk_count": len(task.input_manifest.get("evidence_chunk_ids", [])),
        }

    @staticmethod
    def _direct_response(
        _run: WorkflowRun,
        message: ConversationMessage,
        _task: AgentTask,
    ) -> dict[str, Any]:
        return {
            "response": (
                "你可以直接描述科研目标, 我会判断是否需要材料、计划或专业子流程。"
                "简单只读问题不会强制进入论文修改工作流。"
            ),
            "source_message_id": str(message.id),
        }

    def _present_evidence(
        self,
        run: WorkflowRun,
        _message: ConversationMessage,
        task: AgentTask,
    ) -> dict[str, Any]:
        raw_ids = task.input_manifest.get("evidence_chunk_ids", [])
        chunk_ids = [UUID(str(item)) for item in raw_ids] if isinstance(raw_ids, list) else []
        with self.database.session() as session:
            chunks = list(
                session.scalars(
                    select(EvidenceChunk)
                    .where(
                        EvidenceChunk.project_id == run.project_id,
                        EvidenceChunk.id.in_(chunk_ids),
                    )
                    .order_by(EvidenceChunk.document_version_id, EvidenceChunk.ordinal)
                )
            )
        if {item.id for item in chunks} != set(chunk_ids):
            raise WorkflowIntegrityError("assistant evidence scope changed before execution")
        evidence = [
            {
                "id": str(item.id),
                "text": item.text,
                "page_start": item.page_start,
                "page_end": item.page_end,
                "section_path": item.section_path,
                "content_sha256": item.content_sha256,
            }
            for item in chunks
        ]
        response = (
            "已整理当前选择的证据原文; 阶段 7C 接入经授权的模型后再进行综合回答。"
            if evidence
            else "当前没有选择证据片段, 请先检索或明确材料范围。"
        )
        return {"response": response, "evidence": evidence}
