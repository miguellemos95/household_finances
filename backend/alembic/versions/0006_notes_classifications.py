"""Add optional notes and the additional expense classifications."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0006_notes_classifications"
down_revision: Union[str, None] = "0005_bill_category"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "CREATE TEMPORARY TABLE migration_0006_check "
        "(valid INTEGER NOT NULL CONSTRAINT ck_migration_0006_bill_category "
        "CHECK (valid = 1))"
    )
    op.execute(
        "INSERT INTO migration_0006_check "
        "SELECT CASE WHEN "
        "(SELECT COUNT(*) FROM categories WHERE is_bill_category) = 1 "
        "AND NOT EXISTS (SELECT 1 FROM categories "
        "WHERE name = 'Other' AND is_bill_category) "
        "THEN 1 ELSE 0 END"
    )
    op.execute("DROP TABLE migration_0006_check")
    op.execute(
        "INSERT INTO categories (name, position, is_bill_category) "
        "SELECT 'Other', COALESCE(MAX(position), 0) + 1, false FROM categories "
        "HAVING NOT EXISTS (SELECT 1 FROM categories WHERE name = 'Other')"
    )
    op.execute(
        "INSERT INTO subcategories (category_id, name, position) "
        "SELECT c.id, 'Building Administration', "
        "(SELECT COALESCE(MAX(s.position), 0) + 1 FROM subcategories s "
        "WHERE s.category_id = c.id) "
        "FROM categories c WHERE c.is_bill_category "
        "AND NOT EXISTS (SELECT 1 FROM subcategories s WHERE s.category_id = c.id "
        "AND s.name = 'Building Administration')"
    )
    for table in ("expenses", "bills"):
        op.add_column(
            table,
            sa.Column(
                "note",
                sa.String(50),
                sa.CheckConstraint("length(note) <= 50", name=f"ck_{table}_note_length"),
                nullable=True,
            ),
        )


def downgrade() -> None:
    with op.batch_alter_table("bills") as batch:
        batch.drop_constraint("ck_bills_note_length", type_="check")
        batch.drop_column("note")
    with op.batch_alter_table("expenses") as batch:
        batch.drop_constraint("ck_expenses_note_length", type_="check")
        batch.drop_column("note")
