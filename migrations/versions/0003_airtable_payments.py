"""Airtable payments, payment-to-call matches, review items, prospect phone.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-11
"""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("calls", sa.Column("prospect_phone", sa.String(40)))

    op.create_table(
        "payments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("airtable_record_id", sa.String(40), nullable=False, unique=True),
        sa.Column("email", sa.String(320)),
        sa.Column("email_normalized", sa.String(320)),
        sa.Column("phone", sa.String(60)),
        sa.Column("phone_normalized", sa.String(20)),
        sa.Column("name", sa.String(300)),
        sa.Column("amount", sa.Numeric(14, 2)),
        sa.Column("product", sa.String(300)),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("synced_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_payments_email_normalized", "payments", ["email_normalized"])
    op.create_index("ix_payments_phone_normalized", "payments", ["phone_normalized"])
    op.create_index("ix_payments_paid_at", "payments", ["paid_at"])

    op.create_table(
        "deal_matches",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("payment_id", sa.Integer(), sa.ForeignKey("payments.id", ondelete="CASCADE"), nullable=False),
        sa.Column("call_id", sa.Integer(), sa.ForeignKey("calls.id", ondelete="CASCADE"), nullable=False),
        sa.Column("method", sa.String(20), nullable=False),
        sa.Column("confidence", sa.String(10), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("reviewed_by", sa.String(64)),
        sa.Column("reviewed_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("payment_id", "call_id", name="uq_deal_matches_payment_call"),
    )
    op.create_index("ix_deal_matches_payment_id", "deal_matches", ["payment_id"])
    op.create_index("ix_deal_matches_call_id", "deal_matches", ["call_id"])
    op.create_index("ix_deal_matches_status", "deal_matches", ["status"])

    op.create_table(
        "review_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("call_id", sa.Integer(), sa.ForeignKey("calls.id", ondelete="CASCADE"), nullable=False),
        sa.Column("match_id", sa.Integer(), sa.ForeignKey("deal_matches.id", ondelete="CASCADE")),
        sa.Column("resolved", sa.Boolean(), nullable=False),
        sa.Column("resolution", sa.String(200)),
        sa.Column("slack_channel", sa.String(32)),
        sa.Column("slack_ts", sa.String(32)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("kind", "call_id", "match_id", name="uq_review_items_kind_call_match"),
    )
    op.create_index("ix_review_items_call_id", "review_items", ["call_id"])
    op.create_index("ix_review_items_resolved", "review_items", ["resolved"])


def downgrade() -> None:
    op.drop_table("review_items")
    op.drop_table("deal_matches")
    op.drop_table("payments")
    op.drop_column("calls", "prospect_phone")
