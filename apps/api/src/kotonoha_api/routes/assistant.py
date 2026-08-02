from uuid import UUID

from fastapi import APIRouter, status

from kotonoha_api.assistant.runtime import AssistantRuntime
from kotonoha_api.assistant.store import EditedTaskSpec
from kotonoha_api.dependencies import (
    AssistantRuntimeDependency,
    OwnerIdDependency,
    SettingsDependency,
)
from kotonoha_api.domain.enums import ModelProvider
from kotonoha_api.schemas import (
    AgentPlanResponse,
    AgentTaskResponse,
    ApprovalRequestResponse,
    AssistantResumeRequest,
    AssistantRunSnapshotResponse,
    AssistantThreadCreate,
    AssistantThreadResponse,
    AssistantThreadSnapshotResponse,
    AssistantTurnRequest,
    ConversationMessageResponse,
    PlanRevisionResponse,
    TaskDependencyResponse,
    TaskResultResponse,
    ToolInvocationResponse,
    WorkflowNodeRunResponse,
    WorkflowRunResponse,
)

router = APIRouter(prefix="/projects/{project_id}/assistant", tags=["assistant"])


@router.post(
    "/threads",
    response_model=AssistantThreadResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_thread(
    project_id: UUID,
    payload: AssistantThreadCreate,
    owner_id: OwnerIdDependency,
    runtime: AssistantRuntimeDependency,
) -> AssistantThreadResponse:
    thread = runtime.store.create_thread(
        owner_id=owner_id,
        project_id=project_id,
        title=payload.title,
    )
    return AssistantThreadResponse.model_validate(thread)


@router.get("/threads", response_model=list[AssistantThreadResponse])
def list_threads(
    project_id: UUID,
    owner_id: OwnerIdDependency,
    runtime: AssistantRuntimeDependency,
) -> list[AssistantThreadResponse]:
    return [
        AssistantThreadResponse.model_validate(item)
        for item in runtime.store.list_threads(owner_id=owner_id, project_id=project_id)
    ]


@router.get("/threads/{thread_id}", response_model=AssistantThreadSnapshotResponse)
def get_thread(
    project_id: UUID,
    thread_id: UUID,
    owner_id: OwnerIdDependency,
    runtime: AssistantRuntimeDependency,
) -> AssistantThreadSnapshotResponse:
    thread = runtime.store.get_owned_thread(
        owner_id=owner_id,
        project_id=project_id,
        thread_id=thread_id,
    )
    return AssistantThreadSnapshotResponse(
        thread=AssistantThreadResponse.model_validate(thread),
        messages=[
            ConversationMessageResponse.model_validate(item)
            for item in runtime.store.list_messages(
                owner_id=owner_id,
                project_id=project_id,
                thread_id=thread_id,
            )
        ],
        runs=[
            WorkflowRunResponse.model_validate(item)
            for item in runtime.store.list_runs(
                owner_id=owner_id,
                project_id=project_id,
                thread_id=thread_id,
            )
        ],
    )


@router.post(
    "/threads/{thread_id}/turns",
    response_model=AssistantRunSnapshotResponse,
    status_code=status.HTTP_201_CREATED,
)
def start_turn(
    project_id: UUID,
    thread_id: UUID,
    payload: AssistantTurnRequest,
    owner_id: OwnerIdDependency,
    settings: SettingsDependency,
    runtime: AssistantRuntimeDependency,
) -> AssistantRunSnapshotResponse:
    model = payload.model
    if model is None:
        model = (
            settings.deepseek_default_model
            if payload.provider == ModelProvider.DEEPSEEK
            else settings.openai_default_model
        )
    run = runtime.start_turn(
        owner_id=owner_id,
        project_id=project_id,
        thread_id=thread_id,
        content=payload.content,
        document_version_ids=payload.document_version_ids,
        evidence_chunk_ids=payload.evidence_chunk_ids,
        use_cloud_model=payload.use_cloud_model,
        provider=payload.provider.value,
        model=model,
        max_output_tokens=payload.max_output_tokens,
        max_total_tokens=payload.max_total_tokens,
        max_cost_microusd=payload.max_cost_microusd,
    )
    return _run_snapshot(
        runtime,
        owner_id=owner_id,
        project_id=project_id,
        run_id=run.id,
    )


@router.get("/runs/{run_id}", response_model=AssistantRunSnapshotResponse)
def get_run(
    project_id: UUID,
    run_id: UUID,
    owner_id: OwnerIdDependency,
    runtime: AssistantRuntimeDependency,
) -> AssistantRunSnapshotResponse:
    return _run_snapshot(
        runtime,
        owner_id=owner_id,
        project_id=project_id,
        run_id=run_id,
    )


@router.post("/runs/{run_id}/resume", response_model=AssistantRunSnapshotResponse)
def resume_run(
    project_id: UUID,
    run_id: UUID,
    payload: AssistantResumeRequest,
    owner_id: OwnerIdDependency,
    runtime: AssistantRuntimeDependency,
) -> AssistantRunSnapshotResponse:
    edited_tasks = (
        None
        if payload.edited_tasks is None
        else [
            EditedTaskSpec(
                task_key=item.task_key,
                title=item.title,
                description=item.description,
                capability=item.capability,
                depends_on=tuple(item.depends_on),
            )
            for item in payload.edited_tasks
        ]
    )
    runtime.resume(
        owner_id=owner_id,
        project_id=project_id,
        run_id=run_id,
        approval_id=payload.approval_request_id,
        payload_sha256=payload.payload_sha256,
        decision=payload.decision,
        edited_tasks=edited_tasks,
        comment=payload.comment,
    )
    return _run_snapshot(
        runtime,
        owner_id=owner_id,
        project_id=project_id,
        run_id=run_id,
    )


def _run_snapshot(
    runtime: AssistantRuntime,
    *,
    owner_id: UUID,
    project_id: UUID,
    run_id: UUID,
) -> AssistantRunSnapshotResponse:
    run = runtime.store.get_owned_run(
        owner_id=owner_id,
        project_id=project_id,
        run_id=run_id,
    )
    plan = runtime.store.plan_for_run(run.id)
    revisions = [] if plan is None else runtime.store.list_revisions(plan.id)
    active_revision = (
        None
        if plan is None
        else next(
            (item for item in revisions if item.revision_number == plan.active_revision_number),
            None,
        )
    )
    tasks = [] if active_revision is None else runtime.store.list_tasks(active_revision.id)
    dependencies = (
        [] if active_revision is None else runtime.store.list_dependencies(active_revision.id)
    )
    results = [] if active_revision is None else runtime.store.list_results(active_revision.id)
    approvals = runtime.store.list_approvals(run.id)
    current = next((item for item in approvals if item.id == run.current_approval_id), None)
    return AssistantRunSnapshotResponse(
        run=WorkflowRunResponse.model_validate(run),
        plan=None if plan is None else AgentPlanResponse.model_validate(plan),
        revisions=[PlanRevisionResponse.model_validate(item) for item in revisions],
        active_revision=(
            None
            if active_revision is None
            else PlanRevisionResponse.model_validate(active_revision)
        ),
        tasks=[AgentTaskResponse.model_validate(item) for item in tasks],
        dependencies=[TaskDependencyResponse.model_validate(item) for item in dependencies],
        results=[TaskResultResponse.model_validate(item) for item in results],
        current_approval=(
            None if current is None else ApprovalRequestResponse.model_validate(current)
        ),
        approvals=[ApprovalRequestResponse.model_validate(item) for item in approvals],
        nodes=[
            WorkflowNodeRunResponse.model_validate(item)
            for item in runtime.store.list_nodes(run.id)
        ],
        tools=[
            ToolInvocationResponse.model_validate(item) for item in runtime.store.list_tools(run.id)
        ],
    )
