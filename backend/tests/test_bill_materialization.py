import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from threading import Barrier

import pytest
from fastapi import FastAPI
from sqlalchemy import event, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app import bill_scheduler
from app.ledger_service import materialize_monthly_occurrences
from app.models import Bill, BillOccurrence
from test_ledger import category_reference, read_month


def test_scheduler_runs_once_on_startup_and_stops(ledger_app: FastAPI, monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(bill_scheduler, "_materialize", lambda app: calls.append(app))

    async def run() -> None:
        async with bill_scheduler.application_lifespan(ledger_app):
            await asyncio.sleep(0)
            assert calls == [ledger_app]

    asyncio.run(run())
    assert calls == [ledger_app]


def test_scheduler_waits_until_local_midnight(ledger_app: FastAPI, monkeypatch) -> None:
    waits = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2025, 12, 31, 23, 59, 30)

    async def stop_after_sleep(seconds):
        waits.append(seconds)
        raise asyncio.CancelledError

    monkeypatch.setattr(bill_scheduler, "datetime", Clock)
    monkeypatch.setattr(bill_scheduler.asyncio, "sleep", stop_after_sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(bill_scheduler._run_periodically(ledger_app))
    assert waits == [30]


def test_scheduler_logs_storage_failure_and_retries(ledger_app: FastAPI, monkeypatch, caplog) -> None:
    calls = []

    def materialize(app):
        calls.append(app)
        if len(calls) == 1:
            raise OperationalError("COMMIT", {}, Exception("failure"))

    monkeypatch.setattr(bill_scheduler, "_materialize", materialize)

    async def run() -> None:
        await bill_scheduler._run_once(ledger_app)
        await bill_scheduler._run_once(ledger_app)

    monkeypatch.setattr(bill_scheduler.LOGGER, "disabled", False)
    bill_scheduler.LOGGER.addHandler(caplog.handler)
    try:
        asyncio.run(run())
    finally:
        bill_scheduler.LOGGER.removeHandler(caplog.handler)
    assert len(calls) == 2
    assert "Bill occurrence materialization failed" in caplog.text


def create_monthly(api, due_date: str) -> int:
    response = api("POST", "/bills", json={
        "recurrence": "monthly",
        "due_date": due_date,
        "amount": "40.00",
        **category_reference(api, "Bills", "Water"),
    })
    assert response.status_code == 201
    return response.json()["id"]


def test_startup_catches_up_existing_bills(api, ledger_app: FastAPI, monkeypatch) -> None:
    bill_id = create_monthly(api, "2025-12-10")

    class Clock(date):
        @classmethod
        def today(cls):
            return cls(2026, 2, 1)

    monkeypatch.setattr(bill_scheduler, "date", Clock)

    async def start() -> None:
        async with bill_scheduler.application_lifespan(ledger_app):
            pass

    asyncio.run(start())
    with Session(ledger_app.state.database_engine) as session:
        due_dates = session.scalars(
            select(BillOccurrence.due_date)
            .where(BillOccurrence.bill_id == bill_id)
            .order_by(BillOccurrence.due_date)
        ).all()
    assert due_dates == [date(2025, 12, 10), date(2026, 1, 10), date(2026, 2, 10)]


def test_future_start_and_catch_up_after_downtime(api, ledger_app: FastAPI) -> None:
    bill_id = create_monthly(api, "2026-03-31")
    engine = ledger_app.state.database_engine
    with Session(engine) as session:
        assert materialize_monthly_occurrences(session, date(2026, 2, 1)) == 0
    assert [item["due_date"] for item in read_month(api, "/bills", "2026-02")] == []

    with Session(engine) as session:
        assert materialize_monthly_occurrences(session, date(2026, 6, 1)) == 3
        assert materialize_monthly_occurrences(session, date(2026, 6, 1)) == 0
        bill = session.get(Bill, bill_id)
        assert bill is not None
        assert bill.materialized_through == date(2026, 6, 1)
        occurrences = session.scalars(
            select(BillOccurrence.due_date).where(BillOccurrence.bill_id == bill_id)
            .order_by(BillOccurrence.due_date)
        ).all()
    assert occurrences == [
        date(2026, 3, 31), date(2026, 4, 30),
        date(2026, 5, 31), date(2026, 6, 30),
    ]


def test_leap_year_occurrence_uses_last_day_of_february(api, ledger_app: FastAPI) -> None:
    bill_id = create_monthly(api, "2028-01-31")
    with Session(ledger_app.state.database_engine) as session:
        assert materialize_monthly_occurrences(session, date(2028, 2, 1)) == 1
        due_dates = session.scalars(
            select(BillOccurrence.due_date).where(BillOccurrence.bill_id == bill_id)
            .order_by(BillOccurrence.due_date)
        ).all()
    assert due_dates == [date(2028, 1, 31), date(2028, 2, 29)]


def test_scheduler_failure_rolls_back_and_retries(api, ledger_app: FastAPI) -> None:
    bill_id = create_monthly(api, "2025-12-10")
    engine = ledger_app.state.database_engine

    def fail_commit(connection):
        raise OperationalError("COMMIT", {}, Exception("failure"))

    event.listen(engine, "commit", fail_commit)
    try:
        with Session(engine) as session:
            with pytest.raises(OperationalError):
                materialize_monthly_occurrences(session, date(2026, 2, 1))
    finally:
        event.remove(engine, "commit", fail_commit)

    with Session(engine) as session:
        bill = session.get(Bill, bill_id)
        assert bill is not None
        assert bill.materialized_through == date(2025, 12, 1)
        assert materialize_monthly_occurrences(session, date(2026, 2, 1)) == 2
        assert len(session.scalars(
            select(BillOccurrence).where(BillOccurrence.bill_id == bill_id)
        ).all()) == 3


def test_scheduler_ignores_deleted_bills(api, ledger_app: FastAPI) -> None:
    bill_id = create_monthly(api, "2025-12-10")
    assert api("DELETE", f"/bills/{bill_id}").status_code == 200
    with Session(ledger_app.state.database_engine) as session:
        assert materialize_monthly_occurrences(session, date(2026, 2, 1)) == 0
        assert len(session.scalars(
            select(BillOccurrence).where(BillOccurrence.bill_id == bill_id)
        ).all()) == 1


def test_scheduler_queries_do_not_grow_with_bill_history(api, ledger_app: FastAPI) -> None:
    create_monthly(api, "2010-01-10")
    engine = ledger_app.state.database_engine
    selects: list[str] = []

    def record_select(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().lower().startswith("select"):
            selects.append(statement)

    event.listen(engine, "before_cursor_execute", record_select)
    try:
        with Session(engine) as session:
            assert materialize_monthly_occurrences(session, date(2026, 1, 1)) == 1
    finally:
        event.remove(engine, "before_cursor_execute", record_select)
    assert len(selects) == 2


def test_changed_schedule_preserves_paid_month_on_catch_up(api, ledger_app: FastAPI) -> None:
    bill_id = create_monthly(api, "2025-11-10")
    november = read_month(api, "/bills", "2025-11")[0]
    assert api("POST", f"/bills/occurrences/{november['id']}/pay", json={
        "paid_amount": "40.00", "paid_date": "2025-11-10",
    }).status_code == 200
    assert api("PATCH", f"/bills/{bill_id}", json={
        "recurrence": "monthly", "due_date": "2025-11-15",
        "amount": "40.00", "subcategory_id": november["subcategory"]["id"],
        "note": None,
    }).status_code == 200
    with Session(ledger_app.state.database_engine) as session:
        materialize_monthly_occurrences(session, date(2025, 12, 15))
    november_after = read_month(api, "/bills", "2025-11")
    assert [item["id"] for item in november_after] == [november["id"]]


def test_concurrent_scheduler_runs_are_serialized(api, ledger_app: FastAPI) -> None:
    engine = ledger_app.state.database_engine
    if engine.dialect.name != "postgresql":
        pytest.skip("Concurrent scheduler test requires PostgreSQL.")
    bill_id = create_monthly(api, "2025-12-10")
    start = Barrier(2, timeout=10)

    def run() -> int:
        with Session(engine) as session:
            start.wait()
            return materialize_monthly_occurrences(session, date(2026, 2, 1))

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: run(), range(2))) == [0, 2]
    with Session(engine) as session:
        assert len(session.scalars(
            select(BillOccurrence).where(BillOccurrence.bill_id == bill_id)
        ).all()) == 3
