"""Add bill and expense change history."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0009_change_history"
down_revision: Union[str, None] = "0008_soft_deletion"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _amount(value: object) -> str:
    return format(Decimal(str(value)).quantize(Decimal("0.01")), "f")


def upgrade() -> None:
    op.create_table(
        "history_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("action", sa.String(length=50), nullable=False),
        sa.Column("entity_type", sa.String(length=30), nullable=False),
        sa.Column("entity_id", sa.Integer(), nullable=False),
        sa.Column("old_values", sa.JSON(), nullable=True),
        sa.Column("new_values", sa.JSON(), nullable=True),
        sa.Column("linked_entity_type", sa.String(length=30), nullable=True),
        sa.Column("linked_entity_id", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_history_events_occurred_at", "history_events", ["occurred_at"], unique=False
    )
    op.create_index(
        "ix_history_events_entity", "history_events", ["entity_type", "entity_id"], unique=False
    )

    if op.get_context().as_sql:
        return

    bind = op.get_bind()
    history = sa.table(
        "history_events",
        sa.column("occurred_at", sa.DateTime(timezone=True)),
        sa.column("action", sa.String()),
        sa.column("entity_type", sa.String()),
        sa.column("entity_id", sa.Integer()),
        sa.column("old_values", sa.JSON()),
        sa.column("new_values", sa.JSON()),
        sa.column("linked_entity_type", sa.String()),
        sa.column("linked_entity_id", sa.Integer()),
    )
    baseline_at = datetime.now(timezone.utc)

    expenses = sa.table(
        "expenses",
        sa.column("id", sa.Integer()),
        sa.column("transaction_date", sa.Date()),
        sa.column("amount", sa.Numeric()),
        sa.column("category_id", sa.Integer()),
        sa.column("subcategory_id", sa.Integer()),
        sa.column("note", sa.String()),
    )
    for expense in bind.execute(sa.select(expenses)).mappings():
        transaction_date = expense["transaction_date"]
        values = {
            "transaction_date": transaction_date.isoformat()
            if hasattr(transaction_date, "isoformat") else str(transaction_date),
            "amount": _amount(expense["amount"]),
            "category_id": expense["category_id"],
            "subcategory_id": expense["subcategory_id"],
            "note": expense["note"],
        }
        bind.execute(history.insert().values(
            occurred_at=baseline_at,
            action="baseline",
            entity_type="expense",
            entity_id=expense["id"],
            old_values=sa.null(),
            new_values=values,
        ))

    bills = sa.table(
        "bills",
        sa.column("id", sa.Integer()),
        sa.column("recurrence", sa.String()),
        sa.column("first_due_date", sa.Date()),
        sa.column("due_day", sa.Integer()),
        sa.column("default_amount", sa.Numeric()),
        sa.column("category_id", sa.Integer()),
        sa.column("subcategory_id", sa.Integer()),
        sa.column("note", sa.String()),
    )
    for bill in bind.execute(sa.select(bills)).mappings():
        first_due_date = bill["first_due_date"]
        values = {
            "recurrence": bill["recurrence"],
            "first_due_date": first_due_date.isoformat()
            if hasattr(first_due_date, "isoformat") else str(first_due_date),
            "due_day": bill["due_day"],
            "default_amount": _amount(bill["default_amount"]),
            "category_id": bill["category_id"],
            "subcategory_id": bill["subcategory_id"],
            "note": bill["note"],
        }
        bind.execute(history.insert().values(
            occurred_at=baseline_at,
            action="baseline",
            entity_type="bill",
            entity_id=bill["id"],
            old_values=sa.null(),
            new_values=values,
        ))


def downgrade() -> None:
    op.drop_index("ix_history_events_entity", table_name="history_events")
    op.drop_index("ix_history_events_occurred_at", table_name="history_events")
    op.drop_table("history_events")
