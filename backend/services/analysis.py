import json

import numpy as np
import pandas as pd

from services.datasets import counts
from services.numeric import finite_values, stable_mean, stable_std, stable_quantile, stable_correlation


def records(frame):
    return json.loads(frame.to_json(orient="records", date_format="iso"))


def classify(frame):
    numeric = list(frame.select_dtypes(include="number").columns)
    dates = []
    overrides = frame.attrs.get("column_types", {})
    for name in frame.columns.difference(numeric, sort=False):
        if name in overrides:
            if overrides[name] == "date":
                dates.append(name)
            continue
        sample = frame[name].dropna().astype(str).head(150)
        if sample.empty:
            continue
        looks_like_date = sample.str.match(r"^\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}(?:[ T].*)?$").mean() >= .7
        if looks_like_date or "date" in name.casefold():
            if pd.to_datetime(sample, format="mixed", errors="coerce", utc=True).notna().mean() >= .7:
                dates.append(name)
    return {"numeric": numeric, "categorical": [n for n in frame if n not in numeric + dates], "dates": dates}


def quality(frame):
    frame = frame.replace([np.inf, -np.inf], np.nan)
    result = counts(frame)
    result["missing_by_column"] = {name: int(value) for name, value in frame.isna().sum().items()}
    result["score"] = round(100 * (1 - (
        result["missing"] / max(frame.size, 1) + result["duplicates"] / max(len(frame), 1)
    ) / 2), 1)
    return result


def statistics(frame):
    numeric = frame.select_dtypes(include="number").replace([np.inf, -np.inf], np.nan)
    if numeric.empty:
        return {}
    result = {}
    for name, values in numeric.items():
        finite = finite_values(values)
        result[name] = {"count": int(len(finite)), "mean": stable_mean(finite) if len(finite) else None,
                        "std": stable_std(finite) if len(finite) else None,
                        "min": float(finite.min()) if len(finite) else None,
                        **{key: stable_quantile(finite, probability) if len(finite) else None
                           for key, probability in (("25%", .25), ("50%", .5), ("75%", .75))},
                        "max": float(finite.max()) if len(finite) else None}
    return result


def correlations(frame):
    table = frame.select_dtypes(include="number").iloc[:, :20]
    return {"columns": table.columns.tolist(), "values": [
        [stable_correlation(table[left], table[right]) for right in table] for left in table]}


def histogram(series):
    values = pd.to_numeric(series, errors="coerce").replace([np.inf, -np.inf], np.nan).dropna()
    if values.empty:
        return []
    minimum, maximum = float(values.min()), float(values.max())
    if minimum == maximum:
        return [{"label": f"{minimum:.4g}", "value": len(values)}]
    scale = max(abs(minimum), abs(maximum))
    count, edges = np.histogram(values.to_numpy(dtype="float64") / scale, bins=min(16, max(1, int(np.sqrt(len(values))))))
    edges = edges * scale
    return [{"label": f"{edges[i]:.4g} – {edges[i+1]:.4g}", "value": int(value)} for i, value in enumerate(count)]


def overview(frame):
    types = classify(frame)
    return {
        "rows": len(frame), "columns": len(frame.columns),
        "version": frame.attrs.get("dataset_version", "original"),
        "memory": int(frame.memory_usage(deep=True).sum()), "types": types,
        "quality": quality(frame), "statistics": statistics(frame),
        "correlation": correlations(frame),
        "histograms": {name: histogram(frame[name]) for name in types["numeric"][:12]},
        "categories": {
            name: [{"label": str(label), "value": int(value)} for label, value in frame[name].value_counts().head(12).items()]
            for name in types["categorical"][:12]
        },
    }
