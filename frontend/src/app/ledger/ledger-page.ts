import { CurrencyPipe, DatePipe, KeyValuePipe, TitleCasePipe } from '@angular/common';
import {
  Component,
  ElementRef,
  HostListener,
  OnInit,
  QueryList,
  ViewChild,
  ViewChildren,
  computed,
  inject,
  signal,
} from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { Observable, Subject, catchError, finalize, forkJoin, map, of, switchMap } from 'rxjs';
import { describeApiError } from './api-error';
import { BillForm, BillFormSubmission } from './bill-form';
import { ExpenseForm } from './expense-form';
import {
  Bill,
  BillOccurrence,
  Category,
  CategoryBudget,
  Expense,
  HistoryEvent,
  LedgerApi,
  MonthlySummary,
} from './ledger-api';
import { formatMonth, isMonth, shiftMonth, toIsoDate, toMonth } from './month';
import { PartnerIncome } from './partner-income';

interface MonthLedger {
  categories: Category[];
  summary: MonthlySummary;
  expenses: Expense[];
  bills: BillOccurrence[];
}

type LedgerSection = 'overview' | 'expenses' | 'bills' | 'budgets' | 'history';
type EntryDialog = 'expense' | 'bill';

function sameAmount(first: string, second: string): boolean {
  const normalize = (value: string): string => {
    const text = value.trim().replace(',', '.');
    if (!/^\d+(?:\.\d{1,2})?$/.test(text)) return text;
    const [whole, fraction = ''] = text.split('.');
    return `${whole.replace(/^0+(?=\d)/, '')}.${fraction.padEnd(2, '0')}`;
  };
  return normalize(first) === normalize(second);
}

@Component({
  selector: 'app-ledger-page',
  imports: [BillForm, CurrencyPipe, DatePipe, ExpenseForm, KeyValuePipe, PartnerIncome, TitleCasePipe],
  templateUrl: './ledger-page.html',
  styleUrl: './ledger-page.scss',
})
export class LedgerPage implements OnInit {
  private readonly api = inject(LedgerApi);
  private readonly loads = new Subject<string>();
  @ViewChild('expenseForm') private expenseForm?: ExpenseForm;
  @ViewChild('expenseEditForm') private expenseEditForm?: ExpenseForm;
  @ViewChild('expenseDialog') private expenseDialog?: ElementRef<HTMLDialogElement>;
  @ViewChild('expenseEditDialog') private expenseEditDialog?: ElementRef<HTMLDialogElement>;
  @ViewChild('billDialog') private billDialog?: ElementRef<HTMLDialogElement>;
  @ViewChild('billEditDialog') private billEditDialog?: ElementRef<HTMLDialogElement>;
  @ViewChild('billCreateForm') private billCreateForm?: BillForm;
  @ViewChild('billEditForm') private billEditForm?: BillForm;
  @ViewChildren(PartnerIncome) private partnerIncomes!: QueryList<PartnerIncome>;
  @ViewChildren('budgetInput') private budgetInputs!: QueryList<ElementRef<HTMLInputElement>>;
  @ViewChildren('billAmountInput') private billAmountInputs!: QueryList<
    ElementRef<HTMLInputElement>
  >;
  @ViewChildren('billPaidDate') private billPaidDates!: QueryList<ElementRef<HTMLInputElement>>;
  protected readonly section = signal<LedgerSection>('overview');
  protected readonly expenseSavedMessage = signal<string | null>(null);
  protected readonly billSaving = signal(false);
  protected readonly sections: { id: LedgerSection; label: string }[] = [
    { id: 'overview', label: 'Overview' },
    { id: 'expenses', label: 'Expenses' },
    { id: 'bills', label: 'Bills' },
    { id: 'budgets', label: 'Budgets' },
    { id: 'history', label: 'History' },
  ];
  protected readonly month = signal(toMonth(new Date()));
  protected readonly monthLabel = computed(() => formatMonth(this.month()));
  protected readonly ledger = signal<MonthLedger | null>(null);
  protected readonly history = signal<HistoryEvent[]>([]);
  protected readonly historyLoadError = signal<string | null>(null);
  protected readonly visibleLedger = computed(() => {
    const ledger = this.ledger();
    return ledger?.summary.month === this.month() ? ledger : null;
  });
  protected readonly loadError = signal<string | null>(null);
  protected readonly budgetError = signal<string | null>(null);
  protected readonly budgetSaved = signal(false);
  protected readonly billError = signal<string | null>(null);
  protected readonly billSaved = signal(false);
  protected readonly billDeletedMessage = signal<string | null>(null);
  protected readonly expenseDeleteError = signal<string | null>(null);
  protected readonly expenseEditing = signal<Expense | null>(null);
  protected readonly billEditing = signal<BillOccurrence | null>(null);
  protected readonly billCategory = computed(() =>
    this.visibleLedger()?.categories.find((category) => category.is_bill_category),
  );
  protected readonly today = toIsoDate(new Date());

  constructor() {
    this.loads
      .pipe(
        switchMap((month) =>
          forkJoin({
            categories: this.api.getCategories(),
            summary: this.api.getSummary(month),
            expenses: this.api.getExpenses(month),
            bills: this.api.getBills(month),
          }).pipe(
            map((ledger) => ({ ledger, error: null })),
            catchError((error: unknown) => of({ ledger: null, error: describeApiError(error) })),
          ),
        ),
        takeUntilDestroyed(),
      )
      .subscribe(({ ledger, error }) => {
        this.ledger.set(ledger);
        this.loadError.set(error);
      });
  }

  ngOnInit(): void {
    this.reload();
  }

  @HostListener('window:beforeunload', ['$event'])
  protected beforeUnload(event: BeforeUnloadEvent): void {
    const expenseChanged =
      (this.expenseDialog?.nativeElement.open && this.expenseForm?.hasUnsavedChanges()) ||
      (this.expenseEditDialog?.nativeElement.open && this.expenseEditForm?.hasUnsavedChanges());
    const billChanged =
      (this.billDialog?.nativeElement.open && this.billCreateForm?.hasUnsavedChanges()) ||
      (this.billEditDialog?.nativeElement.open && this.billEditForm?.hasUnsavedChanges());
    if (expenseChanged || billChanged) {
      event.preventDefault();
      event.returnValue = ' ';
    }
  }

  protected reload(): void {
    this.loads.next(this.month());
    this.api.getHistory().subscribe({
      next: (history) => {
        this.history.set(history);
        this.historyLoadError.set(null);
      },
      error: (error: unknown) => {
        this.history.set([]);
        this.historyLoadError.set(describeApiError(error));
      },
    });
  }

  protected selectMonth(month: string, input?: HTMLInputElement): void {
    if (!isMonth(month)) {
      if (input) input.value = this.month();
      return;
    }
    if (
      month !== this.month() &&
      this.hasUnsavedChanges() &&
      !window.confirm('You have unsaved changes. Discard them and change month?')
    ) {
      if (input) input.value = this.month();
      return;
    }
    if (month !== this.month()) {
      this.expenseSavedMessage.set(null);
      this.resetBillEntry();
    }
    this.month.set(month);
    this.reload();
  }

  protected moveMonth(offset: number): void {
    this.selectMonth(shiftMonth(this.month(), offset));
  }

  protected showExpenseMonth(expense: Expense, successMessage = 'Expense recorded.'): void {
    this.expenseDialog?.nativeElement.close();
    this.selectMonth(expense.transaction_date.slice(0, 7));
    this.expenseSavedMessage.set(successMessage);
  }

  protected openDialog(kind: EntryDialog): void {
    if (kind === 'expense') {
      this.expenseSavedMessage.set(null);
      this.expenseDialog?.nativeElement.showModal();
    } else {
      this.billSaved.set(false);
      this.billError.set(null);
      this.billDialog?.nativeElement.showModal();
    }
  }

  protected requestCloseDialog(kind: EntryDialog, event?: Event): void {
    event?.preventDefault();
    if (kind === 'expense' ? this.expenseForm?.isSaving() : this.billSaving()) return;
    if (kind === 'expense') {
      this.expenseForm?.resetEntry();
      this.expenseDialog?.nativeElement.close();
    } else {
      this.resetBillEntry();
      this.billDialog?.nativeElement.close();
    }
  }

  protected expenseIsSaving(): boolean {
    return this.expenseForm?.isSaving() ?? false;
  }

  private resetBillEntry(): void {
    this.billCreateForm?.resetEntry();
    this.billError.set(null);
  }

  private hasUnsavedChanges(): boolean {
    const ledger = this.visibleLedger();
    if (!ledger) return false;
    if (
      this.expenseForm?.hasUnsavedChanges() ||
      (this.expenseEditing() && this.expenseEditForm?.hasUnsavedChanges()) ||
      this.partnerIncomes.some((partner) => partner.hasUnsavedChanges())
    ) {
      return true;
    }
    if (
      this.billCreateForm?.hasUnsavedChanges() ||
      (this.billEditing() && this.billEditForm?.hasUnsavedChanges())
    )
      return true;
    return (
      this.budgetInputs.some(({ nativeElement }) => {
        const budget = ledger.summary.category_budgets.find(
          (item) => `budget-${item.category.id}` === nativeElement.id,
        );
        return budget !== undefined && !sameAmount(nativeElement.value, budget.limit ?? '');
      }) ||
      this.billAmountInputs.some(({ nativeElement }) => {
        const occurrence = ledger.bills.find(
          (item) => `bill-occurrence-${item.id}` === nativeElement.id,
        );
        return occurrence !== undefined && !sameAmount(nativeElement.value, occurrence.amount);
      }) ||
      this.billPaidDates.some(({ nativeElement }) => nativeElement.value !== this.today)
    );
  }

  protected isNegative(amount: string): boolean {
    return amount.startsWith('-');
  }

  protected setBudget(category: CategoryBudget, amountInput: HTMLInputElement): void {
    const amount = amountInput.value.trim().replace(',', '.');
    if (!/^\d+(?:\.\d{1,2})?$/.test(amount) || Number(amount) <= 0) {
      this.budgetError.set('Enter a budget amount greater than 0.');
      this.budgetSaved.set(false);
      return;
    }
    this.api.setBudget(category.category.id, this.month(), amount).subscribe({
      next: () => {
        this.budgetError.set(null);
        this.budgetSaved.set(true);
        this.reload();
      },
      error: (error: unknown) => {
        this.budgetError.set(describeApiError(error));
        this.budgetSaved.set(false);
      },
    });
  }

  protected budgetLabel(budget: CategoryBudget): string {
    if (budget.state === 'unset') return 'Not set';
    if (budget.state === 'warning') return 'Warning';
    if (budget.state === 'exceeded') return 'Over budget';
    return 'Within budget';
  }

  protected budgetProgress(budget: CategoryBudget): number {
    return Math.min(Number(budget.percent), 100);
  }

  protected saveBill(value: BillFormSubmission): void {
    const bill = this.billEditing();
    const category = this.billCategory();
    this.billSaved.set(false);
    this.billError.set(null);
    let request: Observable<Bill | BillOccurrence>;
    if (bill === null) {
      if (!category || value.subcategory_id === null) {
        this.billError.set('Bill categories are unavailable. Reload the ledger and try again.');
        return;
      }
      request = this.api.recordBill({
        recurrence: value.recurrence,
        due_date: value.due_date,
        amount: value.amount,
        category_id: category.id,
        subcategory_id: value.subcategory_id,
        note: value.note,
      });
    } else if (bill.status === 'paid') {
      request = this.api.updatePaidBillOccurrence(bill.id, {
        due_date: value.due_date,
        paid_date: value.paid_date,
        amount: value.amount,
        note: value.note,
      });
    } else {
      if (value.subcategory_id === null) {
        this.billError.set('Choose a bill subcategory.');
        return;
      }
      request = this.api.updateBill(bill.bill.id, {
        recurrence: value.recurrence,
        due_date: value.due_date,
        amount: value.amount,
        subcategory_id: value.subcategory_id,
        note: value.note,
      });
    }
    this.billSaving.set(true);
    request.pipe(finalize(() => this.billSaving.set(false))).subscribe({
      next: () => (bill ? this.finishBillEdit() : this.finishBillCreate()),
      error: (error: unknown) => this.billError.set(describeApiError(error)),
    });
  }

  protected adjustBillAmount(bill: BillOccurrence, amountInput: HTMLInputElement): void {
    this.billSaved.set(false);
    const amount = amountInput.value.trim().replace(',', '.');
    if (!/^\d+(?:\.\d{1,2})?$/.test(amount) || Number(amount) <= 0) {
      this.billError.set('Enter a bill amount greater than 0.');
      return;
    }
    this.api.adjustBillAmount(bill.id, amount).subscribe({
      next: () => {
        this.billError.set(null);
        this.reload();
      },
      error: (error: unknown) => this.billError.set(describeApiError(error)),
    });
  }

  protected payBill(
    bill: BillOccurrence,
    amountInput: HTMLInputElement,
    dateInput: HTMLInputElement,
  ): void {
    this.billSaved.set(false);
    this.api.payBill(bill.id, amountInput.value, dateInput.value).subscribe({
      next: () => {
        this.billError.set(null);
        this.billSaved.set(true);
        this.reload();
      },
      error: (error: unknown) => this.billError.set(describeApiError(error)),
    });
  }

  protected openExpenseEdit(expense: Expense): void {
    this.expenseEditing.set(expense);
    this.expenseEditDialog?.nativeElement.showModal();
  }

  protected closeExpenseEdit(): void {
    if (this.expenseEditForm?.isSaving()) return;
    this.expenseEditing.set(null);
    this.expenseEditDialog?.nativeElement.close();
  }

  protected expenseEditIsSaving(): boolean {
    return this.expenseEditForm?.isSaving() ?? false;
  }

  protected expenseEdited(expense: Expense): void {
    this.expenseEditing.set(null);
    this.expenseEditDialog?.nativeElement.close();
    this.showExpenseMonth(expense, 'Expense updated.');
  }

  protected deleteExpense(expense: Expense): void {
    if (!window.confirm('Delete this expense? This cannot be undone in the app.')) return;
    this.expenseDeleteError.set(null);
    this.api.deleteExpense(expense.id).subscribe({
      next: () => {
        this.expenseSavedMessage.set('Expense deleted.');
        this.reload();
      },
      error: (error: unknown) => this.expenseDeleteError.set(describeApiError(error)),
    });
  }

  protected openBillEdit(bill: BillOccurrence): void {
    this.billEditing.set(bill);
    this.billError.set(null);
    this.billEditDialog?.nativeElement.showModal();
  }

  protected closeBillEdit(): void {
    if (this.billSaving()) return;
    this.billEditing.set(null);
    this.billError.set(null);
    this.billEditDialog?.nativeElement.close();
  }

  protected deleteBill(bill: BillOccurrence): void {
    if (
      !window.confirm(
        'Delete this bill? Its occurrences will be hidden, but existing paid expenses will remain.',
      )
    ) {
      return;
    }
    this.billSaved.set(false);
    this.billDeletedMessage.set(null);
    this.billError.set(null);
    this.api.deleteBill(bill.bill.id).subscribe({
      next: () => {
        this.billDeletedMessage.set('Bill deleted.');
        this.reload();
      },
      error: (error: unknown) => this.billError.set(describeApiError(error)),
    });
  }

  private finishBillCreate(): void {
    this.resetBillEntry();
    this.billDialog?.nativeElement.close();
    this.billSaved.set(true);
    this.reload();
  }

  private finishBillEdit(): void {
    this.billSaved.set(true);
    this.billError.set(null);
    this.billSaving.set(false);
    this.billEditing.set(null);
    this.billEditDialog?.nativeElement.close();
    this.reload();
  }
}
