# Neon workspace persistence verification

Verified locally on 2026-12-16 using the Anaconda-based project environment,
isolated PostgreSQL 15, a production frontend build, and synthetic data only.

- Full backend suite with live PostgreSQL: **313 passed**, no skips.
- Browser suite against the production app with cloud persistence enabled:
  **31 passed**.
- React/TypeScript production build: passed.
- Render Blueprint: passed the official JSON Schema; one free web service,
  no paid Render disk or database.
- Source secret-pattern and configured-local-secret scan: passed.

A separate smoke test started four fresh production processes with different
empty cache directories against the same isolated database. It verified login,
CSV upload, saved SQL, completed background PDF, restored data cleaning, dataset
deletion, and deletion remaining effective after another restart.

Dedicated tests cover SQLite WAL-consistent copies, empty-directory restoration,
committed-file deletion, old-deployment fencing, quota failure recovery, corrupt
checkpoint rejection, rollback of a failed database transaction, shared cloud
quota preflight, and withholding successful HTTP responses/session cookies or
terminal job results until persistence commits.

The first full-process smoke test caught missing empty `undo` directories after
restore; directory records now preserve these and the complete smoke test passes.
The first hosted browser run caught an immediate assertion racing Playwright's
request handler; that assertion now waits for the observed submission count.

The new Neon project's SQL endpoint answered a server-side read-only query.
Direct access from the development computer failed DNS resolution, so the full
durability suite above was run on local PostgreSQL rather than claimed as a live
Neon test. A Render deployment, public health check, sign-in, and restart check
are still required before calling the hosted release verified.

See [deployment instructions and limitations](render-deployment.md).
