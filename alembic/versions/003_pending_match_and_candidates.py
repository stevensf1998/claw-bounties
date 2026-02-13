"""Add pending_match support and candidate provider table

Revision ID: 003
Revises: 002
Create Date: 2026-02-12
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect, text

revision: str = "003"
down_revision: Union[str, None] = "002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)

    # widen status column to avoid unexpected truncation with pending_match
    op.execute(text("ALTER TABLE bounties ALTER COLUMN status TYPE VARCHAR(30)"))

    tables = set(inspector.get_table_names())
    if "bounty_match_candidates" not in tables:
        op.create_table(
            "bounty_match_candidates",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("bounty_id", sa.Integer(), nullable=False),
            sa.Column("agent_wallet", sa.String(length=42), nullable=False),
            sa.Column("agent_name", sa.String(length=200), nullable=True),
            sa.Column("job_offering", sa.String(length=200), nullable=False),
            sa.Column("score", sa.Float(), nullable=False),
            sa.Column("reason", sa.String(length=500), nullable=True),
            sa.Column("discovered_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )

    idx = {i["name"] for i in inspector.get_indexes("bounty_match_candidates")}
    if "ix_bounty_match_candidates_id" not in idx:
        op.create_index("ix_bounty_match_candidates_id", "bounty_match_candidates", ["id"], unique=False)
    if "ix_bounty_match_candidates_bounty_id" not in idx:
        op.create_index("ix_bounty_match_candidates_bounty_id", "bounty_match_candidates", ["bounty_id"], unique=False)
    if "ix_bounty_match_candidates_agent_wallet" not in idx:
        op.create_index("ix_bounty_match_candidates_agent_wallet", "bounty_match_candidates", ["agent_wallet"], unique=False)
    if "ix_bounty_match_candidates_discovered_at" not in idx:
        op.create_index(
            "ix_bounty_match_candidates_discovered_at",
            "bounty_match_candidates",
            ["discovered_at"],
            unique=False,
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    tables = set(inspector.get_table_names())
    if "bounty_match_candidates" in tables:
        idx = {i["name"] for i in inspector.get_indexes("bounty_match_candidates")}
        if "ix_bounty_match_candidates_discovered_at" in idx:
            op.drop_index("ix_bounty_match_candidates_discovered_at", table_name="bounty_match_candidates")
        if "ix_bounty_match_candidates_agent_wallet" in idx:
            op.drop_index("ix_bounty_match_candidates_agent_wallet", table_name="bounty_match_candidates")
        if "ix_bounty_match_candidates_bounty_id" in idx:
            op.drop_index("ix_bounty_match_candidates_bounty_id", table_name="bounty_match_candidates")
        if "ix_bounty_match_candidates_id" in idx:
            op.drop_index("ix_bounty_match_candidates_id", table_name="bounty_match_candidates")
        op.drop_table("bounty_match_candidates")

