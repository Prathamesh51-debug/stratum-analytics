"""Explicit CSV interpretation and bounded, atomic working-copy recipes."""
import csv
import io
import math
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from threading import RLock

import pandas as pd
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pytz.exceptions import AmbiguousTimeError, NonExistentTimeError

from services.analysis import records
from services.datasets import (Cleaning, column_names, counts, read_csv, read_json,
                               require_confirmation, working_version, write_json)
from services.numeric import lossless_numeric_mask, parse_numbers

_recipe_lock = RLock()


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ImportOptions(StrictModel):
    delimiter: Literal["auto", "comma", "semicolon", "tab", "pipe"] = "auto"
    encoding: Literal["utf-8", "utf-8-sig", "cp1252", "latin1"] = "utf-8-sig"
    column_types: dict[str, Literal["text", "number", "date", "datetime"]] = Field(default_factory=dict)
    date_format: str | None = Field(default=None, max_length=100)
    timezone: str = Field(default="UTC", max_length=100)
    allow_invalid: bool = False

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("Choose a valid IANA timezone.") from exc
        return value


class RecipeRequest(StrictModel):
    name: str = Field(min_length=1, max_length=100)
    steps: list[Cleaning] = Field(min_length=1, max_length=20)

    @field_validator("name")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("Give the recipe a name.")
        return value.strip()


class RecipePreview(StrictModel):
    dataset_id: str
    column_mapping: dict[str, str] = Field(default_factory=dict)


class RecipeUpdate(RecipeRequest):
    expected_revision: int = Field(ge=1)


class RecipeApply(RecipePreview):
    expected_version: str
    confirmed: bool = False
    expected_recipe_revision: int | None = Field(default=None, ge=1)


def parse_import(content, options):
    try:
        text = content.decode(options.encoding)
        if "\x00" in text:
            raise ValueError("The file contains null bytes.")
        if options.delimiter == "auto":
            try:
                delimiter = csv.Sniffer().sniff(text[:65536], delimiters=",;\t|").delimiter
            except csv.Error:
                delimiter = ","
        else:
            delimiter = {"comma": ",", "semicolon": ";", "tab": "\t", "pipe": "|"}[options.delimiter]
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
        header = next((row for row in reader if row), [])
        if not header:
            raise ValueError("The CSV needs a header and at least one data row.")
        columns = column_names(header)
        rows = []
        for row in reader:
            if not row:
                continue
            if len(row) != len(header):
                raise ValueError(f"CSV line {reader.line_num} has {len(row)} fields; expected {len(header)}.")
            rows.append(row)
        if not rows:
            raise ValueError("The CSV needs at least one data row.")
    except (UnicodeError, ValueError, csv.Error) as exc:
        raise HTTPException(422, str(exc) or "The CSV cannot be decoded with these settings.") from exc
    unknown = set(options.column_types).difference(columns)
    if unknown:
        raise HTTPException(422, "Column type settings reference unknown columns: " + ", ".join(sorted(unknown)))
    frame = pd.DataFrame(rows, columns=columns, dtype="string").replace("", pd.NA)
    inferred = {}
    precision_warnings = []
    for name, values in frame.items():
        sample = values.dropna()
        numeric = parse_numbers(sample)
        finite = numeric.notna().all() and all(math.isfinite(float(value)) for value in numeric)
        lossless = lossless_numeric_mask(sample, numeric).all()
        if len(sample) and finite and not lossless:
            precision_warnings.append(f"{name}: preserved as text because numeric conversion would lose precision or identity.")
        if len(sample) and finite and lossless and not sample.str.match(r"^[+-]?0\d+$").any():
            inferred[name] = "number"
        elif len(sample) and sample.str.match(r"^\d{4}-\d\d-\d\d(?:[ T].*)?$").all():
            parsed = pd.to_datetime(sample, format="mixed", errors="coerce", utc=True)
            inferred[name] = ("datetime" if sample.str.contains(r"[ T]").any() else "date") if parsed.notna().all() else "text"
        else:
            inferred[name] = "text"
    types = {**inferred, **options.column_types}
    invalid = {}
    for name, dtype in types.items():
        values = frame[name]
        if dtype == "number":
            parsed = parse_numbers(values)
            parsed = parsed.where(parsed.map(lambda value: pd.isna(value) or math.isfinite(float(value))))
            parsed = parsed.where(lossless_numeric_mask(values, parsed))
            invalid[name] = int((values.notna() & parsed.isna()).sum())
            frame[name] = parsed.astype("string")
        elif dtype in {"date", "datetime"}:
            normalized = []
            invalid[name] = 0
            for value in values:
                if pd.isna(value):
                    normalized.append(pd.NA)
                    continue
                try:
                    parsed = pd.Timestamp(pd.to_datetime(value, format=options.date_format or "mixed", errors="raise"))
                    if pd.isna(parsed):
                        raise ValueError("Invalid date")
                    if parsed.tzinfo is None:
                        parsed = parsed.tz_localize(options.timezone, ambiguous="raise", nonexistent="raise")
                    normalized.append(parsed.date().isoformat() if dtype == "date" else parsed.tz_convert("UTC").isoformat())
                except (ValueError, TypeError, OverflowError, AmbiguousTimeError, NonExistentTimeError):
                    normalized.append(pd.NA)
                    invalid[name] += 1
            frame[name] = pd.Series(normalized, dtype="string")
        else:
            invalid[name] = 0
    warnings = precision_warnings
    if columns != header:
        warnings.append("Blank or duplicate column headings were given unique names.")
    if any(invalid.values()):
        warnings.append("Some values do not match the selected types. Committing requires explicit acknowledgement; invalid values become missing.")
    preview = {"columns": columns, "rows": records(frame.head(20)), "row_count": len(frame),
               "inferred_types": inferred, "column_types": types, "invalid_counts": invalid,
               "warnings": warnings, "delimiter": delimiter, "encoding": options.encoding,
               "timezone": options.timezone, "date_format": options.date_format}
    return preview, frame


class PreparationService:
    def __init__(self, store):
        self.store = store

    def import_file(self, filename, content, options, *, commit=False, confirmed=False):
        if not filename or not filename.lower().endswith(".csv"):
            raise HTTPException(422, "Choose a .csv file.")
        preview, frame = parse_import(content, options)
        if not commit:
            return preview
        if not confirmed:
            raise HTTPException(409, "Review the import preview and confirm this import.")
        if any(preview["invalid_counts"].values()) and not options.allow_invalid:
            raise HTTPException(422, "Invalid values require explicit acknowledgement before import.")
        return self.store.create(filename, content, working_content=frame.to_csv(index=False).encode("utf-8"),
                                 column_types=preview["column_types"], import_options=options.model_dump())

    @property
    def recipes_path(self):
        return self.store.root / ".preparation" / "recipes"

    def recipes(self):
        with _recipe_lock:
            entries = [read_json(path) for path in self.recipes_path.glob("*.json")]
            for entry in entries:
                entry.setdefault("revision", 1)
            return sorted(entries, key=lambda item: item["created_at"], reverse=True)

    def save_recipe(self, request):
        self.recipes_path.mkdir(parents=True, exist_ok=True)
        recipe = {"id": str(uuid4()), "name": request.name,
                  "steps": [step.model_dump(exclude={"confirmed"}) for step in request.steps],
                  "created_at": datetime.now(timezone.utc).isoformat(), "revision": 1}
        with _recipe_lock:
            write_json(self.recipes_path / f"{recipe['id']}.json", recipe)
        return recipe

    def recipe(self, recipe_id):
        identifier = self.store.identifier(recipe_id)
        path = self.recipes_path / f"{identifier}.json"
        if not path.is_file():
            raise HTTPException(404, "Recipe not found.")
        result = read_json(path)
        result.setdefault("revision", 1)
        return result

    def update_recipe(self, recipe_id, request):
        with _recipe_lock:
            recipe = self.recipe(recipe_id)
            if recipe["revision"] != request.expected_revision:
                raise HTTPException(409, "The recipe changed. Reload it before editing.")
            recipe.update(name=request.name, steps=[step.model_dump(exclude={"confirmed"}) for step in request.steps],
                          revision=recipe["revision"] + 1, updated_at=datetime.now(timezone.utc).isoformat())
            write_json(self.recipes_path / f"{recipe['id']}.json", recipe)
            return recipe

    def delete_recipe(self, recipe_id, expected_revision):
        with _recipe_lock:
            recipe = self.recipe(recipe_id)
            if recipe["revision"] != expected_revision:
                raise HTTPException(409, "The recipe changed. Reload it before deleting.")
            (self.recipes_path / f"{recipe['id']}.json").unlink()

    def run_recipe(self, recipe_id, request, *, apply=False):
        with _recipe_lock:
            return self._run_recipe(recipe_id, request, apply=apply)

    def _run_recipe(self, recipe_id, request, *, apply=False):
        recipe = self.recipe(recipe_id)
        if apply:
            require_confirmation(request)
            revision = request.expected_recipe_revision
            if (revision is not None and revision != recipe["revision"]) or (revision is None and recipe["revision"] != 1):
                raise HTTPException(409, "The recipe changed. Preview it again before applying it.")
        with self.store.lock(request.dataset_id):
            folder = self.store.path(request.dataset_id)
            version = working_version(read_json(folder / "cleaning_history.json"))
            if apply and request.expected_version != version:
                raise HTTPException(409, "The dataset changed. Preview the recipe again before applying it.")
            required_columns = {step["column"] for step in recipe["steps"] if step.get("column")}
            if set(request.column_mapping).difference(required_columns):
                raise HTTPException(422, "Map only columns used by this recipe.")
            before = counts(read_csv(folder / "working.csv"))
            # Run the actual cleaning implementation on a disposable copy. No real
            # working file/history is written until every step has succeeded.
            with tempfile.TemporaryDirectory(prefix="eda-recipe-") as temporary:
                scratch = Path(temporary)
                for name in ("working.csv", "metadata.json", "cleaning_history.json"):
                    shutil.copyfile(folder / name, scratch / name)
                (scratch / "undo").mkdir()
                steps = []
                for payload in recipe["steps"]:
                    payload = {**payload, "confirmed": True}
                    if payload.get("column"):
                        payload["column"] = request.column_mapping.get(payload["column"], payload["column"])
                    steps.append(self.store.clean(scratch, Cleaning.model_validate(payload)))
                raw = read_csv(scratch / "working.csv")
                typed = self.store.frame(scratch, raw)
                types = typed.attrs["column_types"]
                preview = {"before": before, "after": counts(raw), "steps": steps, "version": version,
                           "recipe_revision": recipe["revision"],
                           "columns": raw.columns.tolist(), "rows": records(raw.head(20))}
                if not apply:
                    return preview
                entry = {"id": str(uuid4()), "operation": "recipe", "recipe_id": recipe["id"],
                         "recipe_name": recipe["name"], "steps": steps, "column_mapping": request.column_mapping,
                         "recipe_snapshot": recipe, "logical_type_overrides": typed.attrs["logical_types"],
                         "before": before, "after": counts(raw), "undone": False, "type_overrides": types}
                self.store.save_version(folder, raw, entry)
                return entry
