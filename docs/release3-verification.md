# Final analytics release verification

Verified on December 2, 2026 (Asia/Calcutta). This release implements the ten fixes and eight additions selected by the user. Tests used disposable storage; actual uploaded datasets were not used as test fixtures.

## Ten requested fixes

| Finding | Delivered behavior | Regression evidence |
| --- | --- | --- |
| Analyst/grouped KPI integer overflow | Exact integer accumulation, compensated float sums, finite-range errors | test_release_numeric.py |
| Mean/median cleaning could write infinity | Stable finite mean and original-order-statistic median | test_release_numeric.py |
| Outlier calculations overflowed | Stable IQR/z-score bounds with finite limits | test_release_numeric.py |
| Null segments collided with `(missing)` | Distinct missing identity and unambiguous labels | test_release_workflows.py |
| Overlapping deletion removed a new dataset from picker | Functional list/selection updates preserve concurrent creation | release.spec.ts |
| Excel silently truncated text | Explicit 32,767-character preflight; source unchanged | test_release_exports.py, test_release_integration.py |
| Excel crashed on XML controls | Actionable validation response | test_release_exports.py, test_release_integration.py |
| Long CSV headings broke PDF layout | Readable heading appendix and bounded layout | test_release_exports.py, test_release_integration.py |
| SQL output settings changed during execution | All execution inputs disabled while pending | release.spec.ts |
| Successful join could be confirmed repeatedly | Consumed confirmation plus completed-state message | release.spec.ts |

## Eight delivered additions

1. Account/dataset-scoped device drafts for SQL/report configuration, output settings, notes and quality rules; recovery, reset, storage warnings and account-scoped sign-out clearing.
2. Load/edit/version saved workflow definitions, full revision history and optimistic conflict protection.
3. Historical run comparisons covering configuration, sources, metrics, exclusions, quality and authored narrative.
4. Rolling, previous calendar month/quarter/year and year-over-year comparison modes with exact local/UTC provenance.
5. CSV import preview/confirmation for encodings, delimiters, lexical identifier types, date format/timezone and invalid-cell acknowledgement; original raw bytes preserved.
6. Optional quality gates on PDF publication and full affected-record CSV downloads, protected against stale source versions.
7. Complete business PDFs with metrics, cohorts, quality checks, interpretation and definition/source provenance.
8. Persisted cleaning recipes with before/after preview, source-version confirmation, atomic application and one-step undo.

## Additional issues found during verification

Mixed-magnitude numerical tests exposed median/quartile underflow, subnormal interpolation loss, cancellation residual loss in mean/sum, and unnecessary combined-total failures for nonadditive group statistics. Regression tests failed before the corresponding corrections and pass now.

Browser and independent review also caught pristine SQL drafts preventing initial source selection, PDF revision provenance using the wrong field, and editing a report silently replacing a distinct saved cohort definition. SQL persists explicit edit intent; PDFs use definition_revision; loaded cohort definitions remain separate unless the user explicitly chooses shared settings. Each has a regression. Explicit accessible names were added to the new selectors.

## Final checks

| Check | Observed result |
| --- | --- |
| Full Python/API suite with disposable live PostgreSQL | 222 passed; no skips; one existing Starlette/httpx deprecation warning |
| TypeScript and Vite production build | Passed |
| Authenticated browser suite against final production Docker image | 23 passed in 45.7 seconds |
| Final mobile report screenshot check after navigation transition | Passed; no horizontal page overflow at 390 px |
| Production image | eda-agent:release3 built successfully; unprivileged analyst user; healthy |
| Container restart/persistent-volume probe | Dataset, account access, recipe, workflow revision and run survived; exact-run PDF and real PostgreSQL query passed |
| PDF visual inspection | Complete-report, long-heading, cohort overflow and revision-provenance pages inspected |
| Independent targeted final review | No remaining confirmed P1/P2 findings in reviewed changes |
| Actual local app | API 8000 and frontend 5173 returned 200; browser title Overview - EDA Agent; no runtime page errors |
| Cleanup | Disposable production/PG containers, test volume, temporary test API/uploads and test passwords removed; final image and user-facing services retained |

API command: from backend, run `..\.venv\Scripts\python.exe -m pytest -q --basetemp=../.run/release3-final-api -p no:cacheprovider` with EDA_TEST_POSTGRES_DSN pointing to disposable PostgreSQL. Browser command: from frontend, run Playwright with EDA_TEST_URL, EDA_TEST_USERNAME, EDA_TEST_PASSWORD and EDA_BROWSER_PATH. Fixtures create isolated datasets, reports, recipes and accounts.

## Practical limits

The app is running locally at http://localhost:5173/#overview. Public hosting, HTTPS/domain configuration and deployment secrets still belong to the chosen host. The verified Docker image and compose configuration are available. Run one worker/replica per persistent volume; analytical processing remains synchronous with documented bounded inputs, without hard process memory/CPU isolation.

No live paid OpenAI call was made: the local health check reports local analysis, with no configured model. Add a funded API key and restart to enable provider-backed analysis. Synthetic tests and this review do not demonstrate customer adoption, measured business impact, or a guaranteed hiring score. Passing tests do not establish absence of every possible defect.
