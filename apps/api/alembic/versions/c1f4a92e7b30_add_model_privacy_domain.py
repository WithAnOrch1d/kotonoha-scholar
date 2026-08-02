"""add model provider privacy and audit domain

Revision ID: c1f4a92e7b30
Revises: 7d91b4f1a2c8
Create Date: 2026-08-01 18:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from kotonoha_api.db.types import UTCDateTime

revision: str = "c1f4a92e7b30"
down_revision: str | None = "7d91b4f1a2c8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


MODEL_PROVIDER = sa.Enum(
    "openai",
    "deepseek",
    name="model_provider",
    native_enum=False,
    create_constraint=True,
)


def upgrade() -> None:
    op.create_table(
        "prompt_templates",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("prompt_key", sa.String(length=160), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("system_prompt", sa.Text(), nullable=False),
        sa.Column("output_schema", sa.JSON(), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.CheckConstraint(
            "length(content_sha256) = 64",
            name="ck_prompt_templates_content_sha256_length",
        ),
        sa.CheckConstraint("version >= 1", name="ck_prompt_templates_version_positive"),
        sa.PrimaryKeyConstraint("id", name="pk_prompt_templates"),
        sa.UniqueConstraint("prompt_key", "version", name="uq_prompt_templates_key_version"),
    )

    op.create_table(
        "model_tasks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("provider", MODEL_PROVIDER, nullable=False),
        sa.Column("model", sa.String(length=255), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("instruction", sa.Text(), nullable=False),
        sa.Column("prompt_template_id", sa.Uuid(), nullable=False),
        sa.Column("material_manifest", sa.JSON(), nullable=False),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column("payload_bytes", sa.Integer(), nullable=False),
        sa.Column("estimated_input_tokens", sa.Integer(), nullable=False),
        sa.Column("estimated_cost_microusd", sa.BigInteger(), nullable=False),
        sa.Column("max_output_tokens", sa.Integer(), nullable=False),
        sa.Column("max_total_tokens", sa.Integer(), nullable=False),
        sa.Column("max_cost_microusd", sa.BigInteger(), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "draft",
                "authorized",
                "running",
                "succeeded",
                "refused",
                "failed",
                "revoked",
                name="model_task_status",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.CheckConstraint(
            "estimated_cost_microusd >= 0",
            name="ck_model_tasks_estimated_cost_microusd_nonnegative",
        ),
        sa.CheckConstraint(
            "estimated_input_tokens >= 1",
            name="ck_model_tasks_estimated_input_tokens_positive",
        ),
        sa.CheckConstraint(
            "max_cost_microusd IS NULL OR max_cost_microusd >= 1",
            name="ck_model_tasks_max_cost_microusd_positive",
        ),
        sa.CheckConstraint(
            "max_output_tokens >= 1", name="ck_model_tasks_max_output_tokens_positive"
        ),
        sa.CheckConstraint(
            "max_total_tokens >= 1", name="ck_model_tasks_max_total_tokens_positive"
        ),
        sa.CheckConstraint(
            "length(payload_sha256) = 64",
            name="ck_model_tasks_payload_sha256_length",
        ),
        sa.CheckConstraint("payload_bytes >= 1", name="ck_model_tasks_payload_bytes_positive"),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["research_projects.id"],
            name="fk_model_tasks_project",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["prompt_template_id"],
            ["prompt_templates.id"],
            name="fk_model_tasks_prompt_template_id_prompt_templates",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_model_tasks"),
        sa.UniqueConstraint("id", "project_id", name="uq_model_tasks_id_project"),
    )
    op.create_index("ix_model_tasks_project_created", "model_tasks", ["project_id", "created_at"])

    op.create_table(
        "consent_grants",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("model_task_id", sa.Uuid(), nullable=False),
        sa.Column("granted_by", sa.Uuid(), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("provider", MODEL_PROVIDER, nullable=False),
        sa.Column("model", sa.String(length=255), nullable=False),
        sa.Column("material_manifest", sa.JSON(), nullable=False),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column("granted_at", UTCDateTime(), nullable=False),
        sa.Column("revoked_at", UTCDateTime(), nullable=True),
        sa.CheckConstraint(
            "length(payload_sha256) = 64",
            name="ck_consent_grants_payload_sha256_length",
        ),
        sa.ForeignKeyConstraint(
            ["granted_by"],
            ["users.id"],
            name="fk_consent_grants_granted_by_users",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["model_task_id", "project_id"],
            ["model_tasks.id", "model_tasks.project_id"],
            name="fk_consent_grants_task_project",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_consent_grants"),
        sa.UniqueConstraint("id", "project_id", name="uq_consent_grants_id_project"),
        sa.UniqueConstraint("model_task_id", name="uq_consent_grants_task"),
    )
    op.create_index(
        "ix_consent_grants_project_granted",
        "consent_grants",
        ["project_id", "granted_at"],
    )

    op.create_table(
        "model_calls",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("model_task_id", sa.Uuid(), nullable=False),
        sa.Column("consent_grant_id", sa.Uuid(), nullable=False),
        sa.Column("prompt_template_id", sa.Uuid(), nullable=False),
        sa.Column("provider", MODEL_PROVIDER, nullable=False),
        sa.Column("model", sa.String(length=255), nullable=False),
        sa.Column("request_payload_sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "running",
                "succeeded",
                "refused",
                "failed",
                name="model_call_status",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("provider_request_id", sa.String(length=255), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("cached_input_tokens", sa.Integer(), nullable=True),
        sa.Column("cache_write_input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("reasoning_tokens", sa.Integer(), nullable=True),
        sa.Column("total_tokens", sa.Integer(), nullable=True),
        sa.Column("estimated_cost_microusd", sa.BigInteger(), nullable=True),
        sa.Column("latency_ms", sa.Float(), nullable=True),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("error_category", sa.String(length=80), nullable=True),
        sa.Column("error_code", sa.String(length=120), nullable=True),
        sa.Column("error_message", sa.String(length=300), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("started_at", UTCDateTime(), nullable=False),
        sa.Column("finished_at", UTCDateTime(), nullable=True),
        sa.CheckConstraint("attempt_count >= 0", name="ck_model_calls_attempt_count_nonnegative"),
        sa.CheckConstraint(
            "estimated_cost_microusd IS NULL OR estimated_cost_microusd >= 0",
            name="ck_model_calls_estimated_cost_microusd_nonnegative",
        ),
        sa.CheckConstraint(
            "latency_ms IS NULL OR latency_ms >= 0",
            name="ck_model_calls_latency_nonnegative",
        ),
        sa.CheckConstraint(
            "length(request_payload_sha256) = 64",
            name="ck_model_calls_request_payload_sha256_length",
        ),
        sa.ForeignKeyConstraint(
            ["consent_grant_id", "project_id"],
            ["consent_grants.id", "consent_grants.project_id"],
            name="fk_model_calls_consent_project",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["model_task_id", "project_id"],
            ["model_tasks.id", "model_tasks.project_id"],
            name="fk_model_calls_task_project",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["prompt_template_id"],
            ["prompt_templates.id"],
            name="fk_model_calls_prompt_template_id_prompt_templates",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_model_calls"),
        sa.UniqueConstraint("id", "project_id", name="uq_model_calls_id_project"),
        sa.UniqueConstraint("model_task_id", name="uq_model_calls_task"),
    )
    op.create_index("ix_model_calls_project_created", "model_calls", ["project_id", "created_at"])

    op.create_table(
        "model_call_attempts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("model_call_id", sa.Uuid(), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "succeeded",
                "retryable_error",
                "final_error",
                name="model_attempt_status",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("provider_request_id", sa.String(length=255), nullable=True),
        sa.Column("latency_ms", sa.Float(), nullable=False),
        sa.Column("retry_delay_ms", sa.Integer(), nullable=False),
        sa.Column("error_category", sa.String(length=80), nullable=True),
        sa.Column("error_code", sa.String(length=120), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.CheckConstraint(
            "attempt_number >= 1",
            name="ck_model_call_attempts_attempt_number_positive",
        ),
        sa.CheckConstraint("latency_ms >= 0", name="ck_model_call_attempts_latency_nonnegative"),
        sa.CheckConstraint(
            "retry_delay_ms >= 0",
            name="ck_model_call_attempts_retry_delay_nonnegative",
        ),
        sa.ForeignKeyConstraint(
            ["model_call_id", "project_id"],
            ["model_calls.id", "model_calls.project_id"],
            name="fk_model_call_attempts_call_project",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_model_call_attempts"),
        sa.UniqueConstraint(
            "model_call_id",
            "attempt_number",
            name="uq_model_call_attempts_call_number",
        ),
    )
    op.create_index(
        "ix_model_call_attempts_project_call",
        "model_call_attempts",
        ["project_id", "model_call_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_model_call_attempts_project_call", table_name="model_call_attempts")
    op.drop_table("model_call_attempts")
    op.drop_index("ix_model_calls_project_created", table_name="model_calls")
    op.drop_table("model_calls")
    op.drop_index("ix_consent_grants_project_granted", table_name="consent_grants")
    op.drop_table("consent_grants")
    op.drop_index("ix_model_tasks_project_created", table_name="model_tasks")
    op.drop_table("model_tasks")
    op.drop_table("prompt_templates")
