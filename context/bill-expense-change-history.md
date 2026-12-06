# Bill and Expense Change History

## Status and ticket

Requirements and initial design approved on 2026-11-29. Registered issue
[#25](https://github.com/miguellemos95/household_finances/issues/25) was closed
after implementation and verification completed. PR
[#30](https://github.com/miguellemos95/household_finances/pull/30) merged on
2026-12-06 and the issue was verified against `master`.

## Objective and scope

Give household members a central history of bill and expense actions.
Record creation and edits of bills, bill occurrences and expenses, and bill
payments. A payment and its generated expense are one linked event.
Deletion and its history will be implemented with
[#24](https://github.com/miguellemos95/household_finances/issues/24).

## Requirements and acceptance criteria

| ID | Requirement and acceptance criterion |
| --- | --- |
| HIST-001 | Successful in-scope actions record a timestamp and applicable old/new values. |
| HIST-002 | A bill payment and its linked expense are presented as one history event. |
| HIST-003 | Existing bills and expenses receive clearly identified baseline entries for their current state, not invented past events. |
| HIST-004 | A central chronological History view presents the events and relevant values. |
| HIST-005 | The action and history event commit in one transaction; failed actions leave neither partial changes nor misleading history. |
| HIST-006 | No user identity is recorded because the application has no accounts. |
| HIST-007 | Existing create, edit, payment, summary and month behavior remains intact. |
| HIST-008 | Deletion events are deferred to issue #24. |

## Design and decisions

Use the existing Angular frontend, FastAPI service, SQLAlchemy persistence,
PostgreSQL and Alembic migration architecture. The migration records baseline
state for existing records, labeled as a baseline rather than a creation or
historical change. Each future event is written transactionally with its
corresponding operation. The central History section shows the recorded
event, timestamp and applicable old/new values. User identity and restoration
are outside this scope.

History persistence, snapshot construction and chronological querying are
isolated in `backend/app/history_service.py`. Ledger operations call this
service transactionally and remain responsible for the ledger action itself.
The frontend loads History independently of month-ledger data, so a history
failure does not prevent the ledger summary, expenses or bills from loading.

### Glossary and domain model

- **History event:** A timestamped record of a successful user action and its
  applicable old/new values.
- **Baseline:** The known current state of an existing record at migration;
  it does not represent its earlier actions.
- **Linked payment event:** One event representing a bill payment and its
  generated expense.

```mermaid
sequenceDiagram
    actor User
    participant UI
    participant API
    participant DB
    User->>UI: Create or edit a bill or expense, or pay a bill
    UI->>API: Submit action
    API->>DB: Save action and history event in one transaction
    API-->>UI: Return success or explicit error
    User->>UI: Open History
    UI->>API: Request history
    API-->>UI: Return baseline and recorded events
```

## Open questions

- Historical changes before the baseline cannot be reconstructed.
- The event details needed for a future deletion action will be settled with
  issue #24.

## Test and error-handling table

| Test ID | Requirement | Level / scenario | Expected outcome | Actual outcome | Status | Evidence |
| --- | --- | --- | --- | --- | --- | --- |
| HIST-T01 | HIST-003 | Migration with existing records | Baseline entries reflect known state without invented history | Passed | Passed | `test_history_migration_creates_only_current_state_baselines` |
| HIST-T02 | HIST-001, HIST-002, HIST-006 | API create, edit and payment | Accurate events; payment and generated expense linked in one event; no actor identity | Passed | Passed | `test_history_records_expense_creation_edit_and_bill_payment` |
| HIST-T03 | HIST-005 | API validation or storage failure | No partial action or misleading event | Verified | Passed | Full backend suite, including existing commit-failure and rollback tests |
| HIST-T04 | HIST-004 | UI central history | Chronological baseline and action details are displayed | Built | Passed | Angular `npm run build` completed; bundle warning only for stylesheet budget |
| HIST-T05 | HIST-007 | Feature and regression tests | Existing behavior remains intact | 139 passed, 3 PostgreSQL-only skipped | Passed | `pytest -q` |
