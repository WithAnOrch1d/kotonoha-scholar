from collections.abc import Callable
from typing import Any, cast

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt

from kotonoha_api.domain.enums import ApprovalType, WorkflowMemoryKind
from kotonoha_api.workflows.contracts import RevisionWorkflowState, append_unique
from kotonoha_api.workflows.store import WorkflowStore
from kotonoha_api.workflows.tools import TOOL_ALLOWLIST, WorkflowToolExecutor

StateUpdate = dict[str, Any]
Node = Callable[[RevisionWorkflowState], StateUpdate]

MEMORY_KIND_BY_NODE = {
    "intake": WorkflowMemoryKind.PROJECT_FACT,
    "parse": WorkflowMemoryKind.RUN_HISTORY,
    "plan": WorkflowMemoryKind.PLAN,
    "extract_tasks": WorkflowMemoryKind.RUN_HISTORY,
    "retrieve": WorkflowMemoryKind.EVIDENCE_REFERENCE,
    "propose": WorkflowMemoryKind.RUN_HISTORY,
    "apply_changes": WorkflowMemoryKind.RUN_HISTORY,
    "export": WorkflowMemoryKind.RUN_HISTORY,
}


def build_revision_graph(
    *,
    store: WorkflowStore,
    tools: WorkflowToolExecutor,
    checkpointer: BaseCheckpointSaver[str],
) -> CompiledStateGraph[
    RevisionWorkflowState,
    None,
    RevisionWorkflowState,
    RevisionWorkflowState,
]:
    builder = StateGraph(RevisionWorkflowState)
    for node_key in TOOL_ALLOWLIST:
        _add_node(builder, node_key, _tool_node(store, tools, node_key))
    _add_node(
        builder,
        "cloud_scope_approval",
        _approval_node(store, "cloud_scope_approval", ApprovalType.CLOUD_SCOPE),
    )
    _add_node(
        builder,
        "plan_approval",
        _approval_node(store, "plan_approval", ApprovalType.PLAN),
    )
    _add_node(
        builder,
        "evidence_approval",
        _approval_node(store, "evidence_approval", ApprovalType.EVIDENCE),
    )
    _add_node(
        builder,
        "academic_approval",
        _approval_node(store, "academic_approval", ApprovalType.ACADEMIC_CLAIM),
    )
    _add_node(
        builder,
        "citation_approval",
        _approval_node(store, "citation_approval", ApprovalType.CITATION),
    )
    _add_node(
        builder,
        "structure_approval",
        _approval_node(store, "structure_approval", ApprovalType.STRUCTURAL_CHANGE),
    )
    _add_node(
        builder, "export_approval", _approval_node(store, "export_approval", ApprovalType.EXPORT)
    )
    _add_node(builder, "quality_review", _quality_review_node(store, tools))
    _add_node(builder, "rejected", _finish_node(store, rejected=True))
    _add_node(builder, "finished", _finish_node(store, rejected=False))

    builder.add_edge(START, "intake")
    builder.add_edge("intake", "cloud_scope_approval")
    _approval_edges(builder, "cloud_scope_approval", "parse")
    builder.add_edge("parse", "plan")
    builder.add_edge("plan", "plan_approval")
    _approval_edges(builder, "plan_approval", "extract_tasks")
    builder.add_edge("extract_tasks", "retrieve")
    builder.add_edge("retrieve", "evidence_approval")
    _approval_edges(builder, "evidence_approval", "propose")
    builder.add_edge("propose", "quality_review")
    builder.add_conditional_edges(
        "quality_review",
        _reflection_route,
        {"reflect": "propose", "continue": "academic_approval"},
    )
    _approval_edges(builder, "academic_approval", "citation_approval")
    _approval_edges(builder, "citation_approval", "structure_approval")
    _approval_edges(builder, "structure_approval", "apply_changes")
    builder.add_edge("apply_changes", "export_approval")
    _approval_edges(builder, "export_approval", "export")
    builder.add_edge("export", "finished")
    builder.add_edge("finished", END)
    builder.add_edge("rejected", END)
    return builder.compile(
        checkpointer=checkpointer,
        name="kotonoha_revision_workflow",
    )


def _add_node(
    builder: StateGraph[RevisionWorkflowState, None, RevisionWorkflowState, RevisionWorkflowState],
    node_key: str,
    node: Node,
) -> None:
    # LangGraph accepts partial state dictionaries, but its current overloads do not express it.
    builder.add_node(node_key, cast(Any, node))


def _tool_node(store: WorkflowStore, tools: WorkflowToolExecutor, node_key: str) -> Node:
    spec = TOOL_ALLOWLIST[node_key]

    def run(state: RevisionWorkflowState) -> StateUpdate:
        iteration = state["reflection_count"] if node_key == "propose" else 0
        store.begin_node(state, node_key=node_key, iteration=iteration)
        invocation = tools.execute(
            state,
            node_key=node_key,
            tool_name=spec.name,
            permission=spec.permission,
            iteration=iteration,
        )
        memory = store.remember(
            state,
            memory_key=f"{node_key}:{iteration}",
            kind=MEMORY_KIND_BY_NODE[node_key],
            content={
                "tool_invocation_id": str(invocation.id),
                "result": invocation.output_manifest,
            },
        )
        store.finish_node(
            state,
            node_key=node_key,
            iteration=iteration,
            output_summary={
                "tool_invocation_id": str(invocation.id),
                "memory_id": str(memory.id),
            },
        )
        return {
            "memory_ids": append_unique(state["memory_ids"], str(memory.id)),
            "current_node": node_key,
            "needs_reflection": False,
        }

    return run


def _approval_node(
    store: WorkflowStore,
    node_key: str,
    approval_type: ApprovalType,
) -> Node:
    def run(state: RevisionWorkflowState) -> StateUpdate:
        store.begin_node(state, node_key=node_key)
        approval = store.ensure_approval(
            state,
            node_key=node_key,
            approval_type=approval_type,
            subject_manifest=_approval_subject(store, state, approval_type),
        )
        resume_payload = interrupt(
            {
                "approval_request_id": str(approval.id),
                "approval_type": approval.approval_type.value,
                "sequence": approval.sequence,
                "payload_sha256": approval.payload_sha256,
                "subject_manifest": approval.subject_manifest,
            }
        )
        resolved = store.resolve_approval(
            state,
            node_key=node_key,
            approval_type=approval_type,
            resume_payload=resume_payload,
        )
        rejected = resolved.status.value == "rejected"
        return {
            "approval_ids": append_unique(state["approval_ids"], str(resolved.id)),
            "current_node": node_key,
            "rejected": rejected,
        }

    return run


def _quality_review_node(store: WorkflowStore, tools: WorkflowToolExecutor) -> Node:
    def run(state: RevisionWorkflowState) -> StateUpdate:
        iteration = state["reflection_count"]
        store.begin_node(state, node_key="quality_review", iteration=iteration)
        proposal = tools.output_for(state, node_key="propose", iteration=iteration)
        needs_reflection = bool(proposal.get("requires_reflection"))
        can_reflect = needs_reflection and iteration < state["max_reflections"]
        new_count = iteration + 1 if can_reflect else iteration
        memory = store.remember(
            state,
            memory_key=f"quality_review:{iteration}",
            kind=WorkflowMemoryKind.REFLECTION,
            content={
                "proposal_iteration": iteration,
                "requires_reflection": needs_reflection,
                "reflection_scheduled": can_reflect,
                "reflection_limit_reached": needs_reflection and not can_reflect,
            },
        )
        store.finish_node(
            state,
            node_key="quality_review",
            iteration=iteration,
            output_summary={
                "memory_id": str(memory.id),
                "reflection_scheduled": can_reflect,
            },
        )
        store.set_reflection_count(state, new_count)
        return {
            "memory_ids": append_unique(state["memory_ids"], str(memory.id)),
            "reflection_count": new_count,
            "current_node": "quality_review",
            "needs_reflection": can_reflect,
        }

    return run


def _finish_node(store: WorkflowStore, *, rejected: bool) -> Node:
    node_key = "rejected" if rejected else "finished"

    def run(state: RevisionWorkflowState) -> StateUpdate:
        store.begin_node(state, node_key=node_key)
        store.finish_node(
            state,
            node_key=node_key,
            output_summary={"outcome": node_key},
        )
        store.finish_run(state, rejected=rejected)
        return {"current_node": node_key, "rejected": rejected}

    return run


def _approval_subject(
    store: WorkflowStore,
    state: RevisionWorkflowState,
    approval_type: ApprovalType,
) -> dict[str, Any]:
    manifest = store.input_manifest(state)
    if approval_type == ApprovalType.CLOUD_SCOPE:
        return {
            "purpose": "revise_manuscript_from_reviewed_evidence",
            "cloud": manifest["cloud"],
            "evidence_chunks": manifest["evidence_chunks"],
        }
    if approval_type == ApprovalType.PLAN:
        return {"memory_ids": state["memory_ids"], "plan_required": True}
    if approval_type == ApprovalType.EVIDENCE:
        return {"evidence_chunks": manifest["evidence_chunks"]}
    if approval_type == ApprovalType.ACADEMIC_CLAIM:
        return {"memory_ids": state["memory_ids"], "claim_review_required": True}
    if approval_type == ApprovalType.CITATION:
        return {
            "evidence_chunks": manifest["evidence_chunks"],
            "citation_review_required": True,
        }
    if approval_type == ApprovalType.STRUCTURAL_CHANGE:
        return {
            "structural_change_expected": manifest["structural_change_expected"],
            "review_required_even_when_empty": True,
        }
    if approval_type == ApprovalType.EXPORT:
        return {
            "document_versions": manifest["document_versions"],
            "export_artifact_created": False,
        }
    raise AssertionError(f"unhandled approval type: {approval_type}")


def _approval_edges(
    builder: StateGraph[RevisionWorkflowState, None, RevisionWorkflowState, RevisionWorkflowState],
    source: str,
    continuation: str,
) -> None:
    builder.add_conditional_edges(
        source,
        _approval_route,
        {"continue": continuation, "reject": "rejected"},
    )


def _approval_route(state: RevisionWorkflowState) -> str:
    return "reject" if state["rejected"] else "continue"


def _reflection_route(state: RevisionWorkflowState) -> str:
    return "reflect" if state["needs_reflection"] else "continue"
