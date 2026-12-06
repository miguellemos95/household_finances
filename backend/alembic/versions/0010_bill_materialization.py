"""Track recurring bill materialization progress."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0010_bill_materialization"
down_revision: Union[str, None] = "0009_change_history"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("bills", sa.Column("materialized_through", sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column("bills", "materialized_through")
