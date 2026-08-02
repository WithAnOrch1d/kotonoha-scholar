import sqlite3
from pathlib import Path
from threading import RLock
from typing import Any, cast
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from kotonoha_api.db.database import Database
from kotonoha_api.db.models import WorkflowRun
from kotonoha_api.domain.errors import WorkflowIntegrityError
from kotonoha_api.workflows.contracts import RevisionWorkflowState
from kotonoha_api.workflows.graph import build_revision_graph
from kotonoha_api.workflows.integrity import IntegritySigner
from kotonoha_api.workflows.store import WorkflowCreateSpec, WorkflowStore
from kotonoha_api.workflows.tools import WorkflowToolExecutor


class WorkflowRuntime:
    def __init__(
        self,
        *,
        database: Database,
        checkpoint_path: Path,
        signing_key_path: Path,
        max_reflections: int,
    ) -> None:
        checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(checkpoint_path, check_same_thread=False)
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("PRAGMA busy_timeout=5000")
        self._checkpointer = SqliteSaver(
            self._connection,
            serde=JsonPlusSerializer(allowed_msgpack_modules=[]),
        )
        self.signer = IntegritySigner.from_file(signing_key_path)
        self.store = WorkflowStore(database, self.signer)
        self.tools = WorkflowToolExecutor(database)
        self.graph = build_revision_graph(
            store=self.store,
            tools=self.tools,
            checkpointer=self._checkpointer,
        )
        self.max_reflections = max_reflections
        self._lock = RLock()

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def start(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        goal: str,
        document_version_ids: list[UUID],
        evidence_chunk_ids: list[UUID],
        provider: str,
        model: str,
        structural_change_expected: bool,
        parent_run_id: UUID | None = None,
    ) -> WorkflowRun:
        run = self.store.create_run(
            owner_id=owner_id,
            project_id=project_id,
            spec=WorkflowCreateSpec(
                goal=goal,
                document_version_ids=document_version_ids,
                evidence_chunk_ids=evidence_chunk_ids,
                provider=provider,
                model=model,
                structural_change_expected=structural_change_expected,
                max_reflections=self.max_reflections,
                parent_run_id=parent_run_id,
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
        comment: str | None,
    ) -> WorkflowRun:
        run = self.store.get_owned_run(
            owner_id=owner_id,
            project_id=project_id,
            run_id=run_id,
        )
        self.store.validate_resume(
            owner_id=owner_id,
            project_id=project_id,
            run_id=run_id,
            approval_id=approval_id,
            payload_sha256=payload_sha256,
        )
        config = self._config(run.langgraph_thread_id)
        with self._lock:
            snapshot = self.graph.get_state(config)
            checkpoint_state = self._validated_state(dict(snapshot.values))
            self.store.verify_checkpoint_signature(run, cast(dict[str, Any], checkpoint_state))
            try:
                resume_command = cast(
                    Command[Any],
                    Command(
                        resume={
                            "approval_request_id": str(approval_id),
                            "payload_sha256": payload_sha256,
                            "decision": decision,
                            "comment": comment,
                            "decided_by": str(owner_id),
                        }
                    ),
                )
                result = cast(
                    dict[str, Any],
                    self.graph.invoke(resume_command, config=config, version="v1"),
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
                raise WorkflowIntegrityError("workflow interrupt payload is malformed")
            current_approval_id = UUID(str(value["approval_request_id"]))
        current_node = snapshot.next[0] if snapshot.next else state["current_node"]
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
    def _validated_state(value: dict[str, Any]) -> RevisionWorkflowState:
        required = {
            "run_id",
            "project_id",
            "thread_id",
            "document_version_ids",
            "evidence_chunk_ids",
            "memory_ids",
            "approval_ids",
            "reflection_count",
            "max_reflections",
            "current_node",
            "rejected",
            "needs_reflection",
        }
        if set(value) != required:
            raise WorkflowIntegrityError("workflow checkpoint has an unexpected state shape")
        for key in ("run_id", "project_id", "thread_id"):
            UUID(str(value[key]))
        for key in (
            "document_version_ids",
            "evidence_chunk_ids",
            "memory_ids",
            "approval_ids",
        ):
            items = value[key]
            if not isinstance(items, list):
                raise WorkflowIntegrityError("workflow checkpoint ID collection is malformed")
            for item in items:
                UUID(str(item))
        if not isinstance(value["reflection_count"], int) or not isinstance(
            value["max_reflections"], int
        ):
            raise WorkflowIntegrityError("workflow checkpoint counters are malformed")
        if value["reflection_count"] < 0 or value["max_reflections"] < 0:
            raise WorkflowIntegrityError("workflow checkpoint counters are invalid")
        if not isinstance(value["current_node"], str):
            raise WorkflowIntegrityError("workflow checkpoint node is malformed")
        if not isinstance(value["rejected"], bool) or not isinstance(
            value["needs_reflection"], bool
        ):
            raise WorkflowIntegrityError("workflow checkpoint flags are malformed")
        return cast(RevisionWorkflowState, value)
