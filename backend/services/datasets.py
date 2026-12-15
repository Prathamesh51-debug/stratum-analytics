import csv
import io
import json
import os
import numpy as np
import shutil
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

import pandas as pd
from services.numeric import scaled_bounds, stable_mean, stable_median, lossless_numeric_mask, parse_numbers
from core.workspace_context import workspace_user
from fastapi import HTTPException
from pydantic import BaseModel, model_validator
from typing import Literal
from threading import Lock, RLock
from weakref import WeakValueDictionary


class Confirmation(BaseModel):
    confirmed: bool = False


class Cleaning(Confirmation):
    operation: Literal["duplicates", "drop_missing", "mean", "median", "mode", "cap_outliers", "drop_outliers", "convert"]
    column: str | None = None
    method: Literal["iqr", "zscore"] = "iqr"
    dtype: Literal["number", "date", "text"] = "number"

    @model_validator(mode="after")
    def required_column(self):
        if self.operation not in {"duplicates", "drop_missing"} and not (self.column and self.column.strip()):
            raise ValueError("Choose a column for this operation.")
        return self


def require_confirmation(request):
    if not request.confirmed:
        raise HTTPException(409, "Confirm this change before applying it.")


def write_json(path, payload):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    os.replace(temporary, path)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def working_version(history):
    return next((entry["id"] for entry in reversed(history) if not entry["undone"]), "original")


def column_names(header):
    reserved = {name for name in header if name.strip()}
    used = set()
    names = []
    for index, original in enumerate(header, start=1):
        base = original if original.strip() else f"Column {index}"
        candidate = base
        suffix = 2
        while candidate in used or (not original.strip() and candidate in reserved) or (candidate != base and candidate in reserved):
            candidate = f"{base} ({suffix})"
            suffix += 1
        names.append(candidate)
        used.add(candidate)
    return names


def validate_csv(content):
    try:
        text = content.decode("utf-8-sig")
        if "\x00" in text:
            raise ValueError("Unexpected null byte")
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        header = next((row for row in reader if row), [])
        if not header:
            raise HTTPException(422, "The CSV needs a header and at least one data row.")
        for row in reader:
            if row and len(row) != len(header):
                raise HTTPException(422, f"CSV line {reader.line_num} has {len(row)} fields. The header has {len(header)}.")
        return header
    except (csv.Error, UnicodeError, ValueError) as exc:
        raise HTTPException(422, "Upload a valid UTF-8, comma-separated CSV with a header.") from exc


def read_csv(source):
    try:
        frame = pd.read_csv(source, encoding="utf-8-sig", low_memory=False, index_col=False, on_bad_lines="error",
                            dtype="string", keep_default_na=False, na_values=[""])
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(422, "Upload a valid UTF-8, comma-separated CSV with a header.") from exc
    return frame


def outlier_bounds(series, method):
    try:
        return scaled_bounds(series, method)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def counts(frame):
    return {
        "rows": len(frame),
        "missing": int(frame.isna().sum().sum()),
        "duplicates": frame.attrs["duplicates"] if "duplicates" in frame.attrs else int(frame.duplicated().sum()),
    }


class DatasetStore:
    @property
    def root(self):
        user = workspace_user.get()
        if user and user["role"] != "admin":
            return self._base_root / "workspaces" / user["id"] / "datasets"
        return self._base_root

    @root.setter
    def root(self, value):
        self._base_root = Path(value)

    def __init__(self, root: Path):
        self.root = root
        self._locks_guard = Lock()
        self._locks = WeakValueDictionary()

    @staticmethod
    def identifier(dataset_id):
        try:
            return str(UUID(dataset_id))
        except ValueError as exc:
            raise HTTPException(404, "Dataset not found.") from exc

    def lock(self, dataset_id):
        identifier = self.identifier(dataset_id)
        with self._locks_guard:
            lock = self._locks.get(identifier)
            if lock is None:
                lock = RLock()
                self._locks[identifier] = lock
            return lock

    def path(self, dataset_id):
        path = self.root / self.identifier(dataset_id)
        if not (path / "metadata.json").is_file():
            raise HTTPException(404, "Dataset not found.")
        self.recover(path)
        return path

    def recover(self, folder):
        journal = folder / "transaction.json"
        if journal.exists():
            transaction = read_json(journal)
            pending = folder / "recovery.tmp"
            shutil.copyfile(folder / "transaction.csv", pending)
            os.replace(pending, folder / "working.csv")
            write_json(folder / "cleaning_history.json", transaction["history"])
            journal.unlink()
            (folder / "transaction.csv").unlink(missing_ok=True)

    def commit(self, folder, pending, history):
        previous_history = read_json(folder / "cleaning_history.json")
        backup = folder / "transaction.csv"
        shutil.copyfile(folder / "working.csv", backup)
        journal = folder / "transaction.json"
        write_json(journal, {"history": previous_history})
        try:
            os.replace(pending, folder / "working.csv")
            write_json(folder / "cleaning_history.json", history)
            journal.unlink()
        except OSError:
            self.recover(folder)
            raise
        backup.unlink(missing_ok=True)

    def create(self, name, content, *, working_content=None, column_types=None, import_options=None):
        source = content if working_content is None else working_content
        header = validate_csv(source)
        names = column_names(header)
        working = source
        if names != header:
            reader = csv.reader(io.StringIO(source.decode("utf-8-sig"), newline=""), strict=True)
            next(row for row in reader if row)
            output = io.StringIO(newline="")
            writer = csv.writer(output)
            writer.writerow(names)
            writer.writerows(reader)
            working = output.getvalue().encode("utf-8")
        frame = read_csv(io.BytesIO(working))
        if frame.empty:
            raise HTTPException(422, "The CSV needs at least one data row.")
        dataset_id = str(uuid4())
        folder = self.root / dataset_id
        metadata = {
            "id": dataset_id,
            "filename": name.replace("\\", "/").split("/")[-1],
            "size": len(content),
            "uploaded_at": datetime.now(timezone.utc).isoformat(),
        }
        if column_types is not None:
            metadata["column_types"] = column_types
        if import_options is not None:
            metadata["import_options"] = import_options
        from services.platform import storage_reservation
        metadata_size = len(json.dumps(metadata, ensure_ascii=False, allow_nan=False).encode('utf-8'))
        # Include both original and interpreted bytes: type/date normalization
        # can expand a small upload considerably. Allow directory/JSON overhead.
        growth = len(content) + len(working) + metadata_size + 2 + 16 * 1024
        with storage_reservation(self._base_root, growth):
            folder.mkdir(parents=True)
            try:
                (folder / "original.csv").write_bytes(content)
                (folder / "working.csv").write_bytes(working)
                for directory in ("generated_charts", "reports", "undo"):
                    (folder / directory).mkdir()
                write_json(folder / "cleaning_history.json", [])
                write_json(folder / "metadata.json", metadata)
            except BaseException:
                shutil.rmtree(folder)
                raise
        return metadata

    def list(self):
        entries = []
        for path in self.root.glob("*/metadata.json"):
            if path.parent.name.startswith("."):
                continue
            try:
                entries.append(read_json(path))
            except FileNotFoundError:
                # A concurrent deletion can remove the file after discovery.
                continue
        return sorted(entries, key=lambda row: row["uploaded_at"], reverse=True)

    def frame(self, folder, raw=None):
        if raw is None:
            raw = read_csv(folder / "working.csv")
        history = read_json(folder / "cleaning_history.json")
        metadata = read_json(folder / "metadata.json")
        import_options = metadata.get("import_options", {})
        logical = {**metadata.get("column_types", {}), **import_options.get("logical_types", {})}
        overrides = {name: ("date" if dtype == "datetime" else dtype) for name, dtype in logical.items()}
        for entry in history:
            if not entry["undone"]:
                overrides.update(entry.get("type_overrides", {}))
                logical.update(entry.get("logical_type_overrides", entry.get("type_overrides", {})))
                if entry.get("dtype"):
                    overrides[entry["column"]] = entry["dtype"]
                    logical[entry["column"]] = entry["dtype"]
        frame = raw.copy(deep=False)
        for name, values in raw.items():
            dtype = overrides.get(name)
            if dtype in {"text", "date"} or (dtype is None and values.str.match(r"^[+-]?0\d+$", na=False).any()):
                continue
            numeric = parse_numbers(values)
            if dtype == "number" or (values.notna().any() and numeric.notna().equals(values.notna()) and lossless_numeric_mask(values, numeric).all()):
                frame[name] = numeric.replace([np.inf, -np.inf], np.nan)
        frame.attrs["column_types"] = overrides
        frame.attrs["logical_types"] = logical
        frame.attrs["source_timezone"] = import_options.get("timezone", "UTC")
        # Internal provenance lets tool adapters reconstruct the base store once;
        # its root property remains responsible for current-account isolation.
        frame.attrs["_dataset_store_root"] = str(self._base_root)
        frame.attrs["column_timezones"] = {**{name: import_options.get("timezone", "UTC") for name, dtype in logical.items() if dtype in {"date", "datetime"}}, **import_options.get("column_timezones", {})}
        frame.attrs["dataset_version"] = working_version(history)
        frame.attrs["duplicates"] = int(raw.duplicated().sum())
        return frame

    def clean(self, folder, request):
        require_confirmation(request)
        raw = read_csv(folder / "working.csv")
        before = counts(raw)
        column, operation = request.column, request.operation
        if column is not None and column not in raw.columns:
            raise HTTPException(422, "Choose a column in the active dataset.")
        if operation == "duplicates":
            raw = raw.drop_duplicates()
        elif operation == "drop_missing":
            raw = raw.dropna(subset=[column] if column else None)
        else:
            if column is None:
                raise HTTPException(422, "Choose a column for this operation.")
            values = raw[column]
            if operation == "mode":
                mode = values.mode()
                if mode.empty:
                    raise HTTPException(422, "This column has no existing value to use.")
                raw[column] = values.fillna(mode.iloc[0])
            elif operation in {"mean", "median"}:
                numeric = self.frame(folder, raw)[column]
                if not pd.api.types.is_numeric_dtype(numeric) or numeric.dropna().empty:
                    raise HTTPException(422, "Choose a populated numeric column for imputation.")
                try:
                    fill = (stable_mean if operation == "mean" else stable_median)(numeric)
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from exc
                raw[column] = values.fillna(str(fill))
            elif operation in {"cap_outliers", "drop_outliers"}:
                numeric = pd.to_numeric(values, errors="coerce")
                low, high = outlier_bounds(numeric, request.method)
                outside = ((numeric < low) | (numeric > high)).fillna(False)
                if operation == "cap_outliers":
                    raw[column] = values.where(~outside, numeric.astype("Float64").clip(low, high).astype("string"))
                else:
                    raw = raw.loc[~outside]
            elif request.dtype == "number":
                parsed = parse_numbers(values).replace([np.inf, -np.inf], np.nan)
                raw[column] = parsed.where(lossless_numeric_mask(values, parsed)).astype("string")
            elif request.dtype == "date":
                raw[column] = pd.to_datetime(values, format="mixed", errors="coerce", utc=True).dt.strftime("%Y-%m-%d")
        entry = {
            "id": str(uuid4()), "operation": operation, "column": column,
            "before": before, "after": counts(raw), "undone": False,
        }
        if operation == "convert":
            entry["dtype"] = request.dtype
            entry["invalid_count"] = int((values.notna() & raw[column].isna()).sum())
        if operation in {"cap_outliers", "drop_outliers"}:
            entry["method"] = request.method
        self.save_version(folder, raw, entry)
        return entry

    def save_version(self, folder, frame, entry):
        from services.platform import storage_reservation
        working = folder / "working.csv"
        backup = folder / "undo" / f"{entry['id']}.csv"
        pending = folder / "working.tmp"
        history_path = folder / "cleaning_history.json"
        history = read_json(history_path)
        next_history = [*history, entry]
        content = frame.to_csv(index=False).encode('utf-8')
        history_size = len(json.dumps(next_history, ensure_ascii=False, allow_nan=False).encode('utf-8'))
        # Reserve the peak transaction footprint, including a persistent undo
        # copy, rollback copy, journal, replacement CSV and atomic JSON temporary.
        growth = len(content) + 2 * working.stat().st_size + history_size + 2 * history_path.stat().st_size + 8 * 1024
        with storage_reservation(self._base_root, growth):
            try:
                pending.write_bytes(content)
                shutil.copyfile(working, backup)
                self.commit(folder, pending, next_history)
            except BaseException:
                pending.unlink(missing_ok=True)
                backup.unlink(missing_ok=True)
                raise

    def undo(self, folder, request):
        require_confirmation(request)
        history_path = folder / "cleaning_history.json"
        history = read_json(history_path)
        entry = next((item for item in reversed(history) if not item["undone"]), None)
        if entry is None:
            raise HTTPException(409, "There are no cleaning changes to undo.")
        working = folder / "working.csv"
        backup = folder / "undo" / f"{entry['id']}.csv"
        pending = folder / "working.tmp"
        shutil.copyfile(backup, pending)
        entry["undone"] = True
        self.commit(folder, pending, history)
        backup.unlink()
        return entry
