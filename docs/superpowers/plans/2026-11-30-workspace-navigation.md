# Workspace navigation implementation plan

**Goal:** Correct the confusing placement of account controls and replace the long collection of appended tools with focused application views.

**Design:** Keep the existing React/FastAPI implementation. Use a persistent desktop sidebar and a compact mobile navigation menu. Place account access in the header at every viewport size. Keep the active dataset selector and upload action above the working area. Provide Overview, Data preview, Clean data, Analyst & canvas, SQL workspace, Join datasets, Business reports, and Jobs & activity views. Preserve component state while switching views and allow browser history through hash routes. A viewer only sees permitted destinations. Account management occupies a dedicated view reached from the top header.

**Design choices:** A single expanded page leaves tool hierarchy unclear. A series of nested accordions still buries navigation. Choose an application shell with restrained indigo navigation, white working surfaces, slate text, visible current location, and compact controls. Reuse existing typography and chart colors so data remains the focus.

**Architecture:** App owns the route and active dataset. DatasetWorkspace retains shared EDA, revision, history and cleaning state, with separate view containers. Dashboard overview and PreviewTable become independent visible areas. Existing SQL/business/account/job components remain authoritative for their operations.

**Tech stack:** React 18, TypeScript, existing CSS and Lucide icons. No new dependency.

## Tasks

- [x] Add a browser acceptance case proving account access is in the top bar, focused navigation works, selected data and analysis persist, deep links restore, and mobile does not overflow. Run it against the current layout to confirm failure.
- [x] Implement the application shell, hash navigation, accessible mobile menu, header account control, and focused dataset views.
- [x] Update existing acceptance flows to navigate between views; preserve upload, cleaning, undo, export, SQL, reports, jobs, and account checks.
- [x] Run TypeScript/Vite build, browser acceptance against isolated storage, and visual inspection at desktop/mobile sizes.
- [x] Rebuild the production image, verify authenticated account flows, update documentation, and leave the local application running.

## Review focus

- Switching views must retain the selected dataset and analyst conversation.
- Reload and browser back/forward must restore the requested permitted view.
- Viewer accounts must not gain mutation destinations through a direct hash link.
- Account controls must remain visible near the top on narrow screens.
- Hidden views must not duplicate accessible headings or disrupt chart layout after opening.

## Expanded user-authorized red-team scope

The user requested 15–20 UI/UX and 15–20 backend/FDE bugs, fixes, or capabilities, implemented before final delivery. Twenty interface findings are documented in `docs/redteam-ui.md`. The two independent backend reviews document twenty substantive changes plus one small SQL error-guidance improvement in `docs/redteam-analytics.md` and `docs/redteam-boundaries.md`. These are labelled bugs or enhancements; the count is not a claim of twenty security vulnerabilities.

## Final verification, 2026-11-30

- Initial navigation acceptance failed because no top account control existed, then passed after implementation.
- Complete assembled API suite: **116 passed** with live disposable PostgreSQL 16; one pre-existing Starlette/httpx deprecation warning.
- Final authenticated production browser suite: **6 passed**, including combined metric/cohort/quality workflows, report history and lifecycle, materialized truncation warnings after refresh, admin/viewer isolation, original dataset lifecycle, navigation, and mobile checks.
- TypeScript/Vite build passed; final image `eda-agent:redteam` built successfully. Desktop and mobile screenshots were inspected.
- Independent review identified two additional P2 issues (DST calendar boundaries and ignored job fields); both were reproduced and fixed with regressions before the final suite.
- Local frontend, API docs, session, saved runs and usage returned HTTP 200 after the backend restart; the new workflow lifecycle route was confirmed in OpenAPI.
- No live OpenAI calls or customer-pilot claims. Public hosting and horizontal scaling remain outside this local release. Backend resource and arithmetic limits are explicitly recorded in the review documents and README.
