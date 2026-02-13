"""Add price and price_type to bounty match candidates

Revision ID: 006
Revises: 005
Create Date: 2026-02-13
"""

from typing import Sequence, Union

from alembic import op
from sqlalchemy import inspect
import sqlalchemy as sa

revision: str = "006"
down_revision: Union[str, None] = "005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    if "bounty_match_candidates" not in set(inspector.get_table_names()):
        return

    cols = {c["name"] for c in inspector.get_columns("bounty_match_candidates")}
    if "price" not in cols:
        op.add_column("bounty_match_candidates", sa.Column("price", sa.Float(), nullable=True))
    if "price_type" not in cols:
        op.add_column("bounty_match_candidates", sa.Column("price_type", sa.String(50), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    if "bounty_match_candidates" not in set(inspector.get_table_names()):
        return

    cols = {c["name"] for c in inspector.get_columns("bounty_match_candidates")}
    if "price_type" in cols:
        op.drop_column("bounty_match_candidates", "price_type")
    if "price" in cols:
        op.drop_column("bounty_match_candidates", "price")

