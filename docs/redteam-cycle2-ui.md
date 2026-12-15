# Second UI/UX and reliability red-team cycle

This pass reviews the first delivered redesign. New findings are listed here; earlier changes are not re-counted. Independent read-only review supplied additional reproductions. Tests operate on isolated datasets and synthetic credentials. Severity describes a demonstrated failure, not an inferred security breach.

1. **P1: missing saved SQL sources changed table meaning.** Loading removed unavailable IDs from the selection array, shifting surviving aliases. Missing ordinal slots now remain blocked until replacements are explicitly selected and applied. Surviving aliases retain their positions. A two-table regression verifies replacement revenue 30 stays in `dataset_1` while the surviving revenue 20 stays in `dataset_2`.

2. **P2: the shared picker discarded SQL drafts.** The whole SQL component was keyed by active dataset. It now stays mounted. A pristine view follows the active dataset; editing, inspecting, executing or loading SQL establishes explicit source context which the shared picker preserves. The regression checks query text, name and source selection after a switch.

3. **P1: business results survived changed inputs.** Date/value edits, saved-column mappings, period override and quality-rule changes could leave old results downloadable. Those inputs invalidate results. Controls are disabled while a calculation is pending, and generation checks discard late responses after source/input invalidation. Regressions check stale comparison removal and correct rerun values; independent mocked-browser review checked saved-period toggling.

4. **P1: cleaning did not invalidate sibling calculations.** Cleaning revision previously stayed inside DatasetWorkspace. Root now distributes a revision to SQL, joins and business reporting. It clears results, schemas, previews and metadata appropriately and rejects late display updates. The regression cleans a duplicate, verifies old totals disappear, then gets the new total 10 instead of 20.

5. **P2: unrelated form dates silently overrode saved reports.** Reruns now use their saved period unless the user enables Override saved reporting period. Overrides require both bounds and a period-based analysis. The regression saves January revenue 10, fills February in the form, verifies the default rerun remains 10, then explicitly overrides and obtains 50.

6. **P2: native Escape could strand a busy dialog.** Browser cancellation closed the native dialog even when React's guarded close handler refused dismissal. Native cancellation is now prevented before invoking that handler. The regression delays deletion, presses Escape, verifies the dialog remains visible, then verifies recovery after an error.

7. **P2: expired sessions trapped the authenticated interface.** Protected 401 responses now return to sign-in; login/setup/session requests have separate handling. Invalid login credentials preserve their actual message instead of being labelled session expiry. The authenticated browser scenario verifies both states. This is UI recovery; backend authentication remains authoritative.

8. **P2: deleted join sources left a confirmable preview.** Source selections and keys now reconcile against the dataset list; missing sources and cleaning revision clear preview/confirmation. A browser regression previews A+B, deletes B through the shared controls, and checks that confirmation disappears and B must be selected again.

9. **P2: repeated report clicks created duplicate jobs.** Report submission, retries and cancellation share a synchronous pending guard and disabled controls. A delayed-request regression verifies one pending submission and a disabled button. Server job limits remain the admission authority.

10. **P2: recovered polling errors remained visible and hidden views kept polling.** Job polling is active-view/document-aware, aborts obsolete reads and schedules after completion. A recovered read clears its polling error independently of action errors. The mocked-failure scenario verifies recovery. Paid-evaluation approval is reset when leaving the view; no live paid calls were made.

11. **P2: a failed post-clean refresh left stale evidence with no retry.** Refresh now clears stale EDA/history, exposes reading/error states and offers Retry dataset refresh. The regression fails the first refresh after cleaning, retries successfully, and checks the new record count.

12. **P2: the deletion dialog misstated its scope.** It now distinguishes deleted CSVs, snapshots, chart files and PDFs from independently retained workflows, run snapshots, saved SQL, job records and shared copies. This corrects user expectations; it does not introduce cascading deletion or claim retained analytical snapshots have been erased.

13. **Accessibility fix: closing the mobile sidebar lost focus.** Close-button and backdrop dismissal now return focus to the opener, matching Escape behavior. The mobile regression checks that the opener is focused. A complete accessibility certification is still outside this pass.

14. **P1: readable table headings could overwrite distinct data columns.** ResultView used humanized titles as dictionary keys, so `customer_id` and `customer id` collapsed into one value. Original keys now identify cells; display labels are independent and fall back to original names on collisions. The new quality-evidence regression failed before the fix and now checks both columns and the retained value.

15. **PDF error recovery: blob downloads hid structured errors.** Failed PDF responses are decoded as JSON when possible before normal error formatting. The cleaning/recovery scenario injects a detailed PDF failure and checks that the user sees it. This is an error-message improvement, not a change to report-generation calculations.

16. **Metadata recovery: empty column selectors needed a full reload.** Join and business column-loading errors now offer explicit retry controls; hooks also reload after cleaning revisions. The SQL/evidence acceptance flow injects a metadata failure, removes it, retries, and verifies selectable columns return.

## Evidence and checks

The first four new UI scenarios were observed failing against the baseline implementation: draft reset, missing-source alias handling, stale metrics and busy native-dialog dismissal. The column-identity regression was separately observed failing before its fix. Additional interaction checks cover the integration and recovery flows. Two ledger caller regressions were observed failing before the reservation day was threaded through chat and evaluation.

The final coordinated results are recorded in `docs/superpowers/plans/2026-12-01-redteam-cycle2.md`. The backend reviews describe their own red/green cases separately. Passing these fixed fixtures does not establish general model accuracy, customer adoption, an accessibility certification, or a hiring score.

## Remaining limits

- SQL/report drafts remain in memory across view switches, not across a full browser reload. A fresh SQL view resumes the shared active source until explicit SQL interaction.
- Independently retained run snapshots can include affected-record samples. Dataset deletion is not a privacy-erasure/cascade operation; the dialog now says so.
- External-tab edits/deletion are not continuously synchronized into the dataset picker. Server validation prevents operations on missing sources.
- Authentication recovery clears mounted authenticated views. It does not introduce single sign-on, cross-device revocation controls or automatic saving of unsaved forms.
- Hard CPU/RSS isolation and distributed jobs/locks remain outside the one-process deployment model. Live OpenAI verification still requires a key.
