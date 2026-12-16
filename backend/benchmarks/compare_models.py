"""Run from backend: python -m benchmarks.compare_models [--run --max-usd 3]."""
import argparse
import csv
import hashlib
import io
import json
import math
import os
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from dotenv import dotenv_values
from pypdf import PdfReader
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen.canvas import Canvas

from benchmarks.providers import run_question
from core.agent import Analyst, ToolArgs
from services.datasets import DatasetStore

ROOT = Path(__file__).resolve().parents[2]
DOMAINS = [
    ("retail", "Revenue"), ("rides", "Fare"), ("inventory", "StockValue"),
    ("support", "ResolutionHours"), ("logistics", "ShippingCost"),
    ("subscriptions", "MonthlyCharge"), ("energy", "Consumption"),
    ("marketing", "Spend"), ("manufacturing", "Units"), ("hospitality", "BookingValue"),
]
RATES = {"openai": (0.10, 0.50), "anthropic": (0.10, 0.50)}
SUITE_VERSION = "pdf-tools-structured-v2"


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf-8")


def build_suite(directory):
    """Independent Python oracles; the models never receive expected answers."""
    directory.mkdir(parents=True, exist_ok=True)
    cases, manifest = [], []
    for index, (domain, value_column) in enumerate(DOMAINS):
        rows = []
        for number in range(1, 19 + index):
            value = "" if number % 7 == 0 else str((number * (index + 3)) % 137 - (20 if index % 2 else 0))
            rows.append([f"r{number:03}", f"2026-{1 + (number % 3):02}-{1 + number % 25:02}",
                         ["North", "South", "West"][number % 3], value])
        if index % 2:
            rows.append(rows[0].copy())
        header = ["RecordID", "EventDate", "Region", value_column]
        document = directory / f"{index + 1:02}-{domain}.pdf"
        canvas = Canvas(str(document), pagesize=A4, invariant=1)
        canvas.setTitle(f"Synthetic {domain} benchmark document")
        canvas.setFont("Courier", 9)
        lines = [f"SYNTHETIC DOCUMENT: {domain.upper()}",
                 "These records are test data. Blank numeric cells mean missing values.",
                 "No currency or causal interpretation is implied.", "BEGIN_TABLE",
                 "|".join(header), *("|".join(row) for row in rows), "END_TABLE"]
        for line_number, line in enumerate(lines):
            canvas.drawString(30, 810 - line_number * 15, line)
        canvas.save()
        extracted = "\n".join(page.extract_text() or "" for page in PdfReader(document).pages)
        table = extracted.split("BEGIN_TABLE\n", 1)[1].split("END_TABLE", 1)[0]
        parsed = list(csv.reader(io.StringIO(table), delimiter="|"))
        if parsed != [header, *rows]:
            raise ValueError("Synthetic PDF extraction changed the source table")
        csv_stream = io.StringIO()
        csv.writer(csv_stream).writerows(parsed)
        table_path = document.with_suffix(".csv")
        table_path.write_text(csv_stream.getvalue(), encoding="utf-8", newline="")
        manifest.append({"id": domain, "pdf": str(document), "csv": str(table_path),
                         "sha256": hashlib.sha256(document.read_bytes()).hexdigest(),
                         "context": extracted})
        values = [int(row[3]) for row in rows if row[3]]
        categories = {region: sum(int(r[3]) for r in rows if r[2] == region and r[3])
                      for region in ("North", "South", "West")}
        monthly = {month: sum(int(r[3]) for r in rows if r[1].startswith(month) and r[3])
                   for month in ("2026-01", "2026-02", "2026-03")}
        tasks = [
            ("rows", "How many records are in this document's table?", "get_dataset_info", {}, ["rows"], len(rows)),
            ("missing", f"How many {value_column} values are missing?", "get_missing_values", {}, ["missing_by_column", value_column], sum(not r[3] for r in rows)),
            ("duplicates", "How many complete duplicate rows are in this table?", "get_missing_values", {}, ["duplicates"], len(rows) - len({tuple(r) for r in rows})),
            ("mean", f"What is the mean {value_column}, excluding missing cells?", "get_column_statistics", {"column": value_column}, [value_column, "mean"], statistics.mean(values)),
            ("median", f"What is the median {value_column}, excluding missing cells?", "get_column_statistics", {"column": value_column}, [value_column, "50%"], statistics.median(values)),
            ("maximum", f"What is the maximum {value_column}?", "get_column_statistics", {"column": value_column}, [value_column, "max"], max(values)),
            ("filter", f"How many records have {value_column} strictly greater than 50?", "filter_dataset", {"column": value_column, "operator": "greater", "value": 50}, ["matching_rows"], sum(v > 50 for v in values)),
            ("regions", f"Show total {value_column} by Region, including every region and all records.", "group_and_aggregate", {"x": "Region", "y": value_column, "aggregate": "sum"}, ["rows"], categories),
            ("monthly", f"Show monthly total {value_column} by EventDate, including all records.", "get_trend_analysis", {"x": "EventDate", "y": value_column, "aggregate": "sum"}, ["rows"], monthly),
            ("chart", f"Create a bar chart of total {value_column} by Region, including all records.", "generate_chart", {"kind": "bar", "x": "Region", "y": value_column, "aggregate": "sum"}, ["points"], categories),
        ]
        for kind, question, tool, args, path, expected in tasks:
            cases.append({"id": f"{domain}-{kind}", "document": domain, "category": kind,
                          "question": question, "tool": tool, "arguments": args, "path": path, "expected": expected})
    return manifest, cases


def equivalent(actual, expected):
    if isinstance(expected, dict):
        return isinstance(actual, dict) and actual.keys() == expected.keys() and all(equivalent(actual[k], v) for k, v in expected.items())
    if isinstance(expected, (int, float)):
        return isinstance(actual, (int, float)) and not isinstance(actual, bool) and math.isfinite(actual) and math.isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-9)
    return actual == expected


def grade(case, result):
    allowed_tools = {case["tool"]}
    # Several app tools can provide the same verified evidence. Do not penalize
    # a correct row count from quality(), or an equivalent chart's actual data.
    if case.get("category") == "rows":
        allowed_tools.add("get_missing_values")
    if case.get("category") in {"regions", "monthly"}:
        allowed_tools.add("generate_chart")
    for entry in result["trace"]:
        try:
            arguments = ToolArgs.model_validate(entry["arguments"]).model_dump()
        except Exception:
            continue
        if entry["tool"] not in allowed_tools or any(arguments.get(k) != v for k, v in case["arguments"].items()
                                                if not (entry["tool"] == "get_column_statistics" and k == "column" and arguments.get(k) is None)):
            continue
        if entry["tool"] == "generate_chart" and case.get("category") == "monthly" and arguments['kind'] not in {'line', 'area'}:
            continue
        try:
            actual = entry["result"]
            path = ['points'] if entry['tool'] == 'generate_chart' and case['tool'] != 'generate_chart' else case['path']
            for part in path:
                actual = actual[part]
            if isinstance(case["expected"], dict):
                actual = {row["label"]: row["value"] for row in actual}
            if equivalent(actual, case["expected"]):
                return True
        except (KeyError, TypeError):
            continue
    return False


def estimated_cost(provider, usage):
    input_rate, output_rate = RATES[provider]
    # Conservatively price cached inputs at normal input rates. Cache writes also counted.
    inputs = usage["input_tokens"]
    if provider == "anthropic":
        inputs += usage["cache_read_input_tokens"] + 1.25 * usage["cache_creation_input_tokens"]
    return (inputs * input_rate + usage["output_tokens"] * output_rate) / 1_000_000


def summarize(results):
    summary = {}
    for provider in RATES:
        rows = [r for r in results if r["provider"] == provider]
        times = sorted(r["elapsed_seconds"] for r in rows)
        summary[provider] = {"completed": len(rows), "evidence_passed": sum(r["evidence_passed"] for r in rows),
                             "structured_replies": sum(r["reply"] is not None for r in rows),
                             "errors": sum(r["error"] is not None for r in rows),
                             "median_seconds": statistics.median(times) if times else None,
                             "p95_seconds": times[max(0, math.ceil(len(times) * .95) - 1)] if times else None,
                             "estimated_usd": round(sum(r["estimated_usd"] for r in rows), 6)}
    return summary


def load_config():
    # agent.py loads the app's .env on import, including an intentionally blank key.
    # Dedicated benchmark credentials must take precedence over those app values.
    return {**os.environ, **dotenv_values(ROOT / "backend" / ".env.benchmark")}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="Make paid calls; otherwise only prepare the suite")
    parser.add_argument("--max-usd", type=float, default=3.0, help="Combined estimated spend threshold; stops between questions")
    parser.add_argument("--delay", type=float, default=8.0, help="Pause between questions to reduce rate-limit pressure")
    parser.add_argument("--limit", type=int, default=100, help="Questions per model (1-100); use 100 for the full suite")
    parser.add_argument("--resume-directory", type=Path, help="Continue an existing run without repeating saved answers")
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= 100 or not math.isfinite(args.max_usd) or args.max_usd <= 0 or not math.isfinite(args.delay) or args.delay < 0:
        parser.error("Use limit 1-100, positive finite budget, and a nonnegative finite delay")
    directory = args.resume_directory.resolve() if args.resume_directory else ROOT / ".run" / "model-benchmark" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    previous = None
    if args.resume_directory:
        if directory.parent != (ROOT / ".run" / "model-benchmark").resolve():
            parser.error("Resume directory must belong to this project's benchmark output directory")
        previous = json.loads((directory / "results.json").read_text(encoding="utf-8"))
        if previous.get('suite_version') != SUITE_VERSION:
            parser.error("Cannot mix results from different benchmark versions")
    manifest, cases = build_suite(directory / "documents")
    write_json(directory / "questions.json", cases)
    write_json(directory / "documents.json", [{k: v for k, v in item.items() if k != "context"} for item in manifest])
    print(f"Prepared {len(cases)} questions across {len(manifest)} PDFs: {directory}", flush=True)
    if not args.run:
        return 0
    config = load_config()
    keys = {"openai": config.get("OPENAI_API_KEY", "").strip(), "anthropic": config.get("ANTHROPIC_API_KEY", "").strip()}
    if not all(keys.values()):
        print("Both keys are required in backend/.env.benchmark. No paid calls made.")
        return 2
    models = {"openai": config.get("BENCHMARK_OPENAI_MODEL", "gpt-6-luna"),
              "anthropic": config.get("BENCHMARK_ANTHROPIC_MODEL", "claude-haiku-5-5")}
    if models != {"openai": "gpt-6-luna", "anthropic": "claude-haiku-5-5"}:
        print("This suite's rates apply only to gpt-6-luna and claude-haiku-5-5. No paid calls made.")
        return 2
    if previous and previous['models'] != models:
        parser.error("Cannot resume a run with different models")
    results = previous['results'] if previous else []
    completed = {(row['provider'], row['id']) for row in results}
    stopped, spent = {}, sum(row['estimated_usd'] for row in results)
    documents = {d["id"]: d for d in manifest}
    with TemporaryDirectory(prefix="stratum-model-comparison-") as temporary:
        store = DatasetStore(Path(temporary))
        datasets = {d["id"]: store.create(d["id"] + ".csv", Path(d["csv"]).read_bytes()) for d in manifest}
        for number, case in enumerate(cases[:args.limit]):
            # Alternate who runs first so one provider is not always tested earlier.
            providers = ["openai", "anthropic"] if number % 2 == 0 else ["anthropic", "openai"]
            for provider in providers:
                if (provider, case['id']) in completed:
                    continue
                if provider in stopped:
                    continue
                if spent >= args.max_usd:
                    stopped[provider] = "estimated_budget_threshold"
                    continue
                folder = store.path(datasets[case["document"]]["id"])
                result = run_question(provider, models[provider], keys[provider], case["question"],
                                      Analyst(folder, store.frame(folder)), context=documents[case["document"]]["context"])
                result.update(id=case["id"], document=case["document"], category=case["category"], question=case["question"],
                              expected=case["expected"], evidence_passed=grade(case, result), narrative_review="pending")
                result["estimated_usd"] = estimated_cost(provider, result["usage"])
                spent += result["estimated_usd"]
                results.append(result)
                if result["error"] and result["error"].startswith("http_"):
                    stopped[provider] = result["error"]  # No repeated charges/retries after a quota/auth error.
                write_json(directory / "results.json", {"suite_version": SUITE_VERSION, "models": models, "results": results, "summary": summarize(results), "stopped": stopped})
                print(f"{provider}: {case['id']} evidence={result['evidence_passed']} error={result['error']} estimated_total=${spent:.4f}", flush=True)
                time.sleep(args.delay)
    summary = summarize(results)
    lines = ["# Stratum model benchmark", "", "100 questions per model; 10 synthetic PDF documents.", "",
             "| Provider | Completed | Correct tool evidence | Structured answers | Errors | Median seconds | Estimated USD |",
             "|---|---:|---:|---:|---:|---:|---:|"]
    for provider, values in summary.items():
        lines.append(f"| {provider} | {values['completed']} | {values['evidence_passed']} | {values['structured_replies']} | {values['errors']} | {values['median_seconds']} | {values['estimated_usd']} |")
    lines += ["", "## Limitations", "", "- Tool evidence is graded against independent numeric references; narrative correctness requires human review.",
              "- Ten task families across ten synthetic domains; not 100 independent task types or real customer PDFs.",
              "- PDF tables use a controlled extractable format; this does not implement native PDF uploads, OCR, or arbitrary PDF table parsing in the app.",
              "- Both models receive identical extracted PDF text and app tools, with thinking disabled and seven-call limits.",
              "- No automatic paid retries. Rate-limit/auth errors stop that provider; incomplete runs are not full benchmarks.",
              "- Spend is estimated from reported tokens, not a billing guarantee. A running question can exceed the threshold; failed requests may omit usage.",
              "- Synthetic documents, raw replies, traces, token usage, and question references are retained locally in this directory.",
              "", "Stopped providers: " + json.dumps(stopped)]
    (directory / "report.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"Report: {directory / 'report.md'}")
    return 0 if len(results) == args.limit * 2 and not stopped else 1


if __name__ == "__main__":
    raise SystemExit(main())
