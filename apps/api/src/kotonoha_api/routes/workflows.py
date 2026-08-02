from uuid import UUID

from fastapi import APIRouter, status

from kotonoha_api.dependencies import (
    OwnerIdDependency,
    SettingsDependency,
    WorkflowRuntimeDependency,
)
from kotonoha_api.domain.enums import ModelProvider
from kotonoha_api.schemas import (
    ApprovalRequestResponse,
    ToolInvocationResponse,
    WorkflowMemoryResponse,
    WorkflowNodeRunResponse,
    WorkflowResumeRequest,
    WorkflowRunResponse,
    WorkflowSnapshotResponse,
    WorkflowStartRequest,
)
from kotonoha_api.workflows.runtime import WorkflowRuntime

router = APIRouter(prefix="/projects/{project_id}/workflows", tags=["workflows"])


@router.post("", response_model=WorkflowSnapshotResponse, status_code=status.HTTP_201_CREATED)
def start_workflow(
    project_id: UUID,
    payload: WorkflowStartRequest,
    owner_id: OwnerIdDependency,
    settings: SettingsDependency,
    runtime: WorkflowRuntimeDependency,
) -> WorkflowSnapshotResponse:
    model = payload.model
    if model is None:
        model = (
            settings.deepseek_default_model
            if payload.provider == ModelProvider.DEEPSEEK
            else settings.openai_default_model
        )
    run = runtime.start(
        owner_id=owner_id,
        project_id=project_id,
        goal=payload.goal,
        document_version_ids=payload.document_version_ids,
        evidence_chunk_ids=payload.evidence_chunk_ids,
        provider=payload.provider.value,
        model=model,
        structural_change_expected=payload.structural_change_expected,
    )
    return _snapshot(runtime, owner_id=owner_id, project_id=project_id, run_id=run.id)


@router.get("", response_model=list[WorkflowRunResponse])
def list_workflows(
    project_id: UUID,
    owner_id: OwnerIdDependency,
    runtime: WorkflowRuntimeDependency,
) -> list[WorkflowRunResponse]:
    return [
        WorkflowRunResponse.model_validate(item)
        for item in runtime.store.list_owned_runs(owner_id=owner_id, project_id=project_id)
    ]


@router.get("/{run_id}", response_model=WorkflowSnapshotResponse)
def get_workflow(
    project_id: UUID,
    run_id: UUID,
    owner_id: OwnerIdDependency,
    runtime: WorkflowRuntimeDependency,
) -> WorkflowSnapshotResponse:
    return _snapshot(runtime, owner_id=owner_id, project_id=project_id, run_id=run_id)


@router.post("/{run_id}/resume", response_model=WorkflowSnapshotResponse)
def resume_workflow(
    project_id: UUID,
    run_id: UUID,
    payload: WorkflowResumeRequest,
    owner_id: OwnerIdDependency,
    runtime: WorkflowRuntimeDependency,
) -> WorkflowSnapshotResponse:
    runtime.resume(
        owner_id=owner_id,
        project_id=project_id,
        run_id=run_id,
        approval_id=payload.approval_request_id,
        payload_sha256=payload.payload_sha256,
        decision=payload.decision,
        comment=payload.comment,
    )
    return _snapshot(runtime, owner_id=owner_id, project_id=project_id, run_id=run_id)


def _snapshot(
    runtime: WorkflowRuntime,
    *,
    owner_id: UUID,
    project_id: UUID,
    run_id: UUID,
) -> WorkflowSnapshotResponse:
    run = runtime.store.get_owned_run(
        owner_id=owner_id,
        project_id=project_id,
        run_id=run_id,
    )
    approvals = runtime.store.list_approvals(
        owner_id=owner_id,
        project_id=project_id,
        run_id=run_id,
    )
    current = next((item for item in approvals if item.id == run.current_approval_id), None)
    return WorkflowSnapshotResponse(
        run=WorkflowRunResponse.model_validate(run),
        current_approval=(
            None if current is None else ApprovalRequestResponse.model_validate(current)
        ),
        approvals=[ApprovalRequestResponse.model_validate(item) for item in approvals],
        nodes=[
            WorkflowNodeRunResponse.model_validate(item)
            for item in runtime.store.list_nodes(
                owner_id=owner_id,
                project_id=project_id,
                run_id=run_id,
            )
        ],
        tools=[
            ToolInvocationResponse.model_validate(item)
            for item in runtime.store.list_tools(
                owner_id=owner_id,
                project_id=project_id,
                run_id=run_id,
            )
        ],
        memories=[
            WorkflowMemoryResponse.model_validate(item)
            for item in runtime.store.list_memories(
                owner_id=owner_id,
                project_id=project_id,
                run_id=run_id,
            )
        ],
    )
