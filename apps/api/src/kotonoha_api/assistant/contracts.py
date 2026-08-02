from dataclasses import dataclass, field
from typing import TypedDict

from kotonoha_api.domain.enums import (
    AgentIntent,
    ApprovalType,
    AssistantRoute,
    TaskSideEffect,
)

ASSISTANT_GRAPH_NAME = "assistant_graph"
ASSISTANT_GRAPH_VERSION = "assistant-v1"


class AssistantState(TypedDict):
    run_id: str
    project_id: str
    thread_id: str
    source_message_id: str
    route: str
    intent: str
    plan_id: str | None
    plan_revision_id: str | None
    task_ids: list[str]
    current_task_index: int
    approval_ids: list[str]
    response_message_id: str | None
    rejected: bool


@dataclass(frozen=True, slots=True)
class TriageDecision:
    route: AssistantRoute
    intent: AgentIntent
    rationale: str


@dataclass(frozen=True, slots=True)
class TaskDraft:
    task_key: str
    title: str
    description: str
    capability: str
    depends_on: tuple[str, ...] = ()
    side_effect: TaskSideEffect = TaskSideEffect.NONE
    network_required: bool = False
    cloud_required: bool = False
    required_approvals: tuple[ApprovalType, ...] = ()
    input_manifest: dict[str, object] = field(default_factory=dict)
    expected_output_keys: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PlanDraft:
    goal: str
    intent: AgentIntent
    rationale: str
    tasks: tuple[TaskDraft, ...]


def append_unique(values: list[str], value: str) -> list[str]:
    return values if value in values else [*values, value]
