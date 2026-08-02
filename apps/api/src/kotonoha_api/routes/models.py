from uuid import UUID

from fastapi import APIRouter, status

from kotonoha_api.dependencies import (
    OwnerIdDependency,
    ProviderRegistryDependency,
    SessionDependency,
    SettingsDependency,
)
from kotonoha_api.domain.enums import ModelProvider
from kotonoha_api.model_gateway.service import ModelGatewayService
from kotonoha_api.schemas import (
    ConsentGrantRequest,
    ConsentGrantResponse,
    ModelCallAttemptResponse,
    ModelCallResponse,
    ModelProviderStatusResponse,
    ModelTaskPreviewRequest,
    ModelTaskPreviewResponse,
    ModelTaskResponse,
)

router = APIRouter(tags=["models"])


def _service(
    session: SessionDependency,
    settings: SettingsDependency,
    providers: ProviderRegistryDependency,
) -> ModelGatewayService:
    return ModelGatewayService(session, settings=settings, providers=providers)


@router.get("/model-providers", response_model=list[ModelProviderStatusResponse])
def list_model_providers(
    settings: SettingsDependency,
    providers: ProviderRegistryDependency,
) -> list[ModelProviderStatusResponse]:
    default_models = {
        ModelProvider.OPENAI: settings.openai_default_model,
        ModelProvider.DEEPSEEK: settings.deepseek_default_model,
    }
    result: list[ModelProviderStatusResponse] = []
    for provider in ModelProvider:
        price = providers.price(provider)
        result.append(
            ModelProviderStatusResponse(
                provider=provider,
                configured=providers.get(provider).configured,
                default_model=default_models[provider],
                price_snapshot_date=price.snapshot_date if price else None,
                price_source_url=price.source_url if price else None,
            )
        )
    return result


@router.post(
    "/projects/{project_id}/model-tasks/preview",
    response_model=ModelTaskPreviewResponse,
    status_code=status.HTTP_201_CREATED,
)
def preview_model_task(
    project_id: UUID,
    payload: ModelTaskPreviewRequest,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
    settings: SettingsDependency,
    providers: ProviderRegistryDependency,
) -> ModelTaskPreviewResponse:
    result = _service(session, settings, providers).create_preview(
        owner_id=owner_id,
        project_id=project_id,
        provider=payload.provider,
        purpose=payload.purpose,
        instruction=payload.instruction,
        evidence_chunk_ids=payload.evidence_chunk_ids,
        max_output_tokens=payload.max_output_tokens,
        max_total_tokens=payload.max_total_tokens,
        max_cost_microusd=payload.max_cost_microusd,
    )
    return ModelTaskPreviewResponse(
        task=ModelTaskResponse.model_validate(result.task),
        price_snapshot_date=result.price_snapshot_date,
        price_source_url=result.price_source_url,
    )


@router.get(
    "/projects/{project_id}/model-tasks/{task_id}",
    response_model=ModelTaskResponse,
)
def get_model_task(
    project_id: UUID,
    task_id: UUID,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
    settings: SettingsDependency,
    providers: ProviderRegistryDependency,
) -> ModelTaskResponse:
    task = _service(session, settings, providers).get_task(
        owner_id=owner_id, project_id=project_id, task_id=task_id
    )
    return ModelTaskResponse.model_validate(task)


@router.post(
    "/projects/{project_id}/model-tasks/{task_id}/consent",
    response_model=ConsentGrantResponse,
    status_code=status.HTTP_201_CREATED,
)
def grant_model_consent(
    project_id: UUID,
    task_id: UUID,
    payload: ConsentGrantRequest,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
    settings: SettingsDependency,
    providers: ProviderRegistryDependency,
) -> ConsentGrantResponse:
    grant = _service(session, settings, providers).grant_consent(
        owner_id=owner_id,
        project_id=project_id,
        task_id=task_id,
        payload_sha256=payload.payload_sha256,
    )
    return ConsentGrantResponse.model_validate(grant)


@router.post(
    "/projects/{project_id}/model-tasks/{task_id}/consent/revoke",
    response_model=ConsentGrantResponse,
)
def revoke_model_consent(
    project_id: UUID,
    task_id: UUID,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
    settings: SettingsDependency,
    providers: ProviderRegistryDependency,
) -> ConsentGrantResponse:
    grant = _service(session, settings, providers).revoke_consent(
        owner_id=owner_id, project_id=project_id, task_id=task_id
    )
    return ConsentGrantResponse.model_validate(grant)


@router.post(
    "/projects/{project_id}/model-tasks/{task_id}/execute",
    response_model=ModelCallResponse,
)
def execute_model_task(
    project_id: UUID,
    task_id: UUID,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
    settings: SettingsDependency,
    providers: ProviderRegistryDependency,
) -> ModelCallResponse:
    call = _service(session, settings, providers).execute(
        owner_id=owner_id, project_id=project_id, task_id=task_id
    )
    return ModelCallResponse.model_validate(call)


@router.get(
    "/projects/{project_id}/model-calls",
    response_model=list[ModelCallResponse],
)
def list_model_calls(
    project_id: UUID,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
    settings: SettingsDependency,
    providers: ProviderRegistryDependency,
) -> list[ModelCallResponse]:
    calls = _service(session, settings, providers).list_calls(
        owner_id=owner_id, project_id=project_id
    )
    return [ModelCallResponse.model_validate(call) for call in calls]


@router.get(
    "/projects/{project_id}/model-calls/{call_id}",
    response_model=ModelCallResponse,
)
def get_model_call(
    project_id: UUID,
    call_id: UUID,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
    settings: SettingsDependency,
    providers: ProviderRegistryDependency,
) -> ModelCallResponse:
    call = _service(session, settings, providers).get_call(
        owner_id=owner_id, project_id=project_id, call_id=call_id
    )
    return ModelCallResponse.model_validate(call)


@router.get(
    "/projects/{project_id}/model-calls/{call_id}/attempts",
    response_model=list[ModelCallAttemptResponse],
)
def list_model_call_attempts(
    project_id: UUID,
    call_id: UUID,
    session: SessionDependency,
    owner_id: OwnerIdDependency,
    settings: SettingsDependency,
    providers: ProviderRegistryDependency,
) -> list[ModelCallAttemptResponse]:
    attempts = _service(session, settings, providers).list_attempts(
        owner_id=owner_id, project_id=project_id, call_id=call_id
    )
    return [ModelCallAttemptResponse.model_validate(item) for item in attempts]
