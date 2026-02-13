"""Widen bounty match candidate text columns to avoid truncation

Revision ID: 004
Revises: 003
Create Date: 2026-02-13
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect, text

revision: str = "004"
down_revision: Union[str, None] = "003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    if "bounty_match_candidates" not in set(inspector.get_table_names()):
        return

    if bind.dialect.name == "postgresql":
        op.execute(text("ALTER TABLE bounty_match_candidates ALTER COLUMN agent_name TYPE VARCHAR(500)"))
        op.execute(text("ALTER TABLE bounty_match_candidates ALTER COLUMN job_offering TYPE VARCHAR(500)"))
    else:
        # Best-effort alter for SQLite/dev; no-op if unsupported by backend.
        with op.batch_alter_table("bounty_match_candidates") as batch_op:
            batch_op.alter_column("agent_name", existing_type=sa.String(length=200), type_=sa.String(length=500))
            batch_op.alter_column("job_offering", existing_type=sa.String(length=200), type_=sa.String(length=500))


def downgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    if "bounty_match_candidates" not in set(inspector.get_table_names()):
        return

    if bind.dialect.name == "postgresql":
        op.execute(text("ALTER TABLE bounty_match_candidates ALTER COLUMN agent_name TYPE VARCHAR(200)"))
        op.execute(text("ALTER TABLE bounty_match_candidates ALTER COLUMN job_offering TYPE VARCHAR(200)"))
    else:
        with op.batch_alter_table("bounty_match_candidates") as batch_op:
            batch_op.alter_column("agent_name", existing_type=sa.String(length=500), type_=sa.String(length=200))
            batch_op.alter_column("job_offering", existing_type=sa.String(length=500), type_=sa.String(length=200))

