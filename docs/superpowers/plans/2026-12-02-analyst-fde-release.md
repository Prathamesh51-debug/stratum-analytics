# Analyst and FDE release implementation plan

> Required execution workflow: subagent-driven-development; independent ownership, regression-first implementation, root UI integration and final review.

Goal: resolve twelve defect groups and two assurance weaknesses, deliver all eight selected capability groups and verify a working local/production build.
Architecture: retain React/FastAPI, canonical business calculations, typed datasets, account-scoped filesystem persistence and bounded process-local workers.
Spec: ../specs/2026-12-02-analyst-fde-release-design.md

## Global constraints

Do not modify real user datasets in tests. Do not make paid OpenAI calls. No public deployment or destructive live restore. Keep admin access boundaries and one worker/replica per persistent volume. Production claims require current test evidence.

## Ownership and tasks

- [x] Integrity worker: numeric.py, analysis.py, datasets.py, preparation.py, api/preparation.py, sql_workspace.py, core/agent.py, api/evaluation.py; fix local intent, import identity, SQL types, nonfinite conversions, statistics/correlation, recipe validation/lifecycle and assurance fingerprints/tolerances. Dedicated regression tests.
- [x] Business worker: services/business.py, api/business.py, new analyst delivery service/router; fix join types, local-date semantics and business reducers; implement canonical metric run/drill-through/reconciliation, sales diagnostics, evidence-linked decisions and acceptance evidence. Dedicated regression tests.
- [x] Platform worker: core/accounts.py, core/access.py, core/jobs.py, api/operations.py, new platform/connector/recovery service/router; identity lifecycle, audit failure semantics, request diagnostics/capacity/retention, environment-secret connector profiles/controlled refresh, checksummed backup and clean restore. Dedicated regression tests.
- [x] Root: main.py integration, all frontend components/navigation/drafts/API handling, cross-tab logout, Excel messages, recipe lifecycle, analyst/customer-delivery UI. Browser regressions and domain acceptance workflows.
- [x] Independent final reviews: correctness, tenancy, credentials, replay/idempotency, restore safety and source provenance. Resolve confirmed issues before completion.
- [x] Full API suite with live PostgreSQL, production build, authenticated browser suite, container startup/restart/restore, mobile/desktop/PDF checks and local app health.
- [x] Documentation, exact verification results, disposable-resource cleanup and final working local app link.

## Review focus

Explicit filters/aggregation/date choices must not be ignored. Identity/date/schema meaning must survive import and derivation. Revoked/disabled accounts must not regain sessions or drafts. Retried refreshes and audit failures must not duplicate committed writes. Backup extraction must prevent traversal/tampering and never replace live user data.

## Decisions and progress

The user authorized all findings and capability groups. Root chooses existing-stack extension and sales-domain defaults; customer mappings remain explicit. Real pilot evidence is represented honestly as pending until supplied. No git repository exists in the current workspace; use disjoint file ownership rather than attempting a worktree.
