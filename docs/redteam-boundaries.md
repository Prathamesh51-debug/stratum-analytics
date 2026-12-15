# Red-team findings: authentication, SQL, usage, and audit boundaries

Scope: `backend/core/access.py`, `backend/core/accounts.py`, `backend/core/usage.py`, and `backend/services/sql_workspace.py`. Tests use temporary dataset/account/ledger directories and synthetic credentials. No live dataset store or PostgreSQL instance was changed.

Ten focused changes are recorded below. Case-collision guidance is a small usability enhancement and should not be counted as a security fix. Severity describes the demonstrated local behavior, not an assumed internet deployment.

## B1. SQL preparation escaped execution limits

- Type: reliability bug plus resource-budget enhancement. Severity: medium.
- Evidence: uploaded frames were read and inserted into SQLite before the five-second deadline was created. A simulated ten-second frame read still returned HTTP 200 for `SELECT 1`; lowering an input-byte budget had no effect.
- Change: start the upload-query deadline before parsing/loading; check it before/after preparation and use the remaining time when acquiring dataset locks. Apply SQLite progress cancellation during table insertion too. Reject cumulative input above 32 MiB of CSV, 64 MiB of measured frame memory, or 2,000,000 cells. Schema inspection uses the same snapshot limits.
- Tests: `test_sql_preparation_rejects_oversized_inputs_before_reading`, `test_sql_deadline_includes_dataset_preparation`.
- Limit: pandas parsing/type inference is synchronous and cannot be forcibly interrupted mid-call; post-stage deadline checks reject its result. Measured frame limits are not a hard peak-RSS bound.

## B2. SQL requests multiplied resource use without admission control

- Type: reliability enhancement. Severity: medium.
- Evidence: while one request held preparation, a second request executed successfully despite an injected one-slot resource budget.
- Change: admit at most two SQL operations per process, covering uploaded queries/schema and PostgreSQL queries/schema/connection tests. Excess requests receive HTTP 429 with `Retry-After: 1`. A `finally` block returns capacity after success or failure.
- Test: `test_sql_rejects_concurrent_work_and_releases_capacity` uses two real HTTP requests and a synchronization event, then verifies a later query succeeds.
- Limit: this is process-local, not a distributed quota. Multiple server workers multiply capacity.

## B3. Duplicate dataset selection needlessly duplicated snapshots

- Type: input-validation/reliability bug. Severity: low.
- Evidence: selecting the same UUID twice, with differing UUID casing, loaded two table copies and returned HTTP 200.
- Change: canonicalize dataset UUIDs, reject duplicates with HTTP 422 and explain using SQL table aliases for self-joins. Enforce the ten-dataset service limit for callers outside request models as well.
- Test: `test_sql_rejects_duplicate_canonical_dataset_selection`.

## B4. Case-colliding CSV columns produced misleading SQL errors

- Type: usability enhancement. Severity: low.
- Evidence: a valid CSV containing `Value,value` failed with an unrelated generic query-syntax/table-alias HTTP 422. SQLite already rejected these columns; this was not a write-policy bypass or an uncaught exception.
- Change: identify SQLite's case-insensitive column collision before insertion and return an actionable rename instruction. Original CSV/metadata remains unchanged.
- Test: `test_sql_rejects_case_colliding_columns_with_actionable_error`.

## B5. A zero daily budget permitted the first request

- Type: quota-enforcement bug. Severity: medium.
- Evidence: when either daily request or token limit was zero and no daily row existed, `reserve()` inserted the first request instead of rejecting it.
- Change: compare budgets against zero-valued counters even when the day's row is absent. Keep the reservation check/increment in one `BEGIN IMMEDIATE` transaction.
- Tests: both parameterized cases of `test_zero_usage_limit_blocks_first_request`; denied reservations leave request count at zero.

## B6. Malformed usage could reduce or corrupt quota counters

- Type: accounting-integrity bug. Severity: medium.
- Evidence: negative token usage was accepted and reduced persisted usage. SQLite also accepts noninteger affinity values and cannot bind integers above its signed range.
- Change: require actual nonnegative integers (exclude booleans, strings, floats) within signed 64-bit bounds before opening the write transaction. Check cumulative overflow under the same write lock before updating either counter.
- Test: `test_usage_rejects_negative_and_invalid_counts_atomically` checks negative, fractional, boolean, string, and overflowing reports; both previous counters remain unchanged.

## B7. The claimed bounded audit log was unbounded

- Type: resource-retention enhancement correcting the documented contract. Severity: medium.
- Evidence: a three-event test budget still retained five events, and oversized detail values had no payload limit.
- Change: retain the latest 10,000 audit events per audit database. On each append, older events are deleted in the same transaction. Bound recursive traversal, collection sizes, strings, and serialized detail payload to 16 KiB; retain the event with a `truncated` marker when details exceed that bound. Continue removing credential-like keys recursively.
- Test: `test_audit_events_have_retention_and_payload_bounds`, plus existing credential-scrubbing coverage.
- Retention behavior: this intentionally expires old audit events after 10,000 entries. Export/centralize audit data externally if longer history is required. Existing SQLite files may retain previously allocated pages; no vacuum or destructive file migration is performed. Dataset content is unaffected.

## B8. Basic authentication bypassed login failure limits

- Type: authentication-abuse bug. Severity: medium.
- Evidence: after ten failed password logins, a Basic request still authenticated successfully rather than applying the same failure budget. Every attempt otherwise invokes 600,000-round PBKDF2.
- Change: route Basic and cookie-login password checks through one limiter. Retain ten attempts per store/address/username and fifty per store/address over five minutes, prune expired entries, and cap map keys at 4,096. Successful authentication releases its attempt and username budget. Return HTTP 429 with `Retry-After: 300`. Move synchronous credential resolution/SQLite access from the ASGI event loop into the existing worker pool.
- Test: `test_basic_auth_cannot_bypass_failed_login_limit`; existing `test_successful_signins_do_not_exhaust_failure_limit` remains green.
- Limit: limiter state is per process and direct client address. It is not a distributed authentication gateway and does not trust arbitrary forwarded-address headers.

## B9. Origin checks skipped initial setup and cookie-free mutations

- Type: authentication-boundary hardening. Severity: medium in an exposed development server.
- Evidence: an initial setup request explicitly carrying an unrelated Origin created the first administrator because the Origin guard only ran when a session cookie already existed.
- Change: check a supplied Origin on every state-changing request before credential resolution. Preserve same-server Origins, configured development frontend Origins, and nonbrowser requests without Origin.
- Test: `test_cross_origin_setup_does_not_create_admin`, plus existing authenticated mutation Origin regression.
- Limit: the regression demonstrates a missing server-side Origin policy, not a complete browser exploit; JSON and CORS preflights already constrain many cross-site request paths. Production still disables initial setup.

## B10. Concurrent first-account setup could crash the loser

- Type: race/reliability bug. Severity: low.
- Evidence: a competing bootstrap after the initial empty-store check caused the losing request to authenticate a nonexistent user, then index `None` while creating a session, returning HTTP 500.
- Change: consume the result of the transactional bootstrap directly. If another request won, return HTTP 409 and create no session. Avoid a redundant second password derivation on successful setup.
- Test: `test_setup_race_returns_conflict_without_session` injects the competing account creation at the transaction boundary and verifies the winner is preserved.

## Verification

- Thirteen regression cases were observed failing for the missing behaviors before each corresponding production change (eleven initial cases, then the setup-race case and an ASCII-only identifier-folding compatibility correction).
- Final focused run: `.venv/Scripts/python.exe -m pytest backend/tests/test_redteam_boundaries.py backend/tests/test_sql_workspace.py backend/tests/test_accounts_jobs.py backend/tests/test_delivery.py -q --basetemp=.run/pytest-boundaries-final` with `PYTHONPATH=backend` and `MPLCONFIGDIR=D:/EDA-Agent/.run/matplotlib-boundaries`.
- Result: **46 passed**. One existing Starlette/httpx deprecation warning. The coordinating agent runs the final project-wide suite after integration.
- No dependencies or environment settings added. Existing `EDA_DAILY_CHAT_LIMIT` and `EDA_DAILY_TOKEN_LIMIT` now correctly enforce zero. SQL and audit budgets are module constants with explicit defaults above.

## Remaining boundaries

- PostgreSQL read-only transactions stop ordinary database writes, but database-provided functions, security-definer functions, extensions, and external effects remain governed by the configured database role. Use a dedicated minimally privileged role; this application is not an arbitrary PostgreSQL-function sandbox.
- PostgreSQL result rows are fetched before the final serialized 5 MiB response check. Large individual database values can consume memory before rejection; the process concurrency cap reduces multiplication but does not provide a hard PostgreSQL result-memory ceiling.
- CSV parsing cannot be killed safely inside a worker thread. Strict CPU/RSS deadlines require process isolation or a separately managed query worker.
- Daily token budgets check already-recorded tokens before request reservation. An in-flight provider response can exceed remaining budget, and request/usage records spanning UTC midnight are not associated by a reservation identifier. Neither behavior is claimed fixed.
- Expired sessions are rejected and pruned on session creation; there is no new account deletion, password rotation, revoke-all endpoint, or cross-worker rate-limit store in this change.
