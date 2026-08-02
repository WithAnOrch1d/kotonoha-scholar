from typing import TypedDict

GRAPH_NAME = "revision_workflow"
GRAPH_VERSION = "revision-v1"


class RevisionWorkflowState(TypedDict):
    run_id: str
    project_id: str
    thread_id: str
    document_version_ids: list[str]
    evidence_chunk_ids: list[str]
    memory_ids: list[str]
    approval_ids: list[str]
    reflection_count: int
    max_reflections: int
    current_node: str
    rejected: bool
    needs_reflection: bool


def append_unique(values: list[str], value: str) -> list[str]:
    return values if value in values else [*values, value]
