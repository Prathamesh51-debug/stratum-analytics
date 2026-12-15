# Analyst and FDE release verification

Verified December 2, 2026 (Asia/Calcutta). The user authorized all twelve findings, both testing weaknesses and the eight capability groups in redteam-cycle4.md. This report records implementation and observed checks; it does not claim customer adoption or absence of every possible defect.

## Correctness fixes

| Audited group | Implemented behavior | Main regression coverage |
| --- | --- | --- |
| Local analyst changes requested question | Explicit aggregation/status-filter/date interpretation; visible assumptions; unsupported/ambiguous constraints clarify without calculating; supported compound category-wise prompts retained | test_integrity4_regressions.py, workspace.spec.ts |
| Large identifiers collapse during import | Unsafe/lossy numeric inference defaults to text with warnings; explicit conversions detect precision loss | test_integrity4_regressions.py |
| Derived datasets discard schema | SQL result types/direct date lineage and join logical types/timezone propagate | test_integrity4_regressions.py, test_business4_regressions.py |
| Imported local dates excluded from local month | Logical date/source timezone metadata survives and business dates use explicit local-calendar interpretation | test_integrity4_regressions.py, test_business4_regressions.py |
| Nonfinite conversion appears blank with perfect quality | Numeric conversion normalizes rejected/nonfinite values consistently; preview/quality/missing counts agree | test_integrity4_regressions.py |
| Dashboard summaries erase tiny values | Original order statistics and stable numeric reducers; adaptive UI formatting preserves visible nonzero values | test_integrity4_regressions.py |
| Valid correlations disappear | Stable pairwise scaled/centered calculations, including close huge values | test_integrity4_regressions.py |
| Business reducers diverge | Canonical safe sum/mean used consistently, including cancellation and subnormal cases | test_business4_regressions.py |
| Excel errors disappear from UI | Download button decodes validation errors into an in-app alert; CSV recovery remains visible | trust4.spec.ts |
| Other tabs recreate cleared drafts after logout | Broadcast/storage session invalidation and generation checks stop stale editors/draft writes | trust4.spec.ts |
| Audit failure misreports committed mutation | Successful mutation status preserved, operation ID/warning and durable receipts; supplied idempotency keys safely replay/conflict | test_platform4.py, test_platform4_operations.py |
| Invalid recipes are persisted without a recovery path | Cross-field validation; edit/delete revision checks; source and recipe preview versions; immutable applied snapshots | test_integrity4_regressions.py, trust4.spec.ts |

Both assurance weaknesses are corrected: implementation fingerprints include numeric/analysis/preparation/delivery dependencies and effective nonsecret configuration; exact identities/counts and explicit metric comparisons replace a blanket absolute tolerance. The local benchmark now has 24 checks, including paraphrases, negative filters, chosen dates, timezone and precision round trips. Live provider behavior remains separate.

## Added analyst capabilities

Metric library provides versioned canonical definitions, guarded runs, paged/CSV contributing/comparison/excluded/outside-period records, full source-row accounting, SQL selection reconciliation and additive segment variance. Overview and the saved-metric chat tool use the same definitions; reports can freeze a copy of those settings. SQL reconciliation deliberately shares normalization/arithmetic and does not claim to be an independent oracle.

Decisions & evidence provides ordered sales funnels with explicit entry/chronology/re-entry/censoring rules and descriptive Wilson intervals; decision owners, actions, expected/measured outcomes and review status; and customer acceptance packages with requirements/mappings/results, feedback, incident evidence and onboarding time. Evidence references preserve source versions and review identity. Completion requires measured outcome and approval. Synthetic demonstrations remain distinct from user-entered real evidence. Actual adoption/impact still requires a real pilot.

## Added customer-delivery capabilities

Account lifecycle includes password rotation/reset, role changes, disable/offboard and session revocation, with last-administrator safeguards. Deployment controls includes request IDs, structured JSON logs, readiness and request/queue/storage diagnostics, bounded work admission, dataset/backup/restore growth reservations, operation receipts and confirmed conservative retention.

Administrator PostgreSQL profiles reference dedicated server environment secrets, validate read-only SQL and schema contracts, support stable-key/watermark refresh with deterministic replay and checkpoint protection, and offer controlled schedules/pause/removal. Outputs use the administrator workspace; other accounts need explicit dataset sharing. Source identity changes reject old checkpoints, while password rotation is permitted. Limits: 1,000 incoming rows, 10,000 cumulative rows and 10 MB snapshots. This is not CDC or an unbounded ingestion platform.

Protected checksummed backups support verification/download, opt-in scheduling, safe pruning and separate clean staging restore. Restore refuses the live/nonempty destination and revokes recovered sessions. Archives have traversal/tamper/bomb/size guards and SQLite consistency checks. Local backups share the storage volume; off-host transport must be configured separately. See platform-recovery.md for exact limits, CLI procedures, recovery targets and rollback steps.

## Additional issues caught and resolved before release

Independent review and integration tests caught binary PDF receipt replay losing bytes/headers, backup/restore growth escaping quota checks, concurrent receipt schema initialization, duplicate scheduler startup, suppressed request logs under default logging, staging-name UI mismatch, missing-versus-literal segment identity collision, loss of multiple evidence references during editing, enriched-reference resubmission, and missing textarea accessible names. These were corrected and checked before final verification. Legacy browser tests were updated to target an always-requested protected endpoint, wait for undo completion, and use the new Excel button.

## Final observed verification

| Check | Result |
| --- | --- |
| Full final backend suite with disposable live PostgreSQL | 295 passed, no skips, 61.76 seconds |
| Backend warning status | 31 deprecation warnings for existing httpx/TestClient integration and legacy FastAPI router lifecycle decorators; lifecycle behavior has dedicated duplicate-start/shutdown coverage |
| TypeScript and Vite production build | Passed |
| Full authenticated browser suite against final Docker production image | 31 passed in 50.5 seconds |
| Live refresh | Actual PostgreSQL contract/query/checkpoint and identical-source replay passed in browser acceptance |
| Backup and clean restore | Protected archive, checksums, separate staging restore and unchanged live store passed; traversal/tamper/bomb/capacity/session-revocation checks included in API tests |
| Production image | eda-agent:release4 built and ran as unprivileged analyst user |
| Source parity and diagnostic logs | Production backend digest matched host; real X-Request-ID matched a structured JSON container log |
| Restart persistence | Dataset CSV hashes, metric/decision/pilot revisions, connector checkpoints, backup catalog and account access preserved |
| Responsive and export checks | Desktop/mobile deployment screens inspected; 390 px page overflow checks passed; PDF/chart/CSV/Excel regressions passed |
| Independent review | Confirmed findings corrected and retested; no remaining concrete P1/P2 in reviewed changes |
| User-facing local app | API 8000 and frontend 5173 returned HTTP200; browser loaded without runtime page errors; initial administrator setup guidance works |

Tests used disposable stores, a disposable PostgreSQL container and a disposable production volume. Real uploaded datasets were not used as fixtures. No live paid OpenAI request was made. The public GitHub Actions run remains pending repository publication; its workflow now includes authenticated tests and a disposable refresh source.

## Handoff and limits

Open http://localhost:5173/#overview. The Anaconda-derived local .venv remains in use. In local mode, use Accounts and access to create the administrator account before protected deployment operations; existing uploads stay in that workspace. Add OPENAI_API_KEY to the backend environment and restart for provider-backed responses. Supply EDA_CONNECTOR_* credentials on the server to use your own sources.

Keep one process/replica per persistent volume. Admission and storage limits are bounded defaults, not hard process-memory isolation. Scheduling is best effort while the service runs. Public hosting/HTTPS, external credential provisioning, off-host backup storage/alert delivery and real customer validation remain deployment/customer inputs. No 9+ hiring score or production recovery timing guarantee is asserted.
