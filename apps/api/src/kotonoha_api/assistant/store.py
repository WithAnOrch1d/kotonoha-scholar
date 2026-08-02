import hashlib
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from kotonoha_api.assistant.capabilities import CapabilityRegistry
from kotonoha_api.assistant.contracts import (
    ASSISTANT_GRAPH_NAME,
    ASSISTANT_GRAPH_VERSION,
    AssistantState,
    PlanDraft,
    TaskDraft,
)
from kotonoha_api.assistant.verifier import DeterministicTaskVerifier
from kotonoha_api.db.database import Database
from kotonoha_api.db.models import (
    AgentPlan,
    AgentTask,
    ApprovalRequest,
    ConversationMessage,
    ConversationThread,
    DocumentVersion,
    EvidenceChunk,
    ModelTask,
    PlanRevision,
    ResearchProject,
    TaskDependency,
    TaskResult,
    ToolInvocation,
    WorkflowNodeRun,
    WorkflowRun,
)
from kotonoha_api.db.types import utc_now
from kotonoha_api.domain.enums import (
    AgentIntent,
    AgentPlanStatus,
    AgentTaskStatus,
    ApprovalStatus,
    ApprovalType,
    MessageRole,
    NodeRunStatus,
    PlanAuthor,
    PlanRevisionStatus,
    TaskResultStatus,
    ToolInvocationStatus,
    VerificationStatus,
    WorkflowStatus,
)
from kotonoha_api.domain.errors import (
    ResourceNotFoundError,
    ToolPermissionError,
    WorkflowConflictError,
    WorkflowIntegrityError,
)
from kotonoha_api.workflows.integrity import IntegritySigner, sha256_json


@dataclass(frozen=True, slots=True)
class AssistantTurnSpec:
    content: str
    document_version_ids: list[UUID]
    evidence_chunk_ids: list[UUID]
    use_cloud_model: bool
    provider: str
    model: str
    max_output_tokens: int | None = None
    max_total_tokens: int | None = None
    max_cost_microusd: int | None = None


@dataclass(frozen=True, slots=True)
class EditedTaskSpec:
    task_key: str
    title: str
    description: str
    capability: str
    depends_on: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PlanResolution:
    plan_revision_id: UUID
    task_ids: list[UUID]
    rejected: bool


class AssistantStore:
    def __init__(
        self,
        database: Database,
        signer: IntegritySigner,
        capabilities: CapabilityRegistry,
    ) -> None:
        self.database = database
        self.signer = signer
        self.capabilities = capabilities
        self.verifier = DeterministicTaskVerifier()

    def create_thread(self, *, owner_id: UUID, project_id: UUID, title: str) -> ConversationThread:
        with self.database.session() as session:
            self._require_owned_project(session, owner_id, project_id)
            thread = ConversationThread(project_id=project_id, title=title.strip()[:300])
            session.add(thread)
            session.flush()
            return thread

    def list_threads(self, *, owner_id: UUID, project_id: UUID) -> list[ConversationThread]:
        with self.database.session() as session:
            self._require_owned_project(session, owner_id, project_id)
            return list(
                session.scalars(
                    select(ConversationThread)
                    .where(ConversationThread.project_id == project_id)
                    .order_by(ConversationThread.updated_at.desc(), ConversationThread.id)
                )
            )

    def get_owned_thread(
        self, *, owner_id: UUID, project_id: UUID, thread_id: UUID
    ) -> ConversationThread:
        with self.database.session() as session:
            return self._require_owned_thread(session, owner_id, project_id, thread_id)

    def start_turn(
        self,
        *,
        owner_id: UUID,
        project_id: UUID,
        thread_id: UUID,
        spec: AssistantTurnSpec,
    ) -> WorkflowRun:
        with self.database.session() as session:
            thread = self._require_owned_thread(session, owner_id, project_id, thread_id)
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
            self._cancel_incomplete_runs(session, project_id=project_id, thread_id=thread_id)
            message = ConversationMessage(
                project_id=project_id,
                thread_id=thread_id,
                role=MessageRole.USER,
                content=spec.content,
                content_sha256=hashlib.sha256(spec.content.encode("utf-8")).hexdigest(),
                message_metadata={"kind": "assistant_turn"},
            )
            session.add(message)
            session.flush()
            version_by_id = {item.id: item for item in versions}
            chunk_by_id = {item.id: item for item in chunks}
            run = WorkflowRun(
                project_id=project_id,
                thread_id=thread_id,
                langgraph_thread_id=f"assistant:{uuid4()}",
                graph_name=ASSISTANT_GRAPH_NAME,
                graph_version=ASSISTANT_GRAPH_VERSION,
                goal=spec.content,
                input_manifest={
                    "source_message_id": str(message.id),
                    "document_versions": [
                        {
                            "id": str(item_id),
                            "document_id": str(version_by_id[item_id].document_id),
                            "content_sha256": version_by_id[item_id].content_sha256,
                        }
                        for item_id in spec.document_version_ids
                    ],
                    "evidence_chunks": [
                        {
                            "id": str(item_id),
                            "document_version_id": str(chunk_by_id[item_id].document_version_id),
                            "content_sha256": chunk_by_id[item_id].content_sha256,
                        }
                        for item_id in spec.evidence_chunk_ids
                    ],
                    "cloud": {
                        "requested": spec.use_cloud_model,
                        "provider": spec.provider,
                        "model": spec.model,
                        "max_output_tokens": spec.max_output_tokens,
                        "max_total_tokens": spec.max_total_tokens,
                        "max_cost_microusd": spec.max_cost_microusd,
                    },
                },
                status=WorkflowStatus.RUNNING,
                current_node="load_context",
                reflection_count=0,
                max_reflections=0,
            )
            session.add(run)
            thread.updated_at = utc_now()
            session.flush()
            return run

    def initial_state(self, run: WorkflowRun) -> AssistantState:
        return AssistantState(
            run_id=str(run.id),
            project_id=str(run.project_id),
            thread_id=str(run.thread_id),
            source_message_id=str(run.input_manifest["source_message_id"]),
            route="",
            intent="",
            plan_id=None,
            plan_revision_id=None,
            task_ids=[],
            current_task_index=0,
            approval_ids=[],
            response_message_id=None,
            rejected=False,
        )

    def source_context(self, state: AssistantState) -> tuple[str, bool, bool, AgentIntent | None]:
        with self.database.session() as session:
            run = self._require_internal_run(session, state)
            message = self._require_source_message(session, run, state)
            manifest = run.input_manifest
            has_materials = bool(
                manifest.get("document_versions") or manifest.get("evidence_chunks")
            )
            previous_intent = session.scalar(
                select(AgentPlan.intent)
                .join(WorkflowRun, AgentPlan.workflow_run_id == WorkflowRun.id)
                .where(
                    AgentPlan.thread_id == run.thread_id,
                    AgentPlan.workflow_run_id != run.id,
                    WorkflowRun.status.in_([WorkflowStatus.SUCCEEDED, WorkflowStatus.CANCELLED]),
                )
                .order_by(AgentPlan.updated_at.desc())
                .limit(1)
            )
            cloud = manifest.get("cloud", {})
            cloud_requested = isinstance(cloud, dict) and cloud.get("requested") is True
            return message.content, has_materials, cloud_requested, previous_intent

    def material_ids(self, state: AssistantState) -> tuple[list[str], list[str]]:
        with self.database.session() as session:
            run = self._require_internal_run(session, state)
            return (
                [str(item["id"]) for item in run.input_manifest["document_versions"]],
                [str(item["id"]) for item in run.input_manifest["evidence_chunks"]],
            )

    def create_plan(
        self,
        state: AssistantState,
        *,
        draft: PlanDraft,
        approval_required: bool,
    ) -> tuple[AgentPlan, PlanRevision, list[AgentTask]]:
        self._validate_draft_tasks(draft.tasks)
        plan_payload = self._plan_payload(draft.goal, draft.rationale, draft.tasks)
        with self.database.session() as session:
            run = self._require_internal_run(session, state)
            existing = session.scalar(select(AgentPlan).where(AgentPlan.workflow_run_id == run.id))
            if existing is not None:
                revision = self._active_revision(session, existing)
                tasks = self._tasks_for_revision(session, revision.id)
                if revision.plan_sha256 != sha256_json(plan_payload):
                    raise WorkflowIntegrityError("assistant plan changed during replay")
                return existing, revision, tasks
            plan = AgentPlan(
                project_id=run.project_id,
                thread_id=run.thread_id,
                workflow_run_id=run.id,
                intent=draft.intent,
                status=(
                    AgentPlanStatus.WAITING_FOR_APPROVAL
                    if approval_required
                    else AgentPlanStatus.ACTIVE
                ),
                active_revision_number=1,
            )
            session.add(plan)
            session.flush()
            revision = PlanRevision(
                project_id=run.project_id,
                plan_id=plan.id,
                source_message_id=UUID(state["source_message_id"]),
                revision_number=1,
                author=PlanAuthor.AGENT,
                status=(
                    PlanRevisionStatus.PENDING_APPROVAL
                    if approval_required
                    else PlanRevisionStatus.APPROVED
                ),
                goal=draft.goal,
                rationale=draft.rationale,
                plan_sha256=sha256_json(plan_payload),
            )
            session.add(revision)
            session.flush()
            tasks = self._persist_tasks(session, run.project_id, revision.id, draft.tasks)
            return plan, revision, tasks

    def ensure_plan_approval(self, state: AssistantState, *, node_key: str) -> ApprovalRequest:
        with self.database.session() as session:
            run = self._require_internal_run(session, state)
            if state["plan_id"] is None or state["plan_revision_id"] is None:
                raise WorkflowIntegrityError("assistant plan state is incomplete")
            revision = session.get(PlanRevision, UUID(state["plan_revision_id"]))
            tasks = self._tasks_for_revision(session, UUID(state["plan_revision_id"]))
            if revision is None or revision.project_id != run.project_id:
                raise WorkflowIntegrityError("assistant plan revision is missing")
            dependency_rows = list(
                session.scalars(
                    select(TaskDependency).where(TaskDependency.plan_revision_id == revision.id)
                )
            )
            task_key_by_id = {item.id: item.task_key for item in tasks}
            dependencies_by_task: dict[UUID, list[str]] = {}
            for row in dependency_rows:
                dependencies_by_task.setdefault(row.task_id, []).append(
                    task_key_by_id[row.depends_on_task_id]
                )
            subject = {
                "plan_id": state["plan_id"],
                "plan_revision_id": state["plan_revision_id"],
                "revision_number": revision.revision_number,
                "goal": revision.goal,
                "rationale": revision.rationale,
                "tasks": [
                    self._task_subject(item, dependencies_by_task.get(item.id, []))
                    for item in tasks
                ],
                "allowed_decisions": ["approve", "edit", "reject"],
            }
            payload = {
                "workflow_run_id": state["run_id"],
                "project_id": state["project_id"],
                "approval_type": ApprovalType.PLAN.value,
                "sequence": 1,
                "subject_manifest": subject,
            }
            payload_sha256 = sha256_json(payload)
            payload_hmac = self.signer.sign(payload)
            approval = session.scalar(
                select(ApprovalRequest).where(
                    ApprovalRequest.workflow_run_id == run.id,
                    ApprovalRequest.approval_type == ApprovalType.PLAN,
                )
            )
            if approval is None:
                approval = ApprovalRequest(
                    project_id=run.project_id,
                    workflow_run_id=run.id,
                    approval_type=ApprovalType.PLAN,
                    sequence=1,
                    status=ApprovalStatus.PENDING,
                    subject_manifest=subject,
                    payload_sha256=payload_sha256,
                    payload_hmac=payload_hmac,
                )
                session.add(approval)
                session.flush()
            elif (
                approval.payload_sha256 != payload_sha256
                or approval.payload_hmac != payload_hmac
                or approval.subject_manifest != subject
            ):
                raise WorkflowIntegrityError("assistant plan approval changed during replay")
            node = self._require_node(session, run.id, node_key, 0)
            node.status = NodeRunStatus.WAITING
            run.status = WorkflowStatus.WAITING_FOR_APPROVAL
            run.current_node = node_key
            run.current_approval_id = approval.id
            return approval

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
            if run.graph_name != ASSISTANT_GRAPH_NAME:
                raise ResourceNotFoundError("assistant run not found")
            if run.status != WorkflowStatus.WAITING_FOR_APPROVAL:
                raise WorkflowConflictError("assistant run is not waiting for approval")
            if run.current_approval_id != approval_id:
                raise WorkflowConflictError("approval is not the assistant run's current gate")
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
            if not self.signer.verify(self._approval_payload(approval), approval.payload_hmac):
                raise WorkflowIntegrityError("approval signature does not match")
            return approval

    def current_task_approval_required(self, state: AssistantState) -> bool:
        if state["current_task_index"] >= len(state["task_ids"]):
            return False
        with self.database.session() as session:
            run = self._require_internal_run(session, state)
            task = session.get(AgentTask, UUID(state["task_ids"][state["current_task_index"]]))
            if task is None or task.project_id != run.project_id:
                raise WorkflowIntegrityError("assistant current task is missing")
            return bool(task.required_approvals)

    def ensure_task_approval(self, state: AssistantState, *, node_key: str) -> ApprovalRequest:
        iteration = state["current_task_index"]
        with self.database.session() as session:
            run = self._require_internal_run(session, state)
            task = session.get(AgentTask, UUID(state["task_ids"][iteration]))
            if task is None or task.project_id != run.project_id:
                raise WorkflowIntegrityError("assistant current task is missing")
            if len(task.required_approvals) != 1:
                raise WorkflowIntegrityError(
                    "stage 7C supports exactly one task approval per capability"
                )
            approval_type = ApprovalType(task.required_approvals[0])
            subject = self._task_approval_subject(session, run, task, approval_type)
            payload = {
                "workflow_run_id": state["run_id"],
                "project_id": state["project_id"],
                "approval_type": approval_type.value,
                "sequence": 2,
                "subject_manifest": subject,
            }
            payload_sha256 = sha256_json(payload)
            payload_hmac = self.signer.sign(payload)
            approval = session.scalar(
                select(ApprovalRequest).where(
                    ApprovalRequest.workflow_run_id == run.id,
                    ApprovalRequest.approval_type == approval_type,
                )
            )
            if approval is None:
                approval = ApprovalRequest(
                    project_id=run.project_id,
                    workflow_run_id=run.id,
                    approval_type=approval_type,
                    sequence=2,
                    status=ApprovalStatus.PENDING,
                    subject_manifest=subject,
                    payload_sha256=payload_sha256,
                    payload_hmac=payload_hmac,
                )
                session.add(approval)
                session.flush()
            elif (
                approval.payload_sha256 != payload_sha256
                or approval.payload_hmac != payload_hmac
                or approval.subject_manifest != subject
            ):
                raise WorkflowIntegrityError("assistant task approval changed during replay")
            node = self._require_node(session, run.id, node_key, iteration)
            node.status = NodeRunStatus.WAITING
            task.status = AgentTaskStatus.WAITING
            run.status = WorkflowStatus.WAITING_FOR_APPROVAL
            run.current_node = node_key
            run.current_approval_id = approval.id
            return approval

    def resolve_task_approval(
        self,
        state: AssistantState,
        *,
        node_key: str,
        resume_payload: object,
    ) -> ApprovalRequest:
        if not isinstance(resume_payload, dict):
            raise WorkflowIntegrityError("assistant task approval payload must be an object")
        required = {
            "approval_request_id",
            "payload_sha256",
            "decision",
            "decided_by",
        }
        if not required.issubset(resume_payload):
            raise WorkflowIntegrityError("assistant task approval payload is incomplete")
        decision = str(resume_payload["decision"])
        if decision not in {"approve", "reject"}:
            raise WorkflowConflictError("task approval decision must be approve or reject")
        iteration = state["current_task_index"]
        with self.database.session() as session:
            run = self._require_internal_run(session, state)
            task = session.get(AgentTask, UUID(state["task_ids"][iteration]))
            approval = session.scalar(
                select(ApprovalRequest).where(
                    ApprovalRequest.id == UUID(str(resume_payload["approval_request_id"])),
                    ApprovalRequest.project_id == run.project_id,
                    ApprovalRequest.workflow_run_id == run.id,
                )
            )
            if task is None or approval is None or approval.status != ApprovalStatus.PENDING:
                raise WorkflowConflictError("assistant task approval is not pending")
            if approval.approval_type.value not in task.required_approvals:
                raise WorkflowIntegrityError("assistant task approval type does not match")
            if approval.payload_sha256 != str(resume_payload["payload_sha256"]):
                raise WorkflowIntegrityError("assistant task approval hash does not match")
            if not self.signer.verify(self._approval_payload(approval), approval.payload_hmac):
                raise WorkflowIntegrityError("assistant task approval signature does not match")
            current_subject = self._task_approval_subject(
                session,
                run,
                task,
                ApprovalType(approval.approval_type),
            )
            if current_subject != approval.subject_manifest:
                raise WorkflowIntegrityError("assistant task approval subject changed")
            owner_id = UUID(str(resume_payload["decided_by"]))
            project = session.get(ResearchProject, run.project_id)
            if project is None or project.owner_id != owner_id:
                raise WorkflowIntegrityError("assistant task approval owner does not match")
            approval.status = (
                ApprovalStatus.APPROVED if decision == "approve" else ApprovalStatus.REJECTED
            )
            approval.decided_at = utc_now()
            approval.decided_by = owner_id
            comment_value = resume_payload.get("comment")
            approval.decision_comment = (
                None if comment_value is None else str(comment_value).strip()[:2000] or None
            )
            task.status = (
                AgentTaskStatus.PENDING if decision == "approve" else AgentTaskStatus.CANCELLED
            )
            node = self._require_node(session, run.id, node_key, iteration)
            node.status = NodeRunStatus.SUCCEEDED
            node.output_summary = {
                "approval_request_id": str(approval.id),
                "task_id": str(task.id),
                "decision": decision,
            }
            node.finished_at = utc_now()
            run.status = WorkflowStatus.RUNNING
            run.current_approval_id = None
            return approval

    def resolve_plan_approval(
        self,
        state: AssistantState,
        *,
        node_key: str,
        resume_payload: object,
    ) -> PlanResolution:
        if not isinstance(resume_payload, dict):
            raise WorkflowIntegrityError("assistant approval payload must be an object")
        required = {
            "approval_request_id",
            "payload_sha256",
            "decision",
            "decided_by",
        }
        if not required.issubset(resume_payload):
            raise WorkflowIntegrityError("assistant approval payload is incomplete")
        decision = str(resume_payload["decision"])
        if decision not in {"approve", "edit", "reject"}:
            raise WorkflowConflictError("plan decision must be approve, edit, or reject")
        with self.database.session() as session:
            run = self._require_internal_run(session, state)
            approval = session.scalar(
                select(ApprovalRequest).where(
                    ApprovalRequest.id == UUID(str(resume_payload["approval_request_id"])),
                    ApprovalRequest.project_id == run.project_id,
                    ApprovalRequest.workflow_run_id == run.id,
                    ApprovalRequest.approval_type == ApprovalType.PLAN,
                )
            )
            if approval is None or approval.status != ApprovalStatus.PENDING:
                raise WorkflowConflictError("assistant plan approval is not pending")
            if approval.payload_sha256 != str(resume_payload["payload_sha256"]):
                raise WorkflowIntegrityError("assistant approval hash does not match")
            if not self.signer.verify(self._approval_payload(approval), approval.payload_hmac):
                raise WorkflowIntegrityError("assistant approval signature does not match")
            owner_id = UUID(str(resume_payload["decided_by"]))
            project = session.get(ResearchProject, run.project_id)
            if project is None or project.owner_id != owner_id:
                raise WorkflowIntegrityError("assistant approval owner does not match")
            plan = session.get(AgentPlan, UUID(str(state["plan_id"])))
            revision = session.get(PlanRevision, UUID(str(state["plan_revision_id"])))
            if plan is None or revision is None or plan.project_id != run.project_id:
                raise WorkflowIntegrityError("assistant plan state is missing")
            approval.status = (
                ApprovalStatus.REJECTED if decision == "reject" else ApprovalStatus.APPROVED
            )
            approval.decided_at = utc_now()
            approval.decided_by = owner_id
            comment_value = resume_payload.get("comment")
            approval.decision_comment = (
                None if comment_value is None else str(comment_value).strip()[:2000] or None
            )
            if decision == "reject":
                plan.status = AgentPlanStatus.REJECTED
                plan.finished_at = utc_now()
                revision.status = PlanRevisionStatus.REJECTED
                task_ids = [item.id for item in self._tasks_for_revision(session, revision.id)]
                for task in self._tasks_for_revision(session, revision.id):
                    task.status = AgentTaskStatus.CANCELLED
                rejected = True
            elif decision == "edit":
                edited = tuple(
                    replace(draft, input_manifest=self._material_scope(run))
                    for draft in self._edited_drafts(resume_payload.get("edited_tasks"))
                )
                revision.status = PlanRevisionStatus.SUPERSEDED
                next_number = revision.revision_number + 1
                plan.active_revision_number = next_number
                plan.status = AgentPlanStatus.ACTIVE
                new_payload = self._plan_payload(revision.goal, "user_edited_plan", edited)
                revision = PlanRevision(
                    project_id=run.project_id,
                    plan_id=plan.id,
                    source_message_id=UUID(state["source_message_id"]),
                    revision_number=next_number,
                    author=PlanAuthor.USER,
                    status=PlanRevisionStatus.APPROVED,
                    goal=revision.goal,
                    rationale="user_edited_plan",
                    plan_sha256=sha256_json(new_payload),
                )
                session.add(revision)
                session.flush()
                task_ids = [
                    item.id
                    for item in self._persist_tasks(session, run.project_id, revision.id, edited)
                ]
                rejected = False
            else:
                plan.status = AgentPlanStatus.ACTIVE
                revision.status = PlanRevisionStatus.APPROVED
                task_ids = [item.id for item in self._tasks_for_revision(session, revision.id)]
                rejected = False
            node = self._require_node(session, run.id, node_key, 0)
            node.status = NodeRunStatus.SUCCEEDED
            node.output_summary = {
                "approval_request_id": str(approval.id),
                "decision": decision,
                "plan_revision_id": str(revision.id),
            }
            node.finished_at = utc_now()
            session.add(
                ConversationMessage(
                    project_id=run.project_id,
                    thread_id=run.thread_id,
                    role=MessageRole.USER,
                    content=decision,
                    content_sha256=hashlib.sha256(decision.encode("utf-8")).hexdigest(),
                    message_metadata={
                        "kind": "assistant_plan_decision",
                        "approval_request_id": str(approval.id),
                        "decision": decision,
                    },
                )
            )
            run.status = WorkflowStatus.RUNNING
            run.current_approval_id = None
            return PlanResolution(revision.id, task_ids, rejected)

    def validate_edited_tasks(self, raw_tasks: object) -> None:
        self._edited_drafts(raw_tasks)

    def execute_task(self, state: AssistantState) -> TaskResult:
        index = state["current_task_index"]
        if index >= len(state["task_ids"]):
            raise WorkflowIntegrityError("assistant task cursor is out of range")
        task_id = UUID(state["task_ids"][index])
        with self.database.session() as session:
            run = self._require_internal_run(session, state)
            message = self._require_source_message(session, run, state)
            task = session.get(AgentTask, task_id)
            if task is None or task.project_id != run.project_id:
                raise WorkflowIntegrityError("assistant task is missing")
            self._require_dependencies_succeeded(session, task)
            spec = self.capabilities.validate_task(task)
            input_payload = {
                "task_id": str(task.id),
                "capability": task.capability,
                "input_manifest": task.input_manifest,
                "source_message_sha256": message.content_sha256,
            }
            input_sha256 = sha256_json(input_payload)
            invocation = session.scalar(
                select(ToolInvocation).where(
                    ToolInvocation.workflow_run_id == run.id,
                    ToolInvocation.idempotency_key == task.idempotency_key,
                )
            )
            existing_result = session.scalar(
                select(TaskResult).where(TaskResult.task_id == task.id, TaskResult.attempt == 1)
            )
            if invocation is not None:
                if invocation.input_sha256 != input_sha256 or existing_result is None:
                    raise WorkflowIntegrityError("assistant task replay payload changed")
                return existing_result
            invocation = ToolInvocation(
                project_id=run.project_id,
                workflow_run_id=run.id,
                node_key="execute_task",
                iteration=index,
                tool_name=task.capability,
                permission=spec.permission,
                idempotency_key=task.idempotency_key,
                status=ToolInvocationStatus.RUNNING,
                input_manifest=input_payload,
                input_sha256=input_sha256,
                output_manifest={},
                attempt_count=1,
            )
            session.add(invocation)
            task.status = AgentTaskStatus.RUNNING
            task.started_at = utc_now()
            session.flush()
        try:
            output = self.capabilities.execute(run=run, message=message, task=task)
            verification = self.verifier.verify(
                output=output,
                expected_output_schema=task.expected_output_schema,
            )
            succeeded = verification.status == VerificationStatus.PASSED
        except Exception as error:
            self._fail_task(run.id, task_id, type(error).__name__, str(error))
            raise
        with self.database.session() as session:
            run = self._require_internal_run(session, state)
            task = session.get(AgentTask, task_id)
            invocation = session.scalar(
                select(ToolInvocation).where(
                    ToolInvocation.workflow_run_id == run.id,
                    ToolInvocation.idempotency_key == f"assistant-task:{task_id}",
                )
            )
            if task is None or invocation is None:
                raise WorkflowIntegrityError("assistant task audit record is missing")
            result = TaskResult(
                project_id=run.project_id,
                task_id=task.id,
                attempt=1,
                status=TaskResultStatus.SUCCEEDED if succeeded else TaskResultStatus.FAILED,
                verification_status=verification.status,
                output_manifest=output,
                output_sha256=sha256_json(output),
                verification=verification.details,
                error_code=None if succeeded else "output_contract_failed",
                error_message=None if succeeded else "task output did not satisfy its contract",
            )
            session.add(result)
            task.status = AgentTaskStatus.SUCCEEDED if succeeded else AgentTaskStatus.FAILED
            task.finished_at = utc_now()
            invocation.status = (
                ToolInvocationStatus.SUCCEEDED if succeeded else ToolInvocationStatus.FAILED
            )
            invocation.output_manifest = output
            invocation.finished_at = utc_now()
            session.flush()
            if not succeeded:
                raise WorkflowIntegrityError("assistant task output verification failed")
            return result

    def create_response(
        self, state: AssistantState, *, clarify: bool = False
    ) -> ConversationMessage:
        with self.database.session() as session:
            run = self._require_internal_run(session, state)
            existing = session.scalar(
                select(ConversationMessage).where(
                    ConversationMessage.project_id == run.project_id,
                    ConversationMessage.thread_id == run.thread_id,
                    ConversationMessage.message_metadata["workflow_run_id"].as_string()
                    == str(run.id),
                    ConversationMessage.role == MessageRole.ASSISTANT,
                )
            )
            if existing is not None:
                return existing
            if clarify:
                content = "请明确要处理的材料或研究目标, 并在本次任务中选择可见的文档范围。"
                result_ids: list[str] = []
            else:
                tasks = self._tasks_for_revision(session, UUID(str(state["plan_revision_id"])))
                results = list(
                    session.scalars(
                        select(TaskResult)
                        .where(TaskResult.task_id.in_([item.id for item in tasks]))
                        .order_by(TaskResult.created_at, TaskResult.id)
                    )
                )
                result_ids = [str(item.id) for item in results]
                model_answers = [
                    str(item.output_manifest["answer"])
                    for item in results
                    if "answer" in item.output_manifest
                ]
                local_responses = [
                    str(item.output_manifest["response"])
                    for item in results
                    if "response" in item.output_manifest
                ]
                prepared = [
                    str(item.output_manifest["workflow"])
                    for item in results
                    if item.output_manifest.get("prepared") is True
                ]
                if model_answers:
                    content = "\n\n".join(model_answers)
                elif local_responses:
                    content = "\n\n".join(local_responses)
                elif prepared:
                    content = "已按当前请求准备后续专项流程: " + "、".join(prepared) + "。"
                else:
                    content = "当前计划已执行完成。"
            message = ConversationMessage(
                project_id=run.project_id,
                thread_id=run.thread_id,
                role=MessageRole.ASSISTANT,
                content=content,
                content_sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
                message_metadata={
                    "kind": "assistant_response",
                    "workflow_run_id": str(run.id),
                    "task_result_ids": result_ids,
                },
            )
            session.add(message)
            session.flush()
            return message

    def begin_node(
        self, state: AssistantState, *, node_key: str, iteration: int = 0
    ) -> WorkflowNodeRun:
        input_sha256 = sha256_json(state)
        with self.database.session() as session:
            run = self._require_internal_run(session, state)
            node = session.scalar(
                select(WorkflowNodeRun).where(
                    WorkflowNodeRun.workflow_run_id == run.id,
                    WorkflowNodeRun.node_key == node_key,
                    WorkflowNodeRun.iteration == iteration,
                )
            )
            if node is None:
                node = WorkflowNodeRun(
                    project_id=run.project_id,
                    workflow_run_id=run.id,
                    node_key=node_key,
                    iteration=iteration,
                    status=NodeRunStatus.RUNNING,
                    idempotency_key=f"node:{node_key}:{iteration}",
                    input_sha256=input_sha256,
                    execution_count=1,
                )
                session.add(node)
            else:
                if node.input_sha256 != input_sha256:
                    raise WorkflowIntegrityError("assistant node replay input changed")
                node.execution_count += 1
                node.status = NodeRunStatus.RUNNING
                node.finished_at = None
            run.status = WorkflowStatus.RUNNING
            run.current_node = node_key
            run.current_approval_id = None
            session.flush()
            return node

    def finish_node(
        self,
        state: AssistantState,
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

    def finish_run(self, state: AssistantState, *, rejected: bool = False) -> None:
        with self.database.session() as session:
            run = self._require_internal_run(session, state)
            run.status = WorkflowStatus.REJECTED if rejected else WorkflowStatus.SUCCEEDED
            run.current_approval_id = None
            run.finished_at = utc_now()
            if state["plan_id"] is not None:
                plan = session.get(AgentPlan, UUID(state["plan_id"]))
                if plan is not None:
                    plan.status = (
                        AgentPlanStatus.REJECTED if rejected else AgentPlanStatus.SUCCEEDED
                    )
                    plan.finished_at = utc_now()

    def fail_run(self, *, run_id: UUID, error_code: str, error_message: str) -> None:
        with self.database.session() as session:
            run = session.get(WorkflowRun, run_id)
            if run is None:
                return
            run.status = WorkflowStatus.FAILED
            run.error_code = error_code[:120]
            run.error_message = error_message[:300]
            run.finished_at = utc_now()

    def get_owned_run(self, *, owner_id: UUID, project_id: UUID, run_id: UUID) -> WorkflowRun:
        with self.database.session() as session:
            run = self._require_owned_run(session, owner_id, project_id, run_id)
            if run.graph_name != ASSISTANT_GRAPH_NAME:
                raise ResourceNotFoundError("assistant run not found")
            return run

    def list_messages(
        self, *, owner_id: UUID, project_id: UUID, thread_id: UUID
    ) -> list[ConversationMessage]:
        self.get_owned_thread(owner_id=owner_id, project_id=project_id, thread_id=thread_id)
        with self.database.session() as session:
            return list(
                session.scalars(
                    select(ConversationMessage)
                    .where(
                        ConversationMessage.project_id == project_id,
                        ConversationMessage.thread_id == thread_id,
                    )
                    .order_by(ConversationMessage.created_at, ConversationMessage.id)
                )
            )

    def list_runs(self, *, owner_id: UUID, project_id: UUID, thread_id: UUID) -> list[WorkflowRun]:
        self.get_owned_thread(owner_id=owner_id, project_id=project_id, thread_id=thread_id)
        with self.database.session() as session:
            return list(
                session.scalars(
                    select(WorkflowRun)
                    .where(
                        WorkflowRun.project_id == project_id,
                        WorkflowRun.thread_id == thread_id,
                        WorkflowRun.graph_name == ASSISTANT_GRAPH_NAME,
                    )
                    .order_by(WorkflowRun.created_at, WorkflowRun.id)
                )
            )

    def plan_for_run(self, run_id: UUID) -> AgentPlan | None:
        with self.database.session() as session:
            return session.scalar(select(AgentPlan).where(AgentPlan.workflow_run_id == run_id))

    def list_revisions(self, plan_id: UUID) -> list[PlanRevision]:
        with self.database.session() as session:
            return list(
                session.scalars(
                    select(PlanRevision)
                    .where(PlanRevision.plan_id == plan_id)
                    .order_by(PlanRevision.revision_number)
                )
            )

    def list_tasks(self, revision_id: UUID) -> list[AgentTask]:
        with self.database.session() as session:
            return self._tasks_for_revision(session, revision_id)

    def list_dependencies(self, revision_id: UUID) -> list[TaskDependency]:
        with self.database.session() as session:
            return list(
                session.scalars(
                    select(TaskDependency)
                    .where(TaskDependency.plan_revision_id == revision_id)
                    .order_by(TaskDependency.task_id, TaskDependency.depends_on_task_id)
                )
            )

    def list_results(self, revision_id: UUID) -> list[TaskResult]:
        with self.database.session() as session:
            task_ids = [item.id for item in self._tasks_for_revision(session, revision_id)]
            if not task_ids:
                return []
            return list(
                session.scalars(
                    select(TaskResult)
                    .where(TaskResult.task_id.in_(task_ids))
                    .order_by(TaskResult.created_at, TaskResult.id)
                )
            )

    def list_approvals(self, run_id: UUID) -> list[ApprovalRequest]:
        with self.database.session() as session:
            return list(
                session.scalars(
                    select(ApprovalRequest)
                    .where(ApprovalRequest.workflow_run_id == run_id)
                    .order_by(ApprovalRequest.sequence)
                )
            )

    def list_nodes(self, run_id: UUID) -> list[WorkflowNodeRun]:
        with self.database.session() as session:
            return list(
                session.scalars(
                    select(WorkflowNodeRun)
                    .where(WorkflowNodeRun.workflow_run_id == run_id)
                    .order_by(WorkflowNodeRun.started_at, WorkflowNodeRun.id)
                )
            )

    def list_tools(self, run_id: UUID) -> list[ToolInvocation]:
        with self.database.session() as session:
            return list(
                session.scalars(
                    select(ToolInvocation)
                    .where(ToolInvocation.workflow_run_id == run_id)
                    .order_by(ToolInvocation.created_at, ToolInvocation.id)
                )
            )

    def save_checkpoint_signature(
        self,
        *,
        run_id: UUID,
        state: dict[str, Any],
        current_node: str | None,
        current_approval_id: UUID | None,
    ) -> None:
        with self.database.session() as session:
            run = session.get(WorkflowRun, run_id)
            if run is None:
                raise WorkflowIntegrityError("assistant run disappeared")
            run.checkpoint_hmac = self.signer.sign(state)
            run.current_node = current_node
            run.current_approval_id = current_approval_id

    def verify_checkpoint_signature(self, run: WorkflowRun, state: dict[str, Any]) -> None:
        if run.checkpoint_hmac is None or not self.signer.verify(state, run.checkpoint_hmac):
            raise WorkflowIntegrityError("assistant checkpoint signature does not match")

    def _persist_tasks(
        self,
        session: Session,
        project_id: UUID,
        revision_id: UUID,
        drafts: tuple[TaskDraft, ...],
    ) -> list[AgentTask]:
        ordered = self._topological_order(drafts)
        tasks: list[AgentTask] = []
        for ordinal, draft in enumerate(ordered):
            spec = self.capabilities.get(draft.capability)
            approvals = [item.value for item in spec.approvals]
            task = AgentTask(
                project_id=project_id,
                plan_revision_id=revision_id,
                task_key=draft.task_key,
                ordinal=ordinal,
                title=draft.title,
                description=draft.description,
                capability=draft.capability,
                status=AgentTaskStatus.PENDING,
                side_effect=spec.side_effect,
                network_required=spec.network_required,
                cloud_required=spec.cloud_required,
                input_manifest=draft.input_manifest,
                expected_output_schema={"required": list(spec.required_output_keys)},
                required_approvals=approvals,
                idempotency_key="pending",
            )
            session.add(task)
            session.flush()
            task.idempotency_key = f"assistant-task:{task.id}"
            tasks.append(task)
        by_key = {item.task_key: item for item in tasks}
        draft_by_key = {item.task_key: item for item in ordered}
        for task in tasks:
            for dependency_key in draft_by_key[task.task_key].depends_on:
                session.add(
                    TaskDependency(
                        project_id=project_id,
                        plan_revision_id=revision_id,
                        task_id=task.id,
                        depends_on_task_id=by_key[dependency_key].id,
                    )
                )
        session.flush()
        return tasks

    def _edited_drafts(self, raw_tasks: object) -> tuple[TaskDraft, ...]:
        if not isinstance(raw_tasks, list) or not raw_tasks:
            raise WorkflowConflictError("edited plan must contain at least one task")
        drafts: list[TaskDraft] = []
        for raw in raw_tasks:
            if not isinstance(raw, dict):
                raise WorkflowConflictError("edited plan task is malformed")
            required = {"task_key", "title", "description", "capability", "depends_on"}
            if set(raw) != required:
                raise WorkflowConflictError("edited task contains unsupported risk fields")
            spec = self.capabilities.get(str(raw["capability"]))
            raw_dependencies = raw["depends_on"]
            if not isinstance(raw_dependencies, list):
                raise WorkflowConflictError("edited task dependencies are malformed")
            drafts.append(
                TaskDraft(
                    task_key=str(raw["task_key"]).strip(),
                    title=str(raw["title"]).strip(),
                    description=str(raw["description"]).strip(),
                    capability=spec.name,
                    depends_on=tuple(str(item) for item in raw_dependencies),
                    side_effect=spec.side_effect,
                    network_required=spec.network_required,
                    cloud_required=spec.cloud_required,
                    required_approvals=spec.approvals,
                    expected_output_keys=(),
                )
            )
        result = tuple(drafts)
        self._validate_draft_tasks(result)
        return result

    @staticmethod
    def _material_scope(run: WorkflowRun) -> dict[str, object]:
        document_versions = run.input_manifest.get("document_versions", [])
        evidence_chunks = run.input_manifest.get("evidence_chunks", [])
        if not isinstance(document_versions, list) or not isinstance(evidence_chunks, list):
            raise WorkflowIntegrityError("assistant material scope is malformed")
        try:
            return {
                "document_version_ids": [str(item["id"]) for item in document_versions],
                "evidence_chunk_ids": [str(item["id"]) for item in evidence_chunks],
            }
        except (KeyError, TypeError) as error:
            raise WorkflowIntegrityError("assistant material scope is malformed") from error

    def _validate_draft_tasks(self, drafts: tuple[TaskDraft, ...]) -> None:
        if not drafts:
            raise WorkflowConflictError("assistant plan cannot be empty")
        keys = [item.task_key for item in drafts]
        if any(not key or len(key) > 120 for key in keys) or len(keys) != len(set(keys)):
            raise WorkflowConflictError("assistant plan task keys are invalid")
        key_set = set(keys)
        for draft in drafts:
            spec = self.capabilities.get(draft.capability)
            if (
                draft.side_effect != spec.side_effect
                or draft.network_required != spec.network_required
                or draft.cloud_required != spec.cloud_required
                or set(draft.required_approvals) != set(spec.approvals)
            ):
                raise ToolPermissionError("assistant draft risk declaration is invalid")
            if not draft.title or not draft.description:
                raise WorkflowConflictError("assistant plan task text cannot be blank")
            if any(item not in key_set or item == draft.task_key for item in draft.depends_on):
                raise WorkflowConflictError("assistant plan dependency is invalid")
        self._topological_order(drafts)

    @staticmethod
    def _topological_order(drafts: tuple[TaskDraft, ...]) -> tuple[TaskDraft, ...]:
        remaining = {item.task_key: item for item in drafts}
        resolved: set[str] = set()
        ordered: list[TaskDraft] = []
        while remaining:
            ready = [
                item
                for item in drafts
                if item.task_key in remaining and set(item.depends_on) <= resolved
            ]
            if not ready:
                raise WorkflowConflictError("assistant plan dependencies contain a cycle")
            for item in ready:
                ordered.append(item)
                resolved.add(item.task_key)
                remaining.pop(item.task_key)
        return tuple(ordered)

    @staticmethod
    def _plan_payload(goal: str, rationale: str, drafts: tuple[TaskDraft, ...]) -> dict[str, Any]:
        return {
            "goal": goal,
            "rationale": rationale,
            "tasks": [
                {
                    "task_key": item.task_key,
                    "title": item.title,
                    "description": item.description,
                    "capability": item.capability,
                    "depends_on": list(item.depends_on),
                    "side_effect": item.side_effect.value,
                    "network_required": item.network_required,
                    "cloud_required": item.cloud_required,
                    "required_approvals": [value.value for value in item.required_approvals],
                    "input_manifest": item.input_manifest,
                    "expected_output_keys": list(item.expected_output_keys),
                }
                for item in drafts
            ],
        }

    @staticmethod
    def _task_subject(task: AgentTask, dependencies: list[str]) -> dict[str, Any]:
        return {
            "task_key": task.task_key,
            "title": task.title,
            "description": task.description,
            "capability": task.capability,
            "side_effect": task.side_effect.value,
            "network_required": task.network_required,
            "cloud_required": task.cloud_required,
            "required_approvals": task.required_approvals,
            "depends_on": dependencies,
        }

    def _fail_task(self, run_id: UUID, task_id: UUID, error_code: str, error_message: str) -> None:
        with self.database.session() as session:
            task = session.get(AgentTask, task_id)
            invocation = session.scalar(
                select(ToolInvocation).where(
                    ToolInvocation.workflow_run_id == run_id,
                    ToolInvocation.idempotency_key == f"assistant-task:{task_id}",
                )
            )
            if task is not None:
                task.status = AgentTaskStatus.FAILED
                task.finished_at = utc_now()
            if invocation is not None:
                invocation.status = ToolInvocationStatus.FAILED
                invocation.error_code = error_code[:120]
                invocation.error_message = error_message[:300]
                invocation.finished_at = utc_now()

    @staticmethod
    def _task_approval_subject(
        session: Session,
        run: WorkflowRun,
        task: AgentTask,
        approval_type: ApprovalType,
    ) -> dict[str, Any]:
        if approval_type != ApprovalType.CLOUD_SCOPE:
            raise WorkflowIntegrityError("unsupported assistant task approval type")
        preview_results = list(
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
        preview = next(
            (
                item.output_manifest
                for item in preview_results
                if "model_task_id" in item.output_manifest
            ),
            None,
        )
        if preview is None:
            raise WorkflowIntegrityError("model preview result is missing before cloud approval")
        model_task = session.get(ModelTask, UUID(str(preview["model_task_id"])))
        if model_task is None or model_task.project_id != run.project_id:
            raise WorkflowIntegrityError("model preview task is missing before cloud approval")
        if model_task.payload_sha256 != str(preview["payload_sha256"]):
            raise WorkflowIntegrityError("model preview payload changed before cloud approval")
        return {
            "agent_task_id": str(task.id),
            "capability": task.capability,
            "model_task_id": str(model_task.id),
            "purpose": model_task.purpose,
            "provider": model_task.provider.value,
            "model": model_task.model,
            "instruction": model_task.instruction,
            "material_manifest": model_task.material_manifest,
            "payload_sha256": model_task.payload_sha256,
            "payload_bytes": model_task.payload_bytes,
            "estimated_input_tokens": model_task.estimated_input_tokens,
            "estimated_cost_microusd": model_task.estimated_cost_microusd,
            "max_output_tokens": model_task.max_output_tokens,
            "max_total_tokens": model_task.max_total_tokens,
            "max_cost_microusd": model_task.max_cost_microusd,
            "allowed_decisions": ["approve", "reject"],
        }

    @staticmethod
    def _require_dependencies_succeeded(session: Session, task: AgentTask) -> None:
        dependencies = list(
            session.scalars(
                select(AgentTask)
                .join(TaskDependency, AgentTask.id == TaskDependency.depends_on_task_id)
                .where(TaskDependency.task_id == task.id)
            )
        )
        if any(item.status != AgentTaskStatus.SUCCEEDED for item in dependencies):
            raise WorkflowConflictError("assistant task dependencies are not complete")

    @staticmethod
    def _active_revision(session: Session, plan: AgentPlan) -> PlanRevision:
        revision = session.scalar(
            select(PlanRevision).where(
                PlanRevision.plan_id == plan.id,
                PlanRevision.revision_number == plan.active_revision_number,
            )
        )
        if revision is None:
            raise WorkflowIntegrityError("active plan revision is missing")
        return revision

    @staticmethod
    def _tasks_for_revision(session: Session, revision_id: UUID) -> list[AgentTask]:
        return list(
            session.scalars(
                select(AgentTask)
                .where(AgentTask.plan_revision_id == revision_id)
                .order_by(AgentTask.ordinal)
            )
        )

    @staticmethod
    def _require_source_message(
        session: Session, run: WorkflowRun, state: AssistantState
    ) -> ConversationMessage:
        message = session.get(ConversationMessage, UUID(state["source_message_id"]))
        if (
            message is None
            or message.project_id != run.project_id
            or message.thread_id != run.thread_id
        ):
            raise WorkflowIntegrityError("assistant source message is missing")
        return message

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
            raise WorkflowIntegrityError("assistant node trace is missing")
        return node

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

    @classmethod
    def _require_owned_thread(
        cls,
        session: Session,
        owner_id: UUID,
        project_id: UUID,
        thread_id: UUID,
    ) -> ConversationThread:
        cls._require_owned_project(session, owner_id, project_id)
        thread = session.scalar(
            select(ConversationThread).where(
                ConversationThread.id == thread_id,
                ConversationThread.project_id == project_id,
            )
        )
        if thread is None:
            raise ResourceNotFoundError("assistant thread not found")
        return thread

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
            raise ResourceNotFoundError("assistant run not found")
        return run

    @staticmethod
    def _require_internal_run(session: Session, state: AssistantState) -> WorkflowRun:
        run = session.get(WorkflowRun, UUID(state["run_id"]))
        if (
            run is None
            or str(run.project_id) != state["project_id"]
            or str(run.thread_id) != state["thread_id"]
            or run.graph_name != ASSISTANT_GRAPH_NAME
        ):
            raise WorkflowIntegrityError("assistant state does not match its run")
        return run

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

    @staticmethod
    def _cancel_incomplete_runs(session: Session, *, project_id: UUID, thread_id: UUID) -> None:
        runs = list(
            session.scalars(
                select(WorkflowRun).where(
                    WorkflowRun.project_id == project_id,
                    WorkflowRun.thread_id == thread_id,
                    WorkflowRun.graph_name == ASSISTANT_GRAPH_NAME,
                    WorkflowRun.status.in_(
                        [WorkflowStatus.RUNNING, WorkflowStatus.WAITING_FOR_APPROVAL]
                    ),
                )
            )
        )
        for run in runs:
            run.status = WorkflowStatus.CANCELLED
            run.current_approval_id = None
            run.finished_at = utc_now()
            approvals = list(
                session.scalars(
                    select(ApprovalRequest).where(
                        ApprovalRequest.workflow_run_id == run.id,
                        ApprovalRequest.status == ApprovalStatus.PENDING,
                    )
                )
            )
            for approval in approvals:
                approval.status = ApprovalStatus.REJECTED
                approval.decided_at = utc_now()
                approval.decision_comment = "superseded_by_new_turn"
            plan = session.scalar(select(AgentPlan).where(AgentPlan.workflow_run_id == run.id))
            if plan is not None:
                plan.status = AgentPlanStatus.CANCELLED
                plan.finished_at = utc_now()
                revisions = list(
                    session.scalars(select(PlanRevision).where(PlanRevision.plan_id == plan.id))
                )
                for revision in revisions:
                    if revision.status == PlanRevisionStatus.PENDING_APPROVAL:
                        revision.status = PlanRevisionStatus.SUPERSEDED
                    for task in AssistantStore._tasks_for_revision(session, revision.id):
                        if task.status in {
                            AgentTaskStatus.PENDING,
                            AgentTaskStatus.WAITING,
                        }:
                            task.status = AgentTaskStatus.CANCELLED

    @staticmethod
    def _approval_payload(approval: ApprovalRequest) -> dict[str, Any]:
        return {
            "workflow_run_id": str(approval.workflow_run_id),
            "project_id": str(approval.project_id),
            "approval_type": approval.approval_type.value,
            "sequence": approval.sequence,
            "subject_manifest": approval.subject_manifest,
        }
