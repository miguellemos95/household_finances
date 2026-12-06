from io import StringIO
import sqlite3

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import IntegrityError


def test_clean_database_is_migrated_to_the_latest_revision(
    migrated_database_url: str,
    alembic_config: Config,
) -> None:
    engine = create_engine(migrated_database_url)
    with engine.connect() as connection:
        tables = set(inspect(connection).get_table_names())
        revision = connection.exec_driver_sql(
            "SELECT version_num FROM alembic_version"
        ).scalar_one()
    engine.dispose()

    assert revision == ScriptDirectory.from_config(alembic_config).get_current_head()
    assert {
        "members",
        "categories",
        "subcategories",
        "expenses",
        "incomes",
        "category_budgets",
        "bills",
        "bill_occurrences",
        "history_events",
    } <= tables


def test_bill_materialization_migration_preserves_existing_bills(
    tmp_path, monkeypatch, alembic_config: Config
) -> None:
    database_url = f"sqlite+pysqlite:///{(tmp_path / 'materialization.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    command.upgrade(alembic_config, "0009_change_history")
    engine = create_engine(database_url)
    with engine.begin() as connection:
        category_id = connection.exec_driver_sql(
            "SELECT id FROM categories WHERE is_bill_category"
        ).scalar_one()
        subcategory_id = connection.exec_driver_sql(
            "SELECT id FROM subcategories WHERE category_id = ? LIMIT 1", (category_id,)
        ).scalar_one()
        bill_id = connection.exec_driver_sql(
            "INSERT INTO bills "
            "(recurrence, first_due_date, due_day, default_amount, category_id, subcategory_id) "
            "VALUES ('monthly', '2025-01-10', 10, 40.00, ?, ?) RETURNING id",
            (category_id, subcategory_id),
        ).scalar_one()
    command.upgrade(alembic_config, "head")
    with engine.connect() as connection:
        row = connection.exec_driver_sql(
            "SELECT first_due_date, materialized_through FROM bills WHERE id = ?", (bill_id,)
        ).one()
        assert row == ("2025-01-10", None)
    command.downgrade(alembic_config, "0009_change_history")
    with engine.connect() as connection:
        assert "materialized_through" not in {
            column["name"] for column in inspect(connection).get_columns("bills")
        }
    engine.dispose()


def test_soft_deletion_migration_preserves_rows(
    tmp_path, monkeypatch, alembic_config: Config
) -> None:
    database_url = f"sqlite+pysqlite:///{(tmp_path / 'soft-delete.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    command.upgrade(alembic_config, "0007_editing")
    engine = create_engine(database_url)
    with engine.begin() as connection:
        category_id = connection.exec_driver_sql(
            "SELECT id FROM categories WHERE name = 'Groceries'"
        ).scalar_one()
        expense_id = connection.exec_driver_sql(
            "INSERT INTO expenses (transaction_date, amount, category_id, subcategory_id) "
            "VALUES ('2025-11-03', 12.36, ?, NULL) RETURNING id",
            (category_id,),
        ).scalar_one()
        bill_category_id = connection.exec_driver_sql(
            "SELECT id FROM categories WHERE is_bill_category"
        ).scalar_one()
        subcategory_id = connection.exec_driver_sql(
            "SELECT id FROM subcategories WHERE category_id = ? LIMIT 1",
            (bill_category_id,),
        ).scalar_one()
        bill_id = connection.exec_driver_sql(
            "INSERT INTO bills "
            "(recurrence, first_due_date, due_day, default_amount, category_id, subcategory_id) "
            "VALUES ('one_off', '2025-11-10', NULL, 40.00, ?, ?) RETURNING id",
            (bill_category_id, subcategory_id),
        ).scalar_one()
    command.upgrade(alembic_config, "head")
    with engine.connect() as connection:
        assert "deleted_at" in {
            column["name"] for column in inspect(connection).get_columns("expenses")
        }
        assert "deleted_at" in {
            column["name"] for column in inspect(connection).get_columns("bills")
        }
        assert connection.exec_driver_sql(
            "SELECT COUNT(*) FROM expenses WHERE id = ? AND deleted_at IS NULL",
            (expense_id,),
        ).scalar_one() == 1
        assert connection.exec_driver_sql(
            "SELECT COUNT(*) FROM bills WHERE id = ? AND deleted_at IS NULL",
            (bill_id,),
        ).scalar_one() == 1
    command.downgrade(alembic_config, "0007_editing")
    with engine.connect() as connection:
        assert "deleted_at" not in {
            column["name"] for column in inspect(connection).get_columns("expenses")
        }
        assert "deleted_at" not in {
            column["name"] for column in inspect(connection).get_columns("bills")
        }
    engine.dispose()


def test_editing_migration_backfills_occurrence_snapshots(
    tmp_path, monkeypatch, alembic_config: Config
) -> None:
    database_url = f"sqlite+pysqlite:///{(tmp_path / 'editing.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    command.upgrade(alembic_config, "0006_notes_classifications")
    engine = create_engine(database_url)
    with engine.begin() as connection:
        bill_category = connection.exec_driver_sql(
            "SELECT id FROM categories WHERE is_bill_category"
        ).scalar_one()
        subcategory = connection.exec_driver_sql(
            "SELECT id FROM subcategories WHERE category_id = ? LIMIT 1", (bill_category,)
        ).scalar_one()
        bill_id = connection.exec_driver_sql(
            "INSERT INTO bills "
            "(recurrence, first_due_date, due_day, default_amount, category_id, subcategory_id, note) "
            "VALUES ('one_off', '2025-12-10', NULL, 40.00, ?, ?, 'Original') "
            "RETURNING id",
            (bill_category, subcategory),
        ).scalar_one()
        connection.exec_driver_sql(
            "INSERT INTO bill_occurrences "
            "(bill_id, due_date, amount, status) "
            "VALUES (?, '2025-12-10', 40.00, 'pending')",
            (bill_id,),
        )
    command.upgrade(alembic_config, "head")
    with engine.connect() as connection:
        row = connection.exec_driver_sql(
            "SELECT category_id, subcategory_id, note FROM bill_occurrences"
        ).one()
        assert row.category_id == bill_category
        assert row.subcategory_id == subcategory
        assert row.note == "Original"
        assert "category_id" in {
            column["name"] for column in inspect(connection).get_columns("bill_occurrences")
        }
        assert {tuple(item["column_names"]) for item in inspect(connection).get_unique_constraints("bill_occurrences")} >= {
            ("bill_id", "due_date"), ("expense_id",)
        }
    for sql in (
        "UPDATE bill_occurrences SET category_id = 999999",
        "UPDATE bill_occurrences SET category_id = NULL",
        "UPDATE bill_occurrences SET subcategory_id = 999999",
        "UPDATE bill_occurrences SET note = '" + "x" * 51 + "'",
    ):
        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.exec_driver_sql("PRAGMA foreign_keys = ON")
                connection.exec_driver_sql(sql)
    engine.dispose()


def test_models_do_not_drift_from_migrations(
    migrated_database_url: str,
    alembic_config: Config,
) -> None:
    command.check(alembic_config)


def test_history_migration_creates_only_current_state_baselines(
    tmp_path, monkeypatch, alembic_config: Config
) -> None:
    database_url = f"sqlite+pysqlite:///{(tmp_path / 'history.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    command.upgrade(alembic_config, "0008_soft_deletion")
    engine = create_engine(database_url)
    with engine.begin() as connection:
        category_id = connection.exec_driver_sql(
            "SELECT id FROM categories WHERE name = 'Groceries'"
        ).scalar_one()
        expense_id = connection.exec_driver_sql(
            "INSERT INTO expenses (transaction_date, amount, category_id, subcategory_id) "
            "VALUES ('2025-11-03', 12.36, ?, NULL) RETURNING id",
            (category_id,),
        ).scalar_one()
        bill_category_id = connection.exec_driver_sql(
            "SELECT id FROM categories WHERE is_bill_category"
        ).scalar_one()
        subcategory_id = connection.exec_driver_sql(
            "SELECT id FROM subcategories WHERE category_id = ? LIMIT 1",
            (bill_category_id,),
        ).scalar_one()
        bill_id = connection.exec_driver_sql(
            "INSERT INTO bills "
            "(recurrence, first_due_date, due_day, default_amount, category_id, subcategory_id) "
            "VALUES ('one_off', '2025-12-10', NULL, 40.00, ?, ?) RETURNING id",
            (bill_category_id, subcategory_id),
        ).scalar_one()
    command.upgrade(alembic_config, "head")
    with engine.connect() as connection:
        rows = connection.exec_driver_sql(
            "SELECT action, entity_type, entity_id, old_values, new_values "
            "FROM history_events ORDER BY entity_type, entity_id"
        ).all()
    assert [(row.action, row.entity_type, row.entity_id) for row in rows] == [
        ("baseline", "bill", bill_id),
        ("baseline", "expense", expense_id),
    ]
    assert all(row.old_values is None for row in rows)
    engine.dispose()


@pytest.mark.parametrize("existing", [False, True])
def test_notes_migration_preserves_existing_data_and_classifications(
    tmp_path, monkeypatch, alembic_config: Config, existing: bool
) -> None:
    database_url = f"sqlite+pysqlite:///{(tmp_path / 'notes.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    command.upgrade(alembic_config, "0005_bill_category")
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO expenses (transaction_date, amount, category_id) "
            "SELECT '2025-11-03', 12.36, id FROM categories WHERE name = 'Groceries'"
        )
        if existing:
            connection.exec_driver_sql(
                "INSERT INTO categories (name, position, is_bill_category) VALUES ('Other', 20, false)"
            )
            connection.exec_driver_sql(
                "INSERT INTO subcategories (category_id, name, position) "
                "SELECT id, 'Building Administration', 30 FROM categories WHERE is_bill_category"
            )
    command.upgrade(alembic_config, "head")
    with engine.connect() as connection:
        other = connection.exec_driver_sql(
            "SELECT id, position FROM categories WHERE name = 'Other' AND NOT is_bill_category"
        ).one()
        building = connection.exec_driver_sql(
            "SELECT s.id, s.position FROM subcategories s JOIN categories c ON c.id = s.category_id "
            "WHERE s.name = 'Building Administration' AND c.is_bill_category"
        ).one()
        assert connection.exec_driver_sql("SELECT note FROM expenses").scalar_one() is None
        if existing:
            assert other.position == 20
            assert building.position == 30
    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.exec_driver_sql("UPDATE expenses SET note = ?", ("x" * 51,))
    command.downgrade(alembic_config, "0005_bill_category")
    with engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT id FROM categories WHERE name = 'Other'").scalar_one() == other.id
        assert connection.exec_driver_sql(
            "SELECT id FROM subcategories WHERE name = 'Building Administration'"
        ).scalar_one() == building.id
        assert connection.exec_driver_sql("SELECT COUNT(*) FROM expenses").scalar_one() == 1
    engine.dispose()


def test_notes_migration_requires_a_flagged_bill_category(
    tmp_path, monkeypatch, alembic_config: Config
) -> None:
    database_url = f"sqlite+pysqlite:///{(tmp_path / 'missing_bill.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    command.upgrade(alembic_config, "0005_bill_category")
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.exec_driver_sql("UPDATE categories SET is_bill_category = false")
    with pytest.raises(IntegrityError):
        command.upgrade(alembic_config, "head")
    with engine.connect() as connection:
        assert connection.exec_driver_sql(
            "SELECT COUNT(*) FROM categories WHERE name = 'Other'"
        ).scalar_one() == 0
    engine.dispose()


def test_bill_category_migration_preserves_data_and_enforces_uniqueness(
    tmp_path, monkeypatch, alembic_config: Config
) -> None:
    database_url = f"sqlite+pysqlite:///{(tmp_path / 'upgrade.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    command.upgrade(alembic_config, "0004_bills")
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO expenses (transaction_date, amount, category_id, subcategory_id) "
            "SELECT '2025-11-03', 30.33, id, NULL FROM categories WHERE name = 'Bills'"
        )
        original_expenses = connection.exec_driver_sql(
            "SELECT amount, category_id, subcategory_id FROM expenses"
        ).all()

    command.upgrade(alembic_config, "head")
    with engine.connect() as connection:
        categories = connection.exec_driver_sql(
            "SELECT name, is_bill_category FROM categories ORDER BY position"
        ).all()
        expenses = connection.exec_driver_sql(
            "SELECT amount, category_id, subcategory_id FROM expenses"
        ).all()
    assert [name for name, flagged in categories if flagged] == ["Bills"]
    assert len(original_expenses) == 1
    assert expenses == original_expenses

    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "UPDATE categories SET is_bill_category = true WHERE name = 'Groceries'"
            )

    command.downgrade(alembic_config, "0004_bills")
    with engine.connect() as connection:
        assert connection.exec_driver_sql(
            "SELECT amount, category_id, subcategory_id FROM expenses"
        ).all() == expenses
    engine.dispose()


def test_bill_category_migration_reports_missing_seed_before_altering_schema(
    tmp_path, monkeypatch, alembic_config: Config
) -> None:
    database_url = f"sqlite+pysqlite:///{(tmp_path / 'missing.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", database_url)
    command.upgrade(alembic_config, "0004_bills")
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "DELETE FROM subcategories WHERE category_id = "
            "(SELECT id FROM categories WHERE name = 'Bills')"
        )
        connection.exec_driver_sql("DELETE FROM categories WHERE name = 'Bills'")
    with pytest.raises(RuntimeError, match="existing Bills category is missing"):
        command.upgrade(alembic_config, "head")
    assert "is_bill_category" not in {
        column["name"] for column in inspect(engine).get_columns("categories")
    }
    engine.dispose()


@pytest.mark.parametrize("missing", [False, True])
def test_offline_bill_category_migration_checks_for_missing_seed(
    tmp_path, monkeypatch, alembic_config: Config, missing: bool
) -> None:
    database_path = tmp_path / "offline.db"
    monkeypatch.setenv("APP_DATABASE_URL", f"sqlite+pysqlite:///{database_path.as_posix()}")
    command.upgrade(alembic_config, "0004_bills")
    if missing:
        with sqlite3.connect(database_path) as connection:
            connection.execute(
                "DELETE FROM subcategories WHERE category_id = "
                "(SELECT id FROM categories WHERE name = 'Bills')"
            )
            connection.execute("DELETE FROM categories WHERE name = 'Bills'")

    output = StringIO()
    offline_config = Config("alembic.ini", output_buffer=output)
    command.upgrade(offline_config, "0004_bills:head", sql=True)
    with sqlite3.connect(database_path) as connection:
        if not missing:
            connection.executescript(output.getvalue())
            assert connection.execute(
                "SELECT name FROM categories WHERE is_bill_category"
            ).fetchall() == [("Bills",)]
        else:
            with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
                connection.executescript(output.getvalue())
            assert "is_bill_category" not in {
                column[1] for column in connection.execute("PRAGMA table_info(categories)")
            }
