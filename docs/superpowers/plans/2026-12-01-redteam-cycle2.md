# Red-team cycle 2 implementation plan

User authorization: repeat the previous UI/UX and backend/FDE audit-and-fix cycle on the delivered application. Prioritize newly reproduced bugs; do not re-count old fixes or invent findings to meet a numerical target.

Architecture remains React/FastAPI with one process and the existing storage model. Root owns all frontend, main.py and evaluation integration; independent agents own analytics/jobs and dataset/auth/SQL/usage boundaries. A read-only UI reviewer supplies independent findings. No real customer datasets are mutated by verification.

- [x] Reproduce new interface issues: missing SQL source alias reordering, SQL draft loss, stale report results, implicit workflow period replacement, busy dialog dismissal, authentication expiry, inaccessible narrow-screen focus, and polling/error recovery.
- [x] Implement bounded fixes with focused interface regressions. Preserve selected data and original uploads.
- [x] Reproduce and fix new numerical, request-validation, dataset, credential, SQL, job and usage-day boundary issues in isolated stores.
- [x] Integrate reservation-day attribution in real analyst/evaluation callers and add integration evidence.
- [x] Review the assembled changes, run full API tests including disposable PostgreSQL, build React/container, and run authenticated browser acceptance on isolated storage.
- [x] Record new findings and residual limitations, clean disposable resources, restart the local application and verify endpoints.

This cycle does not promise a hiring score, cloud hosting, a live OpenAI benchmark without a key, or unlimited resource isolation.

## Final evidence, 2026-12-01

- Findings: sixteen interface/UX/reliability entries in `docs/redteam-cycle2-ui.md`, four analytics entries in `docs/redteam-cycle2-analytics.md`, and six boundary entries in `docs/redteam-cycle2-boundaries.md`. These include explicitly labelled enhancements and are not a claim of twenty-six security vulnerabilities.
- Complete API suite: **138 passed**, with live disposable PostgreSQL and one existing Starlette/httpx deprecation warning. The earlier run while Docker was starting was **137 passed, 1 skipped**; it was superseded by the full live-database run.
- Complete authenticated production browser suite: **15 passed**. Tests cover both new regressions and prior upload/cleaning/export/report/account workflows.
- TypeScript/Vite build and Docker image `eda-agent:cycle2` succeeded. The image uses the current source, without dependency changes.
- Independent review confirmed the initial alias, stale-result, dialog, expired-session and duplicate-job findings, then checked SQL async source identity and saved-report input invalidation. Its final login-message regression was corrected and is covered by the authenticated expiry test.
- Root integration tests proved the reservation day passes through both actual chat and live-evaluation call sites using provider doubles, without paid API requests.
- Local application endpoints were verified after restarting the final API. Disposable app/database containers, volumes and the separate test API are cleaned while the final image and user-facing local services are retained.

## Residuals

High-cardinality segment/cohort calculations remain synchronous and can be slow. SQL preparation/result limits are bounded admission checks, not hard process RSS/CPU isolation. PostgreSQL permissions and externally effectful database functions remain a deployment-role boundary. Account/SQL/job quotas are process-local. Live OpenAI verification, public hosting and customer adoption evidence remain external steps. Dataset deletion deliberately retains independently stored analytical history, as now disclosed in the interface.
