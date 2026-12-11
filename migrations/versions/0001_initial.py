"""Initial schema: reps, calls, participants, transcripts, analyses.

Revision ID: 0001
Revises:
Create Date: 2026-12-11
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "reps",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("google_email", sa.String(320), nullable=False, unique=True),
        sa.Column("slack_user_id", sa.String(32)),
        sa.Column("role", sa.String(20), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("takes_calls", sa.Boolean(), nullable=False),
    )
    op.create_table(
        "calls",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("conference_record", sa.String(200), nullable=False, unique=True),
        sa.Column("meeting_code", sa.String(50)),
        sa.Column("calendar_event_id", sa.String(200)),
        sa.Column("rep_id", sa.Integer(), sa.ForeignKey("reps.id")),
        sa.Column("title", sa.String(500)),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("duration_sec", sa.Integer()),
        sa.Column("recording_file_id", sa.String(200)),
        sa.Column("recording_url", sa.Text()),
        sa.Column("transcript_source", sa.String(20)),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("status_reason", sa.Text()),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_calls_status", "calls", ["status"])
    op.create_index("ix_calls_started_at", "calls", ["started_at"])
    op.create_index("ix_calls_rep_id", "calls", ["rep_id"])
    op.create_table(
        "call_participants",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("call_id", sa.Integer(), sa.ForeignKey("calls.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(300)),
        sa.Column("email", sa.String(320)),
        sa.Column("is_internal", sa.Boolean(), nullable=False),
        sa.Column("source", sa.String(20), nullable=False),
    )
    op.create_index("ix_call_participants_call_id", "call_participants", ["call_id"])
    op.create_index("ix_call_participants_email", "call_participants", ["email"])
    op.create_table(
        "transcripts",
        sa.Column("call_id", sa.Integer(), sa.ForeignKey("calls.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("segments", postgresql.JSONB(), nullable=False),
        sa.Column("full_text", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_table(
        "call_analyses",
        sa.Column("call_id", sa.Integer(), sa.ForeignKey("calls.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("is_sales_call", sa.Boolean(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("prospect_name", sa.String(300)),
        sa.Column("prospect_company", sa.String(300)),
        sa.Column("prospect_email", sa.String(320)),
        sa.Column("ai_outcome", sa.String(30), nullable=False),
        sa.Column("outcome_evidence", sa.Text()),
        sa.Column("primary_objection_category", sa.String(30), nullable=False),
        sa.Column("objections", postgresql.JSONB(), nullable=False),
        sa.Column("not_closed_reasons", postgresql.JSONB(), nullable=False),
        sa.Column("next_steps", postgresql.JSONB(), nullable=False),
        sa.Column("model", sa.String(100), nullable=False),
        sa.Column("prompt_version", sa.String(20), nullable=False),
        sa.Column("analyzed_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_call_analyses_ai_outcome", "call_analyses", ["ai_outcome"])
    op.create_index(
        "ix_call_analyses_primary_objection_category", "call_analyses", ["primary_objection_category"]
    )


def downgrade() -> None:
    op.drop_table("call_analyses")
    op.drop_table("transcripts")
    op.drop_table("call_participants")
    op.drop_table("calls")
    op.drop_table("reps")
