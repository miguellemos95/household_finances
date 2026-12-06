"""Add soft-deletion metadata."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0008_soft_deletion"
down_revision: Union[str, None] = "0007_editing"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "expenses",
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "bills",
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    with op.batch_alter_table("expenses") as batch:
        batch.drop_column("deleted_at")
    with op.batch_alter_table("bills") as batch:
        batch.drop_column("deleted_at")
