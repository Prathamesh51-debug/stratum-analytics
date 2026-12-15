# Second-cycle findings: authentication, SQL and usage boundaries

Scope: `backend/core/access.py`, `backend/core/accounts.py`, `backend/core/usage.py` and `backend/services/sql_workspace.py`. New regressions are in `backend/tests/test_cycle2_boundaries.py`. All account, dataset and ledger writes used isolated synthetic temporary directories; no live PostgreSQL connection or real dataset was changed. No dependencies or storage migrations were introduced.

These six findings are new failure paths or explicitly identified improvements. They do not recount the first cycle's ten fixes. The UTC-midnight issue was an acknowledged first-cycle residual and is now addressed. Severity describes demonstrated behavior rather than an assumed deployment.

## C2-B1. Validation errors echoed credentials and crashed on invalid Unicode

- Classification: response-data minimization hardening plus input/reliability bug. Severity: low.
- Red evidence: malformed password and DSN objects were copied verbatim into HTTP 422 `detail[].input`. JSON containing a lone surrogate in setup credentials or a SQL query returned HTTP 500. Pydantic correctly rejected the string, but FastAPI's default validation-error response then failed UTF-8 encoding while echoing that rejected input.
- Change: `install_access()` installs a validation-error handler retaining `type`, `loc` and `msg`, omitting raw `input` and exception context. ASCII JSON escaping makes even invalid Unicode in an error location serializable. Field location and actionable validation messages remain available.
- Regressions: `test_validation_errors_do_not_echo_credentials` (password and DSN); `test_account_setup_rejects_unencodable_credentials_without_partial_account` (username and password); surrogate case of `test_sql_invalid_character_input_returns_client_error`.
- Scope limit: the demonstrated credential exposure was an echo back to the requester, not a cross-user disclosure or evidence that application logs captured credentials. This change does not claim to sanitize arbitrary database literals or every possible custom validation-message string.

## C2-B2. Valid uploaded unsigned integers crashed SQLite preparation

- Classification: input compatibility/reliability bug. Severity: low.
- Red evidence: a one-row CSV containing `18446744073709551615` uploaded successfully, but a SQL query selecting it returned HTTP 500. Pandas inferred unsigned 64-bit integers, while SQLite's adapter raised `OverflowError` for values outside its signed 64-bit range. That exception is not a `sqlite3.Error`.
- Change: translate this insertion overflow to HTTP 422 with a specific integer-range explanation and guidance to convert the column to text. Dataset bytes remain untouched.
- Regression: `test_sql_unsigned_integer_overflow_is_actionable_and_preserves_csv` asserts both the client error and unchanged working CSV.
- Limit: SQLite still cannot represent unsigned integers above its signed range as integers; the change does not silently round or stringify them.

## C2-B3. Basic authentication retained arbitrarily long usernames in limiter keys

- Classification: authentication input consistency and resource hardening. Severity: low.
- Red evidence: a Basic request with a 10,000-character username returned 401 but retained that entire username in the shared failure-budget map and invoked password authentication. JSON login already limited usernames to 64 characters. The prior map-entry count limit did not bound key length.
- Change: apply the existing 3–64 username and 1–1024 password length limits before creating limiter entries. Apply the same limits in `AccountStore.authenticate()` for service callers.
- Regression: `test_basic_oversized_username_does_not_consume_unbounded_limiter_key` uses an initialized account store and verifies rejection without retained attempt keys.
- Limit: failed login budgets remain process-local; this is not a distributed authentication-rate limiter or an HTTP header-size limit.

## C2-B4. Active bearer sessions had no per-account retention bound

- Classification: bounded-retention enhancement. Severity: low.
- Red evidence: with a three-session test budget, creating a fourth active session left all four usable. Successful logins release failure-budget entries, so the failed-login limiter does not bound active session retention. Sessions expired after eight hours, but issuance within that period had no count bound.
- Change: retain at most 20 active sessions per user. Session creation, expired-session pruning, insertion and oldest-session eviction run in one `BEGIN IMMEDIATE` transaction. Other users' active sessions remain valid. Expiry order followed by insertion order gives deterministic oldest-session eviction.
- Regression: `test_sessions_evict_oldest_per_user_but_preserve_other_users` verifies the oldest user's token is revoked, three newer tokens remain usable and another user's token remains usable.
- Compatibility: the twenty-first active login signs out the oldest session for that account. This intentionally bounds session credentials; it does not delete accounts or dataset content, and requires no schema change.

## C2-B5. Token accounting lost or misattributed usage across UTC midnight

- Classification: accounting-integrity bug; previously acknowledged residual. Severity: medium.
- Red evidence: a request reserved at 23:59 UTC and completed at 00:01 UTC had no association with its reservation date. The existing `record()` used completion day, so when no new-day ledger row existed the UPDATE silently affected no row. If a new-day row existed, the previous request's tokens would be charged to it instead.
- Change: `reserve()` now returns its UTC `YYYY-MM-DD` day. `record(usage, day=reservation_day)` records against that reservation day, with canonical date validation. Omitting `day` preserves the prior service interface. The coordinating agent wires the chat and evaluation callers to carry this returned value across provider execution.
- Regression: `test_usage_record_keeps_reservation_day_across_utc_midnight` uses a controlled clock around a real SQLite ledger, asserting the previous day's request and token totals and an empty next-day snapshot.
- Limit: a day string identifies the accounting bucket, not an idempotency token. Double recording, provider failures after reservation, and in-flight responses exceeding remaining token budget are not claimed fixed.

## C2-B6. Deeply nested SQL escaped the parser's advertised error type

- Classification: input/reliability bug. Severity: low.
- Red evidence: `SELECT ` followed by 100 opening parentheses, `1`, then 100 closing parentheses returned HTTP 500 from both execution and saved-query endpoints. The installed native sqlglot parser raised `TypeError: argument of type 'ParserCore' is not iterable`, outside the existing `SqlglotError` catch. This takes only approximately 200 query characters.
- Change: translate native-parser `TypeError` and recursion exhaustion to HTTP 422 with guidance to simplify nested expressions or unsupported syntax.
- Regression: both cases of `test_sql_excessive_nesting_returns_client_error_and_recovers` assert rejection, a subsequent ordinary query succeeds, and no saved-query entry was created.
- Limit: this is exception containment, not a hard parser CPU/RSS sandbox. The existing request length, SQL admission and execution bounds still apply.

## Verification

- Initial regression runs: nine failures and one existing-behavior control passed. The nested-parser regression then produced two additional expected HTTP-status failures before its fix. All eleven new failing cases were observed before the corresponding production changes.
- The NUL-query case already returned HTTP 422 before changes and is retained only as a negative-input control; it is not counted as a new finding.
- Final focused compatibility command: `.venv/Scripts/python.exe -m pytest backend/tests/test_cycle2_boundaries.py backend/tests/test_redteam_boundaries.py backend/tests/test_sql_workspace.py backend/tests/test_accounts_jobs.py backend/tests/test_delivery.py -q -p no:cacheprovider --basetemp=.run/pytest-cycle2-boundaries-final`, with `PYTHONPATH=backend` and `MPLCONFIGDIR=D:/EDA-Agent/.run/matplotlib-cycle2-boundaries`.
- Result: **58 passed** in 17.71 seconds, including 12 second-cycle cases. One pre-existing Starlette/httpx deprecation warning. Cache writes were disabled to avoid unrelated workspace cache-permission warnings seen in the first red run.
- The coordinating agent owns full-suite and UI verification after integration. This report does not claim those broader checks ran here.

## Residual boundaries

The first-cycle PostgreSQL privilege/function boundary, result-fetch memory limit, process-local SQL admission, and noninterruptible pandas parsing limitations remain. Authentication headers rejected early by middleware may still omit the response security headers attached after route processing; no cross-user data exposure was demonstrated from that response-header inconsistency. No additional CSV corruption or deletion defect was established in this focused cycle, so no speculative dataset parser changes were made.
