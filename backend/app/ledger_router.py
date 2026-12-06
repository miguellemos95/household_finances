from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from sqlalchemy.orm import Session

from app import history_service, ledger_service
from app.database import get_session
from app.months import Month
from app.schemas import (
    MAX_ENTITY_ID,
    BudgetSet,
    CategoryBudgetRead,
    CategoryRead,
    ExpenseCreate,
    ExpenseRead,
    IncomeCreate,
    IncomeRead,
    MemberRead,
    MemberRename,
    MonthlySummary,
    BillCreate,
    BillRead,
    BillOccurrenceAmount,
    BillOccurrenceRead,
    BillPay,
    BillUpdate,
    ExpenseUpdate,
    HistoryEventRead,
    HistoryPage,
    PaidBillOccurrenceUpdate,
)

router = APIRouter(tags=["ledger"])


def get_today() -> date:
    return date.today()


SessionDependency = Annotated[Session, Depends(get_session)]
MonthQuery = Annotated[Month, Query(description="Calendar month in YYYY-MM format.")]


@router.get("/categories", response_model=list[CategoryRead])
def read_categories(session: SessionDependency):
    return ledger_service.list_categories(session)


@router.get("/members", response_model=list[MemberRead])
def read_members(session: SessionDependency):
    return ledger_service.list_members(session)


@router.patch("/members/{member_id}", response_model=MemberRead)
def rename_member(
    member_id: Annotated[int, Path(ge=1, le=MAX_ENTITY_ID)],
    change: MemberRename,
    session: SessionDependency,
):
    return ledger_service.rename_member(session, member_id, change.name)


@router.post("/expenses", response_model=ExpenseRead, status_code=201)
def create_expense(
    entry: ExpenseCreate,
    session: SessionDependency,
    today: Annotated[date, Depends(get_today)],
):
    return ledger_service.record_expense(session, entry, today)


@router.get("/expenses", response_model=list[ExpenseRead])
def read_expenses(month: MonthQuery, session: SessionDependency):
    return ledger_service.list_expenses(session, month)


@router.patch("/expenses/{expense_id}", response_model=ExpenseRead)
def update_expense(
    expense_id: Annotated[int, Path(ge=1, le=MAX_ENTITY_ID)],
    change: ExpenseUpdate,
    session: SessionDependency,
    today: Annotated[date, Depends(get_today)],
):
    return ledger_service.update_expense(session, expense_id, change, today)


@router.delete("/expenses/{expense_id}", response_model=ExpenseRead)
def delete_expense(
    expense_id: Annotated[int, Path(ge=1, le=MAX_ENTITY_ID)],
    session: SessionDependency,
):
    return ledger_service.delete_expense(session, expense_id)


@router.post("/incomes", response_model=IncomeRead, status_code=201)
def create_income(entry: IncomeCreate, session: SessionDependency):
    return ledger_service.record_income(session, entry)


@router.get("/incomes", response_model=list[IncomeRead])
def read_incomes(month: MonthQuery, session: SessionDependency):
    return ledger_service.list_incomes(session, month)


@router.get("/summary", response_model=MonthlySummary)
def read_summary(month: MonthQuery, session: SessionDependency):
    return ledger_service.get_monthly_summary(session, month)


@router.put("/budgets/{category_id}", response_model=CategoryBudgetRead)
def set_budget(
    category_id: Annotated[int, Path(ge=1, le=MAX_ENTITY_ID)],
    month: MonthQuery,
    change: BudgetSet,
    session: SessionDependency,
):
    return ledger_service.set_category_budget(
        session, category_id, month, change.amount
    )


@router.post("/bills", response_model=BillRead, status_code=201)
def create_bill(entry: BillCreate, session: SessionDependency, today: Annotated[date, Depends(get_today)]):
    return ledger_service.create_bill(session, entry, today)


@router.patch("/bills/{bill_id}", response_model=BillRead)
def update_bill(
    bill_id: Annotated[int, Path(ge=1, le=MAX_ENTITY_ID)],
    change: BillUpdate,
    session: SessionDependency,
):
    return ledger_service.update_bill(session, bill_id, change)


@router.delete("/bills/{bill_id}", response_model=BillRead)
def delete_bill(
    bill_id: Annotated[int, Path(ge=1, le=MAX_ENTITY_ID)],
    session: SessionDependency,
):
    return ledger_service.delete_bill(session, bill_id)


@router.get("/bills", response_model=list[BillOccurrenceRead])
def read_bills(month: MonthQuery, session: SessionDependency, today: Annotated[date, Depends(get_today)]):
    return ledger_service.list_bill_occurrences(session, month, today)


@router.put("/bills/occurrences/{occurrence_id}/amount", response_model=BillOccurrenceRead)
def adjust_bill_amount(
    occurrence_id: Annotated[int, Path(ge=1, le=MAX_ENTITY_ID)],
    change: BillOccurrenceAmount,
    session: SessionDependency,
    today: Annotated[date, Depends(get_today)],
):
    return ledger_service.adjust_bill_occurrence(session, occurrence_id, change.amount, today)


@router.post("/bills/occurrences/{occurrence_id}/pay", response_model=BillOccurrenceRead)
def pay_bill(
    occurrence_id: Annotated[int, Path(ge=1, le=MAX_ENTITY_ID)],
    change: BillPay,
    session: SessionDependency,
    today: Annotated[date, Depends(get_today)],
):
    return ledger_service.pay_bill_occurrence(
        session, occurrence_id, change.paid_amount, change.paid_date, today
    )


@router.patch("/bills/occurrences/{occurrence_id}", response_model=BillOccurrenceRead)
def update_paid_bill(
    occurrence_id: Annotated[int, Path(ge=1, le=MAX_ENTITY_ID)],
    change: PaidBillOccurrenceUpdate,
    session: SessionDependency,
    today: Annotated[date, Depends(get_today)],
):
    return ledger_service.update_paid_bill_occurrence(
        session,
        occurrence_id,
        change.due_date,
        change.paid_date,
        change.amount,
        change.note,
        today,
    )


@router.get("/history", response_model=HistoryPage)
def read_history(
    session: SessionDependency,
    limit: Annotated[
        int,
        Query(ge=1, le=history_service.MAX_HISTORY_LIMIT),
    ] = history_service.DEFAULT_HISTORY_LIMIT,
    cursor: Annotated[int | None, Query(ge=1)] = None,
):
    try:
        items, next_cursor = history_service.list_history(
            session,
            limit=limit,
            cursor=cursor,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return HistoryPage(items=items, next_cursor=next_cursor)
