# Stratum Analytics

Data Intelligence & Delivery Workspace.

A React and FastAPI analytics workspace with persistent CSV datasets, local/OpenAI analysis, read-only SQL, validated joins, business metrics, reusable cleaning, versioned reports, accounts and background jobs.

## Run on Windows

The project uses an isolated environment created from Anaconda Python. From the repository root:

```powershell
& 'C:\Users\user\anaconda3\python.exe' -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.lock.txt
if (!(Test-Path backend\.env)) { Copy-Item backend\.env.example backend\.env }
npm.cmd --prefix frontend ci
```

Start the API and Vite in separate terminals:

```powershell
.\.venv\Scripts\python.exe -m uvicorn main:app --app-dir backend --host 127.0.0.1 --port 8000 --workers 1
```

```powershell
npm.cmd --prefix frontend run dev -- --host 127.0.0.1
```

- [Workspace](http://localhost:5173)
- [API health](http://localhost:8000/api/health)
- [API documentation](http://localhost:8000/docs)

## Production deployment

The Docker image builds React and serves its assets and the API from FastAPI on port 8000. It runs as an unprivileged user. The named volume preserves uploaded datasets, undo snapshots, charts, recipes, reports, accounts, sessions, usage, audit records, jobs and saved workflow definitions.

Create a private root `.env` for Docker Compose:

```dotenv
EDA_USERNAME=analyst
EDA_PASSWORD=replace-with-a-long-random-password
OPENAI_API_KEY=
OPENAI_MODEL=gpt-5.4-mini
```

Build and start:

```powershell
docker compose up --build -d
docker compose logs -f
```

Open [the production service](http://localhost:8000). Bootstrap credentials create the first administrator only; existing accounts persist across restarts. Passwords require 12-1024 characters. Accounts use salted PBKDF2 hashes and eight-hour HttpOnly sessions. Each account retains at most twenty active sessions; later logins revoke the oldest. Protected requests returning 401 reopen sign-in; invalid login credentials retain their distinct error. Validation responses omit rejected raw inputs. `/api/health` is public and contains no dataset details.

For internet access, configure your host's HTTPS reverse proxy to forward `/`, `/assets/` and `/api/` to this service. Compose binds to loopback. Configure at least a 26 MB upload limit and a 600-second response timeout for analysis. Forward the original Host and X-Forwarded-Proto headers and set `FORWARDED_ALLOW_IPS` to the trusted proxy address. Production cookies are Secure by default. `EDA_COOKIE_SECURE=false` is reserved for isolated HTTP loopback tests.

Run **one Uvicorn worker and one application replica per volume**: filesystem transactions use process-local locks. A container interruption during cleaning is recovered on the next dataset access. This release does not provide distributed execution or hard per-request memory/CPU isolation.

Administrators share the administrator workspace and manage accounts. Analysts have isolated dataset/report storage. Viewers read working copies shared by an administrator. Sharing creates an independent copy of the current working CSV. PostgreSQL access is administrator-only; other users can receive materialized result datasets. Local development without credentials supports account setup through Accounts and access. Production requires explicit bootstrap credentials.

Back up the volume with the service stopped for a consistent snapshot. Include hidden directories such as `.system`, `.business` and `.preparation`. Store protected backups outside that volume and restore to `/data/datasets`. `docker compose down` retains the volume; `-v` removes it.

Alternatively build `frontend` with `npm ci` and `npm run build`, then run Python directly with `EDA_ENV=production`, `EDA_PASSWORD`, an absolute persistent `EDA_STORAGE_DIR`, and Uvicorn bound to `0.0.0.0` behind HTTPS. Startup validates credentials, the frontend build and writable storage. Dependency versions are in `backend/requirements.lock.txt` and `frontend/package-lock.json`.

## Free Render demo

Use the included `render.yaml` to deploy the private repository as a free Docker
web service. See [Render deployment instructions](docs/render-deployment.md).
Set the required `EDA_WORKSPACE_DSN` secret to a dedicated Neon database.
The bounded cloud mode checkpoints workspace changes to PostgreSQL and restores
them after restarts. This is a single-writer demo with a 64 MiB workspace limit.

## Connect OpenAI

Set `OPENAI_API_KEY` in `backend/.env` for local use, or deployment environment variables for Docker, and restart the API. `OPENAI_MODEL` defaults to `gpt-5.4-mini`. The key stays on the backend. OpenAI receives the question, recent conversation, column metadata and selected analytical summaries; Pandas reads the CSV locally. A funded, enabled key is required for live provider verification. Basic analysis works without it: overview, quality, category comparisons, monthly trends, correlations, cleaning and exports remain available.

## Dataset lifecycle and navigation

Upload from the dashboard or try the sales sample. Each dataset keeps original and working CSVs under `backend/storage/datasets/<id>` (or `EDA_STORAGE_DIR`). The active dataset is shared across sections and restored after refresh; earlier uploads remain in the picker. Frames load on demand and are released when requests finish. Deletion removes the dataset folder, generated files and dataset-specific browser workspace/report draft. Independently stored workflows, historical runs, saved SQL, job records and shared working copies remain. Replace deleted source references before rerunning them.

The sidebar opens Overview, Data preview, Clean data, Analyst & canvas, SQL workspace, Join datasets, Business reports, and Jobs & activity. Accounts and access is in the top-right bar. Mobile uses the navigation menu. Hash links support refresh and browser Back/Forward.

**Import with preview** handles CSVs up to 25 MB. Choose automatic/comma/semicolon/tab/pipe delimiters and UTF-8, UTF-8 BOM, Windows-1252 or Latin-1 encoding. Inspect rows and explicitly mark identifiers as text to preserve values such as `1.00` and `1.0`. Date/datetime columns accept a format and timezone; ambiguous/nonexistent local times count as invalid. Changed options require a fresh preview. Invalid conversions require acknowledgement and become missing cells. Original bytes stay in `original.csv`; only the working CSV is normalized.

**Clean data** requires confirmation, tracks before/after counts and supports undo. Cleaning invalidates displayed SQL, join and business results; failed EDA/history refreshes expose a retry. Extreme-value mean/median/outlier operations use finite-safe arithmetic and reject unrepresentable results.

**Reusable cleaning recipes** saves up to twenty applied history steps, retaining conversion types and outlier methods. Undone and prior composite-recipe entries are excluded. Select a recipe on another dataset with matching column names, preview before/after, and confirm against the source version. All steps commit atomically as one undoable change; failure preserves the working copy. Recipes persist in the workspace volume.

## Business analysis and SQL

- Uploaded tables use ordered aliases `dataset_1`, `dataset_2`, etc. Inspect schema, run SELECT, save/load/delete queries or open results as a dataset. SQL output settings lock during execution. Explicit source order survives active-dataset changes. Missing saved sources require explicit replacements in their original ordinal slots; aliases never shift silently.
- SQL results are limited to 1,000 rows and 5 MB. Truncated materializations display warnings and retain provenance. Input preparation is included in deadline checks: five seconds, 32 MiB cumulative CSV inputs, 64 MiB measured frames, 2,000,000 cells and two concurrent operations per process. Synchronous Pandas stages cannot be forcibly interrupted mid-call; these budgets are not hard peak-memory guarantees.
- Set `EDA_POSTGRES_DSN` to enable PostgreSQL. Use a dedicated role with SELECT access only to approved reporting schemas. Transactions are read-only with a five-second statement timeout. Request credentials are never saved. One server connection is shared, so access is administrator-only. Docker can reach a host database using `host.docker.internal`.
- Join previews show duplicate keys, unmatched records, predicted row multiplication and total reconciliation. Confirm against preview source versions; many-to-many joins need explicit acknowledgement. Creation consumes its confirmation. Joins are capped at 200,000 rows, preserve lexical identifiers and never match null keys.
- Business metrics explicitly map date, value, entity, segment, status, currency, timezone and reporting bounds. Start is inclusive and end exclusive. Default comparison is the preceding equal-duration period. Other modes use the previous complete calendar month/quarter/year anchored on the selected start, or selected bounds shifted back one year (February 29 clamps to February 28). Local calendar boundaries and exact UTC bounds are recorded.
- Naive source timestamps are interpreted as UTC during calculations. Importing datetime values with an explicit timezone normalizes the working values first. A mapped currency column filters rows to the chosen currency, with exclusion counts. Without a currency column the label assumes one currency. No currency conversion is performed.
- Cohort retention counts distinct entities by first observed activity in available history. Partial-month cells show observation bounds and a partial-period flag; calendar bounds use the earliest valid local instant across daylight-saving changes. Missing earlier history prevents claims about true first purchase or complete customer activity.
- Quality rules cover required/unique values, ranges, dates, allowed values and foreign keys. UI evidence samples at most ten affected rows. Unique/foreign-key rules skip blanks; add a required rule to reject blanks. The dashboard quality score reflects missing cells and duplicate records only. Null segments remain separate from a literal `(missing)` segment.
- Monetary business calculations use compensated floating-point accumulation, not decimal accounting arithmetic. Analyst group calculations preserve cancellation residuals and reject totals outside the supported finite range.

## Drafts, report versions and deliverables

SQL drafts are scoped to account; report drafts additionally to dataset. Queries, source order, output settings, report configuration, notes and quality rules recover after refresh on the same browser/device, up to 256 KiB per draft. A pristine SQL draft follows the active dataset until edited or explicitly used. **New SQL draft** and **New report draft** reset editors. Storage failures show a warning while current editing remains usable. Sign-out clears that account's drafts only. Device storage is not an encrypted vault or a server backup.

Saved workflows contain metrics, cohorts, quality rules, business questions, findings, recommendations and limitations. **Load report for editing**, **Save new report revision** and **View definition versions** preserve earlier definitions and runs. Conflicting revisions are rejected. Loaded reports containing both analyses preserve saved cohort settings separately by default; inspect them and explicitly uncheck the preserve option to replace them with shared form settings. Rerun against a new dataset with explicit column mapping. Saved periods remain authoritative unless **Override saved reporting period** supplies both form bounds; quality-only reports have no period to override. Authored interpretations need review when sources change.

Compare two historical runs to inspect configuration, source-version, metric, exclusion, quality and narrative differences. Numeric deltas are comparison minus baseline. Changed calculation inputs clear displayed old results. Renaming/deleting reusable definitions retains run history.

**Block PDF publication if quality checks fail** requires at least one quality rule. Failed runs remain inspectable but their PDFs are blocked. Fix the data and rerun. **Download affected records** exports every failed source row with failed-rule labels rather than only the UI sample; stale/deleted source versions are rejected.

**Download business PDF** exports the selected run's metrics, segment/month tables, cohort retention, quality checks, narrative and source/definition-revision provenance. All recorded sources must still match. Large displayed tables state their limits; the saved run retains complete results. Generic dataset PDFs include the latest matching primary-version run per workflow, up to three workflows, and show recorded source versions. Selected-run downloads enforce all-source freshness.

Excel export rejects cells beyond 32,767 characters and unsupported XML characters with a clear error instead of truncating or crashing. The CSV stays intact. Excel numeric cells retain Excel's precision limits; use explicit text identifiers or CSV when exact text is required. Long PDF headings appear in a full-heading appendix.

## Jobs, evaluations and operations

Jobs & activity provides persisted progress, cancellation, activity and daily usage. Restart marks incomplete jobs interrupted; retry uses the current source version. Limits are two active jobs per workspace and two worker threads process-wide. Queued workflows freeze definitions and main/reference dataset versions. Source changes reject the run. Cancellation is cooperative; an already committed result stays successful. Polling pauses when the view/tab is inactive and exposes recovered polling failures.

Audit retention is 10,000 events with 16 KiB detail per event; older events expire on append. Export/back up audit data for longer retention. `EDA_DAILY_CHAT_LIMIT` defaults to 100 analyst requests per workspace per UTC day, and `EDA_DAILY_TOKEN_LIMIT` to 1,000,000 observed tokens. Reservations happen before execution; failures count toward request limits. Token counters cover successful provider responses, are not billing statements, and a request can finish beyond the token threshold before later requests are blocked. Responses after UTC midnight are attributed to the reservation day.

The local benchmark runs twenty-four synthetic checks with actual/expected values, fixture/implementation hashes and runtime versions. The separate live OpenAI benchmark requires a configured key and explicit approval for paid calls. Its three fixed questions check tool-artifact values, not general narrative/model accuracy.

Two synthetic analytical walkthroughs and reference SQL are in [case studies](docs/case_studies.md). Actual customer feedback, adoption and business impact require a real pilot. No hiring score is implied by synthetic tests.

## Verification and release evidence

```powershell
Set-Location backend
..\.venv\Scripts\python.exe -m pytest -q --basetemp=../.run/pytest
```

```powershell
npm.cmd --prefix frontend run build
Set-Location frontend
npx.cmd playwright test
```

Set `EDA_TEST_POSTGRES_DSN` to a disposable PostgreSQL instance to include its live test (otherwise explicitly skipped). Browser tests use `EDA_TEST_URL`, `EDA_TEST_USERNAME`, `EDA_TEST_PASSWORD`, and optionally `EDA_BROWSER_PATH` for installed Chromium. Account tests require the password setting. Use isolated storage: tests create datasets, queries, reports, recipes and accounts.

GitHub Actions runs API tests with PostgreSQL, builds React and runs browser regressions. Its first hosted run requires pushing this repository to GitHub.

Earlier review evidence: [UI/UX](docs/redteam-ui.md), [analytics/jobs](docs/redteam-analytics.md), [boundaries](docs/redteam-boundaries.md), [cycle-two UI](docs/redteam-cycle2-ui.md), [cycle-two analytics](docs/redteam-cycle2-analytics.md), [cycle-two boundaries](docs/redteam-cycle2-boundaries.md). The final ten-fix/eight-feature release and exact checks are recorded in [release verification](docs/release3-verification.md). High-cardinality business grouping remains synchronous; one-volume/one-replica and memory limits above still apply.


## Analyst and customer-delivery tools

The sidebar now includes **Metric library**, **Decisions & evidence**, and administrator **Deployment controls**. The top-right Accounts and access control remains the entry point for identity management. In local mode, create an administrator account there before protected deployment operations are enabled; existing datasets remain in the administrator workspace.

Metric library saves versioned definitions against an explicit source version. Configure period, aggregation, status filters, segment and timezone, then run a KPI and inspect contributing/comparison/excluded/outside-period records. Download those records or inspect SQL selection reconciliation and complete source-row accounting. The SQL check shares canonical normalization/arithmetic and is not an independent proof of those policies. Source changes require reviewing and saving the definition again. Overview can run the same saved KPI; Business reports can load its settings and freeze a copy into a workflow. Ask the analyst `run metric <name>` to execute the saved definition. Local-language analysis supports bounded explicit aggregations, observed status filters and named monthly dates; unsupported or ambiguous constraints request clarification instead of substituting an answer.

Decisions & evidence offers ordered sales conversion funnels, with chronology/re-entry rules and descriptive Wilson intervals. Metric library provides additive segment variance drivers. Evidence-linked decisions track owners, actions, expected/measured outcomes, status and review approval. Completion requires measured outcomes and approval. Customer acceptance packages retain requirements, field mappings, expected/actual results, onboarding time, stakeholder feedback and incident/support evidence. Demo evidence is explicitly synthetic; real customer labels and impact are user-supplied and need stakeholder validation.

Accounts and access supports current-password rotation, administrator password reset, role changes, disabling accounts and session revocation. The last enabled administrator is protected. Explicit sign-out invalidates other tabs and prevents cleared drafts being recreated. Recovered evidence edits preserve attached metric/report references. Cleaning recipes can be edited and deleted with revision checks; previously applied snapshots remain in history.

Deployment controls shows readiness, capacity and request diagnostics, safe generated-file retention, customer PostgreSQL refresh profiles and protected backup/recovery tools. Set a dedicated server environment secret such as `EDA_CONNECTOR_REPORTING_DSN`; enter that variable NAME in the profile, never the DSN/password. Compose passes the private root `.env` through to the container, while development reads `backend/.env`. Configure a read-only query, logical schema contract, unique keys and optional watermark. A zero refresh interval is manual mode; scheduled intervals start at 60 seconds. Pause or remove obsolete profiles; immutable schema contracts are replaced deliberately. Connector snapshots are bounded to 1,000 incoming and 10,000 cumulative rows; they are not a bulk warehouse ingestion service. Checkpoints use a nondecreasing source watermark and do not capture hard deletes or late corrections below it.

Backups have protected catalogs and file checksums. Automatic backups are opt-in. Verify archives, test a clean staging restore, and download protected copies to a separate failure domain. The UI staging restore never overwrites live data and revokes restored sessions. A local backup on the same disk cannot protect against loss of that disk. Capacity defaults, receipts/idempotency, scheduling, CLI restore and rollback procedures are documented in [platform recovery](docs/platform-recovery.md). Hosted HTTPS, external secret provisioning, off-host backup transport and actual customer adoption are deployment/customer inputs, not claims established by synthetic tests.

The fourth-audit implementation and final verification are documented in [analyst/FDE release verification](docs/release4-verification.md).
