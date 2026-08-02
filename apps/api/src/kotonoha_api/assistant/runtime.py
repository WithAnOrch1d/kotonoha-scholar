import sqlite3
from pathlib import Path
from threading import RLock
from typing import Any, cast
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from kotonoha_api.assistant.capabilities import CapabilityRegistry
from kotonoha_api.assistant.contracts import AssistantState
from kotonoha_api.assistant.graph import build_assistant_graph
from kotonoha_api.assistant.planner import DeterministicAssistantPlanner
from kotonoha_api.assistant.policy import ApprovalPolicy
from kotonoha_api.assistant.store import AssistantStore, AssistantTurnSpec, EditedTaskSpec
from kotonoha_api.config import Settings
from kotonoha_api.db.database import Database
from kotonoha_api.db.models import WorkflowRun
from kotonoha_api.domain.enums import ApprovalType
from kotonoha_api.domain.errors import WorkflowConflictError, WorkflowIntegrityError
from kotonoha_api.providers.registry import ProviderRegistry
from kotonoha_api.research.clients import ResearchRegistry
from kotonoha_api.retrieval.embeddings import TextEmbedder
from kotonoha_api.workflows.integrity import IntegritySigner
from kotonoha_api.workflows.runtime import WorkflowRuntime


class AssistantRuntime:
    def __init__(
        self,
        *,
        database: Database,
        checkpoint_path: Path,
        signing_key_path: Path,
        settings: Settings,
        providers: ProviderRegistry,
        embedder: TextEmbedder,
        research_registry: ResearchRegistry,
        revision_runtime: WorkflowRuntime,
    ) -> None:
        checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(checkpoint_path, check_same_thread=False)
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("PRAGMA busy_timeout=5000")
        self._checkpointer = SqliteSaver(
            self._connection,
            serde=JsonPlusSerializer(allowed_msgpack_modules=[]),
        )
        signer = IntegritySigner.from_file(signing_key_path)
        capabilities = CapabilityRegistry(
            database,
            settings=settings,
            providers=providers,
            embedder=embedder,
            research_registry=research_registry,
            signer=signer,
            revision_runtime=revision_runtime,
        )
        self.store = AssistantStore(database, signer, capabilities)
        self.graph = build_assistant_graph(
            store=self.store,
            planner=DeterministicAssistantPlanner(),
            policy=ApprovalPolicy(),
            checkpointer=self._checkpointer,
        )
        self._lock = RLock()

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def start_turn(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        thread_id: UUID,
        content: str,
        document_version_ids: list[UUID],
        evidence_chunk_ids: list[UUID],
        use_cloud_model: bool = False,
        provider: str,
        model: str,
        max_output_tokens: int | None = None,
        max_total_tokens: int | None = None,
        max_cost_microusd: int | None = None,
    ) -> WorkflowRun:
        run = self.store.start_turn(
            owner_id=owner_id,
            project_id=project_id,
            thread_id=thread_id,
            spec=AssistantTurnSpec(
                content=content,
                document_version_ids=document_version_ids,
                evidence_chunk_ids=evidence_chunk_ids,
                use_cloud_model=use_cloud_model,
                provider=provider,
                model=model,
                max_output_tokens=max_output_tokens,
                max_total_tokens=max_total_tokens,
                max_cost_microusd=max_cost_microusd,
            ),
        )
        config = self._config(run.langgraph_thread_id)
        try:
            with self._lock:
                result = cast(
                    dict[str, Any],
                    self.graph.invoke(self.store.initial_state(run), config=config, version="v1"),
                )
                self._sync_checkpoint(run.id, config, result)
        except Exception as error:
            self.store.fail_run(
                run_id=run.id,
                error_code=type(error).__name__,
                error_message=str(error),
            )
            raise
        return self.store.get_owned_run(
            owner_id=owner_id,
            project_id=project_id,
            run_id=run.id,
        )

    def resume(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        run_id: UUID,
        approval_id: UUID,
        payload_sha256: str,
        decision: str,
        edited_tasks: list[EditedTaskSpec] | None,
        comment: str | None,
    ) -> WorkflowRun:
        run = self.store.get_owned_run(
            owner_id=owner_id,
            project_id=project_id,
            run_id=run_id,
        )
        approval = self.store.validate_resume(
            owner_id=owner_id,
            project_id=project_id,
            run_id=run_id,
            approval_id=approval_id,
            payload_sha256=payload_sha256,
        )
        serialized_tasks = (
            None
            if edited_tasks is None
            else [
                {
                    "task_key": item.task_key,
                    "title": item.title,
                    "description": item.description,
                    "capability": item.capability,
                    "depends_on": list(item.depends_on),
                }
                for item in edited_tasks
            ]
        )
        if decision == "edit" and approval.approval_type != ApprovalType.PLAN:
            raise WorkflowConflictError("only assistant plan approvals support edit")
        if decision == "edit":
            self.store.validate_edited_tasks(serialized_tasks)
        config = self._config(run.langgraph_thread_id)
        with self._lock:
            snapshot = self.graph.get_state(config)
            state = self._validated_state(dict(snapshot.values))
            self.store.verify_checkpoint_signature(run, cast(dict[str, Any], state))
            try:
                command = cast(
                    Command[Any],
                    Command(
                        resume={
                            "approval_request_id": str(approval_id),
                            "payload_sha256": payload_sha256,
                            "decision": decision,
                            "edited_tasks": serialized_tasks,
                            "comment": comment,
                            "decided_by": str(owner_id),
                        }
                    ),
                )
                result = cast(
                    dict[str, Any],
                    self.graph.invoke(command, config=config, version="v1"),
                )
                self._sync_checkpoint(run.id, config, result)
            except Exception as error:
                self.store.fail_run(
                    run_id=run.id,
                    error_code=type(error).__name__,
                    error_message=str(error),
                )
                raise
        return self.store.get_owned_run(
            owner_id=owner_id,
            project_id=project_id,
            run_id=run_id,
        )

    def verify_recoverable(self, *, owner_id: UUID, project_id: UUID, run_id: UUID) -> WorkflowRun:
        run = self.store.get_owned_run(
            owner_id=owner_id,
            project_id=project_id,
            run_id=run_id,
        )
        config = self._config(run.langgraph_thread_id)
        with self._lock:
            state = self._validated_state(dict(self.graph.get_state(config).values))
        self.store.verify_checkpoint_signature(run, cast(dict[str, Any], state))
        return run

    def _sync_checkpoint(
        self,
        run_id: UUID,
        config: RunnableConfig,
        result: dict[str, Any],
    ) -> None:
        snapshot = self.graph.get_state(config)
        state = self._validated_state(dict(snapshot.values))
        interrupts = result.get("__interrupt__", [])
        current_approval_id: UUID | None = None
        if interrupts:
            value = interrupts[0].value
            if not isinstance(value, dict) or "approval_request_id" not in value:
                raise WorkflowIntegrityError("assistant interrupt payload is malformed")
            current_approval_id = UUID(str(value["approval_request_id"]))
        current_node = snapshot.next[0] if snapshot.next else None
        self.store.save_checkpoint_signature(
            run_id=run_id,
            state=cast(dict[str, Any], state),
            current_node=current_node,
            current_approval_id=current_approval_id,
        )

    @staticmethod
    def _config(thread_id: str) -> RunnableConfig:
        return {"configurable": {"thread_id": thread_id}}

    @staticmethod
    def _validated_state(value: dict[str, Any]) -> AssistantState:
        required = {
            "run_id",
            "project_id",
            "thread_id",
            "source_message_id",
            "route",
            "intent",
            "plan_id",
            "plan_revision_id",
            "task_ids",
            "current_task_index",
            "approval_ids",
            "response_message_id",
            "rejected",
        }
        if set(value) != required:
            raise WorkflowIntegrityError("assistant checkpoint has an unexpected state shape")
        for key in ("run_id", "project_id", "thread_id", "source_message_id"):
            UUID(str(value[key]))
        for key in ("plan_id", "plan_revision_id", "response_message_id"):
            if value[key] is not None:
                UUID(str(value[key]))
        for key in ("task_ids", "approval_ids"):
            if not isinstance(value[key], list):
                raise WorkflowIntegrityError("assistant checkpoint ID list is malformed")
            for item in value[key]:
                UUID(str(item))
        if not isinstance(value["current_task_index"], int) or value["current_task_index"] < 0:
            raise WorkflowIntegrityError("assistant checkpoint task cursor is invalid")
        if not isinstance(value["route"], str) or not isinstance(value["intent"], str):
            raise WorkflowIntegrityError("assistant checkpoint routing data is malformed")
        if not isinstance(value["rejected"], bool):
            raise WorkflowIntegrityError("assistant checkpoint rejection flag is malformed")
        return cast(AssistantState, value)
