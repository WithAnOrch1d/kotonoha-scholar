from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import select

from kotonoha_api.db.database import Database
from kotonoha_api.db.models import DocumentParse, ToolInvocation, WorkflowRun
from kotonoha_api.db.types import utc_now
from kotonoha_api.domain.enums import ToolInvocationStatus
from kotonoha_api.domain.errors import (
    ToolPermissionError,
    WorkflowConflictError,
    WorkflowIntegrityError,
)
from kotonoha_api.workflows.contracts import RevisionWorkflowState
from kotonoha_api.workflows.integrity import sha256_json


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    permission: str


TOOL_ALLOWLIST = {
    "intake": ToolSpec("inspect_project_inputs", "project:read"),
    "parse": ToolSpec("inspect_parse_results", "document:read"),
    "plan": ToolSpec("build_revision_plan", "workflow_memory:write"),
    "extract_tasks": ToolSpec("prepare_task_extraction", "workflow_memory:write"),
    "retrieve": ToolSpec("inspect_evidence_scope", "evidence:read"),
    "propose": ToolSpec("prepare_revision_proposal", "workflow_memory:write"),
    "apply_changes": ToolSpec("prepare_change_application", "workflow_memory:write"),
    "export": ToolSpec("prepare_export", "workflow_memory:write"),
}


class WorkflowToolExecutor:
    def __init__(self, database: Database) -> None:
        self.database = database
        self._handlers: dict[str, Callable[[RevisionWorkflowState, int], dict[str, Any]]] = {
            "inspect_project_inputs": self._inspect_project_inputs,
            "inspect_parse_results": self._inspect_parse_results,
            "build_revision_plan": self._build_revision_plan,
            "prepare_task_extraction": self._prepare_task_extraction,
            "inspect_evidence_scope": self._inspect_evidence_scope,
            "prepare_revision_proposal": self._prepare_revision_proposal,
            "prepare_change_application": self._prepare_change_application,
            "prepare_export": self._prepare_export,
        }

    def execute(
        self,
        state: RevisionWorkflowState,
        *,
        node_key: str,
        tool_name: str,
        permission: str,
        iteration: int = 0,
    ) -> ToolInvocation:
        spec = TOOL_ALLOWLIST.get(node_key)
        if spec is None or spec.name != tool_name or spec.permission != permission:
            raise ToolPermissionError("workflow tool is not allowed for this node")
        input_manifest = {
            "run_id": state["run_id"],
            "project_id": state["project_id"],
            "thread_id": state["thread_id"],
            "document_version_ids": state["document_version_ids"],
            "evidence_chunk_ids": state["evidence_chunk_ids"],
            "memory_ids": state["memory_ids"],
            "reflection_count": state["reflection_count"],
            "max_reflections": state["max_reflections"],
        }
        input_sha256 = sha256_json(input_manifest)
        idempotency_key = f"tool:{node_key}:{iteration}:{tool_name}"
        with self.database.session() as session:
            run = session.scalar(
                select(WorkflowRun).where(
                    WorkflowRun.id == UUID(state["run_id"]),
                    WorkflowRun.project_id == UUID(state["project_id"]),
                    WorkflowRun.thread_id == UUID(state["thread_id"]),
                )
            )
            if run is None:
                raise WorkflowIntegrityError("tool state does not match a workflow run")
            existing = session.scalar(
                select(ToolInvocation).where(
                    ToolInvocation.workflow_run_id == run.id,
                    ToolInvocation.idempotency_key == idempotency_key,
                )
            )
            if existing is not None:
                if existing.input_sha256 != input_sha256:
                    raise WorkflowIntegrityError("tool replay input changed")
                if existing.status == ToolInvocationStatus.SUCCEEDED:
                    return existing
                raise WorkflowConflictError("an unfinished or failed tool call cannot be replayed")
            invocation = ToolInvocation(
                project_id=run.project_id,
                workflow_run_id=run.id,
                node_key=node_key,
                iteration=iteration,
                tool_name=tool_name,
                permission=permission,
                idempotency_key=idempotency_key,
                status=ToolInvocationStatus.RUNNING,
                input_manifest=input_manifest,
                input_sha256=input_sha256,
                attempt_count=1,
            )
            session.add(invocation)
            session.flush()
            invocation_id = invocation.id

        try:
            output = self._handlers[tool_name](state, iteration)
        except Exception as error:
            with self.database.session() as session:
                failed = session.get(ToolInvocation, invocation_id)
                if failed is not None:
                    failed.status = ToolInvocationStatus.FAILED
                    failed.error_code = type(error).__name__[:120]
                    failed.error_message = str(error)[:300]
                    failed.finished_at = utc_now()
            raise

        with self.database.session() as session:
            completed = session.get(ToolInvocation, invocation_id)
            if completed is None:
                raise WorkflowIntegrityError("tool invocation disappeared before completion")
            completed.status = ToolInvocationStatus.SUCCEEDED
            completed.output_manifest = output
            completed.finished_at = utc_now()
            session.flush()
            return completed

    def output_for(
        self,
        state: RevisionWorkflowState,
        *,
        node_key: str,
        iteration: int,
    ) -> dict[str, Any]:
        with self.database.session() as session:
            invocation = session.scalar(
                select(ToolInvocation).where(
                    ToolInvocation.workflow_run_id == UUID(state["run_id"]),
                    ToolInvocation.project_id == UUID(state["project_id"]),
                    ToolInvocation.node_key == node_key,
                    ToolInvocation.iteration == iteration,
                    ToolInvocation.status == ToolInvocationStatus.SUCCEEDED,
                )
            )
            if invocation is None:
                raise WorkflowIntegrityError("required tool result is missing")
            return dict(invocation.output_manifest)

    @staticmethod
    def _inspect_project_inputs(state: RevisionWorkflowState, _iteration: int) -> dict[str, Any]:
        return {
            "document_version_count": len(state["document_version_ids"]),
            "evidence_chunk_count": len(state["evidence_chunk_ids"]),
            "accepted": True,
        }

    def _inspect_parse_results(
        self, state: RevisionWorkflowState, _iteration: int
    ) -> dict[str, Any]:
        version_ids = [UUID(item) for item in state["document_version_ids"]]
        with self.database.session() as session:
            parsed_ids = set(
                session.scalars(
                    select(DocumentParse.document_version_id).where(
                        DocumentParse.project_id == UUID(state["project_id"]),
                        DocumentParse.document_version_id.in_(version_ids),
                    )
                )
            )
        missing = [str(item) for item in version_ids if item not in parsed_ids]
        return {
            "parsed_version_ids": [str(item) for item in version_ids if item in parsed_ids],
            "missing_parse_version_ids": missing,
            "requires_parse_jobs": bool(missing),
        }

    @staticmethod
    def _build_revision_plan(_state: RevisionWorkflowState, _iteration: int) -> dict[str, Any]:
        return {
            "steps": [
                "inspect_sources",
                "extract_feedback_tasks",
                "retrieve_evidence",
                "prepare_candidates",
                "review_claims_and_citations",
                "apply_accepted_changes",
                "export_after_confirmation",
            ],
            "requires_human_review": True,
        }

    @staticmethod
    def _prepare_task_extraction(state: RevisionWorkflowState, _iteration: int) -> dict[str, Any]:
        return {
            "source_version_ids": state["document_version_ids"],
            "task_materialization_stage": 10,
            "prepared": True,
        }

    @staticmethod
    def _inspect_evidence_scope(state: RevisionWorkflowState, _iteration: int) -> dict[str, Any]:
        return {
            "evidence_chunk_ids": state["evidence_chunk_ids"],
            "evidence_count": len(state["evidence_chunk_ids"]),
            "empty_scope": not state["evidence_chunk_ids"],
        }

    @staticmethod
    def _prepare_revision_proposal(state: RevisionWorkflowState, iteration: int) -> dict[str, Any]:
        has_evidence = bool(state["evidence_chunk_ids"])
        needs_reflection = not has_evidence and iteration == 0 and state["max_reflections"] > 0
        return {
            "evidence_chunk_ids": state["evidence_chunk_ids"],
            "grounding": "grounded" if has_evidence else "unverified",
            "requires_reflection": needs_reflection,
            "reflection_action": (
                "mark_unverified_and_request_evidence" if needs_reflection else "none"
            ),
            "candidate_materialization_stage": 10,
        }

    @staticmethod
    def _prepare_change_application(
        state: RevisionWorkflowState, _iteration: int
    ) -> dict[str, Any]:
        return {
            "source_version_ids": state["document_version_ids"],
            "ready_for_diff_stage": True,
            "version_created": False,
        }

    @staticmethod
    def _prepare_export(state: RevisionWorkflowState, _iteration: int) -> dict[str, Any]:
        return {
            "source_version_ids": state["document_version_ids"],
            "ready_for_export_stage": True,
            "artifact_created": False,
        }
