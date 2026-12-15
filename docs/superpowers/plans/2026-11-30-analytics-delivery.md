# Analytics delivery implementation plan

Build the agreed Data Analyst and FDE feature set in the existing React/FastAPI workspace.

## Architecture

Keep the current dataset store and version history. Add separate routers built with the active dataset store. Isolate registered users through a request-scoped storage directory. Persist saved definitions, provenance and job state. Use read-only PostgreSQL transactions for external SQL and an in-memory SQLite sandbox for SQL over uploaded tables. All derived datasets enter the existing dataset lifecycle.

## Deliverables

- [x] SQL schema inspection, protected queries, saved queries, CSV materialization and source provenance.
- [x] Join preview and confirmed creation with cardinality, unmatched counts, row multiplication and total reconciliation.
- [x] Saved business definitions, period comparisons, segment contribution, cohort retention and data-quality rules with affected records.
- [x] Versioned saved workflows and run history with reproducible source/config snapshots.
- [x] Individual accounts, roles, dataset ownership, job progress/cancellation/recovery and audit records.
- [x] UI for all capabilities in one workspace, clear validation and polling/error states.
- [x] Automated correctness/isolation tests, analytic reference cases, browser tests, container build and deployment instructions.

## Acceptance

Preserve original uploads and current endpoints. Test mismatched schemas, missing columns, duplicate join keys, empty periods, SQL writes, cross-user access, retries and restart behavior. Never fabricate customer feedback, live OpenAI evaluation, or measured business impact. Use isolated test data and only delete test-created resources.

## Execution

Use focused subagents for independent backend SQL and analytics modules. Root integrates frontend, identity, jobs and deployment. Review the assembled feature entry points and run all feasible checks before completion.

## Verification recorded 2026-11-30

- Complete API suite: 80 passed, including a live disposable PostgreSQL 16 database. One Starlette test-client deprecation warning remains.
- Browser acceptance: 3 passed against the production Docker image, covering account isolation, the analytics delivery workflow, and the original upload/clean/export/delete lifecycle. Desktop and mobile screenshots inspected.
- Production Docker image built as `eda-agent:delivery`; TypeScript and Vite build passed during the image build.
- Stopped-volume backup and restore verified for account credentials, saved SQL, and a dataset sentinel.
- Local frontend, API documentation, session, SQL connection configuration, and usage endpoints responded with HTTP 200 after restarting the final API code.
- Real OpenAI calls were not executed because no API key is configured. Synthetic case studies do not establish customer impact. Public hosting and the first hosted CI run remain external deployment steps. Deployment supports one application worker and replica per persistent volume.
