# Cycle 2 analytics red team

Scope: `backend/services/business.py` and `backend/api/operations.py`, with regressions in `backend/tests/test_cycle2_analytics.py`. All uploads use isolated pytest stores below `.run`; existing uploaded data was not changed. No dependencies added.

## New findings fixed

1. **P1 bug — materializing a join corrupted non-key source fields.** Joining `account` values `1.00` and `1.0` wrote both as `1.0`; decimal-looking external IDs such as `9007199254740993.0` also lost precision. The join used inferred numeric frames to write the derived CSV, although the user requested only a join. Materialization now joins the lexical working CSVs under the existing snapshot locks. Preview response types and numeric reconciliation remain compatible. Regression: `test_materialized_join_preserves_nonkey_lexical_fields`, which checks both sides of the join, decimal text, amount formatting, and reconciliation. This differs from cycle 1's lexical cohort/quality identity fixes: the new failure permanently rewrote non-key fields in a newly materialized dataset.

2. **P2 bug — report jobs accepted workflow-only arguments and ignored them.** Supplying a workflow ID, column mapping, or period bound to a `kind=report` request returned 202, while the generated report ignored that argument. Such requests now return 422 before queueing. Regression: `test_report_jobs_reject_workflow_only_arguments` (four cases). Default empty mapping/null arguments remain accepted. This is operation-specific validation, distinct from cycle 1's unknown-field and empty-bound validation.

3. **P2 bug — quality-only workflows accepted period overrides without applying them.** A synchronous run returned 201 and persisted an all-row quality result despite an explicit period override; background submission similarly returned 202. Because quality rules have no date/period configuration, the service now rejects those overrides with 422 in the shared workflow configuration path. Regression: `test_quality_only_workflow_rejects_ignored_period_override` (synchronous/background cases), including absence of a persisted run. This closes another ignored-argument case, rather than adding period-scoped quality rules.

4. **P2 bug — cohort end-bound conversion dropped valid final-month activity.** With exclusive end `2026-02-01T00:00:00.000000001Z`, February events at midnight were eligible, but converting the end to Python datetime discarded nanoseconds and then subtracted a microsecond. The output omitted the February cohort and retention cell. The end-month calculation now subtracts one unit at the actual pandas timestamp resolution and keeps timezone conversion in pandas. Regression: `test_cohorts_include_activity_before_nanosecond_exclusive_end`, checking both cohort membership and exact observation-end provenance. This is an existing precision bug, separate from cycle 1's partial-month metadata enhancement.

## Verification

All eight new regression cases were observed failing before the production changes: one join corruption, four ignored report arguments, two ignored quality-only overrides, and one dropped cohort month.

Focused green command:

```powershell
$env:PYTHONPATH='backend'
$env:MPLCONFIGDIR='D:\EDA-Agent\.run\mpl-cycle2-analytics'
.\.venv\Scripts\python.exe -m pytest backend/tests/test_cycle2_analytics.py backend/tests/test_business.py backend/tests/test_redteam_analytics.py -q -p no:cacheprovider --basetemp=.run/cycle2-analytics-green-01
```

Result: **43 passed**, including eight new cases. The existing upstream Starlette/httpx deprecation warning remains. The coordinator runs the assembled backend suite.

## Investigated limits and residuals

- The existing ten-year period limit already prevents arbitrarily wide cohort spans; no duplicate finding or new feature is claimed for that protection.
- Exclusion counters currently describe the full supplied dataset, while current/previous metrics use their respective time windows. Invalid timestamps cannot reliably be assigned to a period. Changing this contract or adding separate scoped counters would be an enhancement and was not included.
- Numeric parsing rejects/coerces nonfinite and unparseable values into the existing `invalid_numeric` exclusion path. This pass does not add currency-symbol parsing, decimal accounting, or arbitrary-precision JSON numeric results.
- Deliberately mapping multiple configured roles to one target column can be meaningful, so collisions alone were not treated as a validation bug.
- High-cardinality segment and cohort calculations still repeatedly scan activity. A local measurement over direct metric calculations with unique segments took approximately 0.64 s for 1,000, 1.92 s for 2,000, and 4.15 s for 4,000 segments. That establishes a performance concern, but this bounded change does not claim a completed DoS fix or add a timing-sensitive regression. Grouped aggregation and an explicit output-size policy remain follow-up work.
- Preview values still follow the existing inferred numeric response representation. The derived CSV now retains lexical values, but this does not promise byte-for-byte CSV formatting, quoting, or line-ending preservation.
- Existing single-process locking, cooperative cancellation, and queued source-version rejection limits from cycle 1 still apply.

These changes fix correctness and ignored-input bugs; they do not add analytical features or reclassify cycle 1's enhancements as new findings.
