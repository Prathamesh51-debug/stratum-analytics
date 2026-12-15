# UI and UX red-team changes

This review separates interaction defects from missing product capabilities. It does not claim that twenty security vulnerabilities existed. The changes below address twenty interface findings in the existing analytics application. Reversible visual styling was checked in desktop/mobile screenshots; interaction behavior is covered by browser acceptance scenarios.

1. **Buried account controls — hierarchy defect.** Accounts and access was the last accordion on a long page. It is now a persistent, labelled top-right account control that opens its own view, including before any dataset is uploaded. Verification: navigation and authenticated account scenarios.

2. **All tools competed on one page — missing navigation.** Added a persistent desktop sidebar with focused Overview, Data preview, Clean data, Analyst & canvas, SQL, Join datasets, Business reports, and Jobs & activity views. Only the selected working area is visible. Verification: navigation scenario asserts that another view's heading and action are hidden.

3. **Locations could not be linked or revisited — missing capability.** Hash routes support reload, deep links, browser Back/Forward and meaningful document titles without a new routing dependency. Verification: navigation scenario restores the SQL draft with Back and the analyst view after reload.

4. **Desktop navigation had no narrow-screen equivalent — missing capability.** Added a mobile menu, visible header account access, backdrop, compact layout, and no horizontal document overflow at 390 px. Verification: navigation, business-report and original workspace mobile assertions/screenshots.

5. **Keyboard navigation lacked a clear route into the working area — accessibility gap.** Added Skip to content, active-page semantics, an expanded-state menu control, Escape dismissal, menu focus containment, return focus, closed-menu inertness, and reduced-motion support. Verification: mobile navigation Escape/focus assertion; code review of focus/visibility behavior. This is not a complete accessibility certification.

6. **The source context was easy to lose — hierarchy defect.** Dataset selection and upload/delete actions live above every working view. The chosen dataset remains selected while navigating and after refresh. A derived SQL/join dataset opens in Overview. Verification: original lifecycle, SQL/join and navigation scenarios.

7. **Separate views could discard work — regression prevention.** Analyst, SQL, report, and dashboard components retain state while navigating. Dataset/version changes still deliberately reset dependent results. Verification: navigation preserves query text and analyst response across view changes; original lifecycle checks persisted canvas after reload and invalidation after cleaning.

8. **Read-only users saw unsuitable destinations — capability-discovery gap.** Viewer navigation exposes Overview and Data preview; account access stays available. Direct mutation-view hashes resolve to the permitted overview. PostgreSQL source selection is shown only to administrators. API authorization remains authoritative. Verification: authenticated account scenario and existing API isolation tests.

9. **Column-loading failures were swallowed — error-handling bug.** Dataset/reference column errors now appear as actionable alerts in joins and reporting instead of silently leaving empty dropdowns. Verification: SQL red-team UI scenario intercepts metadata failure and asserts the visible error.

10. **SQL results could outlive the query that produced them — misleading-state bug.** Editing SQL, source, or selected tables clears the old result; changing sources/tables clears schema information. Verification: SQL red-team scenario edits a successful query and asserts its old result cells disappear.

11. **SQL actions could overlap — interaction bug.** Query/source controls and saving are disabled while the request is pending, saving sets a busy state, and repeated action handlers are guarded. The checklist enforces the ten-table selection limit. Verification: SQL browser flows and review; backend admission control provides the actual resource limit.

12. **Saved SQL could silently refer to deleted datasets — recovery gap.** Loading checks source availability, drops unavailable selections, and explains that replacement tables must retain the original alias order. This does not automatically guess a replacement schema. Verification: implementation review and saved-query browser lifecycle.

13. **Saved queries accumulated without a UI removal action — missing capability.** Added controlled saved-query selection and delete, preserving source datasets. Verification: SQL red-team scenario creates, loads and deletes its own saved query.

14. **A capped SQL dataset could look complete — analytical-risk defect.** The SQL view explicitly explains the 1,000-row limit. Truncated derived datasets carry a warning in the shared dataset area after materialization and reload, with expandable source provenance. Verification: SQL red-team scenario exercises a 1,005-row query, materialization, and persisted warning.

15. **Blank quality bounds became zero or forced two-sided ranges — input bug.** Minimum/maximum are independently optional; blank bounds are omitted, both blank and inverted ranges are rejected. Verification: report-builder scenario rejects both blank and verifies a minimum-only request contains no maximum.

16. **The save action omitted cohort calculations — missing capability.** Added explicit report contents and persistence of the selected cohort configuration. Verification: report-builder scenario checks saved configuration and a rerun's 50% retention reference.

17. **Quality checks could not enter reusable reports — missing capability.** Rules can be added, inspected, removed, batch-checked and saved with a workflow. Duplicate rules are detected. All source-column types are included in rerun mapping. Verification: report-builder saves a numeric quality rule and verifies the workflow rerun's quality result.

18. **Saved reports had no visible lifecycle — missing capability.** Added report rename and a confirmation-based delete, backed by the new workflow API. Historical runs remain available. Verification: report-builder scenario renames, cancels deletion, confirms deletion and checks the run survives.

19. **Historical runs were only an API capability — missing capability.** Added a per-dataset run history with date, report title and inspectable source/config/result snapshot. Background submission reports its queued state and directs the user to Jobs & activity. Verification: report-builder history and delivery background-job scenarios.

20. **Metric output buried the comparison in generic nested records — presentation gap.** Added a readable result strip for current value, prior value, eligible-record counts and percentage change, with currency/count formatting and an equal-duration comparison caveat. Structured calculation evidence remains inspectable. Invalid currency display labels fall back safely. Verification: delivery reference calculation and report-builder workflow checks, plus screenshot review.

## Acceptance scenarios

- `navigation.spec.ts`: account placement, focused routes, history, shared dataset, retained analysis, mobile menu, Escape/focus, overflow.
- `redteam-ui.spec.ts`: range validation, combined workflow definitions, exact rerun references, saved-run history, rename/delete, SQL truncation/materialization, stale results, unsafe-query error, saved-query deletion, visible metadata errors.
- `accounts.spec.ts`: admin sharing, viewer restrictions, forbidden direct route and API isolation.
- `delivery.spec.ts`: SQL, validated join creation, business metric, background workflow, fixed correctness benchmark and affected-record drilldown.
- `workspace.spec.ts`: upload, refresh, preview/search, analytical charts, layout editing, cleaning/undo, all exports and deletion.

## Remaining product limitations

- This remains one React application with client-side views; it does not introduce independent server-rendered pages.
- Unsaved SQL/report drafts survive view switching, not a full browser reload. Analyst results retain their existing session storage behavior.
- Generic structured evidence views remain for advanced output; this release does not introduce a chart designer, scheduling service, or certified accessibility audit.
- Live OpenAI verification needs a configured key. A stronger interface and passing synthetic tests do not establish customer adoption or a hiring score.
