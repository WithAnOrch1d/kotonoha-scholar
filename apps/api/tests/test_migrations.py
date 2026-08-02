from pathlib import Path

from conftest import alembic_config
from sqlalchemy import create_engine, inspect, text

from alembic import command

DOMAIN_TABLES = {
    "users",
    "research_projects",
    "artifacts",
    "documents",
    "document_versions",
    "content_blocks",
    "document_annotations",
    "document_parses",
    "parse_jobs",
    "evidence_chunks",
    "evidence_chunk_blocks",
    "chunk_embeddings",
    "retrieval_runs",
    "retrieval_hits",
    "evidence_chunks_fts",
    "prompt_templates",
    "model_tasks",
    "consent_grants",
    "model_calls",
    "model_call_attempts",
    "conversation_threads",
    "conversation_messages",
    "workflow_runs",
    "workflow_node_runs",
    "approval_requests",
    "workflow_memories",
    "tool_invocations",
    "agent_plans",
    "plan_revisions",
    "agent_tasks",
    "task_dependencies",
    "task_results",
    "literature_records",
    "literature_sources",
    "zotero_sync_states",
    "external_search_runs",
    "external_search_hits",
    "download_candidates",
}


def test_migration_upgrades_fresh_database_and_matches_metadata(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'migration.db'}"
    config = alembic_config(database_url)

    command.upgrade(config, "head")
    engine = create_engine(database_url)
    try:
        assert DOMAIN_TABLES.issubset(inspect(engine).get_table_names())
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT version_num FROM alembic_version")) == (
                "f6bf62d536aa"
            )
    finally:
        engine.dispose()

    command.check(config)


def test_migration_can_downgrade_to_empty_domain(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'downgrade.db'}"
    config = alembic_config(database_url)
    command.upgrade(config, "head")

    command.downgrade(config, "base")

    engine = create_engine(database_url)
    try:
        assert DOMAIN_TABLES.isdisjoint(inspect(engine).get_table_names())
    finally:
        engine.dispose()
