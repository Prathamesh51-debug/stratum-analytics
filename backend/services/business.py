"""Explicit, reproducible business calculations over versioned dataset snapshots."""
from contextlib import contextmanager, ExitStack
from copy import deepcopy
from datetime import datetime, timezone
from math import isfinite
from threading import RLock
from typing import Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import numpy as np
import pandas as pd
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from services.analysis import records
from services.datasets import column_names, read_csv, read_json, write_json
from services.numeric import safe_sum, stable_mean

MAX_JOIN_ROWS = 200_000
PERSISTENCE_LOCK = RLock()


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class JoinRequest(StrictModel):
    left_dataset_id: str
    right_dataset_id: str
    left_key: str
    right_key: str
    how: Literal["left", "inner"] = "left"
    left_version: str | None = None
    right_version: str | None = None
    confirmed: bool = False
    allow_many_to_many: bool = False
    name: str = Field("joined-data.csv", min_length=1, max_length=200)


class MetricConfig(StrictModel):
    date_column: str
    value_column: str | None = None
    entity_column: str | None = None
    segment_column: str | None = None
    status_column: str | None = None
    allowed_statuses: list[str] = Field(default_factory=list, max_length=200)
    currency: str = Field("USD", max_length=12)
    currency_column: str | None = None
    timezone: str = Field("UTC", max_length=100)
    aggregation: Literal["sum", "count", "mean"] = "sum"
    comparison_mode: Literal["previous_period", "previous_month", "previous_quarter", "previous_year", "year_over_year"] = "previous_period"
    period_start: str
    period_end: str


class MetricRequest(MetricConfig):
    dataset_id: str


class QualityRule(StrictModel):
    kind: Literal["required", "unique", "range", "allowed", "date", "foreign_key"]
    column: str
    min: float | None = Field(None, allow_inf_nan=False)
    max: float | None = Field(None, allow_inf_nan=False)
    allowed_values: list[str] = Field(default_factory=list, max_length=1000)
    reference_dataset_id: str | None = None
    reference_column: str | None = None

    @model_validator(mode="after")
    def valid_bounds(self):
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("Minimum cannot exceed maximum.")
        if self.kind == "range" and self.min is None and self.max is None:
            raise ValueError("Range rules require a minimum or maximum.")
        if self.kind == "foreign_key" and not (self.reference_dataset_id and self.reference_column):
            raise ValueError("Foreign key rules require a reference dataset and column.")
        return self


class QualityConfig(StrictModel):
    rules: list[QualityRule] = Field(min_length=1, max_length=100)


class QualityRequest(QualityConfig):
    dataset_id: str
    expected_versions: dict[str, str] | None = None


class DefinitionRequest(StrictModel):
    dataset_id: str
    name: str = Field(min_length=1, max_length=150)
    config: MetricConfig


class WorkflowConfig(StrictModel):
    metrics: MetricConfig | None = None
    cohorts: MetricConfig | None = None
    quality: QualityConfig | None = None
    gate_on_quality: bool = False

    @model_validator(mode="after")
    def not_empty(self):
        if self.metrics is None and self.cohorts is None and self.quality is None:
            raise ValueError("Choose at least one analysis for the workflow.")
        if self.gate_on_quality and self.quality is None:
            raise ValueError("Quality gates require at least one quality rule.")
        return self


class WorkflowRequest(StrictModel):
    dataset_id: str
    name: str = Field(min_length=1, max_length=150)
    config: WorkflowConfig
    question: str = Field(default="", max_length=1000)
    findings: list[str] = Field(default_factory=list, max_length=10)
    recommendations: list[str] = Field(default_factory=list, max_length=10)
    limitations: str = Field(default="", max_length=3000)


class WorkflowUpdate(StrictModel):
    name: str | None = Field(None, min_length=1, max_length=150)
    dataset_id: str | None = None
    config: WorkflowConfig | None = None
    question: str | None = Field(None, max_length=1000)
    findings: list[str] | None = Field(None, max_length=10)
    recommendations: list[str] | None = Field(None, max_length=10)
    limitations: str | None = Field(None, max_length=3000)
    expected_revision: int | None = Field(None, ge=1)

    @model_validator(mode="after")
    def valid_patch(self):
        edits = self.model_fields_set - {"expected_revision"}
        if not edits or any(getattr(self, field) is None for field in edits):
            raise ValueError("Supply at least one non-null workflow field to update.")
        return self

    @field_validator("name")
    @classmethod
    def nonblank_name(cls, value):
        if value is None:
            raise ValueError("Workflow name cannot be null.")
        value = value.strip()
        if not value:
            raise ValueError("Workflow name cannot be blank.")
        return value


class RunRequest(StrictModel):
    dataset_id: str | None = None
    column_mapping: dict[str, str] = Field(default_factory=dict)
    period_start: str | None = Field(None, min_length=1)
    period_end: str | None = Field(None, min_length=1)


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def finite(value):
    if pd.isna(value):
        return None
    result = float(value)
    if not isfinite(result):
        raise HTTPException(422, "The calculation exceeds the supported numeric range.")
    return result


def numbers(series):
    return pd.to_numeric(series, errors="coerce").replace([np.inf, -np.inf], np.nan)


def require_columns(frame, names):
    missing = [name for name in names if name is not None and name not in frame]
    if missing:
        raise HTTPException(422, {"message": "Columns are missing from this dataset.", "columns": missing})


def source(dataset_id, frame):
    return {"dataset_id": dataset_id, "version": frame.attrs.get("dataset_version", "original"),
            "rows": len(frame), "columns": frame.columns.tolist()}


def provenance(operation, sources, config):
    return {"operation": operation, "sources": sources, "config": config, "calculated_at": utc_now()}


def metric_dates(series, frame=None, column=None):
    if frame is not None and frame.attrs.get("logical_types", {}).get(column) == "date":
        zone = frame.attrs.get("column_timezones", {}).get(column, frame.attrs.get("source_timezone", "UTC"))
        parsed = pd.to_datetime(series.astype("string"), errors="coerce", format="mixed")
        # A logical date starts at the first valid local instant, including DST transitions.
        return parsed.dt.tz_localize(zone, ambiguous=True, nonexistent="shift_forward").dt.tz_convert("UTC")
    return pd.to_datetime(series.astype("string"), errors="coerce", format="mixed", utc=True)


def period_bounds(config):
    try:
        ZoneInfo(config.timezone)
        bounds = []
        for raw in (config.period_start, config.period_end):
            datetime.fromisoformat(raw.replace("Z", "+00:00"))
            timestamp = pd.Timestamp(raw)
            if pd.isna(timestamp):
                raise ValueError("Missing date")
            if timestamp.tzinfo is None:
                try:
                    timestamp = timestamp.tz_localize(config.timezone, ambiguous="raise", nonexistent="raise")
                except Exception as exc:
                    raise ValueError("Period boundary is ambiguous or nonexistent in this timezone") from exc
            bounds.append(timestamp.tz_convert("UTC"))
        start, end = bounds
        if end <= start:
            raise ValueError("End must be after start")
        if (end - start).total_seconds() > 3660 * 86400:
            raise ValueError("Choose a period shorter than ten years")
        return start, end
    except (ValueError, TypeError, OverflowError, ZoneInfoNotFoundError) as exc:
        raise HTTPException(422, "Use valid ISO period bounds, an IANA timezone, and an end after the start (at most ten years).") from exc


def prepare_metric(frame, config, numeric=True):
    require_columns(frame, [config.date_column, config.value_column, config.entity_column,
                            config.segment_column, config.status_column, config.currency_column])
    if numeric and config.aggregation != "count" and not config.value_column:
        raise HTTPException(422, "Sum and mean require a value column.")
    if config.allowed_statuses and not config.status_column:
        raise HTTPException(422, "Choose a status column before filtering allowed statuses.")
    start, end = period_bounds(config)
    dates = metric_dates(frame[config.date_column], frame, config.date_column)
    status = (frame[config.status_column].astype("string").isin(config.allowed_statuses)
              if config.allowed_statuses else pd.Series(True, index=frame.index))
    allowed_currency = (frame[config.currency_column].astype("string").str.strip().str.upper().eq(config.currency.upper()).fillna(False)
                        if config.currency_column else pd.Series(True, index=frame.index))
    status_excluded = int((~status).sum())
    currency_excluded = int((status & ~allowed_currency).sum())
    status &= allowed_currency
    values = numbers(frame[config.value_column]) if config.value_column else pd.Series(1.0, index=frame.index)
    numeric_valid = values.notna() if numeric and config.aggregation != "count" else pd.Series(True, index=frame.index)
    valid = status & dates.notna() & numeric_valid
    exclusions = {"status": status_excluded, "currency": currency_excluded, "invalid_date": int((status & dates.isna()).sum()),
                  "invalid_numeric": int((status & dates.notna() & ~numeric_valid).sum())}
    return dates, values, valid, exclusions, start, end


def aggregate(values, mask, operation):
    selected = values.loc[mask]
    if operation == "count":
        return int(mask.sum())
    if selected.empty:
        return 0.0 if operation == "sum" else None
    try:
        return finite(stable_mean(selected) if operation == "mean" else safe_sum(selected))
    except (OverflowError, ValueError) as exc:
        raise HTTPException(422, "The calculation exceeds the supported numeric range.") from exc


def metric_result(frame, config, sources):
    dates, values, valid, exclusions, start, end = prepare_metric(frame, config)
    previous_start, previous_end, comparison_label = comparison_bounds(config, start, end)
    current_mask = valid & dates.ge(start) & dates.lt(end)
    previous_mask = valid & dates.ge(previous_start) & dates.lt(previous_end)
    current = aggregate(values, current_mask, config.aggregation)
    previous = aggregate(values, previous_mask, config.aggregation)
    difference = finite(current - previous) if current is not None and previous is not None else None
    percent = finite(difference / abs(previous) * 100) if difference is not None and previous not in (None, 0) else None
    segments = []
    if config.segment_column:
        labels = frame[config.segment_column].astype("string")
        literal_labels = sorted(labels.loc[current_mask].dropna().unique())
        missing_label = "(missing)"
        while missing_label in literal_labels:
            missing_label += " [null]"
        identities = [(False, label) for label in literal_labels]
        if bool((current_mask & labels.isna()).any()):
            identities.append((True, missing_label))
        for is_missing, label in sorted(identities, key=lambda item: item[1]):
            mask = current_mask & (labels.isna() if is_missing else labels.eq(label).fillna(False))
            value = aggregate(values, mask, config.aggregation)
            # Mean is not additive; report each segment's contribution to the full sum instead.
            if config.aggregation == "mean":
                # Both sums share the same divisor, so their ratio stays unchanged without overflowing.
                numerator = value * (int(mask.sum()) / int(current_mask.sum()))
                denominator = current
            else:
                numerator = aggregate(values, mask, "count" if config.aggregation == "count" else "sum")
                denominator = aggregate(values, current_mask, "count" if config.aggregation == "count" else "sum")
            segments.append({"segment": label, "is_missing": is_missing, "value": value, "rows": int(mask.sum()),
                             "contribution_percent": finite(numerator / denominator * 100) if denominator else None})
    monthly = []
    labels = dates.dt.tz_convert(config.timezone).dt.strftime("%Y-%m")
    for month in sorted(labels.loc[current_mask].unique()):
        mask = current_mask & labels.eq(month)
        monthly.append({"month": month, "value": aggregate(values, mask, config.aggregation), "rows": int(mask.sum())})
    period = {"start_utc": start.isoformat(), "end_utc": end.isoformat(),
              "previous_start_utc": previous_start.isoformat(), "previous_end_utc": previous_end.isoformat(),
              "comparison_mode": config.comparison_mode, "comparison_label": comparison_label,
              "timezone": config.timezone, "bounds": "start inclusive, end exclusive",
              "calendar_boundary_policy": "Earliest valid local instant; nonexistent times shift forward",
              "source_timestamps": "Logical dates use their source timezone's local calendar; timestamps use UTC (untyped naive timestamps use UTC)."}
    return {"current": {"value": current, "rows": int(current_mask.sum())},
            "previous": {"value": previous, "rows": int(previous_mask.sum())}, "difference": difference,
            "percent_change": percent, "currency": config.currency, "aggregation": config.aggregation,
            "period": period,
            "exclusions": exclusions, "segments": segments, "monthly": monthly,
            "contribution_basis": "full current-period count" if config.aggregation == "count" else "full current-period sum",
            "provenance": {**provenance("metrics", sources, config.model_dump()), "comparison": period}}


def local_boundary(timestamp, zone):
    return min(timestamp.tz_localize(zone, ambiguous=choice, nonexistent="shift_forward").tz_convert("UTC")
               for choice in (True, False))


def comparison_bounds(config, start, end):
    mode = config.comparison_mode
    if mode == "previous_period":
        return start - (end - start), start, "Previous period (same elapsed duration)"
    local = start.tz_convert(config.timezone).tz_localize(None)
    if mode == "year_over_year":
        # DateOffset preserves local wall time and clamps Feb 29 to Feb 28.
        previous = [local_boundary(bound.tz_convert(config.timezone).tz_localize(None) - pd.DateOffset(years=1), config.timezone)
                    for bound in (start, end)]
        return *previous, "Year over year (same local dates; February 29 clamps to February 28)"
    if mode == "previous_month":
        boundary = pd.Timestamp(year=local.year, month=local.month, day=1)
        previous = boundary - pd.DateOffset(months=1)
        label = "Previous full calendar month"
    elif mode == "previous_quarter":
        boundary = pd.Timestamp(year=local.year, month=((local.month - 1) // 3) * 3 + 1, day=1)
        previous = boundary - pd.DateOffset(months=3)
        label = "Previous full calendar quarter"
    else:
        boundary = pd.Timestamp(year=local.year, month=1, day=1)
        previous = boundary - pd.DateOffset(years=1)
        label = "Previous full calendar year"
    return local_boundary(previous, config.timezone), local_boundary(boundary, config.timezone), label


def structured_diff(left, right):
    """JSON leaf changes, with an explicit direction and safe numeric deltas."""
    missing = object()
    changes = []

    def visit(before, after, path):
        if isinstance(before, dict) and isinstance(after, dict):
            for key in sorted(set(before) | set(after)):
                visit(before.get(key, missing), after.get(key, missing), [*path, str(key)])
        elif isinstance(before, list) and isinstance(after, list):
            for index in range(max(len(before), len(after))):
                visit(before[index] if index < len(before) else missing,
                      after[index] if index < len(after) else missing, [*path, str(index)])
        elif before != after:
            change = {"path": ".".join(path), "left": None if before is missing else before,
                      "right": None if after is missing else after,
                      "left_present": before is not missing, "right_present": after is not missing}
            if all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in (before, after)):
                delta = after - before
                change["delta"] = delta if isfinite(delta) else None
                change["delta_label"] = "Right minus left"
                if change["delta"] is None:
                    change["delta_unavailable_reason"] = "Difference exceeds the supported numeric range"
            changes.append(change)

    visit(left, right, [])
    return changes


def month_boundary(month, zone):
    # A calendar month begins at its earliest valid local instant, even when midnight repeats or is skipped.
    return min(month.start_time.tz_localize(zone, ambiguous=choice, nonexistent="shift_forward").tz_convert("UTC")
               for choice in (True, False))


def cohort_result(frame, config, sources):
    if not config.entity_column:
        raise HTTPException(422, "Cohorts require an entity column.")
    dates, _, valid, exclusions, start, end = prepare_metric(frame, config, numeric=False)
    entities = frame[config.entity_column].astype("string")
    exclusions["missing_entity"] = int((valid & entities.isna()).sum())
    valid &= entities.notna()
    # Derive first-seen membership from all valid source history, then restrict activity to the period.
    months = dates.dt.tz_convert(config.timezone).dt.strftime("%Y-%m")
    historical = valid & dates.lt(end)
    activity = pd.DataFrame({"entity": entities.loc[historical], "month": months.loc[historical]})
    first = activity.groupby("entity")["month"].min()
    current = activity.loc[dates.loc[historical].ge(start).to_numpy()].drop_duplicates()
    current["cohort"] = current["entity"].map(first)
    first_month = start.tz_convert(config.timezone).strftime("%Y-%m")
    last_month = (end - pd.Timedelta(1, unit=end.unit)).tz_convert(config.timezone).strftime("%Y-%m")
    cohorts = []
    for cohort in sorted(first.unique()):
        if cohort < first_month or cohort > last_month:
            continue
        size = int(first.eq(cohort).sum())
        retention = []
        for offset, month in enumerate(pd.period_range(cohort, last_month, freq="M")):
            active = int(current.loc[current["cohort"].eq(cohort) & current["month"].eq(str(month)), "entity"].nunique())
            month_start = month_boundary(month, config.timezone)
            month_end = month_boundary(month + 1, config.timezone)
            retention.append({"month": str(month), "month_index": offset, "active_customers": active,
                              "retention_percent": active / size * 100,
                              "partial_period": start > month_start or end < month_end,
                              "observation_start_utc": max(start, month_start).isoformat(),
                              "observation_end_utc": min(end, month_end).isoformat()})
        cohorts.append({"cohort": cohort, "size": size, "retention": retention})
    return {"cohorts": cohorts, "exclusions": exclusions,
            "definition": "First observed customer month in all status-eligible source history; unique active customers per month.",
            "timezone": config.timezone, "source_timestamps": "UTC; naive source timestamps are interpreted as UTC",
            "period": {"start_utc": start.isoformat(), "end_utc": end.isoformat(), "bounds": "start inclusive, end exclusive"},
            "provenance": provenance("cohorts", sources, config.model_dump())}


class BusinessService:
    def __init__(self, store):
        self.store = store
        # API handlers and background jobs create separate service objects over the same files.
        self.persistence_lock = PERSISTENCE_LOCK

    @contextmanager
    def snapshots(self, identifiers):
        # Stable ordering prevents deadlock across joins and foreign-key checks.
        ids = sorted({self.store.identifier(identifier) for identifier in identifiers})
        with ExitStack() as stack:
            for identifier in ids:
                stack.enter_context(self.store.lock(identifier))
            frames = {identifier: self.store.frame(self.store.path(identifier)) for identifier in ids}
            yield frames

    def join(self, request, materialize=False):
        left_id, right_id = map(self.store.identifier, [request.left_dataset_id, request.right_dataset_id])
        with self.snapshots([left_id, right_id]) as frames:
            left, right = frames[left_id], frames[right_id]
            require_columns(left, [request.left_key])
            require_columns(right, [request.right_key])
            # Raw lexical keys preserve leading zeros and avoid numeric coercion collisions.
            left = left.copy()
            right = right.copy()
            left[request.left_key] = read_csv(self.store.path(left_id) / "working.csv")[request.left_key]
            right[request.right_key] = read_csv(self.store.path(right_id) / "working.csv")[request.right_key]
            sources = [source(left_id, frames[left_id]), source(right_id, frames[right_id])]
            versions = [request.left_version, request.right_version]
            for supplied, actual in zip(versions, sources):
                if supplied is not None and supplied != actual["version"]:
                    raise HTTPException(409, "A source dataset changed; preview the join again.")
            lc, rc = left[request.left_key].dropna().value_counts(), right[request.right_key].dropna().value_counts()
            keys = lc.index.intersection(rc.index)
            matched = sum(int(lc[key]) * int(rc[key]) for key in keys)
            left_unmatched = int((~left[request.left_key].isin(rc.index)).sum())
            right_unmatched = int((~right[request.right_key].isin(lc.index)).sum())
            predicted = matched + (left_unmatched if request.how == "left" else 0)
            left_many, right_many = bool(lc.gt(1).any()), bool(rc.gt(1).any())
            cardinality = ("many" if left_many else "one") + "_to_" + ("many" if right_many else "one")
            exploding = bool(any(int(lc[key]) > 1 and int(rc[key]) > 1 for key in keys))
            if predicted > MAX_JOIN_ROWS:
                raise HTTPException(422, {"message": "Join exceeds the 200,000 row limit.", "predicted_rows": predicted})
            if materialize:
                if not request.confirmed or any(version is None for version in versions):
                    raise HTTPException(409, "Confirm the join with both versions returned by its preview.")
                if exploding and not request.allow_many_to_many:
                    raise HTTPException(409, "Matching duplicate keys multiply rows. Explicitly allow_many_to_many to continue.")
            # Rename before merging to make arbitrary source headers safe and unique.
            right_names = column_names([*left.columns, *[f"right.{name}" for name in right.columns]])[len(left.columns):]
            renamed = dict(zip(right.columns, right_names))
            merged = left.merge(right.loc[right[request.right_key].notna()].rename(columns=renamed),
                                left_on=request.left_key, right_on=renamed[request.right_key], how=request.how, sort=False)
            reconciliation = {}
            for name in left.columns:
                values = numbers(left[name])
                if name != request.left_key and values.notna().any():
                    before = aggregate(values, values.notna(), "sum")
                    merged_values = numbers(merged[name])
                    after = aggregate(merged_values, merged_values.notna(), "sum")
                    reconciliation[name] = {"source_sum": before, "result_sum": after, "difference": finite(after - before)}
            warnings = []
            if exploding:
                warnings.append("Many-to-many matching keys multiply rows and may inflate sums.")
            elif any(int(rc[key]) > 1 for key in keys):
                warnings.append("Repeated right-side keys multiply left-side rows and may inflate sums.")
            payload = {"left_rows": len(left), "right_rows": len(right), "left_duplicate_key_rows": int(left[request.left_key].duplicated(keep=False).where(left[request.left_key].notna(), False).sum()),
                       "right_duplicate_key_rows": int(right[request.right_key].duplicated(keep=False).where(right[request.right_key].notna(), False).sum()),
                       "left_duplicate_keys": int(lc.gt(1).sum()), "right_duplicate_keys": int(rc.gt(1).sum()),
                       "left_null_keys": int(left[request.left_key].isna().sum()), "right_null_keys": int(right[request.right_key].isna().sum()),
                       "left_unmatched_rows": left_unmatched, "right_unmatched_rows": right_unmatched,
                       "cardinality": cardinality, "many_to_many_matches": exploding, "predicted_rows": predicted,
                       "result_rows": len(merged), "row_multiplier": predicted / len(left) if len(left) else None,
                       "left_version": sources[0]["version"], "right_version": sources[1]["version"],
                       "columns": merged.columns.tolist(), "rows": records(merged.head(10)), "warnings": warnings,
                       "reconciliation": reconciliation, "null_key_policy": "Null keys never match.",
                       "provenance": provenance("join", sources, request.model_dump(exclude={"confirmed"}))}
            if materialize:
                if merged.empty:
                    raise HTTPException(422, "This join has no rows to materialize.")
                # Inference is useful for preview/reconciliation, but must never rewrite source fields on disk.
                raw_left = read_csv(self.store.path(left_id) / "working.csv")
                raw_right = read_csv(self.store.path(right_id) / "working.csv")
                materialized = raw_left.merge(raw_right.loc[raw_right[request.right_key].notna()].rename(columns=renamed),
                    left_on=request.left_key, right_on=renamed[request.right_key], how=request.how, sort=False)
                logical, zones = {}, {}
                for original, mapping in ((frames[left_id], {name: name for name in left.columns}), (frames[right_id], renamed)):
                    types = original.attrs.get("logical_types", original.attrs.get("column_types", {}))
                    logical.update({mapping[name]: dtype for name, dtype in types.items() if name in mapping})
                    zones.update({mapping[name]: zone for name, zone in original.attrs.get("column_timezones", {}).items() if name in mapping})
                metadata = self.store.create(request.name, materialized.to_csv(index=False).encode("utf-8"),
                    column_types=logical, import_options={"logical_types": logical, "column_timezones": zones})
                metadata["provenance"] = payload["provenance"]
                write_json(self.store.path(metadata["id"]) / "metadata.json", metadata)
                payload["dataset"] = metadata
            return payload

    def metrics(self, request, cohort=False):
        identifier = self.store.identifier(request.dataset_id)
        with self.snapshots([identifier]) as frames:
            config = MetricConfig(**request.model_dump(exclude={"dataset_id"}))
            frame = self.metric_frame(identifier, frames[identifier], [config])
            return (cohort_result if cohort else metric_result)(frame, config, [source(identifier, frame)])

    def metric_frame(self, identifier, frame, configs):
        # IDs and filter labels are lexical even when all their values look numeric.
        names = {getattr(config, field) for config in configs if config is not None
                 for field in ("entity_column", "segment_column", "status_column", "currency_column")}
        names.discard(None)
        if names:
            raw = read_csv(self.store.path(identifier) / "working.csv")
            frame = frame.copy()
            for name in names:
                if name in raw:
                    frame[name] = raw[name]
        return frame

    def quality(self, request):
        identifiers = [request.dataset_id] + [rule.reference_dataset_id for rule in request.rules if rule.reference_dataset_id]
        identifier = self.store.identifier(request.dataset_id)
        with self.snapshots(identifiers) as frames:
            self.check_versions(frames, request.expected_versions)
            return self.quality_result(frames, identifier, request.rules)

    def quality_failures(self, frames, identifier, rules):
        # Quality identity is lexical: automatic numeric inference must not rewrite IDs or enums.
        lexical = {key: read_csv(self.store.path(key) / "working.csv") for key in frames}
        frame, failures = lexical[identifier], []
        for rule in rules:
            require_columns(frame, [rule.column])
            values = frame[rule.column]
            if rule.kind == "required":
                failed = values.isna() | values.astype("string").str.strip().eq("").fillna(False)
            elif rule.kind == "unique":
                failed = values.notna() & values.duplicated(keep=False)
            elif rule.kind == "range":
                numeric = numbers(values)
                failed = numeric.isna()
                if rule.min is not None:
                    failed |= numeric.lt(rule.min).fillna(False)
                if rule.max is not None:
                    failed |= numeric.gt(rule.max).fillna(False)
            elif rule.kind == "allowed":
                failed = ~values.astype("string").isin(rule.allowed_values)
            elif rule.kind == "date":
                failed = metric_dates(values).isna()
            else:
                reference = lexical[self.store.identifier(rule.reference_dataset_id)]
                require_columns(reference, [rule.reference_column])
                failed = values.notna() & ~values.astype("string").isin(reference[rule.reference_column].dropna().astype("string"))
            failures.append(failed.fillna(False))
        return frame, failures

    def quality_result(self, frames, identifier, rules):
        frame, failures = self.quality_failures(frames, identifier, rules)
        results = []
        for rule, failed in zip(rules, failures):
            results.append({"rule": rule.model_dump(), "failure_count": int(failed.sum()), "passed": not bool(failed.any()),
                            "samples": records(frame.loc[failed].head(10))})
        return {"dataset_id": identifier, "rows": len(frame), "rules": results,
                "passed": all(result["passed"] for result in results),
                "null_policy": "Unique and foreign-key rules skip nulls; use required to reject nulls. Other rules reject nulls.",
                "provenance": provenance("quality", [source(key, value) for key, value in frames.items()],
                                         {"rules": [rule.model_dump() for rule in rules]})}

    def check_versions(self, frames, expected_versions):
        if expected_versions is not None and (set(expected_versions) != set(frames) or any(
                expected_versions.get(key) != source(key, frame)["version"] for key, frame in frames.items())):
            raise HTTPException(409, "A source dataset changed. Re-run quality checks before downloading affected records.")

    def quality_exceptions(self, request):
        identifier = self.store.identifier(request.dataset_id)
        identifiers = [identifier] + [rule.reference_dataset_id for rule in request.rules if rule.reference_dataset_id]
        with self.snapshots(identifiers) as frames:
            self.check_versions(frames, request.expected_versions)
            frame, failures = self.quality_failures(frames, identifier, request.rules)
            affected = pd.Series(False, index=frame.index)
            labels = [[] for _ in range(len(frame))]
            for index, (rule, failed) in enumerate(zip(request.rules, failures), start=1):
                affected |= failed
                for position in np.flatnonzero(failed.to_numpy(dtype=bool)):
                    labels[position].append(f"{index}: {rule.kind} ({rule.column})")
            # Preserve every source column, including one already named Failed rules.
            column = column_names([*frame.columns, "Failed rules"])[-1]
            output = frame.copy()
            output[column] = ["; ".join(label) for label in labels]
            return output.loc[affected].to_csv(index=False).encode("utf-8-sig")

    def run_exceptions(self, run_id):
        run = self.load_saved("runs", run_id, "Run")
        quality = run["config"].get("quality")
        if not quality:
            raise HTTPException(422, "This run has no quality rules.")
        request = QualityRequest(dataset_id=run["dataset_id"], rules=quality["rules"],
                                 expected_versions={item["dataset_id"]: item["version"] for item in run["sources"]})
        try:
            return self.quality_exceptions(request)
        except HTTPException as exc:
            if exc.status_code == 404:
                raise HTTPException(409, "A source dataset from this run is no longer available. Re-run quality checks on an available source.") from exc
            raise

    def compare_runs(self, left_id, right_id):
        left = self.load_saved("runs", left_id, "Run")
        right = self.load_saved("runs", right_id, "Run")

        def sections(run):
            result = run.get("result", {})
            metric_keys = ("metrics", "cohorts")
            return {
                "configuration": {"config": run.get("config", {}), "column_mapping": run.get("column_mapping", {}),
                                  "workflow_id": run.get("workflow_id"), "definition_revision": run.get("definition_revision", 1)},
                "sources": {entry["dataset_id"]: entry for entry in run.get("sources", [])},
                "metrics": {key: {field: value for field, value in result[key].items() if field not in {"provenance", "exclusions"}}
                            for key in metric_keys if key in result},
                "exclusions": {key: result[key].get("exclusions", {}) for key in metric_keys if key in result},
                "quality": {"checks": {key: value for key, value in result.get("quality", {}).items() if key != "provenance"},
                            "gate": run.get("quality_gate", result.get("quality_gate", {}))},
                "notes": {key: run.get(key, [] if key in {"findings", "recommendations"} else "")
                          for key in ("question", "findings", "recommendations", "limitations")},
            }

        before, after = sections(left), sections(right)
        summary_fields = ("id", "workflow_id", "workflow_name", "dataset_id", "definition_revision", "created_at")
        return {"left_id": left["id"], "right_id": right["id"], "delta_label": "Right minus left",
                "left": {key: left.get(key) for key in summary_fields}, "right": {key: right.get(key) for key in summary_fields},
                "diffs": {key: structured_diff(before[key], after[key]) for key in before}}

    def directory(self, kind):
        directory = self.store.root / ".business" / kind
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def list_saved(self, kind, dataset_id=None):
        # Never acquire a dataset lock while holding persistence: save/run uses the reverse order.
        if dataset_id:
            dataset_id = self.store.identifier(dataset_id)
            with self.store.lock(dataset_id):
                self.store.path(dataset_id)
        with self.persistence_lock:
            entries = [read_json(path) for path in self.directory(kind).glob("*.json")]
            return sorted([entry for entry in entries if not dataset_id or entry["dataset_id"] == dataset_id],
                          key=lambda entry: entry["created_at"], reverse=True)

    def save_definition(self, request):
        identifier = self.store.identifier(request.dataset_id)
        with self.snapshots([identifier]) as frames:
            frame = frames[identifier]
            # Calculate once to validate every mapping and period before persisting it.
            metric_result(frame, request.config, [source(identifier, frame)])
            return self.persist("definitions", {**request.model_dump(), "dataset_id": identifier,
                                "version": source(identifier, frame)["version"],
                                "provenance": provenance("definition", [source(identifier, frame)], request.config.model_dump())})

    def workflow_sources(self, identifier, config):
        return [identifier] + ([rule.reference_dataset_id for rule in config.quality.rules if rule.reference_dataset_id]
                              if config.quality else [])

    def execute(self, identifier, config, frames):
        frame = self.metric_frame(identifier, frames[identifier], [config.metrics, config.cohorts])
        sources = [source(identifier, frame)]
        result = {}
        if config.metrics:
            result["metrics"] = metric_result(frame, config.metrics, sources)
        if config.cohorts:
            result["cohorts"] = cohort_result(frame, config.cohorts, sources)
        if config.quality:
            result["quality"] = self.quality_result(frames, identifier, config.quality.rules)
        passed = result.get("quality", {}).get("passed", True)
        result["quality_gate"] = {"enabled": config.gate_on_quality, "passed": passed,
                                  "blocked": config.gate_on_quality and not passed}
        return result

    def save_workflow(self, request):
        identifier = self.store.identifier(request.dataset_id)
        with self.snapshots(self.workflow_sources(identifier, request.config)) as frames:
            self.execute(identifier, request.config, frames)
            sources = [source(key, value) for key, value in frames.items()]
            return self.persist("workflows", {**request.model_dump(), "dataset_id": identifier,
                                "definition_revision": 1,
                                "version": source(identifier, frames[identifier])["version"],
                                "schema": frames[identifier].columns.tolist(),
                                "provenance": provenance("workflow", sources, request.config.model_dump())})

    def persist(self, kind, payload):
        with self.persistence_lock:
            saved = {**payload, "id": str(uuid4()), "created_at": utc_now()}
            if kind == "workflows":
                self.save_workflow_version(saved)
            write_json(self.directory(kind) / f"{saved['id']}.json", saved)
            return saved

    def load_workflow(self, workflow_id):
        workflow = self.load_saved("workflows", workflow_id, "Workflow")
        workflow.setdefault("definition_revision", 1)
        return workflow

    def load_saved(self, kind, identifier, label):
        try:
            identifier = str(UUID(identifier))
        except (ValueError, TypeError, AttributeError) as exc:
            raise HTTPException(404, f"{label} not found.") from exc
        with self.persistence_lock:
            path = self.directory(kind) / f"{identifier}.json"
            if not path.is_file():
                raise HTTPException(404, f"{label} not found.")
            return read_json(path)

    def save_workflow_version(self, workflow):
        folder = self.directory("workflow_versions") / workflow["id"]
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{workflow['definition_revision']}.json"
        if not path.exists():
            write_json(path, workflow)

    def workflow_versions(self, workflow_id):
        with self.persistence_lock:
            workflow = self.load_workflow(workflow_id)
            self.save_workflow_version(workflow)
            entries = [read_json(path) for path in (self.directory("workflow_versions") / workflow["id"]).glob("*.json")]
            # A failed save may leave an unpublished immutable version; never expose it.
            return sorted([entry for entry in entries if entry["definition_revision"] <= workflow["definition_revision"]],
                          key=lambda entry: entry["definition_revision"], reverse=True)

    def update_workflow(self, workflow_id, request):
        original = self.load_workflow(workflow_id)
        revision = original["definition_revision"]
        edits = request.model_dump(exclude_unset=True, exclude={"expected_revision"})
        if request.expected_revision is not None and request.expected_revision != revision:
            raise HTTPException(409, "This workflow changed. Reload it before saving.")
        if request.expected_revision is None and set(edits) != {"name"}:
            raise HTTPException(409, "Supply the expected workflow revision before saving edits.")
        if set(edits) == {"name"}:
            # Renaming remains available for archived workflows whose datasets were removed.
            with self.persistence_lock:
                if self.load_workflow(workflow_id)["definition_revision"] != revision:
                    raise HTTPException(409, "This workflow changed. Reload it before saving.")
                updated = {**original, "name": request.name, "updated_at": utc_now(), "definition_revision": revision + 1}
                self.save_workflow_version(original)
                write_json(self.directory("workflows") / f"{original['id']}.json", updated)
                self.save_workflow_version(updated)
                return updated
        candidate = WorkflowRequest(**{**{key: value for key, value in original.items() if key in WorkflowRequest.model_fields}, **edits})
        identifier = self.store.identifier(candidate.dataset_id)
        # Dataset locks precede persistence locks, as in save and run.
        with self.snapshots(self.workflow_sources(identifier, candidate.config)) as frames:
            self.execute(identifier, candidate.config, frames)
            sources = [source(key, value) for key, value in frames.items()]
            updated = {**original, **candidate.model_dump(), "dataset_id": identifier, "definition_revision": revision + 1,
                       "updated_at": utc_now(), "version": source(identifier, frames[identifier])["version"],
                       "schema": frames[identifier].columns.tolist(),
                       "provenance": provenance("workflow", sources, candidate.config.model_dump())}
            with self.persistence_lock:
                if self.load_workflow(workflow_id)["definition_revision"] != revision:
                    raise HTTPException(409, "This workflow changed. Reload it before saving.")
                self.save_workflow_version(original)
                # Publish current definition before history; retry will fill a missing history entry.
                write_json(self.directory("workflows") / f"{original['id']}.json", updated)
                self.save_workflow_version(updated)
                return updated

    def delete_workflow(self, workflow_id):
        with self.persistence_lock:
            workflow = self.load_workflow(workflow_id)
            (self.directory("workflows") / f"{workflow['id']}.json").unlink()

    def workflow_config(self, workflow, request):
        raw = deepcopy(workflow["config"])
        if (request.period_start is not None or request.period_end is not None) and not (raw.get("metrics") or raw.get("cohorts")):
            raise HTTPException(422, "Period overrides require metrics or cohorts in the workflow.")
        referenced = {raw[key].get(field) for key in ("metrics", "cohorts") if raw.get(key)
                      for field in ("date_column", "value_column", "entity_column", "segment_column", "status_column", "currency_column")}
        if raw.get("quality"):
            referenced.update(rule["column"] for rule in raw["quality"]["rules"])
        unknown = sorted(set(request.column_mapping) - (referenced - {None}))
        if unknown:
            raise HTTPException(422, {"message": "Column mapping contains fields unused by this workflow.", "columns": unknown})
        mapping = request.column_mapping
        # Column mappings affect source fields, never referenced dataset mappings.
        for key in ("metrics", "cohorts"):
            if raw.get(key):
                if request.period_start is not None:
                    raw[key]["period_start"] = request.period_start
                if request.period_end is not None:
                    raw[key]["period_end"] = request.period_end
                for field in ("date_column", "value_column", "entity_column", "segment_column", "status_column", "currency_column"):
                    name = raw[key].get(field)
                    if name in mapping:
                        raw[key][field] = mapping[name]
        if raw.get("quality"):
            for rule in raw["quality"]["rules"]:
                rule["column"] = mapping.get(rule["column"], rule["column"])
        return WorkflowConfig(**raw)

    def run_workflow(self, workflow_id, request, *, expected_versions=None, workflow=None, cancel_event=None):
        workflow = workflow if workflow is not None else self.load_workflow(workflow_id)
        workflow_id = workflow["id"]
        identifier = self.store.identifier(request.dataset_id or workflow["dataset_id"])
        config = self.workflow_config(workflow, request)
        with self.snapshots(self.workflow_sources(identifier, config)) as frames:
            if expected_versions is not None:
                for key, frame in frames.items():
                    if expected_versions.get(key) != source(key, frame)["version"]:
                        raise HTTPException(409, "A source dataset changed while the job was queued. Submit it again.")
            result = self.execute(identifier, config, frames)
            sources = [source(key, value) for key, value in frames.items()]
            with self.persistence_lock:
                if cancel_event is not None:
                    from core.jobs import check_cancelled
                    check_cancelled(cancel_event)
                return self.persist("runs", {"dataset_id": identifier, "workflow_id": workflow_id,
                                    "definition_revision": workflow.get("definition_revision", 1), "quality_gate": result["quality_gate"],
                                    "workflow_name": workflow["name"], "config": config.model_dump(), "result": result,
                                    "sources": sources, "column_mapping": request.column_mapping,
                                    "provenance": provenance("workflow_run", sources, config.model_dump()),
                                    "question": workflow.get("question", ""), "findings": workflow.get("findings", []),
                                    "recommendations": workflow.get("recommendations", []), "limitations": workflow.get("limitations", "")})


def run_workflow(store, workflow_id, alternate=None):
    """Background-job entry point; callers must establish the tenant context first."""
    request = alternate if isinstance(alternate, RunRequest) else RunRequest(dataset_id=alternate)
    return BusinessService(store).run_workflow(workflow_id, request)
