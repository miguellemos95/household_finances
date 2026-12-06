import { Component, computed, effect, inject, input, output, signal } from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import {
  AbstractControl,
  FormControl,
  FormGroup,
  ReactiveFormsModule,
  ValidatorFn,
  Validators,
} from '@angular/forms';
import { finalize } from 'rxjs';
import { AMOUNT_HINT, amountValidator, parseAmount } from './amount';
import { describeApiError } from './api-error';
import { Category, Expense, LedgerApi, NOTE_MAX_LENGTH } from './ledger-api';
import { toIsoDate } from './month';

const notInFuture: ValidatorFn = (control) =>
  control.value > toIsoDate(new Date()) ? { future: true } : null;
const noteLength: ValidatorFn = (control) =>
  Array.from(control.value as string).length > NOTE_MAX_LENGTH ? { maxlength: true } : null;

@Component({
  selector: 'app-expense-form',
  imports: [ReactiveFormsModule],
  templateUrl: './expense-form.html',
  styleUrl: './expense-form.scss',
})
export class ExpenseForm {
  readonly categories = input.required<Category[]>();
  readonly recorded = output<Expense>();
  readonly edited = output<Expense>();
  readonly expense = input<Expense | null>(null);

  private readonly api = inject(LedgerApi);

  protected readonly amountHint = AMOUNT_HINT;
  protected readonly today = toIsoDate(new Date());
  protected readonly form = new FormGroup({
    transactionDate: new FormControl(this.today, {
      nonNullable: true,
      validators: [Validators.required, notInFuture],
    }),
    amount: new FormControl('', { nonNullable: true, validators: [amountValidator] }),
    categoryId: new FormControl<number | null>(null, [Validators.required]),
    subcategoryId: new FormControl<number | null>(null),
    note: new FormControl('', { nonNullable: true, validators: [noteLength] }),
  });
  private savedValues = this.form.getRawValue();
  private readonly categoryId = toSignal(this.form.controls.categoryId.valueChanges, {
    initialValue: null,
  });
  protected readonly expenseCategories = computed(() =>
    this.categories().filter((category) => !category.is_bill_category),
  );
  protected readonly subcategories = computed(
    () =>
      this.categories().find((category) => category.id === this.categoryId())?.subcategories ?? [],
  );
  protected readonly saving = signal(false);
  protected readonly failure = signal<string | null>(null);

  constructor() {
    effect(() => {
      const expense = this.expense();
      if (!expense) return;
      this.form.reset({
        transactionDate: expense.transaction_date,
        amount: expense.amount,
        categoryId: expense.category.id,
        subcategoryId: expense.subcategory?.id ?? null,
        note: expense.note ?? '',
      });
      const category = this.categories().find((item) => item.id === expense.category.id);
      this.form.controls.subcategoryId.setValidators(
        category?.subcategories.length ? Validators.required : null,
      );
      this.form.controls.subcategoryId.updateValueAndValidity();
      this.savedValues = this.form.getRawValue();
    });
  }

  hasUnsavedChanges(): boolean {
    const current = this.form.getRawValue();
    return (
      current.transactionDate !== this.savedValues.transactionDate ||
      current.amount !== this.savedValues.amount ||
      current.categoryId !== this.savedValues.categoryId ||
      current.subcategoryId !== this.savedValues.subcategoryId ||
      current.note !== this.savedValues.note
    );
  }

  isSaving(): boolean {
    return this.saving();
  }

  resetEntry(): void {
    this.form.controls.subcategoryId.clearValidators();
    this.form.reset({
      transactionDate: this.today,
      amount: '',
      categoryId: null,
      subcategoryId: null,
      note: '',
    });
    this.savedValues = this.form.getRawValue();
    this.failure.set(null);
  }

  protected selectCategory(): void {
    const subcategory = this.form.controls.subcategoryId;
    subcategory.reset();
    subcategory.setValidators(this.subcategories().length ? Validators.required : null);
    subcategory.updateValueAndValidity();
  }

  protected showError(control: AbstractControl): boolean {
    return control.invalid && control.touched;
  }

  protected submit(): void {
    this.failure.set(null);
    const submitted = this.form.getRawValue();
    const { transactionDate, amount, categoryId, subcategoryId, note } = submitted;
    const parsedAmount = parseAmount(amount);
    if (this.form.invalid || parsedAmount === null || categoryId === null) {
      this.form.markAllAsTouched();
      return;
    }

    this.saving.set(true);
    const request = this.expense()
      ? this.api.updateExpense(this.expense()!.id, {
          transaction_date: transactionDate,
          amount: parsedAmount,
          category_id: categoryId,
          subcategory_id: subcategoryId,
          note: note || null,
        })
      : this.api.recordExpense({
        transaction_date: transactionDate,
        amount: parsedAmount,
        category_id: categoryId,
        subcategory_id: subcategoryId,
        note: note || null,
      });
    request
      .pipe(finalize(() => this.saving.set(false)))
      .subscribe({
        next: (expense) => {
          if (this.expense()) {
            this.edited.emit(expense);
          } else {
            this.resetEntry();
            this.recorded.emit(expense);
          }
        },
        error: (error: unknown) =>
          this.failure.set(`The expense was not saved. ${describeApiError(error)}`),
      });
  }
}
