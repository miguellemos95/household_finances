"""Add bill occurrence edit snapshots."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0007_editing"
down_revision: Union[str, None] = "0006_notes_classifications"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _occurrences_table(*, constrained: bool) -> sa.Table:
    metadata = sa.MetaData()
    for name in ("bills", "expenses", "categories", "subcategories"):
        sa.Table(name, metadata, sa.Column("id", sa.Integer(), primary_key=True))
    category_fk = (
        [sa.ForeignKey("categories.id", name="fk_bill_occurrences_category")]
        if constrained else []
    )
    subcategory_fk = (
        [sa.ForeignKey("subcategories.id", name="fk_bill_occurrences_subcategory")]
        if constrained else []
    )
    table = sa.Table(
        "bill_occurrences", metadata,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("bill_id", sa.Integer(), sa.ForeignKey("bills.id"), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("paid_amount", sa.Numeric(12, 2)),
        sa.Column("paid_date", sa.Date()),
        sa.Column("expense_id", sa.Integer(), sa.ForeignKey("expenses.id"), unique=True),
        sa.Column("category_id", sa.Integer(), *category_fk, nullable=not constrained),
        sa.Column("subcategory_id", sa.Integer(), *subcategory_fk),
        sa.Column("note", sa.String(50)),
        sa.Column("original_due_date", sa.Date()),
        sa.UniqueConstraint("bill_id", "due_date", name="uq_bill_occurrences_bill_due"),
        sa.CheckConstraint("amount > 0", name="ck_bill_occurrences_amount_positive"),
        sa.CheckConstraint(
            "paid_amount IS NULL OR paid_amount > 0",
            name="ck_bill_occurrences_paid_amount_positive",
        ),
        sa.CheckConstraint(
            "(status IN ('pending', 'overdue') AND paid_amount IS NULL AND paid_date IS NULL) OR "
            "(status = 'paid' AND paid_amount IS NOT NULL AND paid_date IS NOT NULL)",
            name="ck_bill_occurrences_status",
        ),
    )
    if constrained:
        table.append_constraint(sa.CheckConstraint(
            "note IS NULL OR length(note) <= 50", name="ck_bill_occurrences_note_length"
        ))
    # Explicit indexes are retained by Alembic's SQLite batch copy.
    sa.Index("ix_bill_occurrences_due_date", table.c.due_date)
    sa.Index("ix_bill_occurrences_paid_date", table.c.paid_date)
    return table


def upgrade() -> None:
    op.add_column("bill_occurrences", sa.Column("category_id", sa.Integer(), nullable=True))
    op.add_column("bill_occurrences", sa.Column("subcategory_id", sa.Integer(), nullable=True))
    op.add_column("bill_occurrences", sa.Column("note", sa.String(50), nullable=True))
    op.add_column("bill_occurrences", sa.Column("original_due_date", sa.Date(), nullable=True))
    op.execute(
        "UPDATE bill_occurrences "
        "SET category_id = (SELECT category_id FROM bills WHERE bills.id = bill_occurrences.bill_id), "
        "subcategory_id = (SELECT subcategory_id FROM bills WHERE bills.id = bill_occurrences.bill_id), "
        "note = (SELECT note FROM bills WHERE bills.id = bill_occurrences.bill_id)"
    )
    with op.batch_alter_table(
        "bill_occurrences", copy_from=_occurrences_table(constrained=False)
    ) as batch:
        batch.alter_column("category_id", existing_type=sa.Integer(), nullable=False)
        batch.create_foreign_key(
            "fk_bill_occurrences_category", "categories", ["category_id"], ["id"]
        )
        batch.create_foreign_key(
            "fk_bill_occurrences_subcategory", "subcategories", ["subcategory_id"], ["id"]
        )
        batch.create_check_constraint(
            "ck_bill_occurrences_note_length", "note IS NULL OR length(note) <= 50"
        )


def downgrade() -> None:
    with op.batch_alter_table(
        "bill_occurrences", copy_from=_occurrences_table(constrained=True)
    ) as batch:
        batch.drop_constraint("fk_bill_occurrences_category", type_="foreignkey")
        batch.drop_constraint("fk_bill_occurrences_subcategory", type_="foreignkey")
        batch.drop_constraint("ck_bill_occurrences_note_length", type_="check")
        batch.drop_column("original_due_date")
        batch.drop_column("note")
        batch.drop_column("subcategory_id")
        batch.drop_column("category_id")
