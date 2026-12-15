# Complete analytics release implementation plan

**Goal:** Fix the ten findings from the latest audit and deliver all eight proposed features in the existing application, with regression and production acceptance evidence.

**Authorization/design:** The user explicitly selected all ten fixes and eight additions. Keep the existing React/FastAPI/Anaconda-derived virtual environment and persistent dataset store. Extend the current focused views; no replacement framework or external publication is required. Use independent backend ownership with root frontend/API integration.

## Accepted scope

### Ten fixes

1. Overflow-safe analyst grouped totals and local KPI totals.
2. Finite, stable mean/median imputation.
3. Stable outlier bounds at extreme scales.
4. Separate null segments from literal `(missing)` labels.
5. Functional dataset/selection updates during overlapping deletion and creation.
6. Explicit Excel text-length validation, never silent truncation.
7. Actionable Excel character validation, never an uncaught export failure.
8. PDF layout that accommodates long source headings.
9. Lock every SQL output setting during execution.
10. Consume successful join confirmations and show the completed state.

### Eight additions

1. User/dataset-scoped recoverable SQL and report drafts, including report notes/rules; clear only app-owned drafts on explicit sign-out and disclose device-local storage.
2. Load/edit/version saved workflow definitions with optimistic revision checks and inspectable previous revisions.
3. Compare two historical runs: source versions, configurations, metrics, exclusions, quality failures and notes.
4. Explicit rolling, previous calendar month/quarter/year and year-over-year comparison modes, with clear timezone/period provenance.
5. CSV import preview/confirmation: delimiter, encoding, column types/identifiers, date format/timezone, validation warnings. Preserve original source bytes and normalize only the working CSV.
6. Optional quality gates that mark failed runs blocked for deliverables, plus affected-record CSV downloads. Historical calculations remain inspectable.
7. Complete PDF reports including cohort retention and quality results as well as metrics; enforce selected-run quality gates.
8. Reusable bounded cleaning recipes: save, preview before/after, confirm against source version, apply atomically to a working copy and support undo.

## Ownership / interfaces

- Numeric/import/recipe worker: `services/datasets.py`, `core/agent.py`, new numeric/import/recipe services and preparation router; tests in new dedicated files.
- Workflow worker: `services/business.py`, `api/business.py`, `api/operations.py`; definitions, comparisons, gates, exception downloads and segment correctness.
- Export worker: `services/exports.py`; validated Excel helper and complete safe PDFs. Root wires Excel route in `main.py`.
- Root: all frontend, router registration, isolated integration/browser tests, documentation and deployment verification. Avoid shared file edits between workers.

## Execution checklist

- [x] Reproduce numerical/export/segment regressions and implement backend fixes.
- [x] Add workflow revision, comparison, period and gate APIs with correctness/isolation tests.
- [x] Add import and recipe APIs with original preservation, bounded options, stale-version rejection and undo tests.
- [x] Integrate all eight features into accessible, responsive existing views with explicit error/empty/loading states.
- [x] Add browser regressions for race fixes, SQL settings, join completion, draft recovery, import, recipe, report edit/version/compare, gates/exceptions and PDF download.
- [x] Run full API checks with live disposable PostgreSQL, TypeScript/build, authenticated production browser tests, PDF visual checks and independent review.
- [x] Record exact results/limits, clean disposable resources and leave local user-facing services healthy.

## Constraints

Never mutate actual uploaded data during tests or run paid OpenAI calls. Preserve existing API behavior/default rolling comparisons and data ownership. Keep one worker/replica per persistent volume; no distributed execution or hard RSS/CPU isolation is claimed. Calendar modes and quality gates must record their definitions. No hiring score or actual customer-impact claim is implied by passing synthetic tests.
