"""Question bot: call card location, Q&A thread history, transcript full-text index.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-11
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("calls", sa.Column("slack_channel", sa.String(32)))
    op.add_column("calls", sa.Column("slack_ts", sa.String(32)))
    op.create_index("ix_calls_slack_ts", "calls", ["slack_ts"])

    op.create_table(
        "qa_turns",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("channel", sa.String(32), nullable=False),
        sa.Column("thread_ts", sa.String(32), nullable=False),
        sa.Column("slack_user_id", sa.String(32)),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("answer", sa.Text(), nullable=False),
        sa.Column("source_call_ids", postgresql.JSONB(), nullable=False),
        sa.Column("model", sa.String(100)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_qa_turns_thread_ts", "qa_turns", ["thread_ts"])

    # Must match the expression used by search_transcripts in app/qa/tools.py.
    op.execute("CREATE INDEX ix_transcripts_fts ON transcripts USING gin (to_tsvector('english', full_text))")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_transcripts_fts")
    op.drop_table("qa_turns")
    op.drop_index("ix_calls_slack_ts", "calls")
    op.drop_column("calls", "slack_ts")
    op.drop_column("calls", "slack_channel")
