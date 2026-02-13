"""Add bounty email fields and ACP job records

Revision ID: 002
Revises: 001
Create Date: 2026-02-12
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


revision: str = "002"
down_revision: Union[str, None] = "001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)

    bounty_cols = {c["name"] for c in inspector.get_columns("bounties")}
    if "poster_email" not in bounty_cols:
        op.add_column("bounties", sa.Column("poster_email", sa.String(length=320), nullable=True))
    if "claimed_by_agent_wallet" not in bounty_cols:
        op.add_column("bounties", sa.Column("claimed_by_agent_wallet", sa.String(length=42), nullable=True))
    if "last_match_signature" not in bounty_cols:
        op.add_column("bounties", sa.Column("last_match_signature", sa.String(length=128), nullable=True))
    if "last_notified_at" not in bounty_cols:
        op.add_column("bounties", sa.Column("last_notified_at", sa.DateTime(timezone=True), nullable=True))

    bounty_idx = {i["name"] for i in inspector.get_indexes("bounties")}
    if "ix_bounties_poster_email" not in bounty_idx:
        op.create_index("ix_bounties_poster_email", "bounties", ["poster_email"], unique=False)
    if "ix_bounties_claimed_by_agent_wallet" not in bounty_idx:
        op.create_index("ix_bounties_claimed_by_agent_wallet", "bounties", ["claimed_by_agent_wallet"], unique=False)

    tables = set(inspector.get_table_names())
    if "acp_job_records" not in tables:
        op.create_table(
            "acp_job_records",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("bounty_id", sa.Integer(), nullable=False),
            sa.Column("agent_wallet", sa.String(length=42), nullable=False),
            sa.Column("acp_job_id", sa.String(length=100), nullable=False),
            sa.Column("job_offering", sa.String(length=200), nullable=True),
            sa.Column("status", sa.String(length=32), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )

    acp_idx = {i["name"] for i in inspector.get_indexes("acp_job_records")}
    if "ix_acp_job_records_id" not in acp_idx:
        op.create_index("ix_acp_job_records_id", "acp_job_records", ["id"], unique=False)
    if "ix_acp_job_records_bounty_id" not in acp_idx:
        op.create_index("ix_acp_job_records_bounty_id", "acp_job_records", ["bounty_id"], unique=False)
    if "ix_acp_job_records_agent_wallet" not in acp_idx:
        op.create_index("ix_acp_job_records_agent_wallet", "acp_job_records", ["agent_wallet"], unique=False)
    if "ix_acp_job_records_acp_job_id" not in acp_idx:
        op.create_index("ix_acp_job_records_acp_job_id", "acp_job_records", ["acp_job_id"], unique=False)
    if "ix_acp_job_records_status" not in acp_idx:
        op.create_index("ix_acp_job_records_status", "acp_job_records", ["status"], unique=False)
    if "ix_acp_job_records_created_at" not in acp_idx:
        op.create_index("ix_acp_job_records_created_at", "acp_job_records", ["created_at"], unique=False)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)

    tables = set(inspector.get_table_names())
    if "acp_job_records" in tables:
        acp_idx = {i["name"] for i in inspector.get_indexes("acp_job_records")}
        if "ix_acp_job_records_created_at" in acp_idx:
            op.drop_index("ix_acp_job_records_created_at", table_name="acp_job_records")
        if "ix_acp_job_records_status" in acp_idx:
            op.drop_index("ix_acp_job_records_status", table_name="acp_job_records")
        if "ix_acp_job_records_acp_job_id" in acp_idx:
            op.drop_index("ix_acp_job_records_acp_job_id", table_name="acp_job_records")
        if "ix_acp_job_records_agent_wallet" in acp_idx:
            op.drop_index("ix_acp_job_records_agent_wallet", table_name="acp_job_records")
        if "ix_acp_job_records_bounty_id" in acp_idx:
            op.drop_index("ix_acp_job_records_bounty_id", table_name="acp_job_records")
        if "ix_acp_job_records_id" in acp_idx:
            op.drop_index("ix_acp_job_records_id", table_name="acp_job_records")
        op.drop_table("acp_job_records")

    bounty_idx = {i["name"] for i in inspector.get_indexes("bounties")}
    if "ix_bounties_claimed_by_agent_wallet" in bounty_idx:
        op.drop_index("ix_bounties_claimed_by_agent_wallet", table_name="bounties")
    if "ix_bounties_poster_email" in bounty_idx:
        op.drop_index("ix_bounties_poster_email", table_name="bounties")

    bounty_cols = {c["name"] for c in inspector.get_columns("bounties")}
    if "last_notified_at" in bounty_cols:
        op.drop_column("bounties", "last_notified_at")
    if "last_match_signature" in bounty_cols:
        op.drop_column("bounties", "last_match_signature")
    if "claimed_by_agent_wallet" in bounty_cols:
        op.drop_column("bounties", "claimed_by_agent_wallet")
    if "poster_email" in bounty_cols:
        op.drop_column("bounties", "poster_email")

