from collections.abc import Iterable

from kotonoha_api.assistant.contracts import PlanDraft, TaskDraft, TriageDecision
from kotonoha_api.domain.enums import (
    AgentIntent,
    ApprovalType,
    AssistantRoute,
    TaskSideEffect,
)

DIRECT_MARKERS = ("你好", "您好", "hello", "hi", "你能做什么", "怎么使用", "帮助")
REVISION_MARKERS = ("导师意见", "老师意见", "批注", "修订", "修改论文", "改稿", "reviewer")
LITERATURE_MARKERS = (
    "先行研究",
    "文献综述",
    "文献调查",
    "相关文献",
    "参考文献",
    "literature",
)
READING_MARKERS = ("精读", "伴读", "章节大纲", "观点提取", "方法和结论")
TEXT_ANALYSIS_MARKERS = (
    "文本分析",
    "原作分析",
    "叙事视角",
    "意象",
    "语料分析",
    "译本对照",
)
DESIGN_MARKERS = ("研究问题", "研究设计", "开题", "理论框架", "研究方法", "可行性")
WRITING_MARKERS = ("论文结构", "大纲", "论证链", "起草", "写作", "章节")
SUBMISSION_MARKERS = ("投稿", "匿名化", "期刊格式", "投稿检查")
DOCUMENT_MARKERS = ("pdf", "文档", "这篇", "这份", "文章", "论文", "概括", "总结", "定义")
DEICTIC_MARKERS = ("这篇", "这份", "这个文件", "上述材料", "附件")
CLOUD_MARKERS = ("deepseek", "openai", "云端模型", "用模型", "调用模型")


class DeterministicAssistantPlanner:
    """Auditable local baseline; stage 7C adds a consented model planner."""

    def triage(
        self,
        content: str,
        *,
        has_materials: bool,
        cloud_model_requested: bool = False,
        previous_intent: AgentIntent | None,
    ) -> TriageDecision:
        normalized = content.strip().lower()
        if not normalized:
            return TriageDecision(
                AssistantRoute.CLARIFY,
                previous_intent or AgentIntent.GENERAL_RESEARCH,
                "empty_request",
            )
        if normalized in DIRECT_MARKERS or any(
            normalized.startswith(marker) for marker in ("你好", "您好", "hello", "hi ")
        ):
            return TriageDecision(
                AssistantRoute.DIRECT,
                AgentIntent.DIRECT_CHAT,
                "conversational_or_help_request",
            )
        if normalized in {"继续", "接着做", "继续进行", "続けて"}:
            if previous_intent is None:
                return TriageDecision(
                    AssistantRoute.CLARIFY,
                    AgentIntent.GENERAL_RESEARCH,
                    "continuation_without_prior_task",
                )
            return TriageDecision(
                AssistantRoute.SPECIALIZED,
                previous_intent,
                "continue_previous_intent",
            )
        intent = self._intent_for(normalized)
        if cloud_model_requested and not has_materials:
            return TriageDecision(
                AssistantRoute.CLARIFY,
                intent,
                "cloud_material_is_missing",
            )
        if intent == AgentIntent.REVISION and not has_materials:
            return TriageDecision(
                AssistantRoute.CLARIFY,
                intent,
                "revision_material_is_missing",
            )
        if any(marker in normalized for marker in DEICTIC_MARKERS) and not has_materials:
            return TriageDecision(
                AssistantRoute.CLARIFY,
                intent,
                "referenced_material_is_missing",
            )
        if (
            intent == AgentIntent.DOCUMENT_QA
            and has_materials
            and (cloud_model_requested or any(marker in normalized for marker in CLOUD_MARKERS))
        ):
            return TriageDecision(
                AssistantRoute.SPECIALIZED,
                intent,
                "cloud_model_requested",
            )
        if intent == AgentIntent.DOCUMENT_QA and has_materials:
            return TriageDecision(
                AssistantRoute.DIRECT,
                intent,
                "read_only_material_question",
            )
        if intent == AgentIntent.GENERAL_RESEARCH and len(normalized) < 8:
            return TriageDecision(
                AssistantRoute.CLARIFY,
                intent,
                "goal_is_too_short",
            )
        route = (
            AssistantRoute.PLANNED
            if intent == AgentIntent.GENERAL_RESEARCH
            else AssistantRoute.SPECIALIZED
        )
        return TriageDecision(route, intent, "matched_research_intent")

    def draft_plan(
        self,
        *,
        goal: str,
        decision: TriageDecision,
        document_version_ids: list[str],
        evidence_chunk_ids: list[str],
    ) -> PlanDraft:
        shared = {
            "document_version_ids": document_version_ids,
            "evidence_chunk_ids": evidence_chunk_ids,
        }
        templates = self._templates(
            decision.intent,
            cloud_model_requested=decision.rationale == "cloud_model_requested",
            has_selected_evidence=bool(evidence_chunk_ids),
            external_search_provider=self._external_search_provider(goal),
        )
        tasks = tuple(
            TaskDraft(
                task_key=task.task_key,
                title=task.title,
                description=task.description,
                capability=task.capability,
                depends_on=task.depends_on,
                side_effect=task.side_effect,
                network_required=task.network_required,
                cloud_required=task.cloud_required,
                required_approvals=task.required_approvals,
                input_manifest={**shared, **task.input_manifest},
                expected_output_keys=task.expected_output_keys,
            )
            for task in templates
        )
        return PlanDraft(
            goal=goal,
            intent=decision.intent,
            rationale=decision.rationale,
            tasks=tasks,
        )

    @staticmethod
    def _intent_for(content: str) -> AgentIntent:
        marker_groups: tuple[tuple[Iterable[str], AgentIntent], ...] = (
            (REVISION_MARKERS, AgentIntent.REVISION),
            (LITERATURE_MARKERS, AgentIntent.LITERATURE_RESEARCH),
            (READING_MARKERS, AgentIntent.DOCUMENT_READING),
            (TEXT_ANALYSIS_MARKERS, AgentIntent.TEXT_ANALYSIS),
            (DESIGN_MARKERS, AgentIntent.RESEARCH_DESIGN),
            (SUBMISSION_MARKERS, AgentIntent.SUBMISSION),
            (WRITING_MARKERS, AgentIntent.OUTLINE_WRITING),
            (DOCUMENT_MARKERS, AgentIntent.DOCUMENT_QA),
        )
        for markers, intent in marker_groups:
            if any(marker in content for marker in markers):
                return intent
        return AgentIntent.GENERAL_RESEARCH

    @staticmethod
    def _templates(
        intent: AgentIntent,
        *,
        cloud_model_requested: bool = False,
        has_selected_evidence: bool = False,
        external_search_provider: str = "openalex",
    ) -> tuple[TaskDraft, ...]:
        inspect = TaskDraft(
            "inspect_context",
            "检查当前材料",
            "确认当前任务可见的文档版本和证据范围。",
            "context.inspect",
            expected_output_keys=("document_version_count", "evidence_chunk_count"),
        )
        terminal: dict[AgentIntent, TaskDraft] = {
            AgentIntent.DIRECT_CHAT: TaskDraft(
                "answer_directly",
                "直接回应",
                "在本地生成产品帮助或对话回应。",
                "assistant.direct_response",
                expected_output_keys=("response",),
            ),
            AgentIntent.DOCUMENT_QA: TaskDraft(
                "present_evidence",
                "整理材料证据",
                "返回已选择证据的原文位置; 阶段 7C 再接入模型综合。",
                "evidence.present",
                expected_output_keys=("response", "evidence"),
            ),
            AgentIntent.LITERATURE_RESEARCH: TaskDraft(
                "preview_literature_search",
                "预览文献检索",
                "形成精确查询、Provider 和结果上限, 不在本步骤发送网络请求。",
                "literature.preview_search",
                depends_on=("inspect_context",),
                side_effect=TaskSideEffect.PROJECT_WRITE,
                input_manifest={"provider": external_search_provider},
                expected_output_keys=(
                    "external_search_run_id",
                    "request_sha256",
                    "provider",
                    "query",
                ),
            ),
            AgentIntent.DOCUMENT_READING: TaskDraft(
                "prepare_document_reading",
                "准备文献伴读",
                "根据可见文档与证据准备章节伴读任务。",
                "document.prepare_reading",
                depends_on=("inspect_context",),
                expected_output_keys=("workflow", "prepared"),
            ),
            AgentIntent.TEXT_ANALYSIS: TaskDraft(
                "prepare_text_analysis",
                "准备文本分析",
                "根据原作或语料证据准备分析任务。",
                "text.prepare_analysis",
                depends_on=("inspect_context",),
                expected_output_keys=("workflow", "prepared"),
            ),
            AgentIntent.RESEARCH_DESIGN: TaskDraft(
                "prepare_research_design",
                "准备研究设计",
                "盘点材料并准备问题、理论与方法比较。",
                "research.prepare_design",
                depends_on=("inspect_context",),
                expected_output_keys=("workflow", "prepared"),
            ),
            AgentIntent.OUTLINE_WRITING: TaskDraft(
                "prepare_outline_writing",
                "准备结构与写作",
                "准备论证链、证据覆盖和章节写作任务。",
                "writing.prepare_outline",
                depends_on=("inspect_context",),
                expected_output_keys=("workflow", "prepared"),
            ),
            AgentIntent.REVISION: TaskDraft(
                "start_revision_workflow",
                "启动导师意见修改",
                "创建与当前计划关联的论文修改子运行。",
                "revision.start_workflow",
                depends_on=("inspect_context",),
                side_effect=TaskSideEffect.PROJECT_WRITE,
                expected_output_keys=("child_run_id", "child_status"),
            ),
            AgentIntent.SUBMISSION: TaskDraft(
                "prepare_submission_check",
                "准备投稿检查",
                "准备引用、匿名化、格式和导出前检查。",
                "submission.prepare_check",
                depends_on=("inspect_context",),
                expected_output_keys=("workflow", "prepared"),
            ),
            AgentIntent.GENERAL_RESEARCH: TaskDraft(
                "prepare_general_research",
                "准备研究任务",
                "根据用户目标准备可继续细化的研究任务。",
                "research.prepare_general",
                depends_on=("inspect_context",),
                expected_output_keys=("workflow", "prepared"),
            ),
        }
        if intent == AgentIntent.DOCUMENT_QA and cloud_model_requested:
            evidence_task = (
                TaskDraft(
                    "present_evidence",
                    "确认已选证据",
                    "整理本次明确选择的证据片段。",
                    "evidence.present",
                    expected_output_keys=("response", "evidence"),
                )
                if has_selected_evidence
                else TaskDraft(
                    "retrieve_evidence",
                    "检索本地证据",
                    "在本次文档版本范围内检索与问题相关的证据。",
                    "retrieval.search",
                    side_effect=TaskSideEffect.PROJECT_WRITE,
                    expected_output_keys=("retrieval_run_id", "hits"),
                )
            )
            preview = TaskDraft(
                "preview_model_task",
                "预览云端任务",
                "生成精确材料清单、预算和 payload 哈希, 但不发送网络请求。",
                "model.preview_research",
                depends_on=(evidence_task.task_key,),
                side_effect=TaskSideEffect.PROJECT_WRITE,
                expected_output_keys=(
                    "model_task_id",
                    "payload_sha256",
                    "material_manifest",
                ),
            )
            execute = TaskDraft(
                "execute_model_task",
                "执行已授权云端任务",
                "仅在精确云端材料审批通过后执行模型请求。",
                "model.execute_research",
                depends_on=(preview.task_key,),
                side_effect=TaskSideEffect.EXTERNAL_NETWORK,
                network_required=True,
                cloud_required=True,
                required_approvals=(ApprovalType.CLOUD_SCOPE,),
                expected_output_keys=("model_call_id", "answer", "claims"),
            )
            return (evidence_task, preview, execute)
        final = terminal[intent]
        if intent in {AgentIntent.DIRECT_CHAT, AgentIntent.DOCUMENT_QA}:
            return (final,)
        if intent is AgentIntent.LITERATURE_RESEARCH:
            execute = TaskDraft(
                "execute_literature_search",
                "执行文献检索",
                "按已确认计划执行外部检索并保存来源、命中和规范化文献记录。",
                "literature.execute_search",
                depends_on=(final.task_key,),
                side_effect=TaskSideEffect.EXTERNAL_NETWORK,
                network_required=True,
                expected_output_keys=("external_search_run_id", "hits", "response"),
            )
            return (inspect, final, execute)
        return (inspect, final)

    @staticmethod
    def _external_search_provider(goal: str) -> str:
        normalized = goal.casefold()
        if any(marker in normalized for marker in ("普通搜索", "网页", "互联网", "brave")):
            return "brave"
        if any(marker in normalized for marker in ("crossref", "doi 元数据", "doi检索")):
            return "crossref"
        if any(marker in normalized for marker in ("unpaywall", "开放获取位置", "oa 地址")):
            return "unpaywall"
        return "openalex"
