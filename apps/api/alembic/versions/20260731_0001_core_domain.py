"""Create the stage 2 ownership and document domain.

Revision ID: 20260731_0001
Revises:
Create Date: 2026-07-31 19:20:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20260731_0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("display_name", sa.String(length=200), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
    )
    op.create_table(
        "research_projects",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=300), nullable=False),
        sa.Column(
            "kind",
            sa.Enum(
                "journal_article",
                "thesis",
                name="project_kind",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(
                "active",
                "archived",
                name="project_status",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_research_projects_owner_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_research_projects")),
        sa.UniqueConstraint("id", "owner_id", name="uq_research_projects_id_owner"),
    )
    op.create_index(
        "ix_research_projects_owner_status",
        "research_projects",
        ["owner_id", "status"],
        unique=False,
    )
    op.create_table(
        "artifacts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("original_name", sa.String(length=512), nullable=False),
        sa.Column("media_type", sa.String(length=255), nullable=False),
        sa.Column(
            "role",
            sa.Enum(
                "manuscript",
                "feedback",
                "reference",
                "source_text",
                "export",
                "other",
                name="artifact_role",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("storage_key", sa.String(length=160), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("byte_size >= 0", name=op.f("ck_artifacts_byte_size_nonnegative")),
        sa.CheckConstraint("length(sha256) = 64", name=op.f("ck_artifacts_sha256_length")),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["research_projects.id"],
            name=op.f("fk_artifacts_project_id_research_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_artifacts")),
        sa.UniqueConstraint("id", "project_id", name="uq_artifacts_id_project"),
        sa.UniqueConstraint("project_id", "sha256", name="uq_artifacts_project_sha256"),
    )
    op.create_index("ix_artifacts_project_role", "artifacts", ["project_id", "role"], unique=False)
    op.create_table(
        "documents",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column(
            "format",
            sa.Enum(
                "docx",
                "latex",
                "pdf",
                "text",
                "image",
                "other",
                name="document_format",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("language_code", sa.String(length=35), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["research_projects.id"],
            name=op.f("fk_documents_project_id_research_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_documents")),
        sa.UniqueConstraint("id", "project_id", name="uq_documents_id_project"),
    )
    op.create_index(
        "ix_documents_project_format", "documents", ["project_id", "format"], unique=False
    )
    op.create_table(
        "document_versions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("parent_version_id", sa.Uuid(), nullable=True),
        sa.Column("artifact_id", sa.Uuid(), nullable=True),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("change_summary", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "length(content_sha256) = 64",
            name=op.f("ck_document_versions_content_sha256_length"),
        ),
        sa.CheckConstraint(
            "version_number >= 1", name=op.f("ck_document_versions_version_number_positive")
        ),
        sa.ForeignKeyConstraint(
            ["artifact_id", "project_id"],
            ["artifacts.id", "artifacts.project_id"],
            name="fk_document_versions_artifact_project",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["document_id", "project_id"],
            ["documents.id", "documents.project_id"],
            name="fk_document_versions_document_project",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["parent_version_id", "document_id", "project_id"],
            [
                "document_versions.id",
                "document_versions.document_id",
                "document_versions.project_id",
            ],
            name="fk_document_versions_parent_document_project",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_versions")),
        sa.UniqueConstraint(
            "document_id", "version_number", name="uq_document_versions_document_number"
        ),
        sa.UniqueConstraint(
            "id",
            "document_id",
            "project_id",
            name="uq_document_versions_id_document_project",
        ),
        sa.UniqueConstraint("id", "project_id", name="uq_document_versions_id_project"),
    )
    op.create_index(
        "ix_document_versions_project_document",
        "document_versions",
        ["project_id", "document_id"],
        unique=False,
    )
    op.create_table(
        "content_blocks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("document_version_id", sa.Uuid(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column(
            "kind",
            sa.Enum(
                "heading",
                "paragraph",
                "table",
                "image",
                "footnote",
                "textbox",
                "field",
                "page",
                "other",
                name="block_kind",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("text", sa.Text(), nullable=True),
        sa.Column("page_number", sa.Integer(), nullable=True),
        sa.Column("locator", sa.JSON(), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "length(content_sha256) = 64", name=op.f("ck_content_blocks_content_sha256_length")
        ),
        sa.CheckConstraint("ordinal >= 0", name=op.f("ck_content_blocks_ordinal_nonnegative")),
        sa.CheckConstraint(
            "page_number IS NULL OR page_number >= 1",
            name=op.f("ck_content_blocks_page_number_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["document_version_id", "project_id"],
            ["document_versions.id", "document_versions.project_id"],
            name="fk_content_blocks_version_project",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_content_blocks")),
        sa.UniqueConstraint(
            "document_version_id", "ordinal", name="uq_content_blocks_version_ordinal"
        ),
    )
    op.create_index(
        "ix_content_blocks_project_version",
        "content_blocks",
        ["project_id", "document_version_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_content_blocks_project_version", table_name="content_blocks")
    op.drop_table("content_blocks")
    op.drop_index("ix_document_versions_project_document", table_name="document_versions")
    op.drop_table("document_versions")
    op.drop_index("ix_documents_project_format", table_name="documents")
    op.drop_table("documents")
    op.drop_index("ix_artifacts_project_role", table_name="artifacts")
    op.drop_table("artifacts")
    op.drop_index("ix_research_projects_owner_status", table_name="research_projects")
    op.drop_table("research_projects")
    op.drop_table("users")
