from collections.abc import Sequence
import calendar
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import ColumnElement, and_, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, selectinload

from app.database import commit
from app.errors import ConflictError, InvalidEntryError, NotFoundError
from app import history_service
from app.models import (
    Bill,
    BillOccurrence,
    Category,
    CategoryBudget,
    Expense,
    Income,
    Member,
    Subcategory,
)
from app.months import month_bounds
from app.schemas import (
    BillCreate,
    BillUpdate,
    BillOccurrenceRead,
    BillRead,
    CategoryBudgetRead,
    ExpenseCreate,
    ExpenseUpdate,
    IncomeCreate,
    MemberIncome,
    MonthlySummary,
)

ZERO = Decimal("0.00")



def list_categories(session: Session) -> Sequence[Category]:
    statement = (
        select(Category)
        .options(selectinload(Category.subcategories))
        .order_by(Category.position)
    )
    return session.scalars(statement).all()


def list_members(session: Session) -> Sequence[Member]:
    return session.scalars(select(Member).order_by(Member.id)).all()


def rename_member(session: Session, member_id: int, name: str) -> Member:
    member = session.get(Member, member_id)
    if member is None:
        raise NotFoundError("Member does not exist.")
    member.name = name
    commit(session)
    return member


def _validate_subcategory(
    session: Session, category: Category, subcategory_id: int | None
) -> Subcategory | None:
    if subcategory_id is None:
        if category.subcategories:
            raise InvalidEntryError("Subcategory is required.", field="subcategory_id")
        return None
    subcategory = session.get(Subcategory, subcategory_id)
    if subcategory is None or subcategory.category_id != category.id:
        raise InvalidEntryError(
            "Subcategory does not belong to the category.",
            field="subcategory_id",
        )
    return subcategory


def record_expense(session: Session, entry: ExpenseCreate, today: date) -> Expense:
    if entry.transaction_date > today:
        raise InvalidEntryError(
            "Transaction date cannot be in the future.",
            field="transaction_date",
        )
    category = session.get(Category, entry.category_id)
    if category is None:
        raise InvalidEntryError("Category does not exist.", field="category_id")
    if category.is_bill_category:
        raise InvalidEntryError("Bills cannot be recorded as manual expenses.", field="category_id")
    subcategory = _validate_subcategory(session, category, entry.subcategory_id)

    expense = Expense(
        transaction_date=entry.transaction_date,
        amount=entry.amount,
        category=category,
        subcategory=subcategory,
        note=entry.note,
    )
    session.add(expense)
    session.flush()
    history_service.record(
        session,
        action="created",
        entity_type="expense",
        entity_id=expense.id,
        old_values=None,
        new_values=history_service.expense_values(expense),
    )
    commit(session)
    return expense


def update_expense(
    session: Session,
    expense_id: int,
    entry: ExpenseUpdate,
    today: date,
) -> Expense:
    expense = session.get(
        Expense,
        expense_id,
        options=(joinedload(Expense.category), joinedload(Expense.subcategory)),
    )
    if expense is None:
        raise NotFoundError("Expense does not exist.")
    if expense.deleted_at is not None:
        raise NotFoundError("Expense does not exist.")
    if entry.transaction_date > today:
        raise InvalidEntryError(
            "Transaction date cannot be in the future.",
            field="transaction_date",
        )

    occurrence = session.scalar(
        select(BillOccurrence)
        .where(BillOccurrence.expense_id == expense_id)
        .with_for_update(of=BillOccurrence)
    )
    if occurrence is not None:
        if (
            entry.category_id != occurrence.category_id
            or entry.subcategory_id != occurrence.subcategory_id
        ):
            raise InvalidEntryError(
                "A bill-payment expense category and subcategory cannot be changed.",
                field="category_id",
            )
        old_values = history_service.expense_values(expense)
        occurrence.paid_date = entry.transaction_date
        occurrence.amount = entry.amount
        occurrence.paid_amount = entry.amount
        occurrence.note = entry.note
        expense.transaction_date = entry.transaction_date
        expense.amount = entry.amount
        expense.note = entry.note
        history_service.record(
            session,
            action="updated",
            entity_type="expense",
            entity_id=expense.id,
            old_values=old_values,
            new_values=history_service.expense_values(expense),
            linked_entity_type="bill_occurrence",
            linked_entity_id=occurrence.id,
        )
        commit(session)
        return expense

    category = session.get(Category, entry.category_id)
    if category is None:
        raise InvalidEntryError("Category does not exist.", field="category_id")
    if category.is_bill_category:
        raise InvalidEntryError("Bills cannot be recorded as manual expenses.", field="category_id")
    subcategory = _validate_subcategory(session, category, entry.subcategory_id)
    old_values = history_service.expense_values(expense)
    expense.category = category
    expense.subcategory = subcategory
    expense.transaction_date = entry.transaction_date
    expense.amount = entry.amount
    expense.note = entry.note
    history_service.record(
        session,
        action="updated",
        entity_type="expense",
        entity_id=expense.id,
        old_values=old_values,
        new_values=history_service.expense_values(expense),
    )
    commit(session)
    return expense


def list_expenses(session: Session, month: date) -> Sequence[Expense]:
    statement = (
        select(Expense)
        .join(Expense.category)
        .options(joinedload(Expense.category), joinedload(Expense.subcategory))
        .where(
            _in_month(month),
            Expense.deleted_at.is_(None),
            Category.is_bill_category.is_(False),
        )
        .order_by(Expense.transaction_date.desc(), Expense.id.desc())
    )
    return session.scalars(statement).all()


def delete_expense(session: Session, expense_id: int) -> Expense:
    expense = session.scalar(
        select(Expense)
        .options(joinedload(Expense.category), joinedload(Expense.subcategory))
        .where(Expense.id == expense_id)
        .with_for_update(of=Expense)
    )
    if expense is None or expense.deleted_at is not None:
        raise NotFoundError("Expense does not exist.")

    occurrence = session.scalar(
        select(BillOccurrence)
        .where(BillOccurrence.expense_id == expense_id)
        .with_for_update(of=BillOccurrence)
    )
    if occurrence is not None:
        if occurrence.status != "paid":
            raise ConflictError("The bill-payment expense is not linked to a paid occurrence.")
        bill = occurrence.bill
        occurrence.status = "pending"
        occurrence.paid_amount = None
        occurrence.paid_date = None
        occurrence.expense_id = None
        occurrence.amount = bill.default_amount
        occurrence.category = bill.category
        occurrence.subcategory = bill.subcategory
        occurrence.note = bill.note
        if occurrence.original_due_date is not None:
            occurrence.due_date = occurrence.original_due_date
            occurrence.original_due_date = None

    expense.deleted_at = datetime.now(timezone.utc)
    commit(session)
    return expense


def record_income(session: Session, entry: IncomeCreate) -> Income:
    if session.get(Member, entry.member_id) is None:
        raise InvalidEntryError("Member does not exist.", field="member_id")

    income = Income(member_id=entry.member_id, month=entry.month, amount=entry.amount)
    session.add(income)
    try:
        commit(session)
    except IntegrityError as error:
        raise ConflictError(
            "Income for this member and month is already recorded."
        ) from error
    return income


def list_incomes(session: Session, month: date) -> Sequence[Income]:
    statement = select(Income).where(Income.month == month).order_by(Income.member_id)
    return session.scalars(statement).all()


def get_monthly_summary(session: Session, month: date) -> MonthlySummary:
    income_rows = session.execute(
        select(Member, Income.amount)
        .outerjoin(Income, and_(Income.member_id == Member.id, Income.month == month))
        .order_by(Member.id)
    ).all()
    incomes = [
        MemberIncome(member_id=member.id, member_name=member.name, amount=amount)
        for member, amount in income_rows
    ]
    total_income = sum(
        (income.amount for income in incomes if income.amount is not None),
        ZERO,
    )
    total_expenses = (
        session.scalar(
            select(func.sum(Expense.amount)).where(
                _in_month(month),
                Expense.deleted_at.is_(None),
            )
        ) or ZERO
    )
    category_budgets = list_category_budgets(session, month)
    return MonthlySummary(
        month=month,
        incomes=incomes,
        total_income=total_income,
        total_expenses=total_expenses,
        balance=total_income - total_expenses,
        category_budgets=category_budgets,
    )


def set_category_budget(
    session: Session, category_id: int, month: date, amount: Decimal
) -> CategoryBudgetRead:
    category = session.get(Category, category_id)
    if category is None:
        raise InvalidEntryError("Category does not exist.", field="category_id")

    budget = session.scalar(
        select(CategoryBudget).where(
            CategoryBudget.category_id == category_id,
            CategoryBudget.month == month,
        )
    )
    if budget is None:
        budget = CategoryBudget(category_id=category_id, month=month, amount=amount)
        session.add(budget)
    else:
        budget.amount = amount
    commit(session)

    return next(
        item
        for item in list_category_budgets(session, month)
        if item.category.id == category_id
    )


def list_category_budgets(session: Session, month: date) -> list[CategoryBudgetRead]:
    categories = list_categories(session)
    budgets = {
        budget.category_id: budget.amount
        for budget in session.scalars(
            select(CategoryBudget).where(CategoryBudget.month == month)
        ).all()
    }
    spent_rows = session.execute(
        select(Expense.category_id, func.sum(Expense.amount))
        .where(_in_month(month), Expense.deleted_at.is_(None))
        .group_by(Expense.category_id)
    ).all()
    spent = {category_id: amount for category_id, amount in spent_rows}

    result: list[CategoryBudgetRead] = []
    for category in categories:
        limit = budgets.get(category.id)
        actual = spent.get(category.id, ZERO)
        if limit is None:
            percent = ZERO
            state = "unset"
        else:
            percent = (actual * Decimal("100") / limit).quantize(Decimal("0.01"))
            state = (
                "exceeded"
                if actual > limit
                else "warning"
                if actual * Decimal("100") >= limit * Decimal("80")
                else "under"
            )
        result.append(
            CategoryBudgetRead(
                category={"id": category.id, "name": category.name},
                month=month,
                limit=limit,
                spent=actual,
                percent=percent,
                state=state,
            )
        )
    return result


def _in_month(month: date) -> ColumnElement[bool]:
    first_day, last_day = month_bounds(month)
    return Expense.transaction_date.between(first_day, last_day)


def create_bill(
    session: Session, entry: BillCreate, today: date
) -> Bill:
    if entry.recurrence not in {"one_off", "monthly"}:
        raise InvalidEntryError(
            "Recurrence must be one_off or monthly.",
            field="recurrence",
        )
    category = session.get(Category, entry.category_id)
    if category is None:
        raise InvalidEntryError("Category does not exist.", field="category_id")
    if not category.is_bill_category:
        raise InvalidEntryError("Choose the bill category.", field="category_id")
    subcategory = _validate_subcategory(session, category, entry.subcategory_id)
    if subcategory is None:
        raise InvalidEntryError("Choose a valid bill subcategory.", field="subcategory_id")

    due_day = entry.due_date.day if entry.recurrence == "monthly" else None
    bill = Bill(
        recurrence=entry.recurrence,
        first_due_date=entry.due_date,
        due_day=due_day,
        default_amount=entry.amount,
        category=category,
        subcategory=subcategory,
        note=entry.note,
    )
    first_occurrence = BillOccurrence(
        due_date=entry.due_date,
        amount=entry.amount,
        status="pending",
        category=category,
        subcategory=subcategory,
        note=entry.note,
    )
    bill.occurrences.append(first_occurrence)
    session.add(bill)
    session.flush()
    if bill.recurrence == "monthly" and bill.first_due_date <= month_bounds(today)[1]:
        _add_missing_occurrences(
            session, bill, bill.first_due_date.replace(day=1), today, [first_occurrence]
        )
        bill.materialized_through = today.replace(day=1)
    history_service.record(
        session,
        action="created",
        entity_type="bill",
        entity_id=bill.id,
        old_values=None,
        new_values=history_service.bill_values(bill),
    )
    history_service.record(
        session,
        action="created",
        entity_type="bill_occurrence",
        entity_id=first_occurrence.id,
        old_values=None,
        new_values=history_service.occurrence_values(first_occurrence),
        linked_entity_type="bill",
        linked_entity_id=bill.id,
    )
    commit(session)
    return bill


def update_bill(
    session: Session,
    bill_id: int,
    entry: BillUpdate,
) -> Bill:
    if entry.recurrence not in {"one_off", "monthly"}:
        raise InvalidEntryError(
            "Recurrence must be one_off or monthly.",
            field="recurrence",
        )
    bill = session.scalar(
        select(Bill)
        .options(
            joinedload(Bill.category),
            joinedload(Bill.subcategory),
        )
        .where(Bill.id == bill_id, Bill.deleted_at.is_(None))
        .with_for_update(of=Bill)
    )
    if bill is None:
        raise NotFoundError("Bill does not exist.")
    old_values = history_service.bill_values(bill)
    subcategory = session.get(Subcategory, entry.subcategory_id)
    if subcategory is None or subcategory.category_id != bill.category_id:
        raise InvalidEntryError(
            "Subcategory does not belong to the bill category.",
            field="subcategory_id",
        )
    occurrences = session.scalars(
        select(BillOccurrence)
        .where(BillOccurrence.bill_id == bill_id)
        .order_by(BillOccurrence.id)
        .with_for_update(of=BillOccurrence)
    ).all()

    was_monthly = bill.recurrence == "monthly"
    if bill.recurrence != entry.recurrence or bill.first_due_date != entry.due_date:
        bill.materialized_through = None
    bill.recurrence = entry.recurrence
    bill.first_due_date = entry.due_date
    bill.due_day = entry.due_date.day if entry.recurrence == "monthly" else None
    bill.default_amount = entry.amount
    bill.subcategory = subcategory
    bill.note = entry.note

    paid_dates = {
        occurrence.due_date
        for occurrence in occurrences
        if occurrence.status == "paid"
    }
    paid_months = {
        _scheduled_month(occurrence)
        for occurrence in occurrences
        if occurrence.status == "paid"
    }
    unpaid = sorted(
        (occurrence for occurrence in occurrences if occurrence.status != "paid"),
        key=lambda occurrence: (occurrence.due_date, occurrence.id),
    )
    if entry.recurrence == "one_off":
        if was_monthly or len(unpaid) > 1:
            schedule: list[date] = [occurrence.due_date for occurrence in unpaid]
        else:
            schedule = [entry.due_date for _ in unpaid]
    else:
        schedule = []
        cursor = entry.due_date.replace(day=1)
        for _ in range(len(unpaid)):
            candidate = _due_date_for_month(cursor.year, cursor.month, bill.due_day)
            while candidate in paid_dates or cursor in paid_months or candidate in schedule:
                cursor = _next_month(cursor)
                candidate = _due_date_for_month(cursor.year, cursor.month, bill.due_day)
            schedule.append(candidate)
            cursor = _next_month(cursor)
    if any(due_date in paid_dates for due_date in schedule):
        raise ConflictError("The due date conflicts with a paid bill occurrence.")
    _reschedule_unpaid(session, unpaid, schedule)
    for occurrence in unpaid:
        occurrence.amount = entry.amount
        occurrence.status = "pending"
        occurrence.category = bill.category
        occurrence.subcategory = subcategory
        occurrence.note = entry.note
    history_service.record(
        session,
        action="updated",
        entity_type="bill",
        entity_id=bill.id,
        old_values=old_values,
        new_values=history_service.bill_values(bill),
    )
    commit(session)
    return bill


def delete_bill(session: Session, bill_id: int) -> Bill:
    bill = session.scalar(
        select(Bill)
        .options(joinedload(Bill.category), joinedload(Bill.subcategory))
        .where(Bill.id == bill_id, Bill.deleted_at.is_(None))
        .with_for_update(of=Bill)
    )
    if bill is None:
        raise NotFoundError("Bill does not exist.")
    bill.deleted_at = datetime.now(timezone.utc)
    commit(session)
    return bill


def _reschedule_unpaid(
    session: Session, occurrences: list[BillOccurrence], schedule: list[date]
) -> None:
    occupied = {occurrence.due_date for occurrence in occurrences}
    remaining = [
        (occurrence, due_date)
        for occurrence, due_date in zip(occurrences, schedule)
        if occurrence.due_date != due_date
    ]
    while remaining:
        for occurrence, due_date in remaining:
            if due_date not in occupied:
                occupied.remove(occurrence.due_date)
                occurrence.due_date = due_date
                session.flush()
                occupied.add(due_date)
                remaining.remove((occurrence, due_date))
                break
        else:
            raise ConflictError("The bill occurrences cannot be rescheduled.")


def _scheduled_month(occurrence: BillOccurrence) -> date:
    return (occurrence.original_due_date or occurrence.due_date).replace(day=1)


def list_bill_occurrences(
    session: Session, month: date, today: date
) -> list[BillOccurrenceRead]:
    first_day, last_day = month_bounds(month)
    occurrences = session.scalars(
        select(BillOccurrence)
        .options(
            joinedload(BillOccurrence.bill).joinedload(Bill.category),
            joinedload(BillOccurrence.bill).joinedload(Bill.subcategory),
            joinedload(BillOccurrence.category),
            joinedload(BillOccurrence.subcategory),
        )
        .join(Bill, BillOccurrence.bill_id == Bill.id)
        .where(
            Bill.deleted_at.is_(None),
            (BillOccurrence.due_date.between(first_day, last_day))
            | (
                (BillOccurrence.status != "paid")
                & (BillOccurrence.due_date < first_day)
            )
        )
        .order_by(BillOccurrence.due_date, BillOccurrence.id)
    ).all()

    return [_bill_occurrence_read(occurrence, today) for occurrence in occurrences]


def _add_missing_occurrences(
    session: Session,
    bill: Bill,
    start: date,
    end: date,
    existing: Sequence[BillOccurrence],
) -> int:
    occupied_dates = {occurrence.due_date for occurrence in existing}
    occupied_dates.update(
        occurrence.original_due_date
        for occurrence in existing
        if occurrence.original_due_date is not None
    )
    paid_months = {
        _scheduled_month(occurrence) for occurrence in existing if occurrence.status == "paid"
    }
    count = 0
    cursor = start.replace(day=1)
    last_month = end.replace(day=1)
    while cursor <= last_month:
        due_date = _due_date_for_month(cursor.year, cursor.month, bill.due_day)
        if (
            due_date >= bill.first_due_date
            and due_date not in occupied_dates
            and cursor not in paid_months
        ):
            session.add(
                BillOccurrence(
                    bill=bill,
                    due_date=due_date,
                    amount=bill.default_amount,
                    status="pending",
                    category_id=bill.category_id,
                    subcategory_id=bill.subcategory_id,
                    note=bill.note,
                )
            )
            count += 1
        if cursor == last_month:
            break
        cursor = _next_month(cursor)
    return count


def materialize_monthly_occurrences(session: Session, today: date) -> int:
    current_month = today.replace(day=1)
    bills = session.scalars(
        select(Bill)
        .where(
            Bill.deleted_at.is_(None),
            Bill.recurrence == "monthly",
            Bill.first_due_date <= month_bounds(current_month)[1],
            (Bill.materialized_through.is_(None))
            | (Bill.materialized_through < current_month),
        )
        .order_by(Bill.id)
        .with_for_update(of=Bill)
    ).all()
    if not bills:
        return 0

    start_by_bill = {
        bill.id: (
            _next_month(bill.materialized_through)
            if bill.materialized_through is not None
            else bill.first_due_date.replace(day=1)
        )
        for bill in bills
    }
    first_month = min(start_by_bill.values())
    last_day = month_bounds(current_month)[1]
    existing_by_bill: dict[int, list[BillOccurrence]] = {bill.id: [] for bill in bills}
    existing = session.scalars(
        select(BillOccurrence).where(
            BillOccurrence.bill_id.in_(existing_by_bill),
            BillOccurrence.due_date.between(first_month, last_day)
            | BillOccurrence.original_due_date.between(first_month, last_day),
        )
    )
    for occurrence in existing:
        existing_by_bill[occurrence.bill_id].append(occurrence)

    count = 0
    for bill in bills:
        count += _add_missing_occurrences(
            session, bill, start_by_bill[bill.id], current_month, existing_by_bill[bill.id]
        )
        bill.materialized_through = current_month
    commit(session)
    return count


def _bill_occurrence_read(occurrence: BillOccurrence, today: date) -> BillOccurrenceRead:
    result = BillOccurrenceRead.model_validate(occurrence)
    if result.status != "paid":
        result.status = "overdue" if result.due_date < today else "pending"
    return result


def adjust_bill_occurrence(
    session: Session, occurrence_id: int, amount: Decimal, today: date
) -> BillOccurrenceRead:
    occurrence = session.scalar(
        select(BillOccurrence)
        .options(joinedload(BillOccurrence.bill).joinedload(Bill.category),
                 joinedload(BillOccurrence.bill).joinedload(Bill.subcategory),
                 joinedload(BillOccurrence.category),
                 joinedload(BillOccurrence.subcategory))
        .join(Bill, BillOccurrence.bill_id == Bill.id)
        .where(BillOccurrence.id == occurrence_id, Bill.deleted_at.is_(None))
        .with_for_update(of=BillOccurrence)
    )
    if occurrence is None:
        raise NotFoundError("Bill occurrence does not exist.")
    if occurrence.status == "paid":
        raise ConflictError("A paid bill occurrence cannot be adjusted.")
    old_values = history_service.occurrence_values(occurrence)
    occurrence.amount = amount
    history_service.record(
        session,
        action="amount_adjusted",
        entity_type="bill_occurrence",
        entity_id=occurrence.id,
        old_values=old_values,
        new_values=history_service.occurrence_values(occurrence),
        linked_entity_type="bill",
        linked_entity_id=occurrence.bill_id,
    )
    commit(session)
    return _bill_occurrence_read(occurrence, today)


def pay_bill_occurrence(
    session: Session,
    occurrence_id: int,
    paid_amount: Decimal,
    paid_date: date,
    today: date,
) -> BillOccurrenceRead:
    if paid_date > today:
        raise InvalidEntryError(
            "Paid date cannot be in the future.",
            field="paid_date",
        )
    occurrence = session.scalar(
        select(BillOccurrence)
        .options(joinedload(BillOccurrence.bill).joinedload(Bill.category),
                 joinedload(BillOccurrence.bill).joinedload(Bill.subcategory),
                 joinedload(BillOccurrence.category),
                 joinedload(BillOccurrence.subcategory))
        .join(Bill, BillOccurrence.bill_id == Bill.id)
        .where(BillOccurrence.id == occurrence_id, Bill.deleted_at.is_(None))
        .with_for_update(of=BillOccurrence)
    )
    if occurrence is None:
        raise NotFoundError("Bill occurrence does not exist.")
    if occurrence.status == "paid":
        raise ConflictError("Bill occurrence is already paid.")

    old_values = history_service.occurrence_values(occurrence)
    expense = Expense(
        transaction_date=paid_date,
        amount=paid_amount,
        category=occurrence.bill.category,
        subcategory=occurrence.bill.subcategory,
        note=occurrence.bill.note,
    )
    session.add(expense)
    session.flush()
    occurrence.status = "paid"
    occurrence.paid_amount = paid_amount
    occurrence.paid_date = paid_date
    occurrence.amount = paid_amount
    occurrence.category = occurrence.bill.category
    occurrence.subcategory = occurrence.bill.subcategory
    occurrence.note = occurrence.bill.note
    occurrence.expense_id = expense.id
    history_service.record(
        session,
        action="paid",
        entity_type="bill_occurrence",
        entity_id=occurrence.id,
        old_values={**old_values, "expense": None},
        new_values={
            **history_service.occurrence_values(occurrence),
            "expense": history_service.expense_values(expense),
        },
        linked_entity_type="expense",
        linked_entity_id=expense.id,
    )
    commit(session)
    return BillOccurrenceRead.model_validate(occurrence)


def update_paid_bill_occurrence(
    session: Session,
    occurrence_id: int,
    due_date: date,
    paid_date: date,
    amount: Decimal,
    note: str | None,
    today: date,
) -> BillOccurrenceRead:
    if paid_date > today:
        raise InvalidEntryError(
            "Paid date cannot be in the future.",
            field="paid_date",
        )
    bill_id = session.scalar(
        select(BillOccurrence.bill_id)
        .join(Bill, BillOccurrence.bill_id == Bill.id)
        .where(BillOccurrence.id == occurrence_id, Bill.deleted_at.is_(None))
    )
    if bill_id is None:
        raise NotFoundError("Bill occurrence does not exist.")
    session.scalar(select(Bill.id).where(Bill.id == bill_id).with_for_update())
    occurrence = session.scalar(
        select(BillOccurrence)
        .options(
            joinedload(BillOccurrence.bill).joinedload(Bill.category),
            joinedload(BillOccurrence.bill).joinedload(Bill.subcategory),
            joinedload(BillOccurrence.category),
            joinedload(BillOccurrence.subcategory),
        )
        .join(Bill, BillOccurrence.bill_id == Bill.id)
        .where(BillOccurrence.id == occurrence_id, Bill.deleted_at.is_(None))
        .with_for_update(of=BillOccurrence)
    )
    if occurrence is None:
        raise NotFoundError("Bill occurrence does not exist.")
    if occurrence.status != "paid":
        raise ConflictError("Only paid bill occurrences can be corrected.")
    bill = occurrence.bill
    if (
        bill.recurrence == "monthly"
        and due_date != occurrence.due_date
        and due_date >= bill.first_due_date
        and due_date.replace(day=1) != _scheduled_month(occurrence)
        and due_date == _due_date_for_month(due_date.year, due_date.month, bill.due_day)
    ):
        raise ConflictError("The due date conflicts with another recurring bill date.")
    if session.scalar(
        select(BillOccurrence.id).where(
            BillOccurrence.bill_id == occurrence.bill_id,
            BillOccurrence.id != occurrence.id,
            BillOccurrence.due_date == due_date,
        )
    ):
        raise ConflictError("The due date conflicts with another bill occurrence.")
    if occurrence.original_due_date is None and occurrence.due_date != due_date:
        occurrence.original_due_date = occurrence.due_date
    old_occurrence = history_service.occurrence_values(occurrence)
    old_expense = None
    occurrence.due_date = due_date
    occurrence.paid_date = paid_date
    occurrence.amount = amount
    occurrence.paid_amount = amount
    occurrence.note = note
    if occurrence.expense_id is not None:
        expense = session.get(Expense, occurrence.expense_id)
        if expense is None:
            raise ConflictError("The linked expense does not exist.")
        old_expense = history_service.expense_values(expense)
        expense.transaction_date = paid_date
        expense.amount = amount
        expense.note = note
    history_service.record(
        session,
        action="updated",
        entity_type="bill_occurrence",
        entity_id=occurrence.id,
        old_values={**old_occurrence, "expense": old_expense},
        new_values={
            **history_service.occurrence_values(occurrence),
            "expense": history_service.expense_values(expense) if occurrence.expense_id is not None else None,
        },
        linked_entity_type="expense" if occurrence.expense_id is not None else None,
        linked_entity_id=occurrence.expense_id,
    )
    commit(session)
    return _bill_occurrence_read(occurrence, today)


def _due_date_for_month(year: int, month: int, due_day: int | None) -> date:
    if due_day is None:
        raise ValueError("Monthly bill must have a due day.")
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(due_day, last_day))


def _next_month(month: date) -> date:
    if month.month == 12:
        return date(month.year + 1, 1, 1)
    return date(month.year, month.month + 1, 1)
