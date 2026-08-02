from kotonoha_api.assistant.contracts import TaskDraft, TriageDecision
from kotonoha_api.domain.enums import ApprovalType, AssistantRoute, TaskSideEffect


class ApprovalPolicy:
    def plan_approval_required(
        self, decision: TriageDecision, tasks: tuple[TaskDraft, ...]
    ) -> bool:
        return bool(tasks) and decision.route in {
            AssistantRoute.PLANNED,
            AssistantRoute.SPECIALIZED,
        }

    def approvals_for_task(self, task: TaskDraft) -> tuple[ApprovalType, ...]:
        required = list(task.required_approvals)
        if task.cloud_required and ApprovalType.CLOUD_SCOPE not in required:
            required.insert(0, ApprovalType.CLOUD_SCOPE)
        if task.side_effect == TaskSideEffect.EXPORT and ApprovalType.EXPORT not in required:
            required.append(ApprovalType.EXPORT)
        if task.side_effect == TaskSideEffect.DOCUMENT_WRITE:
            for approval in (ApprovalType.ACADEMIC_CLAIM, ApprovalType.CITATION):
                if approval not in required:
                    required.append(approval)
        return tuple(required)
