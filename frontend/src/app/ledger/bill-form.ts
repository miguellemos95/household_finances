import { Component, computed, effect, input, output, signal } from '@angular/core';
import {
  FormControl,
  FormGroup,
  ReactiveFormsModule,
  ValidatorFn,
  Validators,
} from '@angular/forms';
import { parseAmount } from './amount';
import { BillOccurrence, Category, NOTE_MAX_LENGTH } from './ledger-api';
import { toIsoDate } from './month';

const noteLength: ValidatorFn = (control) =>
  Array.from(control.value as string).length > NOTE_MAX_LENGTH ? { maxlength: true } : null;
const billAmount: ValidatorFn = (control) =>
  parseAmount(String(control.value ?? '').replace(',', '.')) === null ? { amount: true } : null;

export interface BillFormSubmission {
  recurrence: 'one_off' | 'monthly';
  due_date: string;
  amount: string;
  subcategory_id: number | null;
  paid_date: string;
  note: string | null;
}

@Component({
  selector: 'app-bill-form',
  imports: [ReactiveFormsModule],
  templateUrl: './bill-form.html',
  styleUrl: './bill-form.scss',
})
export class BillForm {
  readonly categories = input.required<Category[]>();
  readonly bill = input<BillOccurrence | null>(null);
  readonly saving = input(false);
  readonly failure = input<string | null>(null);
  readonly submitted = output<BillFormSubmission>();

  protected readonly today = toIsoDate(new Date());
  protected readonly isEditing = computed(() => this.bill() !== null);
  protected readonly isPaid = computed(() => this.bill()?.status === 'paid');
  protected readonly subcategories = computed(
    () => this.categories().find((category) => category.is_bill_category)?.subcategories ?? [],
  );
  protected readonly validationError = signal<string | null>(null);
  protected readonly form = new FormGroup({
    recurrence: new FormControl<'one_off' | 'monthly'>('one_off', {
      nonNullable: true,
      validators: [Validators.required],
    }),
    dueDate: new FormControl('', { nonNullable: true, validators: [Validators.required] }),
    amount: new FormControl('', { nonNullable: true, validators: [billAmount] }),
    subcategoryId: new FormControl('', { nonNullable: true, validators: [Validators.required] }),
    paidDate: new FormControl(this.today, { nonNullable: true }),
    note: new FormControl('', { nonNullable: true, validators: [noteLength] }),
  });
  private savedValues = this.form.getRawValue();

  constructor() {
    this.form.controls.paidDate.disable();
    effect(() => {
      const bill = this.bill();
      if (!bill) {
        this.form.controls.recurrence.enable();
        this.form.controls.subcategoryId.enable();
        this.form.controls.paidDate.disable();
        return;
      }

      this.form.reset({
        recurrence: bill.bill.recurrence,
        dueDate: bill.status === 'paid' ? bill.due_date : bill.bill.first_due_date,
        amount:
          bill.status === 'paid' ? (bill.paid_amount ?? bill.amount) : bill.bill.default_amount,
        subcategoryId: bill.subcategory?.id.toString() ?? '',
        paidDate: bill.paid_date ?? this.today,
        note: (bill.status === 'paid' ? bill.note : bill.bill.note) ?? '',
      });
      if (bill.status === 'paid') {
        this.form.controls.recurrence.disable();
        this.form.controls.subcategoryId.disable();
        this.form.controls.paidDate.enable();
      } else {
        this.form.controls.recurrence.enable();
        this.form.controls.subcategoryId.enable();
        this.form.controls.paidDate.disable();
      }
      this.form.controls.paidDate.setValidators(
        bill.status === 'paid'
          ? [
              Validators.required,
              (control) => (control.value > this.today ? { future: true } : null),
            ]
          : null,
      );
      this.form.updateValueAndValidity();
      this.form.controls.paidDate.updateValueAndValidity();
      this.savedValues = this.form.getRawValue();
      this.validationError.set(null);
    });
  }

  hasUnsavedChanges(): boolean {
    const current = this.form.getRawValue();
    return (
      current.recurrence !== this.savedValues.recurrence ||
      current.dueDate !== this.savedValues.dueDate ||
      current.amount !== this.savedValues.amount ||
      current.subcategoryId !== this.savedValues.subcategoryId ||
      current.paidDate !== this.savedValues.paidDate ||
      current.note !== this.savedValues.note
    );
  }

  resetEntry(): void {
    this.form.reset({
      recurrence: 'one_off',
      dueDate: '',
      amount: '',
      subcategoryId: '',
      paidDate: this.today,
      note: '',
    });
    this.savedValues = this.form.getRawValue();
    this.validationError.set(null);
  }

  protected submit(): void {
    this.validationError.set(null);
    const value = this.form.getRawValue();
    const amount = parseAmount(value.amount.replace(',', '.'));
    const bill = this.bill();
    const subcategoryId = value.subcategoryId ? Number(value.subcategoryId) : null;
    if (!bill && this.subcategories().length === 0) return;
    if (Array.from(value.note).length > NOTE_MAX_LENGTH) {
      this.validationError.set('Note must be 50 characters or fewer.');
      return;
    }
    if (
      this.form.invalid ||
      amount === null ||
      (!this.isPaid() &&
        (subcategoryId === null ||
          !this.subcategories().some((subcategory) => subcategory.id === subcategoryId)))
    ) {
      this.validationError.set(
        `Enter a due date, an amount greater than 0 and a bill ${bill ? 'subcategory' : 'category'}.`,
      );
      this.form.markAllAsTouched();
      return;
    }

    this.submitted.emit({
      recurrence: value.recurrence,
      due_date: value.dueDate,
      amount,
      subcategory_id: subcategoryId,
      paid_date: value.paidDate,
      note: value.note || null,
    });
  }
}
