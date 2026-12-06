from datetime import date
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.models import AMOUNT_PRECISION, AMOUNT_SCALE, NAME_LENGTH, NOTE_LENGTH
from app.months import Month

MAX_ENTITY_ID = 2_147_483_647

Amount = Annotated[
    Decimal,
    Field(gt=0, max_digits=AMOUNT_PRECISION, decimal_places=AMOUNT_SCALE),
]
EntityId = Annotated[int, Field(ge=1, le=MAX_ENTITY_ID)]
MemberName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=NAME_LENGTH),
]
Note = Annotated[str, StringConstraints(max_length=NOTE_LENGTH, pattern=r"^[^\x00]*$")]


class ReadModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class NamedReference(ReadModel):
    id: int
    name: str


class CategoryRead(NamedReference):
    is_bill_category: bool
    subcategories: list[NamedReference]


class MemberRead(NamedReference):
    pass


class MemberRename(BaseModel):
    name: MemberName


class ExpenseCreate(BaseModel):
    transaction_date: date
    amount: Amount
    category_id: EntityId
    subcategory_id: EntityId | None = None
    note: Note | None = None


class ExpenseRead(ReadModel):
    id: int
    transaction_date: date
    amount: Decimal
    category: NamedReference
    subcategory: NamedReference | None
    note: str | None


class ExpenseUpdate(BaseModel):
    transaction_date: date
    amount: Amount
    category_id: EntityId
    subcategory_id: EntityId | None = None
    note: Note | None = None


class IncomeCreate(BaseModel):
    member_id: EntityId
    month: Month
    amount: Amount


class IncomeRead(ReadModel):
    id: int
    member_id: int
    month: Month
    amount: Decimal


class MemberIncome(BaseModel):
    member_id: int
    member_name: str
    amount: Decimal | None


class BudgetSet(BaseModel):
    amount: Amount


class CategoryBudgetRead(ReadModel):
    category: NamedReference
    month: Month
    limit: Decimal | None
    spent: Decimal
    percent: Decimal
    state: str


class MonthlySummary(BaseModel):
    month: Month
    incomes: list[MemberIncome]
    total_income: Decimal
    total_expenses: Decimal
    balance: Decimal
    category_budgets: list[CategoryBudgetRead]


class BillCreate(BaseModel):
    recurrence: str
    due_date: date
    amount: Amount
    category_id: EntityId
    subcategory_id: EntityId
    note: Note | None = None


class BillRead(ReadModel):
    id: int
    recurrence: str
    first_due_date: date
    due_day: int | None
    default_amount: Decimal
    category: NamedReference
    subcategory: NamedReference | None
    note: str | None


class BillUpdate(BaseModel):
    recurrence: str
    due_date: date
    amount: Amount
    subcategory_id: EntityId
    note: Note | None = None


class BillOccurrenceRead(ReadModel):
    id: int
    bill: BillRead
    due_date: date
    amount: Decimal
    status: str
    paid_amount: Decimal | None
    paid_date: date | None
    category: NamedReference
    subcategory: NamedReference | None
    note: str | None


class BillOccurrenceAmount(BaseModel):
    amount: Amount


class BillPay(BaseModel):
    paid_amount: Amount
    paid_date: date


class PaidBillOccurrenceUpdate(BaseModel):
    due_date: date
    paid_date: date
    amount: Amount
    note: Note | None = None
