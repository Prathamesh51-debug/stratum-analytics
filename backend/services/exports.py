import io
import json
import os
import re
from xml.sax.saxutils import escape
from zipfile import ZipFile

import numpy as np
import pandas as pd
from fastapi import HTTPException
from matplotlib.figure import Figure
from openpyxl.xml import LXML
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from services.analysis import overview
from services.datasets import outlier_bounds, read_json


EXCEL_MAX_ROWS = 1_048_576
EXCEL_MAX_COLUMNS = 16_384
EXCEL_MAX_TEXT = 32_767
XML_UNSUPPORTED = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def make_excel(frame):
    """Validate before writing: openpyxl otherwise silently truncates long strings."""
    if len(frame) + 1 > EXCEL_MAX_ROWS or len(frame.columns) > EXCEL_MAX_COLUMNS:
        raise HTTPException(422, "Excel supports at most 1,048,575 data rows plus a header and 16,384 columns. "
                            "Filter or split the dataset, or download CSV instead.")

    def validate(value, location):
        if not isinstance(value, str):
            return
        if len(value) > EXCEL_MAX_TEXT:
            raise HTTPException(422, f"{location} contains {len(value):,} characters; Excel allows at most "
                                "32,767 per cell. Shorten this value or download CSV to preserve the full text.")
        match = XML_UNSUPPORTED.search(value)
        if match:
            raise HTTPException(422, f"{location} contains unsupported Excel/XML character U+{ord(match[0]):04X}. "
                                "Remove that character in a working copy or download CSV to preserve the source.")

    for index, column in enumerate(frame.columns, 1):
        validate(str(column), f"Header in column {index}")
        for row, value in enumerate(frame.iloc[:, index - 1], 2):
            validate(value, f"Cell at row {row}, column {index}")
    output = io.BytesIO()
    try:
        with pd.ExcelWriter(output, engine="openpyxl") as writer:
            frame.to_excel(writer, index=False, sheet_name="Data")
            for row in writer.sheets["Data"].iter_rows():
                for cell in row:
                    if cell.data_type == "f":
                        cell.data_type = "s"
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(422, "Excel cannot represent a value in this dataset. Check text and date values, "
                            "or download CSV to preserve the data.") from exc
    content = output.getvalue()
    # ElementTree's writer can leave literal CRs in XML, where readers normalize them to LF.
    # Character references retain the original allowed carriage-return text in Excel cells.
    if any(isinstance(value, str) and "\r" in value for value in frame.columns) or any(
        isinstance(value, str) and "\r" in value for row in frame.itertuples(index=False, name=None) for value in row
    ):
        preserved = io.BytesIO()
        with ZipFile(io.BytesIO(content)) as source, ZipFile(preserved, "w") as target:
            for entry in source.infolist():
                data = source.read(entry.filename)
                if entry.filename.startswith("xl/worksheets/") and entry.filename.endswith(".xml"):
                    if os.name == "nt" and not LXML:
                        data = data.replace(b"\r\n", b"\n")
                    data = data.replace(b"\r", b"&#13;")
                target.writestr(entry, data)
        content = preserved.getvalue()
    return content


def save_chart(path, title, data):
    figure = Figure(figsize=(9, 5), layout="constrained")
    axis = figure.subplots()
    points = data.get("points", [])
    labels, values = [p["label"] for p in points], [p["value"] for p in points]
    kind = data["kind"]
    if kind == "heatmap":
        values = [[np.nan if cell is None else cell for cell in row] for row in data["values"]]
        color = axis.imshow(values, vmin=-1, vmax=1, cmap="coolwarm")
        axis.set_xticks(range(len(data["columns"])), data["columns"], rotation=35, ha="right")
        axis.set_yticks(range(len(data["columns"])), data["columns"])
        figure.colorbar(color, ax=axis)
    elif kind == "box":
        axis.boxplot(data["values"], orientation="vertical")
        axis.set_xticks([1], [data["y"]])
    elif kind in {"line", "area"}:
        axis.plot(labels, values, color="#147d75", marker="o", markersize=3)
        if kind == "area":
            axis.fill_between(labels, values, alpha=.25, color="#147d75")
    elif kind == "scatter":
        axis.scatter([p["x"] for p in points], values, color="#147d75", alpha=.6)
    elif kind == "pie":
        axis.pie(values, labels=labels, autopct="%1.0f%%")
    else:
        axis.bar(labels, values, color="#147d75")
    if kind not in {"heatmap", "box", "pie"}:
        axis.tick_params(axis="x", labelrotation=30)
        axis.set_xlabel(data.get("x", ""))
        axis.set_ylabel(data.get("y", ""))
    axis.set_title(title)
    figure.savefig(path, dpi=140)
    figure.clear()


def report_runs(folder, version, selected=None):
    if selected is not None:
        if selected.get("dataset_id") != folder.name or not any(
            source.get("dataset_id") == folder.name and source.get("version") == version
            for source in selected.get("sources", [])
        ):
            raise HTTPException(409, "This report run uses a different dataset version. Rerun the workflow on the current dataset.")
        runs = [selected]
    else:
        matching = []
        for run_path in (folder.parent / ".business" / "runs").glob("*.json"):
            candidate = read_json(run_path)
            if candidate.get("dataset_id") == folder.name and any(
                source.get("dataset_id") == folder.name and source.get("version") == version
                for source in candidate.get("sources", [])
            ):
                matching.append(candidate)
        latest = {}
        for candidate in sorted(matching, key=lambda value: value.get("created_at", ""), reverse=True):
            latest.setdefault(candidate.get("workflow_id", candidate.get("workflow_name", candidate["id"])), candidate)
        runs = list(latest.values())[:3]
    for candidate in runs:
        gate = candidate.get("quality_gate") or candidate.get("result", {}).get("quality_gate", {})
        if gate.get("blocked"):
            raise HTTPException(409, f"PDF publication is blocked by failed quality rules in run {candidate['id']}. "
                                "Review the quality results and affected records, correct the data, and rerun the workflow.")
    return runs


def make_report(path, metadata, frame, folder, run=None):
    selected_runs = report_runs(folder, frame.attrs["dataset_version"], run)
    summary = overview(frame)
    style = getSampleStyleSheet()
    story = []
    full_headings = {}

    def heading(value):
        text = str(value)
        if len(text) > 80:
            reference = full_headings.setdefault(text, len(full_headings) + 1)
            return f"{text[:65]}... [heading {reference}]"
        return text

    def body(text, kind="BodyText"):
        text = str(text)
        if kind in {"Title", "Heading2", "Heading3"}:
            text = heading(text)
        # A paragraph must remain splittable even for the largest accepted notes/headings.
        for start in range(0, max(len(text), 1), 1200):
            story.append(Paragraph(escape(text[start:start + 1200]), style[kind]))

    def table(rows, widths):
        truncated = False
        cells = []
        for row in rows:
            values = []
            for value in row:
                text = str(value)
                if len(text) > 160:
                    text, truncated = text[:157] + "...", True
                values.append(Paragraph(escape(text), style["BodyText"]))
            cells.append(values)
        widget = Table(cells, colWidths=widths, repeatRows=1)
        widget.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#d8eeeb")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f3f6f5")]),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))
        story.extend([widget, Spacer(1, 10)])
        if truncated:
            body("Long table values are shortened to 160 characters for display; consult the source or affected-record CSV for full values.")

    body("Exploratory data analysis", "Title")
    body(metadata["filename"], "Heading2")
    quality = summary["quality"]
    body(f"{summary['rows']:,} rows across {summary['columns']:,} columns. Quality score {quality['score']:g}/100.")
    body(f"{quality['missing']:,} missing cells, {quality['duplicates']:,} duplicate records.")
    body("Column quality", "Heading2")
    rows = [["Column", "Missing", "IQR outliers"]]
    for column, missing in quality["missing_by_column"].items():
        outliers = "-"
        if column in summary["types"]["numeric"] and frame[column].notna().any():
            low, high = outlier_bounds(frame[column], "iqr")
            outliers = int(((frame[column] < low) | (frame[column] > high)).sum())
        rows.append([heading(column), missing, outliers])
    table(rows, [3.6 * inch, inch, inch])
    body("Numeric summary", "Heading2")
    rows = [["Column", "Mean", "Median", "Minimum", "Maximum"]]
    for column, values in summary["statistics"].items():
        rows.append([heading(column), *[f"{values[key]:.5g}" if values[key] is not None else "-" for key in ("mean", "50%", "min", "max")]])
    table(rows, [2.4 * inch, .8 * inch, .8 * inch, .8 * inch, .8 * inch])
    correlation = summary["correlation"]
    if correlation["columns"]:
        body("Strongest numeric correlations", "Heading2")
        pairs = [(abs(value), i, j, value) for i, row in enumerate(correlation["values"])
                 for j, value in enumerate(row) if j < i and value is not None]
        for _, i, j, value in sorted(pairs, reverse=True)[:10]:
            body(f"{heading(correlation['columns'][i])} and {heading(correlation['columns'][j])}: {value:+.2f}")
    if run is None and selected_runs:
        body("Business reports include up to three latest workflows for this dataset version, one run per workflow. Select a saved run for an exact-run PDF.")
    for run in selected_runs:
        body(run["workflow_name"], "Heading2")
        if run.get("question"):
            body(run["question"])
        metrics = run.get("result", {}).get("metrics")
        if metrics:
            body("Business metrics", "Heading3")
            body(f"Current value {metrics['current']['value']}. Previous value {metrics['previous']['value']}. Difference {metrics['difference']}. Currency {metrics['currency']}.")
            body(f"Aggregation {metrics['aggregation']}. Period start {metrics['period']['start_utc']}, end {metrics['period']['end_utc']} (exclusive).")
            body(f"Percent change {metrics.get('percent_change')}. Current rows {metrics['current'].get('rows')}; previous rows {metrics['previous'].get('rows')}.")
            body("Comparison and period: " + json.dumps(metrics["period"], ensure_ascii=False))
            body("Metric exclusions: " + json.dumps(metrics.get("exclusions", {}), ensure_ascii=False))
            for field, title, columns in (
                ("segments", "Segment contributions", ("segment", "value", "rows", "contribution_percent")),
                ("monthly", "Monthly totals", ("month", "value", "rows")),
            ):
                items = metrics.get(field, [])
                if items:
                    body(title, "Heading3")
                    if field == "segments":
                        body("Contribution basis: " + metrics.get("contribution_basis", "unspecified"))
                    table([[name.replace("_", " ") for name in columns]] + [
                        [item.get(name, "-") for name in columns] for item in items[:100]
                    ], [6.2 * inch / len(columns)] * len(columns))
                    if len(items) > 100:
                        body(f"Showing 100 of {len(items)} {field}; remaining entries are omitted from this PDF. Inspect the saved run for the complete result.")
        cohorts = run.get("result", {}).get("cohorts")
        if cohorts:
            body("Cohort retention", "Heading3")
            body(cohorts.get("definition", "First observed customer month; unique active customers per month."))
            body("Cohort period: " + json.dumps(cohorts.get("period", {}), ensure_ascii=False))
            body(f"Timezone: {cohorts.get('timezone', 'UTC')}. {cohorts.get('source_timestamps', '')}")
            body("Cohort exclusions: " + json.dumps(cohorts.get("exclusions", {}), ensure_ascii=False))
            retention_rows, total_cells = [], 0
            for cohort in cohorts.get("cohorts", []):
                cells = cohort.get("retention", [])
                if not cells:
                    body(f"Cohort {cohort['cohort']}: {cohort['size']} customers, no observed retention cells.")
                for cell in cells:
                    total_cells += 1
                    if len(retention_rows) < 200:
                        retention_rows.append([cohort["cohort"], cohort["size"], cell["month"],
                                               cell["active_customers"], f"{cell['retention_percent']:.2f}%",
                                               "partial" if cell.get("partial_period") else "full"])
            if retention_rows:
                table([["Cohort", "Size", "Month", "Active", "Retention", "Coverage"], *retention_rows],
                      [1.1 * inch, .55 * inch, 1.1 * inch, .65 * inch, .9 * inch, .9 * inch])
            else:
                body("No observable cohorts in this period.")
            body("Partial cells cover only the intersection of the report period and the calendar month; they are not full-month comparisons.")
            if total_cells > len(retention_rows):
                body(f"Showing {len(retention_rows)} of {total_cells} cohort retention cells; remaining cells are omitted. Inspect the saved run for the complete result.")
        checks = run.get("result", {}).get("quality")
        if checks:
            body("Quality rule results", "Heading3")
            body(f"Overall quality: {'passed' if checks.get('passed') else 'failed'}. Records checked: {checks.get('rows', 0)}.")
            body(checks.get("null_policy", ""))
            for index, check in enumerate(checks.get("rules", []), 1):
                rule = check.get("rule", {})
                body(f"Rule {index}: {rule.get('kind', '')} on {heading(rule.get('column', ''))}. "
                     f"{'Passed' if check.get('passed') else 'Failed'}. Affected records: {check.get('failure_count', 0)}.")
                body("Rule definition: " + json.dumps(rule, ensure_ascii=False))
                samples = check.get("samples", [])
                shown = samples[:10]
                for record in shown:
                    body("Affected record: " + json.dumps(record, ensure_ascii=False, default=str))
                if check.get("failure_count", 0):
                    body(f"Showing {len(shown)} affected-record samples of {check['failure_count']} failures for this rule. "
                         "Samples are not the full exception set; download the affected-record CSV for complete records. Counts across rules can overlap.")
        gate = run.get("quality_gate") or run.get("result", {}).get("quality_gate", {})
        body(f"Quality gate: {'enabled' if gate.get('enabled') else 'disabled'}; "
             f"checks {'passed' if gate.get('passed', checks is None or checks.get('passed')) else 'failed'}.")
        for label, field in (("Findings", "findings"), ("Recommendations", "recommendations")):
            if run.get(field):
                body(label, "Heading3")
                for text in run[field]:
                    body(text)
        if run.get("limitations"):
            body("Limitations", "Heading3")
            body(run["limitations"])
        body(f"Run {run['id']}. Dataset version {frame.attrs['dataset_version']}.")
        revision = run.get("definition_revision", run.get("workflow_revision", run.get("revision", "unspecified")))
        body(f"Created {run.get('created_at', 'unspecified')}. Workflow {run.get('workflow_id', 'unspecified')}; revision {revision}.")
        body("Source versions: " + json.dumps(run.get("sources", []), ensure_ascii=False))
        body("Run configuration: " + json.dumps(run.get("config", {}), ensure_ascii=False))
        body("Run provenance: " + json.dumps(run.get("provenance", {}), ensure_ascii=False))
    body("Cleaning history", "Heading2")
    history = read_json(folder / "cleaning_history.json")
    for operation in history:
        status = "undone" if operation["undone"] else "applied"
        body(f"{operation['operation'].replace('_', ' ')} ({status}): {operation['before']['rows']:,} to {operation['after']['rows']:,} rows.")
    if not history:
        body("No cleaning changes yet.")
    if quality["missing"] or quality["duplicates"]:
        body("Review missing values and duplicate records before relying on dataset totals.", "Heading2")
    version = frame.attrs["dataset_version"]
    notes = folder / "insights.json"
    if notes.exists():
        recent = [note for note in read_json(notes) if note.get("version", "original") == version][-5:]
        if recent:
            body("Analyst insights", "Heading2")
        for note in recent:
            body(note["summary"])
            for finding in note["findings"]:
                body(finding)
    chart_paths = sorted((folder / "generated_charts").glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True)
    current_charts = [(chart, path) for path in chart_paths
                      if (chart := read_json(path)).get("version", "original") == version]
    for chart, chart_path in current_charts[:6]:
        body(chart["title"], "Heading2")
        story.append(Image(str(chart_path.with_suffix(".png")), width=5.6 * inch, height=3.11 * inch))
    if full_headings:
        body("Full source headings", "Heading2")
        body("Long headings use numbered references in the report; their complete original text follows.")
        for text, reference in full_headings.items():
            body(f"Heading {reference}", "Heading3")
            body(text)
    output = io.BytesIO()

    def page_footer(canvas, document):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#53615e"))
        canvas.drawString(document.leftMargin, 36, "Stratum Analytics report")
        canvas.drawRightString(document.pagesize[0] - document.rightMargin, 36, f"Page {document.page}")
        canvas.restoreState()

    SimpleDocTemplate(output, title="Stratum Analytics report").build(story, onFirstPage=page_footer, onLaterPages=page_footer)
    path.write_bytes(output.getvalue())
    return output.getvalue()
