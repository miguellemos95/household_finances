from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from threading import Barrier
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from httpx import Response
from sqlalchemy import Engine, event, func, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session

from api_client import send
from app.config import Settings
from app.main import create_app
from app.models import Bill, BillOccurrence, Category, Expense, HistoryEvent, Subcategory
from app.ledger_service import materialize_monthly_occurrences

Api = Callable[..., Response]

WORKBOOK_CATEGORIES = [
    ("Bills", ["Water", "Electricity", "Heating", "Home Internet", "Phone Plan", "Building Administration"]),
    ("Groceries", []),
    ("Beauty", ["Hairdresser", "Face", "Body", "Hair"]),
    ("Transports", ["Bus", "Spark", "Bolt/Uber"]),
    ("Eat out", ["Restaurants", "Cafe"]),
    ("Clothes", []),
    ("Other", []),
]
# November amounts from the workbook; it has no transaction dates, so these are illustrative.
WORKBOOK_NOVEMBER_EXPENSES = [
    ("2025-11-03", "12.36", "Bills", "Home Internet"),
    ("2025-11-03", "17.97", "Bills", "Phone Plan"),
    ("2025-11-08", "52.89", "Groceries", None),
    ("2025-11-12", "2.99", "Beauty", "Hair"),
    ("2025-11-14", "8.75", "Transports", "Bus"),
    ("2025-11-14", "10.14", "Transports", "Spark"),
    ("2025-11-21", "32.00", "Eat out", "Restaurants"),
    ("2025-11-22", "49.19", "Eat out", "Cafe"),
    ("2025-11-29", "520.94", "Clothes", None),
]
DATABASE_UNAVAILABLE = {
    "detail": {"code": "database_unavailable", "message": "Database is unavailable."}
}


def category_reference(api: Api, category: str, subcategory: str | None = None) -> dict:
    categories = {item["name"]: item for item in api("GET", "/categories").json()}
    selected = categories[category]
    subcategory_id = None
    if subcategory is not None:
        subcategory_id = next(
            item["id"] for item in selected["subcategories"] if item["name"] == subcategory
        )
    return {"category_id": selected["id"], "subcategory_id": subcategory_id}


def record_expense(
    api: Api,
    transaction_date: str,
    amount: str,
    category: str,
    subcategory: str | None = None,
) -> Response:
    payload = {
        "transaction_date": transaction_date,
        "amount": amount,
        **category_reference(api, category, subcategory),
    }
    return api("POST", "/expenses", json=payload)


def member_ids(api: Api) -> dict[str, int]:
    return {member["name"]: member["id"] for member in api("GET", "/members").json()}


def record_income(api: Api, member_name: str, month: str, amount: str) -> Response:
    payload = {"member_id": member_ids(api)[member_name], "month": month, "amount": amount}
    return api("POST", "/incomes", json=payload)


def read_month(api: Api, path: str, month: str):
    response = api("GET", path, params={"month": month})
    assert response.status_code == 200
    return response.json()


def assert_invalid(response: Response, field: str) -> None:
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "invalid_input"
    assert field in [error["field"] for error in detail["errors"]]


@contextmanager
def failing_commits(app: FastAPI) -> Iterator[None]:
    def fail(connection) -> None:
        raise OperationalError("COMMIT", {}, Exception("private storage detail"))

    engine = app.state.database_engine
    event.listen(engine, "commit", fail)
    try:
        yield
    finally:
        event.remove(engine, "commit", fail)


def assert_sanitized_storage_failure(response: Response) -> None:
    assert response.status_code == 503
    assert response.json() == DATABASE_UNAVAILABLE
    assert "private" not in response.text


def test_categories_match_workbook_without_groceries_subcategories(api: Api) -> None:
    response = api("GET", "/categories")

    assert response.status_code == 200
    assert [
        (category["name"], [item["name"] for item in category["subcategories"]])
        for category in response.json()
    ] == WORKBOOK_CATEGORIES
    assert [
        category["name"] for category in response.json() if category["is_bill_category"]
    ] == ["Bills"]


def test_members_have_default_labels(api: Api) -> None:
    response = api("GET", "/members")

    assert response.status_code == 200
    assert [member["name"] for member in response.json()] == ["Azul", "Pinketa"]


def test_member_label_can_be_changed(api: Api) -> None:
    azul_id = member_ids(api)["Azul"]

    response = api("PATCH", f"/members/{azul_id}", json={"name": "  Miguel  "})

    assert response.status_code == 200
    assert response.json() == {"id": azul_id, "name": "Miguel"}
    assert [member["name"] for member in api("GET", "/members").json()] == ["Miguel", "Pinketa"]
    summary = read_month(api, "/summary", "2025-11")
    assert [income["member_name"] for income in summary["incomes"]] == ["Miguel", "Pinketa"]


@pytest.mark.parametrize("name", ["", "   ", "x" * 51])
def test_member_label_rejects_invalid_names(api: Api, name: str) -> None:
    azul_id = member_ids(api)["Azul"]

    response = api("PATCH", f"/members/{azul_id}", json={"name": name})

    assert_invalid(response, "name")
    assert list(member_ids(api)) == ["Azul", "Pinketa"]


def test_unknown_member_cannot_be_renamed(api: Api) -> None:
    response = api("PATCH", "/members/9999", json={"name": "Nobody"})

    assert response.status_code == 404
    assert response.json() == {
        "detail": {"code": "not_found", "message": "Member does not exist."}
    }


def test_expense_is_recorded_with_category_and_subcategory(api: Api) -> None:
    response = record_expense(api, "2025-11-03", "12.36", "Beauty", "Hair")

    assert response.status_code == 201
    expense = response.json()
    assert expense["transaction_date"] == "2025-11-03"
    assert expense["amount"] == "12.36"
    assert expense["category"]["name"] == "Beauty"
    assert expense["subcategory"]["name"] == "Hair"
    assert read_month(api, "/expenses", "2025-11") == [expense]


def test_expense_note_round_trips_at_the_character_limit(api: Api) -> None:
    note = "\U0001f427" * 50
    response = api("POST", "/expenses", json={
        "transaction_date": "2025-11-03", "amount": "12.36", "note": note,
        **category_reference(api, "Other"),
    })
    assert response.status_code == 201
    assert response.json()["note"] == note
    assert read_month(api, "/expenses", "2025-11")[0]["note"] == note


@pytest.mark.parametrize("kind", ["expense", "bill"])
@pytest.mark.parametrize("note", ["x" * 51, "\x00"])
def test_invalid_note_is_rejected_without_storing_a_record(api: Api, kind: str, note: str) -> None:
    if kind == "expense":
        path = "/expenses"
        payload = {
            "transaction_date": "2025-11-03", "amount": "12.36",
            **category_reference(api, "Other"),
        }
    else:
        path = "/bills"
        payload = {
            "recurrence": "one_off", "due_date": "2025-11-03", "amount": "12.36",
            **category_reference(api, "Bills", "Building Administration"),
        }
    response = api("POST", path, json={**payload, "note": note})
    assert_invalid(response, "note")
    assert read_month(api, path, "2025-11") == []


def test_bill_note_is_returned_and_copied_to_paid_expense(api: Api, ledger_app: FastAPI) -> None:
    note = "Building maintenance"
    response = api("POST", "/bills", json={
        "recurrence": "monthly", "due_date": "2025-11-03", "amount": "12.36",
        "note": note, **category_reference(api, "Bills", "Building Administration"),
    })
    assert response.status_code == 201
    assert response.json()["note"] == note
    occurrence = read_month(api, "/bills", "2025-11")[0]
    assert occurrence["bill"]["note"] == note
    paid = api("POST", f"/bills/occurrences/{occurrence['id']}/pay", json={
        "paid_amount": "12.36", "paid_date": "2025-11-03",
    })
    assert paid.status_code == 200
    assert paid.json()["bill"]["note"] == note
    with Session(ledger_app.state.database_engine) as session:
        expense = session.scalar(select(Expense))
        assert expense is not None
        assert expense.note == note
    assert read_month(api, "/bills", "2025-12")[0]["bill"]["note"] == note


@pytest.mark.parametrize("category", ["Groceries", "Clothes", "Other"])
def test_expense_without_subcategories_does_not_require_one(api: Api, category: str) -> None:
    response = record_expense(api, "2025-11-03", "30.33", category)

    assert response.status_code == 201
    assert response.json()["subcategory"] is None


@pytest.mark.parametrize("category", ["Beauty", "Transports", "Eat out"])
def test_expense_requires_subcategory_when_category_has_one(api: Api, category: str) -> None:
    response = record_expense(api, "2025-11-03", "30.33", category)

    assert_invalid(response, "subcategory_id")
    assert read_month(api, "/expenses", "2025-11") == []


def test_manual_expense_cannot_use_bills(api: Api) -> None:
    response = record_expense(api, "2025-11-03", "30.33", "Bills", "Water")

    assert_invalid(response, "category_id")
    assert read_month(api, "/summary", "2025-11")["total_expenses"] == "0.00"


def test_historical_bills_expense_is_hidden_but_included_in_totals(
    api: Api, ledger_app: FastAPI
) -> None:
    with Session(ledger_app.state.database_engine) as session:
        category = session.scalar(select(Category).where(Category.name == "Bills"))
        assert category is not None
        session.add(Expense(
            transaction_date=date(2025, 11, 3),
            amount=Decimal("30.33"),
            category_id=category.id,
        ))
        session.commit()

    assert record_expense(api, "2025-11-04", "12.00", "Groceries").status_code == 201
    expenses = read_month(api, "/expenses", "2025-11")
    assert len(expenses) == 1
    assert expenses[0]["category"]["name"] == "Groceries"
    summary = read_month(api, "/summary", "2025-11")
    assert summary["total_expenses"] == "42.33"
    assert summary["balance"] == "-42.33"
    bills_budget = next(
        item for item in summary["category_budgets"] if item["category"]["name"] == "Bills"
    )
    assert bills_budget["spent"] == "30.33"
    with Session(ledger_app.state.database_engine) as session:
        assert session.scalar(select(func.count(Expense.id))) == 2


def test_expense_dated_today_is_accepted(api: Api) -> None:
    response = record_expense(api, "2025-12-15", "5.00", "Groceries")

    assert response.status_code == 201


def test_expenses_count_towards_the_month_of_their_transaction_date(api: Api) -> None:
    for transaction_date, amount in [
        ("2024-02-29", "16.00"),
        ("2025-10-31", "1.00"),
        ("2025-11-01", "2.00"),
        ("2025-11-30", "4.00"),
        ("2025-12-01", "8.00"),
    ]:
        assert record_expense(api, transaction_date, amount, "Groceries").status_code == 201

    totals = {
        month: read_month(api, "/summary", month)["total_expenses"]
        for month in ["2024-02", "2024-03", "2025-10", "2025-11", "2025-12"]
    }
    assert totals == {
        "2024-02": "16.00",
        "2024-03": "0.00",
        "2025-10": "1.00",
        "2025-11": "6.00",
        "2025-12": "8.00",
    }
    november = read_month(api, "/expenses", "2025-11")
    assert [expense["transaction_date"] for expense in november] == ["2025-11-30", "2025-11-01"]


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"amount": "0"}, "amount"),
        ({"amount": "-5.00"}, "amount"),
        ({"amount": "12.345"}, "amount"),
        ({"amount": "abc"}, "amount"),
        ({"amount": "12345678901.00"}, "amount"),
        ({"transaction_date": "2025-12-16"}, "transaction_date"),
        ({"transaction_date": "2025-02-30"}, "transaction_date"),
        ({"category_id": 9999}, "category_id"),
        ({"category_id": 0}, "category_id"),
        ({"subcategory_id": 9999}, "subcategory_id"),
    ],
)
def test_invalid_expense_is_rejected_and_not_stored(api: Api, overrides: dict, field: str) -> None:
    payload = {
        "transaction_date": "2025-11-05",
        "amount": "10.00",
        **category_reference(api, "Beauty", "Hair"),
        **overrides,
    }

    response = api("POST", "/expenses", json=payload)

    assert_invalid(response, field)
    assert read_month(api, "/expenses", "2025-11") == []
    assert read_month(api, "/expenses", "2025-12") == []


def test_expense_requires_date_amount_and_category(api: Api) -> None:
    response = api("POST", "/expenses", json={})

    for field in ["transaction_date", "amount", "category_id"]:
        assert_invalid(response, field)


@pytest.mark.parametrize("category", ["Transports", "Groceries"])
def test_expense_rejects_subcategory_of_another_category(api: Api, category: str) -> None:
    payload = {
        "transaction_date": "2025-11-05",
        "amount": "10.00",
        "category_id": category_reference(api, category)["category_id"],
        "subcategory_id": category_reference(api, "Bills", "Water")["subcategory_id"],
    }

    response = api("POST", "/expenses", json=payload)

    assert_invalid(response, "subcategory_id")
    assert read_month(api, "/expenses", "2025-11") == []


def test_income_is_recorded_for_a_member_and_month(api: Api) -> None:
    response = record_income(api, "Azul", "2025-11", "4053.50")

    assert response.status_code == 201
    income = response.json()
    assert income["member_id"] == member_ids(api)["Azul"]
    assert income["month"] == "2025-11"
    assert income["amount"] == "4053.50"
    assert read_month(api, "/incomes", "2025-11") == [income]
    assert read_month(api, "/incomes", "2025-12") == []


def test_second_income_for_the_same_member_and_month_is_rejected(api: Api) -> None:
    assert record_income(api, "Azul", "2025-11", "4053.50").status_code == 201

    response = record_income(api, "Azul", "2025-11", "1.00")

    assert response.status_code == 409
    assert response.json() == {
        "detail": {
            "code": "conflict",
            "message": "Income for this member and month is already recorded.",
        }
    }
    assert [income["amount"] for income in read_month(api, "/incomes", "2025-11")] == ["4053.50"]
    assert record_income(api, "Pinketa", "2025-11", "2025.00").status_code == 201
    assert record_income(api, "Azul", "2025-12", "4053.50").status_code == 201


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"amount": "0"}, "amount"),
        ({"amount": "-1.00"}, "amount"),
        ({"amount": "10.001"}, "amount"),
        ({"month": "2025-13"}, "month"),
        ({"month": "2025-1"}, "month"),
        ({"month": "11-2025"}, "month"),
        ({"member_id": 9999}, "member_id"),
    ],
)
def test_invalid_income_is_rejected_and_not_stored(api: Api, overrides: dict, field: str) -> None:
    payload = {
        "member_id": member_ids(api)["Azul"],
        "month": "2025-11",
        "amount": "100.00",
        **overrides,
    }

    response = api("POST", "/incomes", json=payload)

    assert_invalid(response, field)
    assert read_month(api, "/incomes", "2025-11") == []


def test_summary_keeps_partner_incomes_separate_and_combines_totals(
    api: Api, ledger_app: FastAPI
) -> None:
    for expense in WORKBOOK_NOVEMBER_EXPENSES:
        if expense[2] == "Bills":
            reference = category_reference(api, expense[2], expense[3])
            with Session(ledger_app.state.database_engine) as session:
                session.add(Expense(
                    transaction_date=date.fromisoformat(expense[0]),
                    amount=Decimal(expense[1]),
                    **reference,
                ))
                session.commit()
        else:
            assert record_expense(api, *expense).status_code == 201
    assert record_income(api, "Azul", "2025-11", "4053.50").status_code == 201
    assert record_income(api, "Pinketa", "2025-11", "2025.00").status_code == 201
    members = member_ids(api)

    assert read_month(api, "/summary", "2025-11") == {
        "month": "2025-11",
        "incomes": [
            {"member_id": members["Azul"], "member_name": "Azul", "amount": "4053.50"},
            {"member_id": members["Pinketa"], "member_name": "Pinketa", "amount": "2025.00"},
        ],
        "total_income": "6078.50",
        "total_expenses": "707.23",
        "balance": "5371.27",
        "category_budgets": [
            {"category": {"id": 1, "name": "Bills"}, "month": "2025-11", "limit": None, "spent": "30.33", "percent": "0.00", "state": "unset"},
            {"category": {"id": 2, "name": "Groceries"}, "month": "2025-11", "limit": None, "spent": "52.89", "percent": "0.00", "state": "unset"},
            {"category": {"id": 3, "name": "Beauty"}, "month": "2025-11", "limit": None, "spent": "2.99", "percent": "0.00", "state": "unset"},
            {"category": {"id": 4, "name": "Transports"}, "month": "2025-11", "limit": None, "spent": "18.89", "percent": "0.00", "state": "unset"},
            {"category": {"id": 5, "name": "Eat out"}, "month": "2025-11", "limit": None, "spent": "81.19", "percent": "0.00", "state": "unset"},
            {"category": {"id": 6, "name": "Clothes"}, "month": "2025-11", "limit": None, "spent": "520.94", "percent": "0.00", "state": "unset"},
            {"category": {"id": 7, "name": "Other"}, "month": "2025-11", "limit": None, "spent": "0.00", "percent": "0.00", "state": "unset"},
        ],
    }


def test_summary_of_a_month_without_records_is_zero(api: Api) -> None:
    summary = read_month(api, "/summary", "2025-11")

    assert [income["amount"] for income in summary["incomes"]] == [None, None]
    assert summary["total_income"] == "0.00"
    assert summary["total_expenses"] == "0.00"
    assert summary["balance"] == "0.00"


def test_summary_uses_exact_decimal_arithmetic(api: Api) -> None:
    assert record_expense(api, "2025-11-01", "0.10", "Groceries").status_code == 201
    assert record_expense(api, "2025-11-02", "0.20", "Groceries").status_code == 201
    assert record_income(api, "Azul", "2025-11", "0.30").status_code == 201

    summary = read_month(api, "/summary", "2025-11")

    assert summary["total_expenses"] == "0.30"
    assert summary["balance"] == "0.00"


def test_summary_balance_is_negative_when_expenses_exceed_income(api: Api) -> None:
    assert record_expense(api, "2025-11-01", "150.25", "Clothes").status_code == 201
    assert record_income(api, "Pinketa", "2025-11", "100.00").status_code == 201

    assert read_month(api, "/summary", "2025-11")["balance"] == "-50.25"


@pytest.mark.parametrize("path", ["/expenses", "/incomes", "/summary"])
@pytest.mark.parametrize("params", [{"month": "2025-13"}, {"month": "november"}, {}])
def test_month_query_must_be_a_valid_month(api: Api, path: str, params: dict) -> None:
    response = api("GET", path, params=params)

    assert_invalid(response, "month")


def test_failed_expense_write_is_reported_and_not_stored(api: Api, ledger_app: FastAPI) -> None:
    with failing_commits(ledger_app):
        response = record_expense(api, "2025-11-03", "12.36", "Beauty", "Hair")

    assert_sanitized_storage_failure(response)
    assert read_month(api, "/expenses", "2025-11") == []
    assert read_month(api, "/summary", "2025-11")["total_expenses"] == "0.00"


def test_failed_income_write_is_reported_and_not_stored(api: Api, ledger_app: FastAPI) -> None:
    with failing_commits(ledger_app):
        response = record_income(api, "Azul", "2025-11", "4053.50")

    assert_sanitized_storage_failure(response)
    assert read_month(api, "/incomes", "2025-11") == []
    assert record_income(api, "Azul", "2025-11", "4053.50").status_code == 201


def test_failed_member_rename_is_reported_and_not_stored(api: Api, ledger_app: FastAPI) -> None:
    azul_id = member_ids(api)["Azul"]

    with failing_commits(ledger_app):
        response = api("PATCH", f"/members/{azul_id}", json={"name": "Miguel"})

    assert_sanitized_storage_failure(response)
    assert list(member_ids(api)) == ["Azul", "Pinketa"]


@pytest.mark.parametrize(
    "path",
    ["/categories", "/members", "/expenses?month=2025-11", "/incomes?month=2025-11", "/summary?month=2025-11"],
)
def test_reads_report_an_unavailable_database_without_details(path: str) -> None:
    engine = MagicMock(spec=Engine)
    engine.connect.side_effect = SQLAlchemyError("private connection detail")
    app = create_app(settings=Settings(_env_file=None), engine=engine)

    response = send(app, "GET", path)

    assert_sanitized_storage_failure(response)


def set_budget(api: Api, category: str, month: str, amount: str) -> Response:
    category_id = category_reference(api, category)["category_id"]
    return api("PUT", f"/budgets/{category_id}", params={"month": month}, json={"amount": amount})


def test_budget_write_allows_cross_origin_put(ledger_app: FastAPI) -> None:
    response = send(
        ledger_app,
        "OPTIONS",
        "/budgets/1?month=2025-11",
        headers={
            "Origin": "http://localhost:4200",
            "Access-Control-Request-Method": "PUT",
            "Access-Control-Request-Headers": "content-type",
        },
    )

    assert response.status_code == 200
    assert "PUT" in response.headers["access-control-allow-methods"]


@pytest.mark.parametrize(
    ("spent", "expected_state", "expected_percent"),
    [
        ("79.99", "under", "79.99"),
        ("80.00", "warning", "80.00"),
        ("100.00", "warning", "100.00"),
        ("100.01", "exceeded", "100.01"),
    ],
)
def test_category_budget_boundaries(
    api: Api, spent: str, expected_state: str, expected_percent: str
) -> None:
    assert set_budget(api, "Groceries", "2025-11", "100.00").status_code == 200
    assert record_expense(api, "2025-11-05", spent, "Groceries").status_code == 201

    budget = next(
        item
        for item in read_month(api, "/summary", "2025-11")["category_budgets"]
        if item["category"]["name"] == "Groceries"
    )

    assert budget["limit"] == "100.00"
    assert budget["spent"] == spent
    assert budget["percent"] == expected_percent
    assert budget["state"] == expected_state


def test_budget_does_not_warn_below_exact_threshold_when_display_rounds_to_80(
    api: Api,
) -> None:
    assert set_budget(api, "Groceries", "2025-11", "200.01").status_code == 200
    assert record_expense(api, "2025-11-05", "160.00", "Groceries").status_code == 201

    budget = next(
        item
        for item in read_month(api, "/summary", "2025-11")["category_budgets"]
        if item["category"]["name"] == "Groceries"
    )

    assert budget["percent"] == "80.00"
    assert budget["state"] == "under"


def test_budget_can_be_viewed_and_updated_for_each_month(api: Api) -> None:
    assert set_budget(api, "Bills", "2025-11", "250.00").status_code == 200
    assert set_budget(api, "Bills", "2025-11", "300.00").status_code == 200
    assert set_budget(api, "Bills", "2025-12", "400.00").status_code == 200

    november = next(
        item
        for item in read_month(api, "/summary", "2025-11")["category_budgets"]
        if item["category"]["name"] == "Bills"
    )
    december = next(
        item
        for item in read_month(api, "/summary", "2025-12")["category_budgets"]
        if item["category"]["name"] == "Bills"
    )

    assert november["limit"] == "300.00"
    assert november["month"] == "2025-11"
    assert december["limit"] == "400.00"
    assert december["month"] == "2025-12"


@pytest.mark.parametrize(
    ("category_id", "month", "amount", "field"),
    [
        (9999, "2025-11", "100.00", "category_id"),
        (1, "2025-13", "100.00", "month"),
        (1, "2025-11", "0", "amount"),
        (1, "2025-11", "-1.00", "amount"),
        (1, "2025-11", "12.345", "amount"),
    ],
)
def test_invalid_budget_is_rejected(
    api: Api, category_id: int, month: str, amount: str, field: str
) -> None:
    response = api(
        "PUT",
        f"/budgets/{category_id}",
        params={"month": month},
        json={"amount": amount},
    )

    assert_invalid(response, field)


def test_failed_budget_write_is_reported_and_not_stored(
    api: Api, ledger_app: FastAPI
) -> None:
    category_id = category_reference(api, "Bills")["category_id"]

    with failing_commits(ledger_app):
        response = api(
            "PUT",
            f"/budgets/{category_id}",
            params={"month": "2025-11"},
            json={"amount": "250.00"},
        )

    assert_sanitized_storage_failure(response)
    bills = next(
        item
        for item in read_month(api, "/summary", "2025-11")["category_budgets"]
        if item["category"]["name"] == "Bills"
    )
    assert bills["limit"] is None


def test_one_off_bill_stays_unpaid_and_is_paid_once(api: Api) -> None:
    category = category_reference(api, "Bills", "Water")
    created = api(
        "POST",
        "/bills",
        json={
            "recurrence": "one_off",
            "due_date": "2025-12-20",
            "amount": "45.00",
            **category,
        },
    )
    assert created.status_code == 201
    assert read_month(api, "/summary", "2025-12")["total_expenses"] == "0.00"

    pending = next(
        item for item in read_month(api, "/bills", "2025-12")
        if item["due_date"] == "2025-12-20"
    )
    assert pending["status"] == "pending"
    assert pending["amount"] == "45.00"

    adjusted = api(
        "PUT",
        f"/bills/occurrences/{pending['id']}/amount",
        json={"amount": "43.25"},
    )
    assert adjusted.status_code == 200
    assert adjusted.json()["amount"] == "43.25"

    paid = api(
        "POST",
        f"/bills/occurrences/{pending['id']}/pay",
        json={"paid_amount": "43.25", "paid_date": "2025-12-14"},
    )
    assert paid.status_code == 200
    assert paid.json()["status"] == "paid"
    assert paid.json()["paid_amount"] == "43.25"
    assert paid.json()["paid_date"] == "2025-12-14"
    assert read_month(api, "/summary", "2025-12")["total_expenses"] == "43.25"
    assert read_month(api, "/expenses", "2025-12") == []

    repeated = api(
        "POST",
        f"/bills/occurrences/{pending['id']}/pay",
        json={"paid_amount": "43.25", "paid_date": "2025-12-14"},
    )
    assert repeated.status_code == 409
    assert read_month(api, "/summary", "2025-12")["total_expenses"] == "43.25"


def test_monthly_bill_generates_occurrences_and_adjusted_amount(
    api: Api, ledger_app: FastAPI
) -> None:
    category = category_reference(api, "Bills", "Home Internet")
    created = api(
        "POST",
        "/bills",
        json={
            "recurrence": "monthly",
            "due_date": "2025-10-31",
            "amount": "40.00",
            **category,
        },
    )
    assert created.status_code == 201

    with Session(ledger_app.state.database_engine) as session:
        materialize_monthly_occurrences(session, date(2025, 11, 15))
    november = read_month(api, "/bills", "2025-11")
    assert any(
        item["due_date"] == "2025-11-30"
        and item["amount"] == "40.00"
        for item in november
    )
    assert any(item["due_date"] == "2025-10-31" for item in november)

    with Session(ledger_app.state.database_engine) as session:
        materialize_monthly_occurrences(session, date(2025, 12, 15))
    december = read_month(api, "/bills", "2025-12")
    assert any(item["due_date"] == "2025-12-31" for item in december)


def test_overdue_bill_and_invalid_payment_are_reported(api: Api) -> None:
    category = category_reference(api, "Bills", "Heating")
    created = api(
        "POST",
        "/bills",
        json={
            "recurrence": "one_off",
            "due_date": "2025-12-10",
            "amount": "80.00",
            **category,
        },
    )
    occurrence = next(
        item for item in read_month(api, "/bills", "2025-12")
        if item["id"] >= 1
    )
    assert created.status_code == 201
    assert occurrence["status"] == "overdue"

    future = api(
        "POST",
        f"/bills/occurrences/{occurrence['id']}/pay",
        json={"paid_amount": "80.00", "paid_date": "2025-12-16"},
    )
    assert_invalid(future, "paid_date")
    assert read_month(api, "/summary", "2025-12")["total_expenses"] == "0.00"


def test_bill_payment_counts_in_paid_month_and_budget(api: Api) -> None:
    category = category_reference(api, "Bills", "Water")
    assert set_budget(api, "Bills", "2025-11", "100.00").status_code == 200
    assert set_budget(api, "Bills", "2025-12", "100.00").status_code == 200
    assert api("POST", "/bills", json={
        "recurrence": "monthly", "due_date": "2025-11-30",
        "amount": "40.00", **category,
    }).status_code == 201
    occurrence = next(
        bill for bill in read_month(api, "/bills", "2025-11")
        if bill["due_date"] == "2025-11-30"
    )
    assert occurrence["id"] in {
        bill["id"] for bill in read_month(api, "/bills", "2025-12")
    }
    for month in ("2025-11", "2025-12"):
        summary = read_month(api, "/summary", month)
        assert summary["total_expenses"] == "0.00"
        assert summary["category_budgets"][0]["spent"] == "0.00"
    assert api("PUT", f"/bills/occurrences/{occurrence['id']}/amount",
               json={"amount": "80.00"}).status_code == 200
    assert api("POST", f"/bills/occurrences/{occurrence['id']}/pay",
               json={"paid_amount": "80.00", "paid_date": "2025-12-01"}).status_code == 200
    november = read_month(api, "/summary", "2025-11")
    december = read_month(api, "/summary", "2025-12")
    assert november["total_expenses"] == "0.00"
    assert november["category_budgets"][0]["spent"] == "0.00"
    assert december["total_expenses"] == "80.00"
    assert december["category_budgets"][0]["spent"] == "80.00"
    assert december["category_budgets"][0]["state"] == "warning"
    assert december["balance"] == "-80.00"
    assert read_month(api, "/expenses", "2025-12") == []
    assert any(
        bill["id"] == occurrence["id"] and bill["status"] == "paid"
        for bill in read_month(api, "/bills", "2025-11")
    )
    assert occurrence["id"] not in {
        bill["id"] for bill in read_month(api, "/bills", "2025-12")
    }
    next_occurrence = next(
        bill for bill in read_month(api, "/bills", "2025-12")
        if bill["due_date"] == "2025-12-30"
    )
    assert next_occurrence["amount"] == "40.00"
    assert next_occurrence["status"] == "pending"


def test_failed_bill_payment_rolls_back_expense(api: Api, ledger_app: FastAPI) -> None:
    assert api("POST", "/bills", json={
        "recurrence": "one_off", "due_date": "2025-12-10",
        "amount": "40.00", **category_reference(api, "Bills", "Water"),
    }).status_code == 201
    occurrence = read_month(api, "/bills", "2025-12")[0]
    with failing_commits(ledger_app):
        response = api("POST", f"/bills/occurrences/{occurrence['id']}/pay",
                       json={"paid_amount": "40.00", "paid_date": "2025-12-10"})
    assert_sanitized_storage_failure(response)
    assert read_month(api, "/expenses", "2025-12") == []
    assert read_month(api, "/bills", "2025-12")[0]["status"] == "overdue"
    assert api("POST", f"/bills/occurrences/{occurrence['id']}/pay",
               json={"paid_amount": "40.00", "paid_date": "2025-12-10"}).status_code == 200


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"recurrence": "weekly"}, "recurrence"),
        ({"amount": "0"}, "amount"),
        ({"due_date": "2025-02-30"}, "due_date"),
        ({"category_id": 9999}, "category_id"),
        ({"subcategory_id": 9999}, "subcategory_id"),
    ],
)
def test_invalid_bill_is_rejected(api: Api, overrides: dict, field: str) -> None:
    response = api("POST", "/bills", json={
        "recurrence": "monthly", "due_date": "2025-12-10", "amount": "40.00",
        **category_reference(api, "Bills", "Water"), **overrides,
    })
    assert_invalid(response, field)
    assert read_month(api, "/bills", "2025-12") == []


@pytest.mark.parametrize(
    ("category", "subcategory", "field"),
    [
        ("Bills", None, "subcategory_id"),
        ("Groceries", None, "category_id"),
        ("Beauty", "Hair", "category_id"),
    ],
)
def test_bill_requires_bills_subcategory(
    api: Api, category: str, subcategory: str | None, field: str
) -> None:
    reference = category_reference(api, category, subcategory)
    if category != "Bills" and subcategory is None:
        reference["subcategory_id"] = category_reference(api, "Bills", "Water")["subcategory_id"]
    response = api("POST", "/bills", json={
        "recurrence": "one_off", "due_date": "2025-12-10", "amount": "40.00",
        **reference,
    })
    assert_invalid(response, field)
    assert read_month(api, "/bills", "2025-12") == []
    assert read_month(api, "/summary", "2025-12")["total_expenses"] == "0.00"


def test_bill_requires_subcategory_field(api: Api) -> None:
    response = api("POST", "/bills", json={
        "recurrence": "one_off", "due_date": "2025-12-10", "amount": "40.00",
        "category_id": category_reference(api, "Bills")["category_id"],
    })
    assert_invalid(response, "subcategory_id")
    assert read_month(api, "/bills", "2025-12") == []


def test_bill_rejects_subcategory_from_another_category(api: Api) -> None:
    response = api("POST", "/bills", json={
        "recurrence": "one_off", "due_date": "2025-12-10", "amount": "40.00",
        "category_id": category_reference(api, "Bills")["category_id"],
        "subcategory_id": category_reference(api, "Beauty", "Hair")["subcategory_id"],
    })
    assert_invalid(response, "subcategory_id")
    assert read_month(api, "/bills", "2025-12") == []


@pytest.mark.parametrize("subcategory", ["Water", "Electricity", "Heating", "Home Internet", "Phone Plan", "Building Administration"])
def test_bill_accepts_each_approved_subcategory(api: Api, subcategory: str) -> None:
    response = api("POST", "/bills", json={
        "recurrence": "one_off", "due_date": "2025-12-10", "amount": "40.00",
        **category_reference(api, "Bills", subcategory),
    })
    assert response.status_code == 201
    assert response.json()["subcategory"]["name"] == subcategory


def test_bill_accepts_new_stored_subcategory(api: Api, ledger_app: FastAPI) -> None:
    with Session(ledger_app.state.database_engine) as session:
        category = session.scalar(select(Category).where(Category.name == "Bills"))
        assert category is not None
        subcategory = Subcategory(category_id=category.id, name="Other", position=99)
        session.add(subcategory)
        session.commit()
        category_id, subcategory_id = category.id, subcategory.id

    response = api("POST", "/bills", json={
        "recurrence": "one_off", "due_date": "2025-12-10", "amount": "40.00",
        "category_id": category_id, "subcategory_id": subcategory_id,
    })
    assert response.status_code == 201
    assert response.json()["subcategory"]["name"] == "Other"


def test_bill_classification_does_not_depend_on_category_name(
    api: Api, ledger_app: FastAPI
) -> None:
    with Session(ledger_app.state.database_engine) as session:
        bill_category = session.scalar(select(Category).where(Category.name == "Bills"))
        other_category = session.scalar(select(Category).where(Category.name == "Groceries"))
        assert bill_category is not None and other_category is not None
        bill_category.name = "Utilities"
        session.flush()
        other_category.name = "Bills"
        session.add(Expense(
            transaction_date=date(2025, 11, 3),
            amount=Decimal("10.00"),
            category_id=bill_category.id,
        ))
        session.commit()

    categories = {item["name"]: item for item in api("GET", "/categories").json()}
    assert categories["Utilities"]["is_bill_category"] is True
    assert categories["Bills"]["is_bill_category"] is False
    assert_invalid(record_expense(api, "2025-11-03", "5.00", "Utilities", "Water"), "category_id")
    assert record_expense(api, "2025-11-03", "7.00", "Bills").status_code == 201
    expenses = read_month(api, "/expenses", "2025-11")
    assert [expense["category"]["name"] for expense in expenses] == ["Bills"]
    assert read_month(api, "/summary", "2025-11")["total_expenses"] == "17.00"
    response = api("POST", "/bills", json={
        "recurrence": "one_off", "due_date": "2025-12-10", "amount": "40.00",
        **category_reference(api, "Utilities", "Water"),
    })
    assert response.status_code == 201
    response = api("POST", "/bills", json={
        "recurrence": "one_off", "due_date": "2025-12-10", "amount": "40.00",
        "category_id": categories["Bills"]["id"],
        "subcategory_id": category_reference(api, "Utilities", "Water")["subcategory_id"],
    })
    assert_invalid(response, "category_id")


def test_paid_bill_cannot_be_adjusted(api: Api) -> None:
    assert api("POST", "/bills", json={
        "recurrence": "one_off", "due_date": "2025-12-10",
        "amount": "40.00", **category_reference(api, "Bills", "Water"),
    }).status_code == 201
    occurrence = read_month(api, "/bills", "2025-12")[0]
    assert api("POST", f"/bills/occurrences/{occurrence['id']}/pay",
               json={"paid_amount": "40.00", "paid_date": "2025-12-10"}).status_code == 200
    response = api("PUT", f"/bills/occurrences/{occurrence['id']}/amount",
                   json={"amount": "20.00"})
    assert response.status_code == 409
    assert read_month(api, "/expenses", "2025-12") == []
    assert read_month(api, "/summary", "2025-12")["total_expenses"] == "40.00"


def test_concurrent_bill_payments_create_one_expense(api: Api, ledger_app: FastAPI) -> None:
    if ledger_app.state.database_engine.dialect.name != "postgresql":
        pytest.skip("Concurrent transaction test requires PostgreSQL.")
    assert api("POST", "/bills", json={
        "recurrence": "one_off", "due_date": "2025-12-10",
        "amount": "40.00", **category_reference(api, "Bills", "Water"),
    }).status_code == 201
    occurrence = read_month(api, "/bills", "2025-12")[0]
    barrier = Barrier(2, timeout=10)
    start = Barrier(2, timeout=10)

    def synchronize_unlocked_reads(conn, cursor, statement, parameters, context, executemany):
        sql = statement.lower()
        if sql.startswith("select") and "from bill_occurrences" in sql and "for update" not in sql:
            barrier.wait()

    engine = ledger_app.state.database_engine
    event.listen(engine, "after_cursor_execute", synchronize_unlocked_reads)
    try:
        def pay():
            start.wait()
            return api("POST", f"/bills/occurrences/{occurrence['id']}/pay",
                       json={"paid_amount": "40.00", "paid_date": "2025-12-10"})
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _: pay(), range(2)))
    finally:
        event.remove(engine, "after_cursor_execute", synchronize_unlocked_reads)
    assert sorted(response.status_code for response in responses) == [200, 409]
    assert read_month(api, "/expenses", "2025-12") == []
    with Session(engine) as session:
        assert session.scalar(select(func.count(Expense.id))) == 1


def test_manual_expense_can_be_edited(api: Api) -> None:
    created = record_expense(api, "2025-11-03", "12.36", "Beauty", "Hair")
    expense_id = created.json()["id"]
    beauty = category_reference(api, "Beauty", "Face")
    response = api(
        "PATCH",
        f"/expenses/{expense_id}",
        json={
            "transaction_date": "2025-11-08",
            "amount": "15.50",
            **beauty,
            "note": "Updated note",
        },
    )
    assert response.status_code == 200
    assert response.json()["transaction_date"] == "2025-11-08"
    assert response.json()["amount"] == "15.50"
    assert response.json()["subcategory"]["name"] == "Face"
    assert response.json()["note"] == "Updated note"
    assert read_month(api, "/expenses", "2025-11")[0]["id"] == expense_id


def test_edit_manual_expense_missing_or_invalid_is_explicit(api: Api) -> None:
    missing = api(
        "PATCH",
        "/expenses/999999",
        json={
            "transaction_date": "2025-11-08",
            "amount": "15.50",
            **category_reference(api, "Groceries"),
            "note": None,
        },
    )
    assert missing.status_code == 404

    created = record_expense(api, "2025-11-03", "12.36", "Groceries")
    invalid = api(
        "PATCH",
        f"/expenses/{created.json()['id']}",
        json={
            "transaction_date": "2025-11-08",
            "amount": "15.50",
            **category_reference(api, "Bills", "Water"),
            "note": None,
        },
    )
    assert_invalid(invalid, "category_id")
    assert created.json()["amount"] == "12.36"


def test_bill_edit_reschedules_unpaid_and_paid_history_is_unchanged(api: Api) -> None:
    category = category_reference(api, "Bills", "Water")
    created = api(
        "POST",
        "/bills",
        json={
            "recurrence": "monthly",
            "due_date": "2025-10-31",
            "amount": "40.00",
            **category,
        },
    )
    assert created.status_code == 201
    bill_id = created.json()["id"]
    paid = next(
        item
        for item in read_month(api, "/bills", "2025-11")
        if item["due_date"] == "2025-11-30"
    )
    assert api(
        "POST",
        f"/bills/occurrences/{paid['id']}/pay",
        json={"paid_amount": "40.00", "paid_date": "2025-11-10"},
    ).status_code == 200

    response = api(
        "PATCH",
        f"/bills/{bill_id}",
        json={
            "recurrence": "monthly",
            "due_date": "2025-12-15",
            "amount": "55.00",
            "subcategory_id": category_reference(api, "Bills", "Electricity")["subcategory_id"],
            "note": "Updated bill",
        },
    )
    assert response.status_code == 200
    unpaid = [
        item
        for item in read_month(api, "/bills", "2025-12")
        if item["status"] != "paid"
    ]
    assert any(item["due_date"] == "2025-12-15" for item in unpaid)
    assert all(item["amount"] == "55.00" for item in unpaid)
    paid_after = next(
        item
        for item in read_month(api, "/bills", "2025-11")
        if item["status"] == "paid"
    )
    assert paid_after["due_date"] == "2025-11-30"
    assert paid_after["paid_amount"] == "40.00"


def test_paid_occurrence_edit_synchronizes_linked_expense(
    api: Api, ledger_app: FastAPI
) -> None:
    category = category_reference(api, "Bills", "Water")
    assert api(
        "POST",
        "/bills",
        json={
            "recurrence": "one_off",
            "due_date": "2025-12-10",
            "amount": "40.00",
            **category,
        },
    ).status_code == 201
    occurrence = read_month(api, "/bills", "2025-12")[0]
    assert api(
        "POST",
        f"/bills/occurrences/{occurrence['id']}/pay",
        json={"paid_amount": "40.00", "paid_date": "2025-12-10"},
    ).status_code == 200

    response = api(
        "PATCH",
        f"/bills/occurrences/{occurrence['id']}",
        json={
            "due_date": "2025-12-12",
            "paid_date": "2025-12-11",
            "amount": "42.50",
            "note": "Corrected",
        },
    )
    assert response.status_code == 200
    assert response.json()["due_date"] == "2025-12-12"
    assert response.json()["paid_date"] == "2025-12-11"
    assert response.json()["paid_amount"] == "42.50"
    with Session(ledger_app.state.database_engine) as session:
        expense = session.scalar(
            select(Expense).where(Expense.amount == Decimal("42.50"))
        )
    assert expense is not None
    assert expense.transaction_date == date(2025, 12, 11)
    assert expense.note == "Corrected"


def test_expense_patch_updates_bill_payment_and_history(api: Api, ledger_app: FastAPI) -> None:
    bill_category = category_reference(api, "Bills", "Water")
    assert api(
        "POST",
        "/bills",
        json={
            "recurrence": "one_off",
            "due_date": "2025-12-10",
            "amount": "40.00",
            **bill_category,
        },
    ).status_code == 201
    occurrence = read_month(api, "/bills", "2025-12")[0]
    assert api(
        "POST",
        f"/bills/occurrences/{occurrence['id']}/pay",
        json={"paid_amount": "40.00", "paid_date": "2025-12-10"},
    ).status_code == 200
    with Session(ledger_app.state.database_engine) as session:
        paid_occurrence = session.get(BillOccurrence, occurrence["id"])
        assert paid_occurrence is not None
        expense_id = paid_occurrence.expense_id
        assert expense_id is not None

    response = api(
        "PATCH",
        f"/expenses/{expense_id}",
        json={
            "transaction_date": "2025-12-11",
            "amount": "42.50",
            **bill_category,
            "note": "Corrected through expense",
        },
    )
    assert response.status_code == 200
    assert response.json()["amount"] == "42.50"

    with Session(ledger_app.state.database_engine) as session:
        linked_occurrence = session.get(BillOccurrence, occurrence["id"])
        expense = session.get(Expense, expense_id)
        assert linked_occurrence is not None
        assert expense is not None
        assert linked_occurrence.paid_date == date(2025, 12, 11)
        assert linked_occurrence.amount == Decimal("42.50")
        assert linked_occurrence.paid_amount == Decimal("42.50")
        assert linked_occurrence.note == "Corrected through expense"
        assert expense.transaction_date == date(2025, 12, 11)
        assert expense.amount == Decimal("42.50")
        assert expense.note == "Corrected through expense"
        event = session.scalar(
            select(HistoryEvent)
            .where(
                HistoryEvent.entity_type == "expense",
                HistoryEvent.entity_id == expense_id,
                HistoryEvent.action == "updated",
            )
            .order_by(HistoryEvent.id.desc())
        )
        assert event is not None
        assert event.old_values["transaction_date"] == "2025-12-10"
        assert event.old_values["amount"] == "40.00"
        assert event.old_values["note"] is None
        assert event.new_values["transaction_date"] == "2025-12-11"
        assert event.new_values["amount"] == "42.50"
        assert event.new_values["note"] == "Corrected through expense"
        assert event.linked_entity_type == "bill_occurrence"
        assert event.linked_entity_id == occurrence["id"]


def test_expense_patch_commit_failure_rolls_back_bill_payment(
    api: Api, ledger_app: FastAPI
) -> None:
    bill_category = category_reference(api, "Bills", "Water")
    assert api(
        "POST",
        "/bills",
        json={
            "recurrence": "one_off",
            "due_date": "2025-12-10",
            "amount": "40.00",
            **bill_category,
        },
    ).status_code == 201
    occurrence = read_month(api, "/bills", "2025-12")[0]
    assert api(
        "POST",
        f"/bills/occurrences/{occurrence['id']}/pay",
        json={"paid_amount": "40.00", "paid_date": "2025-12-10"},
    ).status_code == 200
    with Session(ledger_app.state.database_engine) as session:
        paid_occurrence = session.get(BillOccurrence, occurrence["id"])
        assert paid_occurrence is not None
        expense_id = paid_occurrence.expense_id
        assert expense_id is not None

    with failing_commits(ledger_app):
        response = api(
            "PATCH",
            f"/expenses/{expense_id}",
            json={
                "transaction_date": "2025-12-11",
                "amount": "42.50",
                **bill_category,
                "note": "Must not persist",
            },
        )
    assert_sanitized_storage_failure(response)

    with Session(ledger_app.state.database_engine) as session:
        linked_occurrence = session.get(BillOccurrence, occurrence["id"])
        expense = session.get(Expense, expense_id)
        assert linked_occurrence is not None
        assert expense is not None
        assert linked_occurrence.paid_date == date(2025, 12, 10)
        assert linked_occurrence.amount == Decimal("40.00")
        assert linked_occurrence.paid_amount == Decimal("40.00")
        assert linked_occurrence.note is None
        assert expense.transaction_date == date(2025, 12, 10)
        assert expense.amount == Decimal("40.00")
        assert expense.note is None
        failed_updates = session.scalars(
            select(HistoryEvent).where(
                HistoryEvent.entity_type == "expense",
                HistoryEvent.entity_id == expense_id,
                HistoryEvent.action == "updated",
            )
        ).all()
        assert not any(
            event.new_values is not None
            and event.new_values.get("amount") == "42.50"
            for event in failed_updates
        )


def test_switch_monthly_to_one_off_preserves_all_unpaid_occurrences(api: Api) -> None:
    water = category_reference(api, "Bills", "Water")
    response = api("POST", "/bills", json={
        "recurrence": "monthly", "due_date": "2025-10-10",
        "amount": "40.00", **water, "note": "Original",
    })
    assert response.status_code == 201
    bill_id = response.json()["id"]
    before = read_month(api, "/bills", "2025-12")
    assert [item["due_date"] for item in before] == [
        "2025-10-10", "2025-11-10", "2025-12-10",
    ]

    response = api("PATCH", f"/bills/{bill_id}", json={
        "recurrence": "one_off", "due_date": "2025-10-10",
        "amount": "45.00", "subcategory_id": water["subcategory_id"],
        "note": "Updated",
    })
    assert response.status_code == 200
    after = read_month(api, "/bills", "2025-12")
    assert [item["id"] for item in after] == [item["id"] for item in before]
    assert [item["due_date"] for item in after] == [item["due_date"] for item in before]
    assert all(item["amount"] == "45.00" and item["note"] == "Updated" for item in after)
    assert len(read_month(api, "/bills", "2026-01")) == 3


@pytest.mark.parametrize(
    ("due_date", "read_date", "expected"),
    [
        ("2025-11-10", "2026-01", ["2025-11-10", "2025-12-10", "2026-01-10"]),
        ("2025-09-10", "2025-11", ["2025-09-10", "2025-10-10", "2025-11-10"]),
    ],
)
def test_monthly_reschedule_handles_dates_overlapping_existing_occurrences(
    api: Api, due_date: str, read_date: str, expected: list[str]
) -> None:
    water = category_reference(api, "Bills", "Water")
    response = api("POST", "/bills", json={
        "recurrence": "monthly", "due_date": "2025-10-10",
        "amount": "40.00", **water,
    })
    assert response.status_code == 201
    bill_id = response.json()["id"]
    before = read_month(api, "/bills", "2025-12")
    assert len(before) == 3
    response = api("PATCH", f"/bills/{bill_id}", json={
        "recurrence": "monthly", "due_date": due_date,
        "amount": "40.00", "subcategory_id": water["subcategory_id"],
        "note": None,
    })
    assert response.status_code == 200
    after = read_month(api, "/bills", read_date)
    assert [item["due_date"] for item in after] == expected
    assert [item["id"] for item in after] == [item["id"] for item in before]


def test_correcting_paid_recurring_due_date_does_not_generate_duplicate(api: Api) -> None:
    water = category_reference(api, "Bills", "Water")
    response = api("POST", "/bills", json={
        "recurrence": "monthly", "due_date": "2025-11-10",
        "amount": "40.00", **water,
    })
    assert response.status_code == 201
    occurrence = read_month(api, "/bills", "2025-11")[0]
    assert api("POST", f"/bills/occurrences/{occurrence['id']}/pay", json={
        "paid_amount": "40.00", "paid_date": "2025-11-10",
    }).status_code == 200
    response = api("PATCH", f"/bills/occurrences/{occurrence['id']}", json={
        "due_date": "2025-11-11", "paid_date": "2025-11-10",
        "amount": "40.00", "note": None,
    })
    assert response.status_code == 200
    occurrences = read_month(api, "/bills", "2025-11")
    assert len(occurrences) == 1
    assert occurrences[0]["id"] == occurrence["id"]
    assert occurrences[0]["due_date"] == "2025-11-11"
    response = api("PATCH", f"/bills/occurrences/{occurrence['id']}", json={
        "due_date": "2025-11-12", "paid_date": "2025-11-10",
        "amount": "40.00", "note": None,
    })
    assert response.status_code == 200
    occurrences = read_month(api, "/bills", "2025-11")
    assert len(occurrences) == 1
    assert occurrences[0]["due_date"] == "2025-11-12"


@pytest.mark.parametrize("corrected_due_date", ["2025-11-11", "2025-12-01"])
def test_changing_schedule_does_not_create_another_bill_for_paid_month(
    api: Api, corrected_due_date: str
) -> None:
    water = category_reference(api, "Bills", "Water")
    response = api("POST", "/bills", json={
        "recurrence": "monthly", "due_date": "2025-11-10",
        "amount": "40.00", **water,
    })
    bill_id = response.json()["id"]
    occurrences = read_month(api, "/bills", "2025-12")
    paid = occurrences[0]
    assert api("POST", f"/bills/occurrences/{paid['id']}/pay", json={
        "paid_amount": "40.00", "paid_date": "2025-11-10",
    }).status_code == 200
    assert api("PATCH", f"/bills/occurrences/{paid['id']}", json={
        "due_date": corrected_due_date, "paid_date": "2025-11-10",
        "amount": "40.00", "note": None,
    }).status_code == 200
    assert api("PATCH", f"/bills/{bill_id}", json={
        "recurrence": "monthly", "due_date": "2025-11-15",
        "amount": "45.00", "subcategory_id": water["subcategory_id"],
        "note": None,
    }).status_code == 200
    november = read_month(api, "/bills", "2025-11")
    assert [item["id"] for item in november] == (
        [paid["id"]] if corrected_due_date.startswith("2025-11") else []
    )
    december = read_month(api, "/bills", "2025-12")
    unpaid = [item for item in december if item["status"] != "paid"]
    assert len(unpaid) == 1
    assert unpaid[0]["id"] == occurrences[1]["id"]
    assert unpaid[0]["due_date"] == "2025-12-15"
    assert unpaid[0]["amount"] == "45.00"


def test_paid_occurrence_due_date_conflict_does_not_change_linked_records(
    api: Api, ledger_app: FastAPI
) -> None:
    water = category_reference(api, "Bills", "Water")
    assert api("POST", "/bills", json={
        "recurrence": "monthly", "due_date": "2025-11-10",
        "amount": "40.00", **water,
    }).status_code == 201
    occurrences = read_month(api, "/bills", "2025-12")
    paid = occurrences[0]
    assert api("POST", f"/bills/occurrences/{paid['id']}/pay", json={
        "paid_amount": "40.00", "paid_date": "2025-11-10",
    }).status_code == 200
    response = api("PATCH", f"/bills/occurrences/{paid['id']}", json={
        "due_date": occurrences[1]["due_date"], "paid_date": "2025-11-11",
        "amount": "60.00", "note": "Must not persist",
    })
    assert response.status_code == 409
    with Session(ledger_app.state.database_engine) as session:
        occurrence = session.get(BillOccurrence, paid["id"])
        assert occurrence is not None
        expense = session.get(Expense, occurrence.expense_id)
        assert occurrence.due_date == date(2025, 11, 10)
        assert occurrence.paid_date == date(2025, 11, 10)
        assert occurrence.paid_amount == Decimal("40.00")
        assert occurrence.note is None
        assert expense is not None
        assert expense.transaction_date == date(2025, 11, 10)
        assert expense.amount == Decimal("40.00")
        assert expense.note is None


def test_paid_due_date_rejects_conflict_with_ungenerated_recurring_occurrence(api: Api) -> None:
    water = category_reference(api, "Bills", "Water")
    assert api("POST", "/bills", json={
        "recurrence": "monthly", "due_date": "2025-11-10",
        "amount": "40.00", **water,
    }).status_code == 201
    paid = read_month(api, "/bills", "2025-11")[0]
    assert api("POST", f"/bills/occurrences/{paid['id']}/pay", json={
        "paid_amount": "40.00", "paid_date": "2025-11-10",
    }).status_code == 200
    response = api("PATCH", f"/bills/occurrences/{paid['id']}", json={
        "due_date": "2025-12-10", "paid_date": "2025-11-10",
        "amount": "40.00", "note": None,
    })
    assert response.status_code == 409
    december = read_month(api, "/bills", "2025-12")
    assert len(december) == 1
    assert december[0]["status"] != "paid"
    assert december[0]["due_date"] == "2025-12-10"


def test_paid_occurrence_edit_commit_failure_rolls_back_both_records(
    api: Api, ledger_app: FastAPI
) -> None:
    assert api("POST", "/bills", json={
        "recurrence": "one_off", "due_date": "2025-11-10",
        "amount": "40.00", **category_reference(api, "Bills", "Water"),
    }).status_code == 201
    paid = read_month(api, "/bills", "2025-11")[0]
    assert api("POST", f"/bills/occurrences/{paid['id']}/pay", json={
        "paid_amount": "40.00", "paid_date": "2025-11-10",
    }).status_code == 200
    with failing_commits(ledger_app):
        response = api("PATCH", f"/bills/occurrences/{paid['id']}", json={
            "due_date": "2025-11-11", "paid_date": "2025-11-11",
            "amount": "60.00", "note": "Must not persist",
        })
    assert_sanitized_storage_failure(response)
    with Session(ledger_app.state.database_engine) as session:
        occurrence = session.get(BillOccurrence, paid["id"])
        assert occurrence is not None
        expense = session.get(Expense, occurrence.expense_id)
        assert occurrence.due_date == date(2025, 11, 10)
        assert occurrence.paid_date == date(2025, 11, 10)
        assert occurrence.paid_amount == Decimal("40.00")
        assert occurrence.note is None
        assert expense is not None
        assert expense.transaction_date == date(2025, 11, 10)
        assert expense.amount == Decimal("40.00")
        assert expense.note is None


def test_concurrent_paid_due_date_corrections_report_conflict(
    api: Api, ledger_app: FastAPI
) -> None:
    engine = ledger_app.state.database_engine
    if engine.dialect.name != "postgresql":
        pytest.skip("Concurrent transaction test requires PostgreSQL.")
    water = category_reference(api, "Bills", "Water")
    assert api("POST", "/bills", json={
        "recurrence": "monthly", "due_date": "2025-11-10",
        "amount": "40.00", **water,
    }).status_code == 201
    occurrences = read_month(api, "/bills", "2025-12")
    for item in occurrences:
        assert api("POST", f"/bills/occurrences/{item['id']}/pay", json={
            "paid_amount": "40.00", "paid_date": item["due_date"],
        }).status_code == 200
    barrier = Barrier(2, timeout=10)

    def synchronize_reads(conn, cursor, statement, parameters, context, executemany):
        if statement.lower().startswith("select bill_occurrences.bill_id "):
            barrier.wait()

    def correct(item):
        return api("PATCH", f"/bills/occurrences/{item['id']}", json={
            "due_date": "2025-11-20", "paid_date": item["due_date"],
            "amount": "40.00", "note": None,
        })

    event.listen(engine, "after_cursor_execute", synchronize_reads)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(correct, occurrences))
    finally:
        event.remove(engine, "after_cursor_execute", synchronize_reads)
    assert sorted(response.status_code for response in responses) == [200, 409]


def test_bill_reschedule_commit_failure_rolls_back_all_changes(
    api: Api, ledger_app: FastAPI
) -> None:
    water = category_reference(api, "Bills", "Water")
    response = api("POST", "/bills", json={
        "recurrence": "monthly", "due_date": "2025-10-10",
        "amount": "40.00", **water,
    })
    bill_id = response.json()["id"]
    before = read_month(api, "/bills", "2025-12")
    with failing_commits(ledger_app):
        response = api("PATCH", f"/bills/{bill_id}", json={
            "recurrence": "monthly", "due_date": "2025-11-10",
            "amount": "45.00", "subcategory_id": water["subcategory_id"],
            "note": "Must not persist",
        })
    assert_sanitized_storage_failure(response)
    with Session(ledger_app.state.database_engine) as session:
        bill = session.get(Bill, bill_id)
        assert bill is not None
        assert bill.first_due_date == date(2025, 10, 10)
        assert bill.default_amount == Decimal("40.00")
        occurrences = session.scalars(
            select(BillOccurrence)
            .where(BillOccurrence.bill_id == bill_id)
            .order_by(BillOccurrence.id)
        ).all()
        assert [item.due_date.isoformat() for item in occurrences] == [
            item["due_date"] for item in before
        ]
        assert all(item.amount == Decimal("40.00") for item in occurrences)


def test_edit_paid_occurrence_rejects_future_paid_date(api: Api) -> None:
    assert api(
        "POST",
        "/bills",
        json={
            "recurrence": "one_off",
            "due_date": "2025-12-10",
            "amount": "40.00",
            **category_reference(api, "Bills", "Water"),
        },
    ).status_code == 201
    occurrence = read_month(api, "/bills", "2025-12")[0]
    assert api(
        "POST",
        f"/bills/occurrences/{occurrence['id']}/pay",
        json={"paid_amount": "40.00", "paid_date": "2025-12-10"},
    ).status_code == 200
    response = api(
        "PATCH",
        f"/bills/occurrences/{occurrence['id']}",
        json={
            "due_date": "2025-12-12",
            "paid_date": "2025-12-16",
            "amount": "42.50",
            "note": None,
        },
    )
    assert_invalid(response, "paid_date")


def test_concurrent_bill_listing_is_read_only(api: Api, ledger_app: FastAPI) -> None:
    assert api("POST", "/bills", json={
        "recurrence": "monthly", "due_date": "2025-11-30",
        "amount": "40.00", **category_reference(api, "Bills", "Water"),
    }).status_code == 201
    with Session(ledger_app.state.database_engine) as session:
        assert materialize_monthly_occurrences(session, date(2025, 12, 15)) == 0
        assert materialize_monthly_occurrences(session, date(2025, 12, 15)) == 0

    start = Barrier(2, timeout=10)
    statements: list[str] = []
    commits: list[bool] = []

    def record_statement(conn, cursor, statement, parameters, context, executemany):
        sql = statement.lower()
        statements.append(sql)

    def record_commit(conn):
        commits.append(True)

    def list_bills():
        start.wait()
        return api("GET", "/bills", params={"month": "2025-12"})

    engine = ledger_app.state.database_engine
    event.listen(engine, "before_cursor_execute", record_statement)
    event.listen(engine, "commit", record_commit)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _: list_bills(), range(2)))
    finally:
        event.remove(engine, "before_cursor_execute", record_statement)
        event.remove(engine, "commit", record_commit)
    assert [response.status_code for response in responses] == [200, 200]
    assert not commits
    assert len(statements) == 2
    assert all(
        not statement.lstrip().startswith(("insert", "update", "delete"))
        and "for update" not in statement
        for statement in statements
    )
    for response in responses:
        december = [bill for bill in response.json() if bill["due_date"] == "2025-12-30"]
        assert len(december) == 1
        assert december[0]["amount"] == "40.00"
    assert responses[0].json() == responses[1].json()


def test_delete_expense_excludes_it_from_lists_totals_and_budgets(api: Api) -> None:
    response = api("POST", "/expenses", json={
        "transaction_date": "2025-11-03",
        "amount": "12.36",
        "category_id": category_reference(api, "Beauty", "Hairdresser")["category_id"],
        "subcategory_id": category_reference(api, "Beauty", "Hairdresser")["subcategory_id"],
        "note": "Remove me",
    })
    assert response.status_code == 201
    expense_id = response.json()["id"]

    delete = api("DELETE", f"/expenses/{expense_id}")
    assert delete.status_code == 200
    assert read_month(api, "/expenses", "2025-11") == []
    summary = read_month(api, "/summary", "2025-11")
    assert summary["total_expenses"] == "0.00"
    beauty = next(
        item for item in summary["category_budgets"]
        if item["category"]["name"] == "Beauty"
    )
    assert beauty["spent"] == "0.00"

    missing = api("DELETE", f"/expenses/{expense_id}")
    assert missing.status_code == 404


def test_delete_bill_hides_occurrences_but_keeps_generated_expense(api: Api) -> None:
    water = category_reference(api, "Bills", "Water")
    bill = api("POST", "/bills", json={
        "recurrence": "one_off",
        "due_date": "2025-11-10",
        "amount": "40.00",
        **water,
    })
    assert bill.status_code == 201
    bill_id = bill.json()["id"]
    occurrence = read_month(api, "/bills", "2025-11")[0]
    paid = api("POST", f"/bills/occurrences/{occurrence['id']}/pay", json={
        "paid_amount": "40.00",
        "paid_date": "2025-11-12",
    })
    assert paid.status_code == 200

    deleted = api("DELETE", f"/bills/{bill_id}")
    assert deleted.status_code == 200
    assert read_month(api, "/bills", "2025-11") == []
    assert read_month(api, "/expenses", "2025-11") == []
    summary = read_month(api, "/summary", "2025-11")
    assert summary["total_expenses"] == "40.00"
    bills = next(
        item for item in summary["category_budgets"]
        if item["category"]["name"] == "Bills"
    )
    assert bills["spent"] == "40.00"


def test_delete_paid_bill_expense_reopens_occurrence_atomically(
    api: Api, ledger_app: FastAPI
) -> None:
    bill = api("POST", "/bills", json={
        "recurrence": "one_off",
        "due_date": "2025-11-10",
        "amount": "40.00",
        **category_reference(api, "Bills", "Water"),
    })
    assert bill.status_code == 201
    occurrence = read_month(api, "/bills", "2025-11")[0]
    paid = api("POST", f"/bills/occurrences/{occurrence['id']}/pay", json={
        "paid_amount": "40.00",
        "paid_date": "2025-11-12",
    })
    assert paid.status_code == 200
    corrected = api("PATCH", f"/bills/occurrences/{occurrence['id']}", json={
        "due_date": "2025-11-11",
        "paid_date": "2025-11-12",
        "amount": "55.00",
        "note": "Corrected payment",
    })
    assert corrected.status_code == 200
    with Session(ledger_app.state.database_engine) as session:
        expense_id = session.get(BillOccurrence, occurrence["id"]).expense_id
    assert expense_id is not None

    deleted = api("DELETE", f"/expenses/{expense_id}")
    assert deleted.status_code == 200
    reopened = read_month(api, "/bills", "2025-11")[0]
    assert reopened["status"] == "overdue"
    assert reopened["due_date"] == "2025-11-10"
    assert reopened["amount"] == "40.00"
    assert reopened["paid_amount"] is None
    assert reopened["paid_date"] is None
    assert reopened["note"] is None
    assert read_month(api, "/summary", "2025-11")["total_expenses"] == "0.00"


def test_delete_expense_commit_failure_is_not_reported_as_success(
    api: Api, ledger_app: FastAPI
) -> None:
    response = api("POST", "/expenses", json={
        "transaction_date": "2025-11-03",
        "amount": "12.36",
        **category_reference(api, "Beauty", "Hairdresser"),
        "note": None,
    })
    assert response.status_code == 201
    expense_id = response.json()["id"]
    with failing_commits(ledger_app):
        deleted = api("DELETE", f"/expenses/{expense_id}")
    assert_sanitized_storage_failure(deleted)
    with Session(ledger_app.state.database_engine) as session:
        expense = session.get(Expense, expense_id)
        assert expense is not None
        assert expense.deleted_at is None


def test_history_records_expense_creation_edit_and_bill_payment(api: Api) -> None:
    created = record_expense(
        api,
        "2025-11-03",
        "12.36",
        "Groceries",
    )
    assert created.status_code == 201
    expense_id = created.json()["id"]

    updated = api("PATCH", f"/expenses/{expense_id}", json={
        "transaction_date": "2025-11-04",
        "amount": "13.36",
        **category_reference(api, "Groceries"),
        "note": "Updated",
    })
    assert updated.status_code == 200

    bill_category = category_reference(api, "Bills", "Water")
    bill = api("POST", "/bills", json={
        "recurrence": "one_off",
        "due_date": "2025-11-10",
        "amount": "40.00",
        **bill_category,
        "note": "Rent",
    })
    assert bill.status_code == 201
    bill_id = bill.json()["id"]
    occurrence_id = read_month(api, "/bills", "2025-11")[0]["id"]
    paid = api("POST", f"/bills/occurrences/{occurrence_id}/pay", json={
        "paid_amount": "40.00",
        "paid_date": "2025-11-10",
    })
    assert paid.status_code == 200

    history = api("GET", "/history")
    assert history.status_code == 200
    page = history.json()
    events = page["items"]
    assert page["next_cursor"] is None
    assert any(
        event["action"] == "updated"
        and event["entity_type"] == "expense"
        and event["entity_id"] == expense_id
        and event["old_values"]["amount"] == "12.36"
        and event["new_values"]["amount"] == "13.36"
        for event in events
    )
    assert any(
        event["action"] == "created"
        and event["entity_type"] == "bill"
        and event["entity_id"] == bill_id
        for event in events
    )
    assert any(
        event["action"] == "paid"
        and event["entity_type"] == "bill_occurrence"
        and event["linked_entity_type"] == "expense"
        and event["linked_entity_id"] is not None
        for event in events
    )


def test_history_pagination_is_bounded_stable_and_has_continuation(
    api: Api,
    ledger_app: FastAPI,
) -> None:
    with Session(ledger_app.state.database_engine) as session:
        timestamp = datetime(2025, 12, 1, 12, 0, tzinfo=timezone.utc)
        session.add_all(
            HistoryEvent(
                occurred_at=timestamp,
                action="created",
                entity_type="expense",
                entity_id=index,
                old_values=None,
                new_values={"amount": "1.00"},
            )
            for index in range(1, 31)
        )
        session.commit()

    first = api("GET", "/history", params={"limit": 10})
    assert first.status_code == 200
    first_page = first.json()
    assert len(first_page["items"]) == 10
    assert first_page["next_cursor"] is not None

    second = api(
        "GET",
        "/history",
        params={"limit": 10, "cursor": first_page["next_cursor"]},
    )
    assert second.status_code == 200
    second_page = second.json()
    assert len(second_page["items"]) == 10
    assert second_page["next_cursor"] is not None
    assert {item["id"] for item in first_page["items"]}.isdisjoint(
        {item["id"] for item in second_page["items"]}
    )
    assert [item["id"] for item in first_page["items"]] == sorted(
        (item["id"] for item in first_page["items"]),
        reverse=True,
    )

    maximum = api("GET", "/history", params={"limit": 25})
    assert maximum.status_code == 200
    assert len(maximum.json()["items"]) == 25

    invalid_limit = api("GET", "/history", params={"limit": 26})
    assert invalid_limit.status_code == 422
    invalid_cursor = api("GET", "/history", params={"cursor": 999999})
    assert invalid_cursor.status_code == 422


def test_empty_history_page(api: Api) -> None:
    response = api("GET", "/history")
    assert response.status_code == 200
    assert response.json() == {"items": [], "next_cursor": None}
