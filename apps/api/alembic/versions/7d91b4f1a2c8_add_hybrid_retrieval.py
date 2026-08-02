"""add hybrid evidence retrieval

Revision ID: 7d91b4f1a2c8
Revises: e65ce32a1f7b
Create Date: 2026-08-01 16:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from kotonoha_api.db.types import UTCDateTime

revision: str = "7d91b4f1a2c8"
down_revision: str | None = "e65ce32a1f7b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("content_blocks") as batch_op:
        batch_op.create_unique_constraint(
            "uq_content_blocks_id_version_project",
            ["id", "document_version_id", "project_id"],
        )

    op.create_table(
        "evidence_chunks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("document_version_id", sa.Uuid(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("index_version", sa.String(length=64), nullable=False),
        sa.Column("section_path", sa.JSON(), nullable=False),
        sa.Column("section_text", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("page_start", sa.Integer(), nullable=True),
        sa.Column("page_end", sa.Integer(), nullable=True),
        sa.Column("locator", sa.JSON(), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.CheckConstraint("ordinal >= 0", name="ck_evidence_chunks_ordinal_nonnegative"),
        sa.CheckConstraint(
            "length(content_sha256) = 64",
            name="ck_evidence_chunks_content_sha256_length",
        ),
        sa.CheckConstraint(
            "page_start IS NULL OR page_start >= 1",
            name="ck_evidence_chunks_page_start_positive",
        ),
        sa.CheckConstraint(
            "page_end IS NULL OR page_end >= page_start",
            name="ck_evidence_chunks_page_end_valid",
        ),
        sa.ForeignKeyConstraint(
            ["document_version_id", "document_id", "project_id"],
            [
                "document_versions.id",
                "document_versions.document_id",
                "document_versions.project_id",
            ],
            name="fk_evidence_chunks_version_document_project",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_evidence_chunks"),
        sa.UniqueConstraint("id", "project_id", name="uq_evidence_chunks_id_project"),
        sa.UniqueConstraint(
            "id",
            "document_version_id",
            "project_id",
            name="uq_evidence_chunks_id_version_project",
        ),
        sa.UniqueConstraint(
            "document_version_id",
            "index_version",
            "ordinal",
            name="uq_evidence_chunks_version_index_ordinal",
        ),
    )
    op.create_index(
        "ix_evidence_chunks_project_version",
        "evidence_chunks",
        ["project_id", "document_version_id", "index_version"],
    )

    op.create_table(
        "evidence_chunk_blocks",
        sa.Column("evidence_chunk_id", sa.Uuid(), nullable=False),
        sa.Column("content_block_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("document_version_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.CheckConstraint("position >= 0", name="ck_evidence_chunk_blocks_position_nonnegative"),
        sa.ForeignKeyConstraint(
            ["content_block_id", "document_version_id", "project_id"],
            [
                "content_blocks.id",
                "content_blocks.document_version_id",
                "content_blocks.project_id",
            ],
            name="fk_evidence_chunk_blocks_block_version_project",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["evidence_chunk_id", "document_version_id", "project_id"],
            [
                "evidence_chunks.id",
                "evidence_chunks.document_version_id",
                "evidence_chunks.project_id",
            ],
            name="fk_evidence_chunk_blocks_chunk_version_project",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "evidence_chunk_id", "content_block_id", name="pk_evidence_chunk_blocks"
        ),
        sa.UniqueConstraint(
            "evidence_chunk_id",
            "position",
            name="uq_evidence_chunk_blocks_chunk_position",
        ),
    )

    op.create_table(
        "chunk_embeddings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("document_version_id", sa.Uuid(), nullable=False),
        sa.Column("evidence_chunk_id", sa.Uuid(), nullable=False),
        sa.Column("model_id", sa.String(length=255), nullable=False),
        sa.Column("dimensions", sa.Integer(), nullable=False),
        sa.Column("vector", sa.LargeBinary(), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.CheckConstraint("dimensions > 0", name="ck_chunk_embeddings_dimensions_positive"),
        sa.CheckConstraint(
            "length(content_sha256) = 64",
            name="ck_chunk_embeddings_content_sha256_length",
        ),
        sa.ForeignKeyConstraint(
            ["evidence_chunk_id", "document_version_id", "project_id"],
            [
                "evidence_chunks.id",
                "evidence_chunks.document_version_id",
                "evidence_chunks.project_id",
            ],
            name="fk_chunk_embeddings_chunk_version_project",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_chunk_embeddings"),
        sa.UniqueConstraint(
            "evidence_chunk_id", "model_id", name="uq_chunk_embeddings_chunk_model"
        ),
    )
    op.create_index(
        "ix_chunk_embeddings_project_model",
        "chunk_embeddings",
        ["project_id", "model_id", "document_version_id"],
    )

    op.create_table(
        "retrieval_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("query_text", sa.Text(), nullable=False),
        sa.Column("query_sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "mode",
            sa.Enum(
                "keyword",
                "vector",
                "hybrid",
                name="retrieval_mode",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("model_id", sa.String(length=255), nullable=True),
        sa.Column("index_version", sa.String(length=64), nullable=False),
        sa.Column("top_k", sa.Integer(), nullable=False),
        sa.Column("filters", sa.JSON(), nullable=False),
        sa.Column("latency_ms", sa.Float(), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.CheckConstraint(
            "length(query_sha256) = 64",
            name="ck_retrieval_runs_query_sha256_length",
        ),
        sa.CheckConstraint("top_k >= 1", name="ck_retrieval_runs_top_k_positive"),
        sa.CheckConstraint("latency_ms >= 0", name="ck_retrieval_runs_latency_nonnegative"),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["research_projects.id"],
            name="fk_retrieval_runs_project",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_retrieval_runs"),
        sa.UniqueConstraint("id", "project_id", name="uq_retrieval_runs_id_project"),
    )
    op.create_index(
        "ix_retrieval_runs_project_created",
        "retrieval_runs",
        ["project_id", "created_at"],
    )

    op.create_table(
        "retrieval_hits",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("retrieval_run_id", sa.Uuid(), nullable=False),
        sa.Column("evidence_chunk_id", sa.Uuid(), nullable=False),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.Column("keyword_rank", sa.Integer(), nullable=True),
        sa.Column("keyword_score", sa.Float(), nullable=True),
        sa.Column("vector_rank", sa.Integer(), nullable=True),
        sa.Column("vector_score", sa.Float(), nullable=True),
        sa.Column("fusion_score", sa.Float(), nullable=False),
        sa.CheckConstraint("rank >= 1", name="ck_retrieval_hits_rank_positive"),
        sa.ForeignKeyConstraint(
            ["evidence_chunk_id", "project_id"],
            ["evidence_chunks.id", "evidence_chunks.project_id"],
            name="fk_retrieval_hits_chunk_project",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["retrieval_run_id", "project_id"],
            ["retrieval_runs.id", "retrieval_runs.project_id"],
            name="fk_retrieval_hits_run_project",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_retrieval_hits"),
        sa.UniqueConstraint(
            "retrieval_run_id", "evidence_chunk_id", name="uq_retrieval_hits_run_chunk"
        ),
        sa.UniqueConstraint("retrieval_run_id", "rank", name="uq_retrieval_hits_run_rank"),
    )
    op.create_index(
        "ix_retrieval_hits_project_run",
        "retrieval_hits",
        ["project_id", "retrieval_run_id"],
    )

    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        raise RuntimeError("Stage 5 FTS5 migration currently requires SQLite")
    op.execute(
        """
        CREATE VIRTUAL TABLE evidence_chunks_fts USING fts5(
            chunk_id UNINDEXED,
            project_id UNINDEXED,
            document_version_id UNINDEXED,
            index_version UNINDEXED,
            ordinal UNINDEXED,
            section_text,
            text,
            tokenize='trigram case_sensitive 0 remove_diacritics 1'
        )
        """
    )
    op.execute(
        """
        CREATE TRIGGER evidence_chunks_fts_insert AFTER INSERT ON evidence_chunks BEGIN
            INSERT INTO evidence_chunks_fts(
                chunk_id, project_id, document_version_id, index_version,
                ordinal, section_text, text
            ) VALUES (
                new.id, new.project_id, new.document_version_id,
                new.index_version, new.ordinal, new.section_text, new.text
            );
        END
        """
    )
    op.execute(
        """
        CREATE TRIGGER evidence_chunks_fts_delete AFTER DELETE ON evidence_chunks BEGIN
            DELETE FROM evidence_chunks_fts WHERE chunk_id = old.id;
        END
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS evidence_chunks_fts_delete")
    op.execute("DROP TRIGGER IF EXISTS evidence_chunks_fts_insert")
    op.execute("DROP TABLE IF EXISTS evidence_chunks_fts")
    op.drop_index("ix_retrieval_hits_project_run", table_name="retrieval_hits")
    op.drop_table("retrieval_hits")
    op.drop_index("ix_retrieval_runs_project_created", table_name="retrieval_runs")
    op.drop_table("retrieval_runs")
    op.drop_index("ix_chunk_embeddings_project_model", table_name="chunk_embeddings")
    op.drop_table("chunk_embeddings")
    op.drop_table("evidence_chunk_blocks")
    op.drop_index("ix_evidence_chunks_project_version", table_name="evidence_chunks")
    op.drop_table("evidence_chunks")
    with op.batch_alter_table("content_blocks") as batch_op:
        batch_op.drop_constraint(
            "uq_content_blocks_id_version_project",
            type_="unique",
        )
