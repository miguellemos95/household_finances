from datetime import date, datetime, timezone
from decimal import Decimal
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Bill, BillOccurrence, Expense, HistoryEvent


def _iso_date(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _amount(value: Decimal | None) -> str | None:
    return format(value, ".2f") if value is not None else None


def expense_values(expense: Expense) -> dict:
    return {
        "transaction_date": _iso_date(expense.transaction_date),
        "amount": _amount(expense.amount),
        "category_id": expense.category_id,
        "subcategory_id": expense.subcategory_id,
        "note": expense.note,
    }


def bill_values(bill: Bill) -> dict:
    return {
        "recurrence": bill.recurrence,
        "first_due_date": _iso_date(bill.first_due_date),
        "due_day": bill.due_day,
        "default_amount": _amount(bill.default_amount),
        "category_id": bill.category_id,
        "subcategory_id": bill.subcategory_id,
        "note": bill.note,
    }


def occurrence_values(occurrence: BillOccurrence) -> dict:
    return {
        "due_date": _iso_date(occurrence.due_date),
        "amount": _amount(occurrence.amount),
        "status": occurrence.status,
        "paid_amount": _amount(occurrence.paid_amount),
        "paid_date": _iso_date(occurrence.paid_date),
        "category_id": occurrence.category_id,
        "subcategory_id": occurrence.subcategory_id,
        "note": occurrence.note,
    }


def record(
    session: Session,
    *,
    action: str,
    entity_type: str,
    entity_id: int,
    old_values: dict | None,
    new_values: dict | None,
    linked_entity_type: str | None = None,
    linked_entity_id: int | None = None,
) -> None:
    session.add(HistoryEvent(
        occurred_at=datetime.now(timezone.utc),
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        old_values=old_values,
        new_values=new_values,
        linked_entity_type=linked_entity_type,
        linked_entity_id=linked_entity_id,
    ))


def list_history(session: Session) -> Sequence[HistoryEvent]:
    return session.scalars(
        select(HistoryEvent).order_by(
            HistoryEvent.occurred_at.desc(),
            HistoryEvent.id.desc(),
        )
    ).all()
