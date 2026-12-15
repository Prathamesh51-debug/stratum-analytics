# Fourth adversarial audit: analytical trust and customer delivery

Date: December 2, 2026 (Asia/Calcutta). Scope: review and reproduce additional issues in the existing application for Data Analyst and Forward Deployment Engineer use. This pass does not modify production application code or claim that the findings below are fixed.

## Method and evidence

Seventeen service/API probes were executed in isolated temporary DatasetStores, including three ordinary-language analyst questions. Two browser scenarios were run against an authenticated disposable app on port 8082. No real user datasets or paid OpenAI calls were used. Evidence: [.run probe script](../.run/audit4/probe.py), [probe results](../.run/audit4/probes.json), [browser reproduction](../.run/audit4/browser.mjs), [browser results](../.run/audit4/browser.json). The browser script runs from the repository root via standard input so its module imports resolve correctly. Both scenarios use disposable test credentials only.

Priority labels below express impact in this application, not a formal CVSS score. Extreme-scale numerical cases are distinguished from ordinary customer workflows. Related symptoms are grouped rather than counted as independent root causes.

## Twelve functional defect groups

### 1. High: local analyst silently changes the question

Source: [core/agent.py](../backend/core/agent.py#L253), especially lines 265 and 273.

Fixture: category A has Paid Amount 10 and Cancelled Amount 30; category B has Paid Amount 5. The dataset includes OrderDate in January and ShipDate in February, March and April.

- Ask `Show average Amount by Category`: category A returns 40 (sum), expected 20 (mean).
- Ask `Show Amount by Category for Paid orders only`: category A returns 40, expected 10.
- Ask `Show monthly Amount trend using ShipDate`: chart uses OrderDate and returns January 45, instead of February 10, March 30 and April 5.

The local router does not derive aggregation/filter intent and always chooses the first date column. It returns plausible findings instead of rejecting unsupported intent. This is the most important ordinary Data Analyst failure. Fix with explicit parsed intent, visible assumptions, deterministic filters/aggregations, and clarification/rejection when the requested operation is unsupported. Test paraphrases and negative constraints, not just two happy-path prompts.

### 2. High: automatic import collapses distinct large identifiers without warning

Source: [services/preparation.py](../backend/services/preparation.py#L102).

Input identifier strings `18446744073709551616` and `18446744073709551617` both become `1.8446744073709552e+19`. Inferred type is number, invalid count is zero, and warnings are empty. The working CSV is generated from these coerced values. Raw original bytes remain available, but working identity is lost. Default unsafe numeric identifiers to text or detect round-trip/collision loss and require an informed decision. Choosing Text manually avoids the issue, but the automatic path should not silently corrupt identity.

### 3. Medium: derived datasets lose explicit schema intent

Sources: [business.py join materialization](../backend/services/business.py#L499), [sql_workspace.py materialization](../backend/services/sql_workspace.py#L276).

Join a source with explicit text Amount values `10` and `20`: the derived dataset changes Amount from string to Int64. Execute SQL returning text literal `42.00`: query results contain the string, but the materialized dataset preview returns numeric 42.0. Raw CSV text can remain intact while downstream type meaning and formatting change. Preserve source/result type information across materialization, including renamed columns and computed SQL types; do not re-infer every derived field.

### 4. Medium: date-only imports lose local-calendar meaning

Source: [services/preparation.py](../backend/services/preparation.py#L133), [business.py metric_dates](../backend/services/business.py#L194).

Import `2026-01-01` as Date with Source timezone America/Los_Angeles. Reporting January in America/Los_Angeles yields zero records and zero value for an Amount 10 row. The import strips timezone into a date string; calculation then interprets it as midnight UTC, which falls on December 31 locally. This follows the existing downstream naive-UTC rule but breaks the expectation created by the source-timezone import setting. Preserve date-only logical types and local-calendar semantics, or require an explicit UTC interpretation and show the exclusion before confirmation. Date-and-time normalization is a separate working path.

### 5. Medium: numeric conversion permits invisible infinity

Source: [services/datasets.py](../backend/services/datasets.py#L288).

Convert column values `Infinity` and `3` to Number: clean returns 200 and writes `inf` and `3.0`. Dataset preview serializes the first value as null, while quality reports zero missing cells and a score of 100. Enforce a common finite-value policy across conversion, serialization, quality and arithmetic; record rejected conversions consistently.

### 6. Medium, extreme-scale: dashboard descriptive statistics erase valid values

Source: [services/analysis.py](../backend/services/analysis.py#L41).

Values `[1e-300, 2e-300, 3e-300, 4e-300, 1e308]` produce min and median zero. Expected min is 1e-300 and median 3e-300. Normalizing the whole distribution before describe loses small values. Original order statistics and the repaired numerical helpers are not used here. Fix this shared summary path so dashboard, analyst statistics and PDFs agree with cleaning.

### 7. Medium, extreme-scale: valid correlations disappear

Source: [services/analysis.py](../backend/services/analysis.py#L56).

Identical nonconstant columns `[1e200, 2e200, 3e200]`, and separately `[1e-200, 2e-200, 3e-200]`, produce null Pearson coefficients instead of 1. Use numerically stable centered/scaled correlation, preserve missing-pair rules, and distinguish unavailable/constant data from numerical failure.

### 8. Medium, extreme-scale: business calculations still use a different unsafe reducer

Source: [services/business.py](../backend/services/business.py#L241).

Mean of two `5e-324` values returns zero. Sum of `[1e308,1e308,-1e308,-1e308,1e-300]` raises 422 despite a finite correct total of 1e-300. The newer stable helpers used by cleaning/agent grouping are not shared by the business reducer. Consolidate numerical policy instead of maintaining parallel implementations. The separate probe with a truly unrepresentable percentage correctly rejects the result and is not counted as a defect.

### 9. Medium: Excel validation errors are hidden by the interface

Source: [App.tsx](../frontend/src/App.tsx#L284).

An unsupported XML-control cell correctly produces HTTP 422 at the API. Clicking Excel uses a raw download link, however: Chromium emits a cancelled download and the page has no alert explaining the problem. Reuse the blob/error handling used by other exports so the user sees the backend message and can choose CSV. This is an interface failure, not a recurrence of the fixed Excel backend crash.

### 10. Medium: cross-tab sign-out can recreate cleared private drafts

Sources: [Accounts.tsx](../frontend/src/components/Accounts.tsx#L69), [App.tsx](../frontend/src/App.tsx#L38), [drafts.ts](../frontend/src/services/drafts.ts).

Open SQL in tab B, then sign out in tab A. The own-account draft is initially cleared and the server session is correctly revoked. Tab B still shows the authenticated editor; typing recreates the cleared account draft. Broadcast sign-out/session changes to other tabs, invalidate local editors and block writes from a revoked session generation. This is stale-client privacy/draft behavior; it does not demonstrate access to authenticated APIs after revocation.

### 11. Medium: audit-log failure reports failure after a mutation committed

Source: [core/access.py](../backend/core/access.py#L121).

Fault-inject an OSError in audit append and upload a CSV. The API returns 500 while one dataset was successfully persisted. A natural retry can create duplicates. Define an explicit audit durability policy, use transactional/outbox-style event publication where appropriate, expose committed operation receipts, and support idempotency keys for creation requests. Do not simply claim an operation did not happen because logging failed.

### 12. Low: invalid recipes can be saved but never applied

Source: [services/preparation.py](../backend/services/preparation.py#L47), [save_recipe](../backend/services/preparation.py#L177).

The API accepts a median step without a column (201), then its preview always fails (422). Cross-field Cleaning validation is deferred until execution; no edit/delete recipe route exists to repair the persisted entry. Validate step requirements at creation and add recipe lifecycle management. The normal UI history path produces valid steps; this defect matters for integrations and externally authored recipes.

## Two test-assurance weaknesses

1. [evaluation.py implementation fingerprint](../backend/api/evaluation.py#L153) omits services/numeric.py even though evaluated agent/business behavior depends on numerical code. The same reported implementation hash can describe materially different numeric implementations. Hash the effective code/config manifest and required runtime versions.
2. [evaluation.py comparator](../backend/api/evaluation.py#L42) treats zero as equivalent to 1e-10 due to fixed absolute tolerance 1e-9. The current fixture expectations are ordinary scale, so this probe is a coverage/comparator weakness rather than proof that an existing benchmark row falsely passed. Use metric-specific tolerances, exact integer/identity checks and magnitude-aware properties. Add question-intent, round-trip, timezone, exception and fault-injection fixtures.

Invalid IANA timezone and malformed quality-value inputs were correctly rejected with 422. These passing negative controls are not findings. No P0, cross-tenant data access exploit or live-provider issue was established by this pass.

## Missing capabilities to prioritize for the two roles

| Priority | Capability | Role relevance and acceptance evidence |
| --- | --- | --- |
| First | Shared metric semantics across analytical surfaces | Data Analyst and FDE: identical versioned definitions produce reconciled values across dashboard, chat, saved report and reference SQL; show filters, units, timezone and exclusions. Existing saved reports are a starting point, not this cross-surface guarantee. |
| First | Drill-through and complete reconciliation | Data Analyst: click a KPI/segment to inspect contributing records and exclusions under the same period/filter snapshot. A quality-exception CSV already exists; this extends evidence to metric results. |
| First | Identity lifecycle and customer access boundaries | FDE: password reset/rotation, role changes, disable accounts and revoke sessions, cross-tab invalidation and tested offboarding. SSO can follow actual customer requirements. |
| First | Operational diagnosis and capacity controls | FDE: request IDs, structured error logs, latency/error/queue metrics, disk/dependency readiness, alerts, storage/undo/report retention and bounded heavy-work admission. Existing health and audit endpoints do not provide all of these. |
| Next | Connector profiles, data contracts and controlled refresh | FDE and Data Analyst: isolated customer connection configuration, secret references, schema-drift checks, scheduled refresh, incremental checkpoints and deterministic reruns. Current CSV and single administrator PostgreSQL source remain useful. |
| Next | Tested recovery and release rollback | FDE: automated protected backups, restore into a clean environment, checksum reconciliation, migration/rollback rehearsal and documented recovery objectives. The previous container-restart check is not a disaster-recovery restore test. |
| After correctness | Business diagnostics and decision evidence | Data Analyst: one chosen domain with funnel/conversion analysis, variance decomposition and appropriate uncertainty; link recommendations to calculations and record action owners/outcomes. Avoid adding a predictive model just to inflate scope. |
| Before claiming customer readiness | A real deployment/pilot evidence package | FDE and Data Analyst: customer requirements, mapping decisions, acceptance tests, onboarding time, an incident/support walkthrough, stakeholder feedback and measured decision impact. Synthetic tests cannot substitute for adoption evidence. |

## Recommended order

Fix intent handling and precision/type/date preservation first. Consolidate statistics/business arithmetic and nonfinite handling next. Then fix cross-tab state, export feedback, mutation receipts/audit failure and recipe validation. Strengthen adversarial evaluation before expanding features. Deliver one narrow business/customer workflow end to end, then add the operational and connector capabilities needed by that pilot. A 9+ role rating is not justified solely by adding these feature names.
