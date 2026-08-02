from collections.abc import Callable
from typing import Any, cast

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt

from kotonoha_api.assistant.contracts import AssistantState, append_unique
from kotonoha_api.assistant.planner import DeterministicAssistantPlanner
from kotonoha_api.assistant.policy import ApprovalPolicy
from kotonoha_api.assistant.store import AssistantStore
from kotonoha_api.domain.enums import AgentIntent, AssistantRoute

StateUpdate = dict[str, Any]
Node = Callable[[AssistantState], StateUpdate]


def build_assistant_graph(
    *,
    store: AssistantStore,
    planner: DeterministicAssistantPlanner,
    policy: ApprovalPolicy,
    checkpointer: BaseCheckpointSaver[str],
) -> CompiledStateGraph[AssistantState, None, AssistantState, AssistantState]:
    builder = StateGraph(AssistantState)
    _add_node(builder, "load_context", _trace_node(store, "load_context"))
    _add_node(builder, "triage", _triage_node(store, planner))
    _add_node(builder, "draft_plan", _draft_plan_node(store, planner, policy))
    _add_node(builder, "plan_approval", _plan_approval_node(store))
    _add_node(builder, "task_gate", _task_gate_node(store))
    _add_node(builder, "task_approval", _task_approval_node(store))
    _add_node(builder, "execute_task", _execute_task_node(store))
    _add_node(builder, "synthesize_response", _response_node(store, clarify=False))
    _add_node(builder, "clarify_response", _response_node(store, clarify=True))
    _add_node(builder, "rejected", _finish_node(store, rejected=True))
    _add_node(builder, "finished", _finish_node(store, rejected=False))

    builder.add_edge(START, "load_context")
    builder.add_edge("load_context", "triage")
    builder.add_conditional_edges(
        "triage",
        _triage_route,
        {"clarify": "clarify_response", "plan": "draft_plan"},
    )
    builder.add_conditional_edges(
        "draft_plan",
        _plan_route,
        {"approval": "plan_approval", "execute": "task_gate"},
    )
    builder.add_conditional_edges(
        "plan_approval",
        _approval_route,
        {"reject": "rejected", "execute": "task_gate"},
    )
    builder.add_conditional_edges(
        "task_gate",
        _task_gate_route(store),
        {
            "approval": "task_approval",
            "execute": "execute_task",
            "synthesize": "synthesize_response",
        },
    )
    builder.add_conditional_edges(
        "task_approval",
        _approval_route,
        {"reject": "rejected", "execute": "execute_task"},
    )
    builder.add_conditional_edges(
        "execute_task",
        _task_route,
        {"execute": "task_gate", "synthesize": "synthesize_response"},
    )
    builder.add_edge("clarify_response", "finished")
    builder.add_edge("synthesize_response", "finished")
    builder.add_edge("rejected", END)
    builder.add_edge("finished", END)
    return builder.compile(checkpointer=checkpointer, name="kotonoha_dynamic_assistant")


def _add_node(
    builder: StateGraph[AssistantState, None, AssistantState, AssistantState],
    node_key: str,
    node: Node,
) -> None:
    builder.add_node(node_key, cast(Any, node))


def _trace_node(store: AssistantStore, node_key: str) -> Node:
    def run(state: AssistantState) -> StateUpdate:
        store.begin_node(state, node_key=node_key)
        store.finish_node(state, node_key=node_key)
        return {}

    return run


def _triage_node(store: AssistantStore, planner: DeterministicAssistantPlanner) -> Node:
    def run(state: AssistantState) -> StateUpdate:
        store.begin_node(state, node_key="triage")
        content, has_materials, cloud_requested, previous_intent = store.source_context(state)
        decision = planner.triage(
            content,
            has_materials=has_materials,
            cloud_model_requested=cloud_requested,
            previous_intent=previous_intent,
        )
        store.finish_node(
            state,
            node_key="triage",
            output_summary={
                "route": decision.route.value,
                "intent": decision.intent.value,
                "rationale": decision.rationale,
            },
        )
        return {"route": decision.route.value, "intent": decision.intent.value}

    return run


def _draft_plan_node(
    store: AssistantStore,
    planner: DeterministicAssistantPlanner,
    policy: ApprovalPolicy,
) -> Node:
    def run(state: AssistantState) -> StateUpdate:
        store.begin_node(state, node_key="draft_plan")
        content, _has_materials, cloud_requested, _previous_intent = store.source_context(state)
        document_version_ids, evidence_chunk_ids = store.material_ids(state)
        decision = planner.triage(
            content,
            has_materials=bool(document_version_ids or evidence_chunk_ids),
            cloud_model_requested=cloud_requested,
            previous_intent=(AgentIntent(state["intent"]) if state["intent"] else None),
        )
        draft = planner.draft_plan(
            goal=content,
            decision=decision,
            document_version_ids=document_version_ids,
            evidence_chunk_ids=evidence_chunk_ids,
        )
        approval_required = policy.plan_approval_required(decision, draft.tasks)
        plan, revision, tasks = store.create_plan(
            state,
            draft=draft,
            approval_required=approval_required,
        )
        store.finish_node(
            state,
            node_key="draft_plan",
            output_summary={
                "plan_id": str(plan.id),
                "plan_revision_id": str(revision.id),
                "task_count": len(tasks),
                "approval_required": approval_required,
            },
        )
        return {
            "plan_id": str(plan.id),
            "plan_revision_id": str(revision.id),
            "task_ids": [str(item.id) for item in tasks],
        }

    return run


def _plan_approval_node(store: AssistantStore) -> Node:
    def run(state: AssistantState) -> StateUpdate:
        store.begin_node(state, node_key="plan_approval")
        approval = store.ensure_plan_approval(state, node_key="plan_approval")
        resume_payload = interrupt(
            {
                "approval_request_id": str(approval.id),
                "approval_type": approval.approval_type.value,
                "payload_sha256": approval.payload_sha256,
                "subject_manifest": approval.subject_manifest,
            }
        )
        resolution = store.resolve_plan_approval(
            state,
            node_key="plan_approval",
            resume_payload=resume_payload,
        )
        return {
            "plan_revision_id": str(resolution.plan_revision_id),
            "task_ids": [str(item) for item in resolution.task_ids],
            "current_task_index": 0,
            "approval_ids": [*state["approval_ids"], str(approval.id)],
            "rejected": resolution.rejected,
        }

    return run


def _execute_task_node(store: AssistantStore) -> Node:
    def run(state: AssistantState) -> StateUpdate:
        iteration = state["current_task_index"]
        store.begin_node(state, node_key="execute_task", iteration=iteration)
        result = store.execute_task(state)
        store.finish_node(
            state,
            node_key="execute_task",
            iteration=iteration,
            output_summary={
                "task_id": state["task_ids"][iteration],
                "task_result_id": str(result.id),
                "verification_status": result.verification_status.value,
            },
        )
        return {"current_task_index": iteration + 1}

    return run


def _task_gate_node(store: AssistantStore) -> Node:
    def run(state: AssistantState) -> StateUpdate:
        iteration = state["current_task_index"]
        store.begin_node(state, node_key="task_gate", iteration=iteration)
        store.finish_node(
            state,
            node_key="task_gate",
            iteration=iteration,
            output_summary={
                "task_available": iteration < len(state["task_ids"]),
                "approval_required": store.current_task_approval_required(state),
            },
        )
        return {}

    return run


def _task_approval_node(store: AssistantStore) -> Node:
    def run(state: AssistantState) -> StateUpdate:
        iteration = state["current_task_index"]
        store.begin_node(state, node_key="task_approval", iteration=iteration)
        approval = store.ensure_task_approval(state, node_key="task_approval")
        resume_payload = interrupt(
            {
                "approval_request_id": str(approval.id),
                "approval_type": approval.approval_type.value,
                "payload_sha256": approval.payload_sha256,
                "subject_manifest": approval.subject_manifest,
            }
        )
        resolved = store.resolve_task_approval(
            state,
            node_key="task_approval",
            resume_payload=resume_payload,
        )
        rejected = resolved.status.value == "rejected"
        return {
            "approval_ids": append_unique(state["approval_ids"], str(resolved.id)),
            "rejected": rejected,
        }

    return run


def _response_node(store: AssistantStore, *, clarify: bool) -> Node:
    node_key = "clarify_response" if clarify else "synthesize_response"

    def run(state: AssistantState) -> StateUpdate:
        store.begin_node(state, node_key=node_key)
        message = store.create_response(state, clarify=clarify)
        store.finish_node(
            state,
            node_key=node_key,
            output_summary={"response_message_id": str(message.id)},
        )
        return {"response_message_id": str(message.id)}

    return run


def _finish_node(store: AssistantStore, *, rejected: bool) -> Node:
    node_key = "rejected" if rejected else "finished"

    def run(state: AssistantState) -> StateUpdate:
        store.begin_node(state, node_key=node_key)
        store.finish_node(state, node_key=node_key, output_summary={"outcome": node_key})
        store.finish_run(state, rejected=rejected)
        return {"rejected": rejected}

    return run


def _triage_route(state: AssistantState) -> str:
    return "clarify" if state["route"] == AssistantRoute.CLARIFY.value else "plan"


def _plan_route(state: AssistantState) -> str:
    return (
        "approval"
        if state["route"] in {AssistantRoute.PLANNED.value, AssistantRoute.SPECIALIZED.value}
        else "execute"
    )


def _approval_route(state: AssistantState) -> str:
    return "reject" if state["rejected"] else "execute"


def _task_route(state: AssistantState) -> str:
    return "execute" if state["current_task_index"] < len(state["task_ids"]) else "synthesize"


def _task_gate_route(store: AssistantStore) -> Callable[[AssistantState], str]:
    def route(state: AssistantState) -> str:
        if state["current_task_index"] >= len(state["task_ids"]):
            return "synthesize"
        return "approval" if store.current_task_approval_required(state) else "execute"

    return route
