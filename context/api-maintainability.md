# API Maintainability and Read-Path Improvements

## Status

GitHub issues #32-#35 are registered. Issue #34 is assigned to a separate coding session. Issue #32 is implemented through an automatic in-app occurrence-materialization scheduler and is awaiting PR/merge verification. Issues #33 and #35 have design-approval gates before implementation.

## Objective

Address an API correctness defect and improve bill/history read scalability and service-module maintainability without changing the selected FastAPI, SQLAlchemy, and PostgreSQL architecture without approval.

## Current Architecture and Unit of Work

The request path is FastAPI routing and validation -> router endpoint -> ledger service -> SQLAlchemy `Session` and ORM models -> PostgreSQL. There is no Mediatr or separate repository module. The router and service are explicit layers; persistence is accessed directly from the service.

The request-scoped SQLAlchemy `Session` provides the Unit of Work behavior: it tracks pending changes and groups them into a database transaction. There is no separate application-level Unit of Work abstraction. Mutations made in one transaction are atomic at commit; `database.commit` rolls back a failed commit. Multi-record writes such as paying a bill, creating its expense, and recording history are committed together.

Atomicity is per transaction, not automatically per entire HTTP request. A service can commit and then perform another database operation; if that later operation fails, the API can return an error after the earlier commit has persisted. Bill occurrence listing currently does this and is addressed by issue #32.

## Requirements and Acceptance Criteria

| Requirement | Ticket | Acceptance criteria |
| --- | --- | --- |
| API correctness | [#34](https://github.com/miguellemos95/household_finances/issues/34) | Editing a bill-payment expense updates the linked occurrence, expense, and history with correct old/new values; a failed commit persists none of those changes. |
| Safe and scalable bill reads | [#32](https://github.com/miguellemos95/household_finances/issues/32) | GET `/bills` performs no writes, write locks, or commit; occurrence creation uses an automatic in-app write lifecycle; reads remain consistent and query work is bounded. |
| Bounded history responses | [#33](https://github.com/miguellemos95/household_finances/issues/33) | History uses bounded pages, stable ordering, continuation, documented validation, and an API contract approved before implementation. |
| Maintainable service boundaries | [#35](https://github.com/miguellemos95/household_finances/issues/35) | Ledger services are grouped into agreed cohesive modules without changing API behavior or adding unapproved Mediatr/repository abstractions. |

## Design and Open Questions

- Keep the existing router -> service -> SQLAlchemy architecture unless the user approves an architecture change.
- Issue #32 lifecycle is approved: an in-app scheduler materializes the current and next month once at startup and once per 24-hour cycle. It uses a normal database transaction and the bill-occurrence unique constraint to keep concurrent runs safe. `GET /bills` performs only a read and never locks or commits.
- For #33, agree on page versus cursor pagination, default and maximum page size, response shape, and compatibility.
- For #35, agree on service module boundaries before restructuring.
- For #34, use the existing session transaction and history service; no broader architecture change is needed.

## Test and Error-Handling Table

| Ticket | Scenario | Expected outcome | Actual outcome | Status |
| --- | --- | --- | --- | --- |
| #34 | PATCH a bill-linked expense; force commit failure | Linked records and history stay consistent; failed write is rolled back | Not run; fix pending | Not run |
| #32 | Repeated and concurrent bill reads; inspect for writes/locks | Read-only GET, consistent occurrences, bounded query work | `140 passed, 2 skipped` in the SQLite suite; PostgreSQL-only cases skipped | Passed with skips |
| #33 | First/next/empty page and invalid pagination inputs | Bounded, stable pages; standard validation error | Not run; contract pending | Not run |
| #35 | Backend regression after service-only refactor | Existing API behavior and error handling are unchanged | Not run; design pending | Not run |
| Audit baseline | `python -m pytest` from `household_finances/backend` | Existing backend suite passes; PostgreSQL-only concurrency cases require PostgreSQL | 139 passed, 3 skipped (PostgreSQL-only concurrency tests) on 2026-12-06 | Passed with skips |
