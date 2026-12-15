# Analytics and background-work red team

Scope: `backend/services/business.py`, `backend/api/business.py`, and `backend/api/operations.py`. No dependencies added. Dataset tests use disposable stores under `.run`; existing uploaded data was not changed.

## Findings implemented

1. **P1 bug — sums silently wrapped or erased net amounts.** Pandas nullable-integer reduction turned `9223372036854775807 + 1` negative; floating reduction returned zero for `1e16 + 1 - 1e16`. Integer accumulation now uses Python integers; floating accumulation uses compensated `math.fsum`. The shared reducer also covers monthly/segment totals and join reconciliation. Regression: `test_financial_sum_never_wraps_or_discards_small_net_amounts` (two cases).

2. **P1 bug — finite means failed because intermediate sums overflowed.** Two `1e308` values have the finite mean `1e308`, but the previous mean returned an overflow error. Values are scaled before summing; mean segment-contribution ratios use a common divisor instead of requiring overflowing full-period sums. Regression: `test_large_finite_mean_does_not_overflow` (unsegmented, separate segments, one combined segment).

3. **P1 bug — inference changed identity in business rules and cohorts.** `1.00` and `1.0` were inferred as the same number: an allowed-values rule rejected both, and cohorts merged two customer IDs. Quality checks now read lexical working-file values. Metrics/cohorts restore lexical entity, segment, status, and currency fields before calculation. Numeric calculation fields still undergo explicit numeric conversion. Regressions: `test_quality_allowed_values_preserve_uploaded_lexical_identity`, `test_cohort_entity_ids_preserve_uploaded_lexical_identity`.

4. **P2 missing capability — partial calendar months looked like complete retention observations.** A January 15–February 15 selection returned ordinary January/February percentages without indicating incomplete observation. Every retention cell now supplies `partial_period`, `observation_start_utc`, and `observation_end_utc`; existing denominators and retention fields remain compatible. Calendar month boundaries use the earliest UTC occurrence when local midnight repeats, or shift forward to the first valid local instant when midnight is skipped. Both ambiguity choices are compared so this policy also handles negative DST offsets. User-supplied ambiguous/nonexistent period bounds remain rejected by the existing validation. Regressions: `test_partial_month_retention_is_explicitly_marked`, `test_cohort_month_boundaries_use_first_valid_instant_during_dst` (four Havana/Amman cases, including exact adjoining observation boundaries). The latter fixes a P2 introduced in the initial partial-period implementation and caught by independent review.

5. **P2 missing capability — saved workflows had no rename/delete lifecycle.** Added `PATCH /api/business/workflows/{id}` with `{ "name": "..." }` and `DELETE /api/business/workflows/{id}` (204). Rename trims and rejects blank names. Delete removes the reusable definition while preserving immutable historical runs. Unknown/invalid workflow IDs return 404. Regression: `test_workflow_rename_delete_preserves_historical_run`.

6. **P2 bug — rerun overrides could be silently ignored.** A misspelled mapping key such as `ammount` returned success using the old mapping, and an empty period override reused the saved period. Unknown mapping keys now return 422, and empty bounds fail request validation in both synchronous reruns and background submission. Job submissions also forbid unknown fields, so misspelled `period_strat` or `column_mappng` cannot silently queue the unchanged configuration. Regressions: `test_workflow_rejects_unused_mapping_and_empty_period_override` (two cases), `test_job_rejects_empty_period_override_as_validation_error`, `test_job_rejects_unknown_override_fields_instead_of_silently_ignoring_them` (two cases).

7. **P1 bug — queued foreign-key checks were not pinned to reference versions.** Submission recorded only the main dataset; changing the reference while queued silently changed the quality result. Submission now captures versions for every workflow source. Execution acquires all source locks in canonical order, checks all versions, then calculates/persists under those same locks. A changed reference rejects the run with 409. Regression: `test_queued_workflow_rejects_changed_reference_dataset`.

8. **P1 bug — source version validation had a check/use race.** Background reports checked the submitted version, released the source lock, then reacquired it to calculate. A concurrent cleaning mutation in that gap produced a result from a different version. Version validation, loading, and report calculation now share one uninterrupted lock scope. Workflow version checks similarly occur inside the calculation snapshot scope. The deterministic report regression interleaves a real cleaning operation at the old gap and verifies the original version is used: `test_queued_report_cannot_change_source_between_check_and_calculation`.

9. **P1 bug — queued workflows reloaded a changing definition.** The worker fetched its definition at execution time, so a definition edit after submission changed the queued calculation. Submission now captures the complete workflow definition and stores it with job metadata; the worker executes that captured definition. Source version checks still apply. Regression: `test_queued_workflow_uses_submitted_definition`.

10. **P2 bug — cancellation during workflow calculation still persisted a run.** Cancellation was checked before invoking the workflow only. Execution now checks cancellation after calculation and after acquiring the persistence lock, immediately before committing the run. A cancellation after the commit still correctly leaves the job successful. Regression: `test_cancelled_workflow_does_not_persist_a_run`; existing job tests cover cancellation after commit.

11. **P1 bug — persistence locking could deadlock and did not cover multiple service instances.** Saving held dataset locks before acquiring persistence; filtered listing held persistence before waiting for a dataset lock. The regression deterministically reproduced this inversion. Listing now validates the dataset before acquiring persistence. API and worker service objects share a process-wide reentrant persistence lock, which also serializes rename/delete/write operations using the same temporary file convention. Regression: `test_saved_listing_does_not_deadlock_a_concurrent_snapshot_save`.

## Verification

Each regression was run red before its corresponding implementation, including the thread-interleaving cases. Final focused command:

```powershell
$env:PYTHONPATH='backend'
$env:MPLCONFIGDIR='D:\EDA-Agent\.run\mpl-redteam-analytics'
.\.venv\Scripts\python.exe -m pytest backend/tests/test_redteam_analytics.py backend/tests/test_business.py backend/tests/test_accounts_jobs.py -q --basetemp=.run/analytics-review-green-final
```

Result: **44 passed** (23 adversarial cases and 21 existing business/jobs/account cases). One existing upstream Starlette/httpx deprecation warning remains. The coordinating agent runs the assembled full backend suite after the other work is complete.

## Practical limits

- Calculation results remain JSON floating-point numbers; this does not introduce decimal-currency arithmetic or exact arbitrary-size integer outputs. Numeric values outside the supported float result range return 422. Compensated summation can still reject exceptional intermediate floating overflow.
- Cohort partial flags describe truncation by the requested period. They do not certify that the uploaded dataset contains complete activity for any calendar month.
- Dataset and persistence locks coordinate threads within one server process. Multiple independent worker processes require a shared locking/storage design, which is outside this change.
- Queued jobs capture a definition and reject changed source versions; they do not reconstruct old dataset snapshots or resume unfinished jobs after a restart. Existing job recovery marks unfinished jobs interrupted.
- Cancelling a workflow is cooperative: it can finish calculation before noticing cancellation. The pre-commit check prevents persistence when cancellation is observed before commit; a completed commit remains successful.
