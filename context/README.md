# Project Context

This directory is the authoritative, version-controlled project context.

## Status

Project rules registered at the user's request. Household requirements and initial architecture are documented. GitHub issues #1-#4 are registered; the user explicitly authorized creating them and beginning with #1. Issue #1 is completed and closed; local app/API checks and PostgreSQL container integration pass. Issue #2 is complete and closed after PR [#6](https://github.com/miguellemos95/household_finances/pull/6) merged on 2026-11-21 and its acceptance criteria were verified. Remaining product decisions are deferred to the relevant feature tickets.

## Confirmed Goal and Constraints

| ID | Type | Requirement |
| --- | --- | --- |
| GOAL-001 | Product goal | Manage shared household finances for the user and their girlfriend. |
| TECH-001 | Technology constraint | Use Angular for the frontend. |
| TECH-002 | Technology constraint | Use Python for the backend. |
| TECH-003 | Architecture decision | Use FastAPI for the REST API. |
| TECH-004 | Architecture decision | Use PostgreSQL with SQLAlchemy and Alembic for relational persistence and migrations. Use decimal-safe amounts for EUR. |
| NFR-001 | Maintainability | Follow SOLID, DRY, and KISS; keep code simple and avoid hacks and workarounds. |
| NFR-002 | Testability | Make implementations testable and include tests for every implementation. |
| NFR-003 | Consistency | Prevent drift between agreed requirements, architecture, code, tests, and context documentation. |
| NFR-004 | Error handling | Include application error-handling scenarios in the consolidated test table; infrastructure failover is not currently in scope. |
| NFR-005 | Documentation timing | Add or update relevant project documentation in the same implementation request and pull request; do not defer implementation documentation to a separate request. |

Feature-level requirements are tracked in [Personal Expense Tracking](personal-expense-tracking.md). The user has not requested elevated security or privacy requirements. Access model, deployment, accessibility expectations, and other applicable non-functional requirements remain to be clarified rather than assumed.

## Required Workflow

1. Clarify the request with the user. Record confirmed requirements and unresolved questions without guessing.
2. Register each feature/use case in a Markdown file under `context/` and link it in the feature index below.
3. Analyze requirements and design the solution/architecture before implementation. Discuss decisions with the user and record their rationale and status.
4. Draft a ticket with a title and description for the user to register, unless the user explicitly asks the assistant to register it in GitHub. Include scope, acceptance criteria, relevant context, and intended verification.
5. Before implementation, require an actual registered ticket ID. When the assistant creates an issue at the user's explicit request, record the returned issue ID against the feature/use case; a draft ticket is not implementation approval.
6. Implement only the agreed ticket scope, including tests and the consolidated test and failover table.
7. Map every acceptance criterion to specific tests and actual outcomes, including relevant concurrency and failure cases. Execute feature and regression tests; mark missing evidence as not verified. Keep context, diagrams, decisions, and implementation aligned; raise scope changes with the user.
8. Before opening a pull request, fetch remote refs, identify the default branch, and compare the proposed head and base, including unmerged prerequisite commits. Target the default branch for a deliverable by default. Never merge a feature PR into another feature branch as if the issue were complete unless the user explicitly approves a stacked-PR plan. If work is deliberately stacked because a prerequisite is not yet on the default branch, label it as stacked, track the follow-up PR to the default branch, and keep the issue open until that default-branch PR is merged. Once prerequisites are merged, rebase or recreate the topic branch from the updated default branch and verify the resulting diff contains only the intended issue scope. Confirm any non-default target with the user. Include criterion evidence and limitations in each PR; do not claim completion where verification is blocked or fails.
9. The user reviews and approves the pull request. Do not merge without explicit user authorization. Keep evidence and communication concise and grounded in actual results to avoid unnecessary token use.
10. After the user merges the pull request into the default branch, verify the merged commit is reachable from that branch and check the associated issue's acceptance criteria. Close the issue if completed; otherwise report what remains open. A PR merged into a non-default branch is not completion; keep the issue open and complete the tracked default-branch integration first.
11. When the issue is closed and all work and relevant documentation for the session are complete, tell the user to close the session. If anything remains unfinished or unpushed, identify it instead of saying the session is complete.

## Feature Index

| Feature / use case | Status | Ticket |
| --- | --- | --- |
| [Personal expense tracking](personal-expense-tracking.md) | Issues #1-#4 closed; #4 completed and merged into `master` in PR #13 | [#1](https://github.com/miguellemos95/household_finances/issues/1), [#2](https://github.com/miguellemos95/household_finances/issues/2), [#3](https://github.com/miguellemos95/household_finances/issues/3), [#4](https://github.com/miguellemos95/household_finances/issues/4) |
| [Ledger UI organization](ledger-ui-organization.md) | Issue closed; PR #17 merged and verified | [#15](https://github.com/miguellemos95/household_finances/issues/15) |
| [Expense and bill categorization](expense-bill-categorization.md) | Issue closed; PR #18 merged and verified | [#16](https://github.com/miguellemos95/household_finances/issues/16) |
| [Expense notes and additional classifications](expense-notes-and-classifications.md) | PR #21 merged; issue #20 closed and verified | [#20](https://github.com/miguellemos95/household_finances/issues/20) |
| [Expense and bill editing and deletion](expense-bill-editing-and-deletion.md) | #23 and #24 merged to `master`; both issues closed and verified | [#23](https://github.com/miguellemos95/household_finances/issues/23), [#24](https://github.com/miguellemos95/household_finances/issues/24), [PR #26](https://github.com/miguellemos95/household_finances/pull/26), [PR #28](https://github.com/miguellemos95/household_finances/pull/28) |
| [Bill and expense change history](bill-expense-change-history.md) | PR #30 merged; issue #25 closed and verified | [#25](https://github.com/miguellemos95/household_finances/issues/25), [PR #30](https://github.com/miguellemos95/household_finances/pull/30) |
| [API maintainability and read-path improvements](api-maintainability.md) | #32 closed after PR #36 merged and criteria verified; #33 closed after PR #38 merged and criteria verified; #34 implementation complete pending PR review and merge; #35 requires design approval | [#32](https://github.com/miguellemos95/household_finances/issues/32), [#33](https://github.com/miguellemos95/household_finances/issues/33), [#34](https://github.com/miguellemos95/household_finances/issues/34), [#35](https://github.com/miguellemos95/household_finances/issues/35) |

Each future feature/use-case document must capture:

- Registered ticket ID and status; use "awaiting registration" before an ID is supplied.
- Objective, actors, scope, and exclusions confirmed with the user.
- Functional and applicable non-functional requirements, with traceable identifiers.
- Acceptance criteria, normal flow, and agreed failure/alternative flows.
- Requirement analysis, solution design, affected boundaries, and approved decisions.
- Relevant glossary terms, domain model, sequence diagrams, and other needed diagrams.
- Open questions and unresolved decisions.
- Tests, the consolidated test and failover table, and execution evidence.

## Ticket Draft Format

```text
Title: <concise change or outcome>

Description:
Objective: <confirmed need>
Context: <feature/use-case document>
Scope: <agreed inclusions and exclusions>
Requirements and acceptance criteria: <traceable, testable conditions>
Design: <agreed approach and relevant decisions>
Verification: <tests and failure/failover scenarios>
Open questions: <unresolved items, or none>

Registered ticket ID: awaiting user registration
```

## Test and Error-Handling Table

Every implementation must provide a consolidated table covering all its tests and application error-handling scenarios. The user clarified that this primarily means application error handling; infrastructure failover is out of current scope.

| Test ID | Requirement / acceptance criterion | Level | Scenario / failure condition | Expected outcome / recovery | Actual outcome | Status | Evidence |
| --- | --- | --- | --- | --- | --- | --- | --- |

Do not mark unexecuted tests as passed. Distinguish planned, not run, passed, failed, and blocked results. Record execution commands and relevant evidence with the feature documentation.

## Models and Decisions

The household glossary, domain model, data model, sequence diagrams, and selected FastAPI/PostgreSQL architecture are documented in [Personal Expense Tracking](personal-expense-tracking.md). They should be refined as remaining behavior is confirmed; keep diagrams in Markdown where practical.

## Clarification Backlog

- Income is one amount per partner per month. Should income entries later have dates, and can either partner have multiple income sources?
- Is a description/payee needed for financial records?
- Should categories remain fixed or be user-configurable?
- What account/access model and deployment environment are needed? Must hosting itself have zero cost?
- What accessibility expectations apply?

These are pending questions, not assumed requirements. The FastAPI/PostgreSQL decision, the issue #2 decisions, and the registered issue mapping are in `personal-expense-tracking.md`. Resolve remaining product questions before implementing the affected later issues.