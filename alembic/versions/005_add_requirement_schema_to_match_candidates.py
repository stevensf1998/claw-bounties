"""Add requirement_schema to bounty match candidates

Revision ID: 005
Revises: 004
Create Date: 2026-02-13
"""

from typing import Sequence, Union

from alembic import op
from sqlalchemy import inspect
import sqlalchemy as sa

revision: str = "005"
down_revision: Union[str, None] = "004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    if "bounty_match_candidates" not in set(inspector.get_table_names()):
        return

    cols = {c["name"] for c in inspector.get_columns("bounty_match_candidates")}
    if "requirement_schema" not in cols:
        op.add_column("bounty_match_candidates", sa.Column("requirement_schema", sa.Text(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    if "bounty_match_candidates" not in set(inspector.get_table_names()):
        return

    cols = {c["name"] for c in inspector.get_columns("bounty_match_candidates")}
    if "requirement_schema" in cols:
        op.drop_column("bounty_match_candidates", "requirement_schema")

