# Expense Notes and Additional Classifications

## Status

Issue [#20](https://github.com/miguellemos95/household_finances/issues/20) is
closed following the user's merge of [PR #21](https://github.com/miguellemos95/household_finances/pull/21).
The user approved the design and a maximum note length of 50 characters on
2026-11-29. Acceptance criteria were verified after merge.

## Objective and actors

Let household members classify expenses that do not fit existing categories
and add useful context to expense and bill records.

## Scope

- Add `Other` as a non-bill expense category.
- Add `Building Administration` as a subcategory of the flagged Bills category.
- Support an optional note on every expense, including manual expenses and bill
  payments.
- Support an optional note on bills and carry it to the expense created when
  the bill is paid.
- Preserve existing records and accept records without notes.

## Requirements

| ID | Type | Requirement |
| --- | --- | --- |
| ENC-001 | Functional | `Other` is available for manual expenses and is not classified as a bill category. |
| ENC-002 | Functional | `Building Administration` is available among the flagged Bills category's subcategories. |
| ENC-003 | Functional | An optional note can be provided for every expense and bill; it is persisted and returned by the API. |
| ENC-004 | Functional | Notes are shown with their associated expenses or bills. A bill's note is retained on the expense created when it is paid. |
| ENC-005 | Compatibility | Existing records and requests without notes remain valid. |
| ENC-006 | Validation | Notes contain at most 50 characters, enforced by the API and persistence layer; the API rejects NUL characters, which PostgreSQL cannot store. |
| NFR-002 | Testability | Implementations include focused frontend and backend tests, including relevant error handling. |
| NFR-003 | Consistency | Requirements, database/API/UI behavior, tests, and this context remain aligned. |

## Acceptance criteria

1. `GET /categories` and the expense form include `Other` as a non-bill category.
2. The Bills category offers `Building Administration` as a bill subcategory.
3. Expense and bill forms accept an optional note; the API persists and returns it.
4. Notes are visible with their corresponding expense or bill.
5. Paying a bill creates an expense retaining the bill's note.
6. Existing records and requests without notes continue to work.
7. Backend and frontend tests cover the added classifications, note persistence,
   bill-payment propagation, and relevant error handling.

## Design

Add the classifications through a database migration consistent with the
existing seeded-category approach. Persist an optional note on expenses and
bills. When a bill payment creates its internal expense record, copy the bill's
note to that expense. Keep note entry optional for all categories; `Other` does
not require a note.

The user approved a 50-character maximum. No domain rule requires notes on any
category. The migration reuses existing matching classifications and does not
delete category rows on downgrade, because they may predate the migration or
have financial records.

## Glossary and domain model

- **Expense note:** optional text associated with an expense.
- **Bill note:** optional text associated with a bill; copied to the internal
  expense record created when the bill is paid.
- **Other category:** a non-bill category for expenses that do not fit the
  existing classifications.

Target model changes: `Expense` gains an optional note; `Bill` gains an
optional note; payment copies the bill note to the generated expense.
Existing category and bill relationships remain unchanged.

```mermaid
sequenceDiagram
    actor User
    participant UI
    participant API
    participant DB
    User->>UI: Enter bill and optional note
    UI->>API: Create bill with note
    API->>DB: Save bill and note
    User->>UI: Mark occurrence paid
    UI->>API: Submit payment
    API->>DB: Save payment and expense with bill note
    API-->>UI: Return bill occurrence
```

## Open questions

- None for the approved scope.

## Test and error-handling evidence

Executed on 2026-11-29: `python -m pytest -q` against temporary SQLite:
116 passed, 2 PostgreSQL-only concurrency tests skipped; `npm test -- --watch=false`:
63 passed; `npm run build`: passed. A PostgreSQL migration check used a new
schema inside a transaction, which was rolled back and verified absent.

After PR #21 was merged, the user authorized migrating the local household
database. Revision `0006_notes_classifications` was applied; all pre-existing
columns and rows in the application tables compared unchanged. The running API
and browser displayed the existing classifications and optional note fields.
A separate temporary PostgreSQL database was used for browser writes and
targeted tests, then removed. The browser test saved and displayed expense and
bill notes, rejected a 51-character note, paid the bill, and verified the copied
note in the generated expense. No test entries were added to the household
database. The targeted PostgreSQL run, including both concurrency tests, passed
21 tests: `python -m pytest -q -k 'note or concurrent or categories_match or bill_accepts_each or expense_without_subcategories'`.

| Test ID | Requirement / acceptance criterion | Level / scenario | Expected outcome | Actual outcome | Status | Evidence |
| --- | --- | --- | --- | --- | --- | --- |
| ENC-T01 | AC 1, 2 | API / UI: added classifications | Available in intended forms and accepted by API | As expected on SQLite and mocked UI | Passed | `test_categories_match_workbook_without_groceries_subcategories`, `test_expense_without_subcategories_does_not_require_one`, `test_bill_accepts_each_approved_subcategory`, `ledger-page.spec.ts` |
| ENC-T02 | AC 3, 4 | API / UI: save and display notes | Both notes persist and appear with records | As expected on SQLite and mocked UI; 50 Unicode characters accepted | Passed | `test_expense_note_round_trips_at_the_character_limit`, `test_bill_note_is_returned_and_copied_to_paid_expense`, `ledger-page.spec.ts` |
| ENC-T03 | AC 5 | API: pay recurring bill with note | Generated expense retains note; later occurrences retain bill note | As expected on SQLite | Passed | `test_bill_note_is_returned_and_copied_to_paid_expense` |
| ENC-T04 | AC 6 | API / migration regression: no note or existing records | Records and existing requests remain valid | As expected on SQLite | Passed | `test_notes_migration_preserves_existing_data_and_classifications`, backend regression suite |
| ENC-T05 | AC 7 | API / UI errors: 51 characters or NUL | Invalid API input returns `422` and stores nothing; UI rejects overlength notes | As expected on SQLite and mocked UI | Passed | `test_invalid_note_is_rejected_without_storing_a_record`, `ledger-page.spec.ts` |
| ENC-T06 | AC 1, 2, 6 | Migration: existing classifications, records, absent bill category, downgrade | Preserve existing rows; fail safely if bill category absent; downgrade retains classification rows | As expected on SQLite | Passed | `test_notes_migration_preserves_existing_data_and_classifications`, `test_notes_migration_requires_a_flagged_bill_category` |
| ENC-T07 | AC 1, 2, 6 | PostgreSQL migration: pre-existing classifications and expense; 50/51 character storage | Preserve existing rows; accept 50 and reject 51 characters | As expected in isolated schema; transaction rollback verified | Passed | Rollback-only PostgreSQL migration check |
| ENC-T08 | AC 3, 4 | UI: note-only draft during month change | Warn before discarding unsaved note | As expected in mocked UI | Passed | `ledger-page.spec.ts` |
| ENC-T09 | Regression | PostgreSQL concurrent payments and bill listing | Existing concurrency behavior remains safe | Both concurrency tests passed against an isolated PostgreSQL database | Passed | Targeted PostgreSQL run |
| ENC-T10 | AC 1-6 | Live database migration / live browser | Preserve existing data; offer classifications and note fields | Migration completed, existing rows unchanged, classifications and note fields displayed | Passed | Read-only comparison before and after migration; live browser checks |
| ENC-T11 | AC 3-5, 7 | Browser with isolated PostgreSQL: create expense and bill notes, reject 51 characters, pay bill | Notes appear; invalid input rejected; bill note copied to paid expense | As expected; isolated test database removed | Passed | Browser workflow and isolated database query |
