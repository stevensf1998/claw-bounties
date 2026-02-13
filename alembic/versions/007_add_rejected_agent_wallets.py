"""Add rejected_agent_wallets to bounties

Revision ID: 007
Revises: 006
Create Date: 2026-02-13
"""

from typing import Sequence, Union

from alembic import op
from sqlalchemy import inspect
import sqlalchemy as sa

revision: str = "007"
down_revision: Union[str, None] = "006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    cols = {c["name"] for c in inspector.get_columns("bounties")}
    if "rejected_agent_wallets" not in cols:
        op.add_column("bounties", sa.Column("rejected_agent_wallets", sa.Text(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    cols = {c["name"] for c in inspector.get_columns("bounties")}
    if "rejected_agent_wallets" in cols:
        op.drop_column("bounties", "rejected_agent_wallets")

