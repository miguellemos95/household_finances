# API Maintainability and Read-Path Improvements

## Status

Issue [#32](https://github.com/miguellemos95/household_finances/issues/32) is closed: PR [#36](https://github.com/miguellemos95/household_finances/pull/36) merged into `master` on 2026-12-06 and its acceptance criteria were verified. Issue [#33](https://github.com/miguellemos95/household_finances/issues/33) is closed: PR [#38](https://github.com/miguellemos95/household_finances/pull/38) merged into `master` on 2026-12-06 and its acceptance criteria were verified. Issue [#34](https://github.com/miguellemos95/household_finances/issues/34) is closed: PR [#41](https://github.com/miguellemos95/household_finances/pull/41) merged into `master` on 2026-12-06 and its acceptance criteria were verified. Issue #35 requires design approval.

## Objective

Address an API correctness defect and improve bill/history read scalability and service-module maintainability without changing the selected FastAPI, SQLAlchemy, and PostgreSQL architecture without approval.

## Current Architecture and Unit of Work

The request path is FastAPI routing and validation -> router endpoint -> ledger service -> SQLAlchemy `Session` and ORM models -> PostgreSQL. There is no Mediatr or separate repository module. The router and service are explicit layers; persistence is accessed directly from the service.

The request-scoped SQLAlchemy `Session` provides the Unit of Work behavior: it tracks pending changes and groups them into a database transaction. There is no separate application-level Unit of Work abstraction. Mutations made in one transaction are atomic at commit; `database.commit` rolls back a failed commit. Multi-record writes such as paying a bill, creating its expense, and recording history are committed together.

Atomicity is per transaction, not automatically per entire HTTP request. A service can commit and then perform another database operation; if that later operation fails, the API can return an error after the earlier commit has persisted. Before issue #32, bill occurrence listing did this.

## Requirements and Acceptance Criteria

| Requirement | Ticket | Acceptance criteria |
| --- | --- | --- |
| API correctness | [#34](https://github.com/miguellemos95/household_finances/issues/34) | Editing a bill-payment expense updates the linked occurrence, expense, and history with correct old/new values; a failed commit persists none of those changes. |
| Safe and scalable bill reads | [#32](https://github.com/miguellemos95/household_finances/issues/32) | GET `/bills` performs no writes, write locks, or commit; occurrence creation uses an automatic in-app write lifecycle; reads remain consistent and query work is bounded. |
| Bounded history responses | [#33](https://github.com/miguellemos95/household_finances/issues/33) | History uses bounded pages, stable ordering, continuation, documented validation, and an API contract approved before implementation. |
| Maintainable service boundaries | [#35](https://github.com/miguellemos95/household_finances/issues/35) | Ledger services are grouped into agreed cohesive modules without changing API behavior or adding unapproved Mediatr/repository abstractions. |

## Design and Open Questions

- Keep the existing router -> service -> SQLAlchemy architecture unless the user approves an architecture change.
- Issue #32: on 2026-12-06 the user approved materializing recurring occurrences through the current month only, on startup and at local midnight, with catch-up after downtime. Future months remain available for other ledger data; their bill lists show only occurrences already saved. The first occurrence of a new bill is saved immediately, even for a future start date. A new backdated bill is caught up through the current month in its creation transaction.
- A nullable per-bill `materialized_through` watermark tracks completed months. Existing bills begin without a watermark and are caught up on startup. Changing a bill's schedule resets its watermark for the next catch-up. Scheduler transactions lock bill rows in ID order, inspect existing occurrences in a bulk query, create missing instances, and advance watermarks atomically. Database errors are logged and retried on the next run. `GET /bills` performs only a read, without a write lock or commit.
- Routine work is proportional to bills requiring generation and newly materialized months, rather than repeatedly iterating each bill's entire history. A first catch-up must still process each missing occurrence. The scheduler requires a running API process; an offline app catches up at startup.
- For #33, agree on page versus cursor pagination, default and maximum page size, response shape, and compatibility.
- For #35, agree on service module boundaries before restructuring.
- For #34, use the existing session transaction and history service; no broader architecture change is needed.

## Issue #33 approved pagination design

Issue #33 uses keyset/cursor pagination on the composite history order `(occurred_at DESC, id DESC)`.

- Request parameters: `limit` (default `10`, minimum `1`, maximum `25`) and optional `cursor`.
- `cursor` is the ID of the last event from the previous page. The service resolves that event and uses a composite keyset predicate.
- Response: `{ "items": [...history events...], "next_cursor": 123 | null }`.
- The next cursor is the last event ID only when an additional row exists.
- The contract is intentionally breaking: clients must consume the envelope rather than the former array.
- Invalid limits, invalid cursor IDs, and unknown cursor IDs receive FastAPI HTTP 422 validation/error responses.
- API documentation is generated from the FastAPI query and response models.

## Issue #32 closure verification

The merge commit `d90b2fb698e038aacd2c2a038d912faa63116060` is reachable from `origin/master`. GitHub automatically closed #32 when PR #36 merged. Verification below uses the recorded pre-merge runs on the same implementation; the last pre-merge commit changed only the documentation status.

| Acceptance criterion | Evidence |
| --- | --- |
| GET performs no writes, write locks or commit | `test_concurrent_bill_listing_is_read_only` checks SQL and commits on SQLite and PostgreSQL. |
| Occurrences use an agreed write lifecycle | The approved startup/midnight scheduler, bill creation catch-up and future-month behavior are documented above. |
| Repeated/concurrent reads and generation avoid duplicates | `test_concurrent_bill_listing_is_read_only`, `test_future_start_and_catch_up_after_downtime`, and PostgreSQL `test_concurrent_scheduler_runs_are_serialized` passed. |
| Query work does not grow per historical month on GET | The read-only GET test verifies one query per request. `test_scheduler_queries_do_not_grow_with_bill_history` checks the incremental write path. |
| Pending, overdue, paid and deleted behavior | `test_one_off_bill_stays_unpaid_and_is_paid_once`, `test_overdue_bill_and_invalid_payment_are_reported`, and `test_delete_bill_hides_occurrences_but_keeps_generated_expense` passed in the full PostgreSQL regression. |

## Test and Error-Handling Table

| Ticket | Scenario | Expected outcome | Actual outcome | Status |
| --- | --- | --- | --- | --- |
| #34 | PATCH a bill-linked expense | The occurrence and expense update consistently; history contains actual old/new values | Focused success test passed | Passed |
| #34 | Force a commit failure after PATCHing a bill-linked expense | None of the occurrence, expense, or history changes persist; API reports storage failure | Focused rollback test passed | Passed |
| #34 | Full backend regression (`python -m pytest --tb=short`) | Existing API behavior and migrations remain covered | 155 passed; 3 PostgreSQL-only concurrency tests skipped | Passed with skips |
| #32 | Repeated/concurrent reads and SQL/commit inspection | Same results; no writes, write locks or commits | Concurrent SQLite API test passed | Passed |
| #32 | Start date, missed months, leap/month-end dates, deleted bill | No occurrences before start; missing months generated once; deleted bill ignored | SQLite and PostgreSQL scheduler tests passed | Passed |
| #32 | Long history and repeated scheduler run | Two SELECTs for a bill needing a new month; no generation on repeat | SQLite and PostgreSQL scheduler tests passed | Passed |
| #32 | Concurrent scheduler runs | One occurrence per scheduled month, atomic progress | PostgreSQL scheduler test passed | Passed |
| #32 | Scheduler commit failure | Roll back rows and progress, propagate error; later retry succeeds | SQLite and PostgreSQL failure tests passed | Passed |
| #32 | Startup, midnight scheduling and storage error | Run at startup, wait until midnight, log failures and retry | SQLite and PostgreSQL lifecycle tests passed | Passed |
| #32 | Upgrade existing database | Preserve existing bills; null watermark requests catch-up; downgrade removes the column | SQLite migration test and PostgreSQL `alembic check` passed | Passed |
| #32 | Full backend regression (`python -m pytest --tb=short`) | Existing behavior and migrations remain covered | SQLite: 151 passed, 3 PostgreSQL-only tests skipped. PostgreSQL: 154 passed. | Passed |
| #32 | Future-month notice and frontend regression | Explain that only saved future bill occurrences are shown; frontend regression passes | Initial suite failed on unflushed `/history` requests in the base fixture. After correcting the fixture, `npm test -- --watch=false` passed: 74 tests. | Passed after fixture fix |
| #32 | Frontend production build | Build succeeds | `npm run build` passed with a pre-existing SCSS budget warning | Passed with warning |
| #33 | First/next/empty page, stable ordering, maximum size and invalid pagination inputs | Bounded 10-row default/25-row maximum; stable keyset continuation; 422 validation for invalid inputs; empty envelope | Focused history tests passed: 4 passed | Passed |
| #33 | Full backend and frontend regressions | Existing API behavior and UI tests remain covered | Backend: 153 passed, 3 PostgreSQL-only skipped. Frontend: 74 passed. Production build passed with existing SCSS budget warning. | Passed with skips/warning |
| #35 | Backend regression after service-only refactor | Existing API behavior and error handling are unchanged | Not run; design pending | Not run |
| Audit baseline | `python -m pytest` from `household_finances/backend` | Existing backend suite passes; PostgreSQL-only concurrency cases require PostgreSQL | 139 passed, 3 skipped (PostgreSQL-only concurrency tests) on 2026-12-06 | Passed with skips |
