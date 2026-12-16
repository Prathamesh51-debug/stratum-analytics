import io
import re

import pandas as pd
import pytest
from fastapi import HTTPException
from openpyxl import load_workbook
from pypdf import PdfReader

from services import exports
from services.datasets import DatasetStore, write_json


def test_excel_roundtrip_boundary_and_formulas_remain_literal():
    frame = pd.DataFrame({"=header": ["=" + "x" * 32766, "=SUM(1,2)"], "id": ["000001", "12345678901234567890"]})
    original = frame.copy(deep=True)
    book = load_workbook(io.BytesIO(exports.make_excel(frame)))
    assert book.active["A1"].value == "=header"
    assert book.active["A1"].data_type == "s"
    assert book.active["A2"].value == frame.iloc[0, 0]
    assert len(book.active["A2"].value) == 32767
    assert book.active["A3"].value == "=SUM(1,2)"
    assert book.active["A3"].data_type == "s"
    assert book.active["B2"].value == "000001"
    assert book.active["B3"].value == "12345678901234567890"
    pd.testing.assert_frame_equal(frame, original)


@pytest.mark.parametrize("header", [False, True])
def test_excel_rejects_32768_characters_instead_of_truncating(header):
    text = "x" * 32768
    frame = pd.DataFrame({text if header else "text": ["valid" if header else text]})
    with pytest.raises(HTTPException) as error:
        exports.make_excel(frame)
    assert error.value.status_code == 422
    assert "32,767" in error.value.detail and "CSV" in error.value.detail
    assert (text in frame.columns) if header else (frame.iloc[0, 0] == text)


@pytest.mark.parametrize("character", ["\x00", "\x01", "\x0b", "\ufffe", "\ud800"])
@pytest.mark.parametrize("header", [False, True])
def test_excel_rejects_xml_characters_with_location(character, header):
    frame = pd.DataFrame({"bad" + character if header else "text": ["safe" if header else "bad" + character]})
    with pytest.raises(HTTPException) as error:
        exports.make_excel(frame)
    assert error.value.status_code == 422
    assert f"U+{ord(character):04X}" in error.value.detail
    assert ("Header" if header else "row 2, column 1") in error.value.detail


@pytest.mark.parametrize("value", ["Café <tag> & data\tline\nnext\rend", "a\r\nb\rc\nd", "\r\n\r\n"])
def test_excel_allows_xml_whitespace_and_valid_unicode(value):
    result = load_workbook(io.BytesIO(exports.make_excel(pd.DataFrame({"text": [value]}))))
    assert result.active["A2"].value == value


@pytest.mark.parametrize("dimension", ["rows", "columns"])
def test_excel_rejects_dimensions_before_writing(monkeypatch, dimension):
    monkeypatch.setattr(exports, "EXCEL_MAX_ROWS" if dimension == "rows" else "EXCEL_MAX_COLUMNS", 2)
    frame = pd.DataFrame({"a": [1, 2]}) if dimension == "rows" else pd.DataFrame([[1, 2, 3]])
    with pytest.raises(HTTPException) as error:
        exports.make_excel(frame)
    assert error.value.status_code == 422 and "split" in error.value.detail


@pytest.fixture
def saved_dataset(tmp_path):
    store = DatasetStore(tmp_path)
    source = b"date,value,customer\n2026-01-01,10,a\n2026-02-01,20,a\n"
    metadata = store.create("sales.csv", source)
    folder = store.path(metadata["id"])
    return folder, metadata, store.frame(folder), source


def make_run(folder, **changes):
    return {"id": "run-1", "dataset_id": folder.name, "workflow_id": "workflow-1",
            "workflow_name": "Revenue and retention", "created_at": "2026-12-02T00:00:00Z",
            "sources": [{"dataset_id": folder.name, "version": "original"}],
            "config": {}, "result": {}, **changes}


def pdf_text(path):
    return "\f".join(page.extract_text() for page in PdfReader(path).pages) + "\f"


def test_pdf_long_headers_split_across_pages_and_preserve_full_heading(saved_dataset):
    folder, metadata, frame, source = saved_dataset
    heading = "LONGSOURCE" + "q" * 3000 + "FULLHEADINGEND"
    frame = frame.rename(columns={"value": heading})
    path = folder / "reports" / "long-heading.pdf"
    content = exports.make_report(path, metadata, frame, folder)
    assert content.startswith(b"%PDF")
    text = pdf_text(path)
    assert "Full source headings" in text
    assert "[heading 1]" in text
    content_text = re.sub(r"StratumAnalyticsreportPage\d+", "", "".join(text.split()))
    assert heading in content_text
    assert text.count("\f") >= 2
    assert (folder / "original.csv").read_bytes() == source
    assert (folder / "working.csv").read_bytes() == source


def test_pdf_renders_complete_metrics_cohorts_quality_and_narrative(saved_dataset):
    from services.business import BusinessService, MetricConfig, QualityRule
    folder, metadata, frame, _ = saved_dataset
    from services.business import metric_result, cohort_result
    config = MetricConfig(date_column="date", value_column="value", entity_column="customer",
                          period_start="2026-01-01", period_end="2026-03-01")
    sources = [{"dataset_id": folder.name, "version": "original"}]
    quality = BusinessService(DatasetStore(folder.parent)).quality_result(
        {folder.name: frame}, folder.name, [QualityRule(kind="range", column="value", max=15)])
    run = make_run(folder, result={"metrics": metric_result(frame, config, sources),
                                   "cohorts": cohort_result(frame, config, sources), "quality": quality},
                   question="How is retention changing?", findings=["One returning customer."],
                   recommendations=["Review revenue coverage."], limitations="Synthetic sample.",
                   provenance={"operation": "workflow_run", "sources": sources},
                   quality_gate={"enabled": False, "passed": False, "blocked": False})
    path = folder / "reports" / "complete.pdf"
    exports.make_report(path, metadata, frame, folder, run=run)
    text = " ".join(pdf_text(path).split())
    for expected in ["Business metrics", "Current value 30", "Previous value", "Monthly totals", "Cohort retention",
                     "100.00%", "Quality rule results", "Affected records: 1", "Affected record:",
                     '"value": "20"', "How is retention changing?", "One returning customer.",
                     "Review revenue coverage.", "Synthetic sample.", "Source versions:", "Run provenance:",
                     "Metric exclusions:", "Cohort exclusions:", "Samples are not the full exception set"]:
        assert expected in text, expected


@pytest.mark.parametrize("nested", [False, True])
def test_pdf_blocks_selected_failed_quality_gate_without_writing(saved_dataset, nested):
    folder, metadata, frame, _ = saved_dataset
    gate = {"enabled": True, "passed": False, "blocked": True}
    run = make_run(folder, **({"result": {"quality_gate": gate}} if nested else {"quality_gate": gate}))
    path = folder / "reports" / "blocked.pdf"
    with pytest.raises(HTTPException) as error:
        exports.make_report(path, metadata, frame, folder, run=run)
    assert error.value.status_code == 409
    assert "affected records" in error.value.detail and "rerun" in error.value.detail
    assert not path.exists()


def test_pdf_latest_matching_workflow_supersedes_failed_old_run(saved_dataset):
    folder, metadata, frame, _ = saved_dataset
    directory = folder.parent / ".business" / "runs"
    directory.mkdir(parents=True)
    failed = make_run(folder, id="old", created_at="2026-12-01T00:00:00Z",
                      quality_gate={"enabled": True, "passed": False, "blocked": True})
    passed = make_run(folder, id="new", quality_gate={"enabled": True, "passed": True, "blocked": False})
    write_json(directory / "old.json", failed)
    write_json(directory / "new.json", passed)
    path = folder / "reports" / "latest.pdf"
    exports.make_report(path, metadata, frame, folder)
    text = pdf_text(path)
    assert "Run new." in text and "Run old." not in text
    passed["quality_gate"]["blocked"] = True
    write_json(directory / "new.json", passed)
    with pytest.raises(HTTPException) as error:
        exports.make_report(path, metadata, frame, folder)
    assert error.value.status_code == 409


def test_pdf_exact_run_rejects_mismatched_source_version(saved_dataset):
    folder, metadata, frame, _ = saved_dataset
    run = make_run(folder, sources=[{"dataset_id": folder.name, "version": "old"}])
    with pytest.raises(HTTPException) as error:
        exports.make_report(folder / "reports" / "stale.pdf", metadata, frame, folder, run=run)
    assert error.value.status_code == 409 and "version" in error.value.detail


def test_pdf_exact_run_displays_persisted_definition_revision(saved_dataset):
    from services.business import BusinessService, RunRequest, WorkflowRequest, WorkflowUpdate

    folder, metadata, frame, _ = saved_dataset
    service = BusinessService(DatasetStore(folder.parent))
    workflow = service.save_workflow(WorkflowRequest(
        dataset_id=folder.name, name="Revision provenance", config={"metrics": {
            "date_column": "date", "value_column": "value", "period_start": "2026-01-01",
            "period_end": "2026-03-01",
        }},
    ))
    service.update_workflow(workflow["id"], WorkflowUpdate(expected_revision=1, question="Updated question"))
    persisted = service.run_workflow(workflow["id"], RunRequest())
    assert persisted["definition_revision"] == 2
    assert "workflow_revision" not in persisted and "revision" not in persisted
    path = folder / "reports" / "revision.pdf"
    exports.make_report(path, metadata, frame, folder, run=persisted)
    text = " ".join(pdf_text(path).split())
    assert f"Workflow {workflow['id']}; revision 2." in text
    assert "revision unspecified" not in text


def test_pdf_cohort_truncation_is_explicit(saved_dataset):
    folder, metadata, frame, _ = saved_dataset
    cells = [{"month": "2026-01", "active_customers": 1, "retention_percent": 100} for _ in range(205)]
    run = make_run(folder, result={"cohorts": {"cohorts": [{"cohort": "2026-01", "size": 1, "retention": cells}]}})
    path = folder / "reports" / "many-pages.pdf"
    exports.make_report(path, metadata, frame, folder, run=run)
    text = " ".join(pdf_text(path).split())
    assert "Showing 200 of 205 cohort retention cells" in text


def test_excel_validation_does_not_modify_source_csv(saved_dataset):
    folder, _, frame, source = saved_dataset
    exports.make_excel(frame)
    frame.iloc[0, 0] = "x" * 32768
    with pytest.raises(HTTPException):
        exports.make_excel(frame)
    assert (folder / "original.csv").read_bytes() == source
    assert (folder / "working.csv").read_bytes() == source
