import hashlib
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from kotonoha_api.db.database import Database
from kotonoha_api.db.models import (
    ApprovalRequest,
    ConversationMessage,
    ConversationThread,
    DocumentVersion,
    EvidenceChunk,
    ResearchProject,
    ToolInvocation,
    WorkflowMemory,
    WorkflowNodeRun,
    WorkflowRun,
)
from kotonoha_api.db.types import utc_now
from kotonoha_api.domain.enums import (
    ApprovalStatus,
    ApprovalType,
    MessageRole,
    NodeRunStatus,
    WorkflowMemoryKind,
    WorkflowStatus,
)
from kotonoha_api.domain.errors import (
    ResourceNotFoundError,
    WorkflowConflictError,
    WorkflowIntegrityError,
)
from kotonoha_api.workflows.contracts import GRAPH_NAME, GRAPH_VERSION, RevisionWorkflowState
from kotonoha_api.workflows.integrity import IntegritySigner, sha256_json

APPROVAL_SEQUENCE = {
    ApprovalType.CLOUD_SCOPE: 1,
    ApprovalType.PLAN: 2,
    ApprovalType.EVIDENCE: 3,
    ApprovalType.ACADEMIC_CLAIM: 4,
    ApprovalType.CITATION: 5,
    ApprovalType.STRUCTURAL_CHANGE: 6,
    ApprovalType.EXPORT: 7,
}


@dataclass(frozen=True, slots=True)
class WorkflowCreateSpec:
    goal: str
    document_version_ids: list[UUID]
    evidence_chunk_ids: list[UUID]
    provider: str
    model: str
    structural_change_expected: bool
    max_reflections: int
    parent_run_id: UUID | None = None


class WorkflowStore:
    def __init__(self, database: Database, signer: IntegritySigner) -> None:
        self.database = database
        self.signer = signer

    def create_run(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        spec: WorkflowCreateSpec,
    ) -> WorkflowRun:
        with self.database.session() as session:
            self._require_owned_project(session, owner_id, project_id)
            parent_run = None
            if spec.parent_run_id is not None:
                parent_run = self._require_owned_run(
                    session,
                    owner_id,
                    project_id,
                    spec.parent_run_id,
                )
            versions = self._require_versions(
                session,
                owner_id=owner_id,
                project_id=project_id,
                version_ids=spec.document_version_ids,
            )
            chunks = self._require_chunks(
                session,
                owner_id=owner_id,
                project_id=project_id,
                chunk_ids=spec.evidence_chunk_ids,
            )
            version_by_id = {item.id: item for item in versions}
            chunk_by_id = {item.id: item for item in chunks}
            thread: ConversationThread
            if parent_run is None:
                thread = ConversationThread(
                    project_id=project_id,
                    title=spec.goal[:300],
                )
                session.add(thread)
                session.flush()
            else:
                parent_thread = session.get(ConversationThread, parent_run.thread_id)
                if parent_thread is None:
                    raise WorkflowIntegrityError("parent workflow thread is missing")
                thread = parent_thread
            session.add(
                ConversationMessage(
                    project_id=project_id,
                    thread_id=thread.id,
                    role=(MessageRole.USER if parent_run is None else MessageRole.SYSTEM),
                    content=spec.goal,
                    content_sha256=hashlib.sha256(spec.goal.encode("utf-8")).hexdigest(),
                    message_metadata={
                        "kind": (
                            "workflow_goal" if parent_run is None else "revision_subgraph_goal"
                        ),
                        "parent_workflow_run_id": (
                            None if parent_run is None else str(parent_run.id)
                        ),
                    },
                )
            )
            run = WorkflowRun(
                project_id=project_id,
                thread_id=thread.id,
                parent_workflow_run_id=spec.parent_run_id,
                langgraph_thread_id=f"workflow:{uuid4()}",
                graph_name=GRAPH_NAME,
                graph_version=GRAPH_VERSION,
                goal=spec.goal,
                input_manifest={
                    "document_versions": [
                        {
                            "id": str(version_id),
                            "document_id": str(version_by_id[version_id].document_id),
                            "content_sha256": version_by_id[version_id].content_sha256,
                        }
                        for version_id in spec.document_version_ids
                    ],
                    "evidence_chunks": [
                        {
                            "id": str(chunk_id),
                            "document_version_id": str(chunk_by_id[chunk_id].document_version_id),
                            "content_sha256": chunk_by_id[chunk_id].content_sha256,
                        }
                        for chunk_id in spec.evidence_chunk_ids
                    ],
                    "cloud": {"provider": spec.provider, "model": spec.model},
                    "structural_change_expected": spec.structural_change_expected,
                },
                status=WorkflowStatus.RUNNING,
                current_node="intake",
                reflection_count=0,
                max_reflections=spec.max_reflections,
            )
            session.add(run)
            session.flush()
            return run

    def get_owned_run(self, *, owner_id: UUID, project_id: UUID, run_id: UUID) -> WorkflowRun:
        with self.database.session() as session:
            run = session.scalar(
                select(WorkflowRun)
                .join(ResearchProject, WorkflowRun.project_id == ResearchProject.id)
                .where(
                    WorkflowRun.id == run_id,
                    WorkflowRun.project_id == project_id,
                    ResearchProject.owner_id == owner_id,
                )
            )
            if run is None:
                raise ResourceNotFoundError("workflow run not found")
            return run

    def list_owned_runs(self, *, owner_id: UUID, project_id: UUID) -> list[WorkflowRun]:
        with self.database.session() as session:
            self._require_owned_project(session, owner_id, project_id)
            return list(
                session.scalars(
                    select(WorkflowRun)
                    .where(WorkflowRun.project_id == project_id)
                    .order_by(WorkflowRun.created_at, WorkflowRun.id)
                )
            )

    def list_approvals(
        self, *, owner_id: UUID, project_id: UUID, run_id: UUID
    ) -> list[ApprovalRequest]:
        self.get_owned_run(owner_id=owner_id, project_id=project_id, run_id=run_id)
        with self.database.session() as session:
            return list(
                session.scalars(
                    select(ApprovalRequest)
                    .where(
                        ApprovalRequest.project_id == project_id,
                        ApprovalRequest.workflow_run_id == run_id,
                    )
                    .order_by(ApprovalRequest.sequence)
                )
            )

    def list_nodes(
        self, *, owner_id: UUID, project_id: UUID, run_id: UUID
    ) -> list[WorkflowNodeRun]:
        self.get_owned_run(owner_id=owner_id, project_id=project_id, run_id=run_id)
        with self.database.session() as session:
            return list(
                session.scalars(
                    select(WorkflowNodeRun)
                    .where(
                        WorkflowNodeRun.project_id == project_id,
                        WorkflowNodeRun.workflow_run_id == run_id,
                    )
                    .order_by(WorkflowNodeRun.started_at, WorkflowNodeRun.id)
                )
            )

    def list_tools(self, *, owner_id: UUID, project_id: UUID, run_id: UUID) -> list[ToolInvocation]:
        self.get_owned_run(owner_id=owner_id, project_id=project_id, run_id=run_id)
        with self.database.session() as session:
            return list(
                session.scalars(
                    select(ToolInvocation)
                    .where(
                        ToolInvocation.project_id == project_id,
                        ToolInvocation.workflow_run_id == run_id,
                    )
                    .order_by(ToolInvocation.created_at, ToolInvocation.id)
                )
            )

    def list_memories(
        self, *, owner_id: UUID, project_id: UUID, run_id: UUID
    ) -> list[WorkflowMemory]:
        self.get_owned_run(owner_id=owner_id, project_id=project_id, run_id=run_id)
        with self.database.session() as session:
            return list(
                session.scalars(
                    select(WorkflowMemory)
                    .where(
                        WorkflowMemory.project_id == project_id,
                        WorkflowMemory.workflow_run_id == run_id,
                    )
                    .order_by(WorkflowMemory.created_at, WorkflowMemory.id)
                )
            )

    def initial_state(self, run: WorkflowRun) -> RevisionWorkflowState:
        return RevisionWorkflowState(
            run_id=str(run.id),
            project_id=str(run.project_id),
            thread_id=str(run.thread_id),
            document_version_ids=[item["id"] for item in run.input_manifest["document_versions"]],
            evidence_chunk_ids=[item["id"] for item in run.input_manifest["evidence_chunks"]],
            memory_ids=[],
            approval_ids=[],
            reflection_count=0,
            max_reflections=run.max_reflections,
            current_node="intake",
            rejected=False,
            needs_reflection=False,
        )

    def input_manifest(self, state: RevisionWorkflowState) -> dict[str, Any]:
        with self.database.session() as session:
            return dict(self._require_internal_run(session, state).input_manifest)

    def begin_node(
        self,
        state: RevisionWorkflowState,
        *,
        node_key: str,
        iteration: int = 0,
    ) -> WorkflowNodeRun:
        input_sha256 = sha256_json(state)
        with self.database.session() as session:
            run = self._require_internal_run(session, state)
            existing = session.scalar(
                select(WorkflowNodeRun).where(
                    WorkflowNodeRun.workflow_run_id == run.id,
                    WorkflowNodeRun.node_key == node_key,
                    WorkflowNodeRun.iteration == iteration,
                )
            )
            if existing is None:
                existing = WorkflowNodeRun(
                    project_id=run.project_id,
                    workflow_run_id=run.id,
                    node_key=node_key,
                    iteration=iteration,
                    status=NodeRunStatus.RUNNING,
                    idempotency_key=f"node:{node_key}:{iteration}",
                    input_sha256=input_sha256,
                    execution_count=1,
                )
                session.add(existing)
            else:
                if existing.input_sha256 != input_sha256:
                    raise WorkflowIntegrityError("node replay input changed")
                existing.execution_count += 1
                existing.status = NodeRunStatus.RUNNING
                existing.finished_at = None
            run.status = WorkflowStatus.RUNNING
            run.current_node = node_key
            run.current_approval_id = None
            session.flush()
            return existing

    def finish_node(
        self,
        state: RevisionWorkflowState,
        *,
        node_key: str,
        iteration: int = 0,
        output_summary: dict[str, Any] | None = None,
    ) -> None:
        with self.database.session() as session:
            run = self._require_internal_run(session, state)
            node = self._require_node(session, run.id, node_key, iteration)
            node.status = NodeRunStatus.SUCCEEDED
            node.output_summary = output_summary or {}
            node.finished_at = utc_now()

    def remember(
        self,
        state: RevisionWorkflowState,
        *,
        memory_key: str,
        kind: WorkflowMemoryKind,
        content: dict[str, Any],
    ) -> WorkflowMemory:
        content_sha256 = sha256_json(content)
        with self.database.session() as session:
            run = self._require_internal_run(session, state)
            existing = session.scalar(
                select(WorkflowMemory).where(
                    WorkflowMemory.workflow_run_id == run.id,
                    WorkflowMemory.memory_key == memory_key,
                )
            )
            if existing is not None:
                if existing.content_sha256 != content_sha256:
                    raise WorkflowIntegrityError("workflow memory changed during replay")
                return existing
            memory = WorkflowMemory(
                project_id=run.project_id,
                thread_id=run.thread_id,
                workflow_run_id=run.id,
                kind=kind,
                memory_key=memory_key,
                content=content,
                content_sha256=content_sha256,
            )
            session.add(memory)
            session.flush()
            return memory

    def ensure_approval(
        self,
        state: RevisionWorkflowState,
        *,
        node_key: str,
        approval_type: ApprovalType,
        subject_manifest: dict[str, Any],
    ) -> ApprovalRequest:
        payload = {
            "workflow_run_id": state["run_id"],
            "project_id": state["project_id"],
            "approval_type": approval_type.value,
            "sequence": APPROVAL_SEQUENCE[approval_type],
            "subject_manifest": subject_manifest,
        }
        payload_sha256 = sha256_json(payload)
        payload_hmac = self.signer.sign(payload)
        with self.database.session() as session:
            run = self._require_internal_run(session, state)
            existing = session.scalar(
                select(ApprovalRequest).where(
                    ApprovalRequest.workflow_run_id == run.id,
                    ApprovalRequest.approval_type == approval_type,
                )
            )
            if existing is None:
                existing = ApprovalRequest(
                    project_id=run.project_id,
                    workflow_run_id=run.id,
                    approval_type=approval_type,
                    sequence=APPROVAL_SEQUENCE[approval_type],
                    status=ApprovalStatus.PENDING,
                    subject_manifest=subject_manifest,
                    payload_sha256=payload_sha256,
                    payload_hmac=payload_hmac,
                )
                session.add(existing)
                session.flush()
            elif (
                existing.payload_sha256 != payload_sha256
                or existing.payload_hmac != payload_hmac
                or existing.subject_manifest != subject_manifest
            ):
                raise WorkflowIntegrityError("approval payload changed during replay")
            node = self._require_node(session, run.id, node_key, 0)
            node.status = NodeRunStatus.WAITING
            run.status = WorkflowStatus.WAITING_FOR_APPROVAL
            run.current_node = node_key
            run.current_approval_id = existing.id
            return existing

    def validate_resume(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        run_id: UUID,
        approval_id: UUID,
        payload_sha256: str,
    ) -> ApprovalRequest:
        with self.database.session() as session:
            run = self._require_owned_run(session, owner_id, project_id, run_id)
            if run.status != WorkflowStatus.WAITING_FOR_APPROVAL:
                raise WorkflowConflictError("workflow is not waiting for approval")
            if run.current_approval_id != approval_id:
                raise WorkflowConflictError("approval is not the workflow's current gate")
            approval = session.scalar(
                select(ApprovalRequest).where(
                    ApprovalRequest.id == approval_id,
                    ApprovalRequest.project_id == project_id,
                    ApprovalRequest.workflow_run_id == run_id,
                )
            )
            if approval is None:
                raise ResourceNotFoundError("approval request not found")
            if approval.status != ApprovalStatus.PENDING:
                raise WorkflowConflictError("approval request is already decided")
            if approval.payload_sha256 != payload_sha256:
                raise WorkflowIntegrityError("approval payload hash does not match")
            payload = self._approval_payload(approval)
            if not self.signer.verify(payload, approval.payload_hmac):
                raise WorkflowIntegrityError("approval signature does not match")
            return approval

    def resolve_approval(
        self,
        state: RevisionWorkflowState,
        *,
        node_key: str,
        approval_type: ApprovalType,
        resume_payload: object,
    ) -> ApprovalRequest:
        if not isinstance(resume_payload, dict):
            raise WorkflowIntegrityError("approval resume payload must be an object")
        required = {"approval_request_id", "payload_sha256", "decision", "decided_by"}
        if not required.issubset(resume_payload):
            raise WorkflowIntegrityError("approval resume payload is incomplete")
        with self.database.session() as session:
            run = self._require_internal_run(session, state)
            approval = session.scalar(
                select(ApprovalRequest).where(
                    ApprovalRequest.id == UUID(str(resume_payload["approval_request_id"])),
                    ApprovalRequest.project_id == run.project_id,
                    ApprovalRequest.workflow_run_id == run.id,
                    ApprovalRequest.approval_type == approval_type,
                )
            )
            if approval is None:
                raise WorkflowIntegrityError("approval resume target does not match the graph gate")
            if approval.status != ApprovalStatus.PENDING:
                raise WorkflowConflictError("approval request is already decided")
            if approval.payload_sha256 != str(resume_payload["payload_sha256"]):
                raise WorkflowIntegrityError("approval resume hash does not match")
            if not self.signer.verify(self._approval_payload(approval), approval.payload_hmac):
                raise WorkflowIntegrityError("approval signature does not match")
            decision = str(resume_payload["decision"])
            if decision not in {"approve", "reject"}:
                raise WorkflowConflictError("approval decision must be approve or reject")
            decided_by = UUID(str(resume_payload["decided_by"]))
            project = session.get(ResearchProject, run.project_id)
            if (
                project is None
                or project.owner_id != decided_by
                or session.get(ConversationThread, run.thread_id) is None
            ):
                raise WorkflowIntegrityError("workflow ownership records are missing")
            approval.status = (
                ApprovalStatus.APPROVED if decision == "approve" else ApprovalStatus.REJECTED
            )
            approval.decided_at = utc_now()
            approval.decided_by = decided_by
            comment_value = resume_payload.get("comment")
            approval.decision_comment = (
                None if comment_value is None else str(comment_value).strip()[:2000] or None
            )
            node = self._require_node(session, run.id, node_key, 0)
            node.status = NodeRunStatus.SUCCEEDED
            node.output_summary = {
                "approval_request_id": str(approval.id),
                "decision": decision,
            }
            node.finished_at = utc_now()
            session.add(
                ConversationMessage(
                    project_id=run.project_id,
                    thread_id=run.thread_id,
                    role=MessageRole.USER,
                    content=decision,
                    content_sha256=hashlib.sha256(decision.encode()).hexdigest(),
                    message_metadata={
                        "kind": "approval_decision",
                        "approval_request_id": str(approval.id),
                        "approval_type": approval_type.value,
                    },
                )
            )
            return approval

    def save_checkpoint_signature(
        self,
        *,
        run_id: UUID,
        state: dict[str, Any],
        current_node: str | None,
        current_approval_id: UUID | None,
    ) -> None:
        signature_payload = {"run_id": str(run_id), "state": state}
        with self.database.session() as session:
            run = session.get(WorkflowRun, run_id)
            if run is None:
                raise ResourceNotFoundError("workflow run not found")
            run.checkpoint_hmac = self.signer.sign(signature_payload)
            run.current_node = current_node
            run.current_approval_id = current_approval_id
            if current_approval_id is not None:
                run.status = WorkflowStatus.WAITING_FOR_APPROVAL

    def verify_checkpoint_signature(self, run: WorkflowRun, state: dict[str, Any]) -> None:
        if run.checkpoint_hmac is None:
            raise WorkflowIntegrityError("workflow checkpoint has no integrity signature")
        payload = {"run_id": str(run.id), "state": state}
        if not self.signer.verify(payload, run.checkpoint_hmac):
            raise WorkflowIntegrityError("workflow checkpoint integrity check failed")

    def set_reflection_count(self, state: RevisionWorkflowState, value: int) -> None:
        with self.database.session() as session:
            run = self._require_internal_run(session, state)
            run.reflection_count = value

    def finish_run(self, state: RevisionWorkflowState, *, rejected: bool) -> None:
        with self.database.session() as session:
            run = self._require_internal_run(session, state)
            run.status = WorkflowStatus.REJECTED if rejected else WorkflowStatus.SUCCEEDED
            run.current_node = "rejected" if rejected else "finished"
            run.current_approval_id = None
            run.finished_at = utc_now()

    def fail_run(self, *, run_id: UUID, error_code: str, error_message: str) -> None:
        with self.database.session() as session:
            run = session.get(WorkflowRun, run_id)
            if run is None:
                return
            run.status = WorkflowStatus.FAILED
            run.error_code = error_code[:120]
            run.error_message = error_message[:300]
            run.finished_at = utc_now()

    @staticmethod
    def _approval_payload(approval: ApprovalRequest) -> dict[str, Any]:
        return {
            "workflow_run_id": str(approval.workflow_run_id),
            "project_id": str(approval.project_id),
            "approval_type": approval.approval_type.value,
            "sequence": approval.sequence,
            "subject_manifest": approval.subject_manifest,
        }

    @staticmethod
    def _require_owned_project(
        session: Session, owner_id: UUID, project_id: UUID
    ) -> ResearchProject:
        project = session.scalar(
            select(ResearchProject).where(
                ResearchProject.id == project_id,
                ResearchProject.owner_id == owner_id,
            )
        )
        if project is None:
            raise ResourceNotFoundError("project not found")
        return project

    @staticmethod
    def _require_owned_run(
        session: Session, owner_id: UUID, project_id: UUID, run_id: UUID
    ) -> WorkflowRun:
        run = session.scalar(
            select(WorkflowRun)
            .join(ResearchProject, WorkflowRun.project_id == ResearchProject.id)
            .where(
                WorkflowRun.id == run_id,
                WorkflowRun.project_id == project_id,
                ResearchProject.owner_id == owner_id,
            )
        )
        if run is None:
            raise ResourceNotFoundError("workflow run not found")
        return run

    @staticmethod
    def _require_internal_run(session: Session, state: RevisionWorkflowState) -> WorkflowRun:
        run = session.scalar(
            select(WorkflowRun).where(
                WorkflowRun.id == UUID(state["run_id"]),
                WorkflowRun.project_id == UUID(state["project_id"]),
                WorkflowRun.thread_id == UUID(state["thread_id"]),
                WorkflowRun.graph_name == GRAPH_NAME,
                WorkflowRun.graph_version == GRAPH_VERSION,
            )
        )
        if run is None:
            raise WorkflowIntegrityError("graph state does not match a workflow run")
        return run

    @staticmethod
    def _require_node(
        session: Session, run_id: UUID, node_key: str, iteration: int
    ) -> WorkflowNodeRun:
        node = session.scalar(
            select(WorkflowNodeRun).where(
                WorkflowNodeRun.workflow_run_id == run_id,
                WorkflowNodeRun.node_key == node_key,
                WorkflowNodeRun.iteration == iteration,
            )
        )
        if node is None:
            raise WorkflowIntegrityError("workflow node trace is missing")
        return node

    @staticmethod
    def _require_versions(
        session: Session,
        *,
        owner_id: UUID,
        project_id: UUID,
        version_ids: list[UUID],
    ) -> list[DocumentVersion]:
        if not version_ids:
            return []
        rows = list(
            session.scalars(
                select(DocumentVersion)
                .join(ResearchProject, DocumentVersion.project_id == ResearchProject.id)
                .where(
                    DocumentVersion.id.in_(version_ids),
                    DocumentVersion.project_id == project_id,
                    ResearchProject.owner_id == owner_id,
                )
            )
        )
        if {item.id for item in rows} != set(version_ids):
            raise ResourceNotFoundError("document version not found")
        return rows

    @staticmethod
    def _require_chunks(
        session: Session,
        *,
        owner_id: UUID,
        project_id: UUID,
        chunk_ids: list[UUID],
    ) -> list[EvidenceChunk]:
        if not chunk_ids:
            return []
        rows = list(
            session.scalars(
                select(EvidenceChunk)
                .join(ResearchProject, EvidenceChunk.project_id == ResearchProject.id)
                .where(
                    EvidenceChunk.id.in_(chunk_ids),
                    EvidenceChunk.project_id == project_id,
                    ResearchProject.owner_id == owner_id,
                )
            )
        )
        if {item.id for item in rows} != set(chunk_ids):
            raise ResourceNotFoundError("evidence chunk not found")
        return rows
