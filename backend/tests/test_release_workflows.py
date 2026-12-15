import csv
import io
import threading

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.workspace_context import workspace_user
from services.business import BusinessService, MetricConfig, RunRequest, metric_result
from services.datasets import Cleaning, DatasetStore


@pytest.fixture
def business(tmp_path):
    from api.business import build_router
    store = DatasetStore(tmp_path)
    app = FastAPI()
    app.include_router(build_router(store))
    return TestClient(app), store


def dataset(store, text="date,value,id\n2024-03-01,5,001\n2024-03-02,-1,001\n"):
    return store.create("release.csv", text.encode())["id"]


def config(**kwargs):
    return dict(date_column="date", value_column="value", period_start="2024-03-01", period_end="2024-04-01", **kwargs)


def workflow(client, identifier, **kwargs):
    body = {"dataset_id": identifier, "name": "Revenue", "config": {"metrics": config()}, **kwargs}
    response = client.post("/api/business/workflows", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def test_missing_segment_is_distinct_from_literal_missing():
    frame = pd.DataFrame({"date": ["2024-03-01"] * 3, "value": [2, 3, 5], "segment": [None, "(missing)", "(missing) [null]"]})
    result = metric_result(frame, MetricConfig(**config(segment_column="segment")), [])
    assert len(result["segments"]) == 3
    assert sum(row["value"] for row in result["segments"]) == 10
    assert len({row["segment"] for row in result["segments"]}) == 3
    assert [row["value"] for row in result["segments"] if row["is_missing"]] == [2]


@pytest.mark.parametrize("mode,start,end,zone,expected_start,expected_end", [
    ("previous_month", "2024-03-15", "2024-04-15", "UTC", "2024-02-01T00:00:00+00:00", "2024-03-01T00:00:00+00:00"),
    ("previous_quarter", "2024-01-20", "2024-02-20", "UTC", "2023-10-01T00:00:00+00:00", "2024-01-01T00:00:00+00:00"),
    ("previous_year", "2024-08-20", "2024-09-20", "UTC", "2023-01-01T00:00:00+00:00", "2024-01-01T00:00:00+00:00"),
    ("year_over_year", "2024-02-29", "2024-03-01", "UTC", "2023-02-28T00:00:00+00:00", "2023-03-01T00:00:00+00:00"),
    ("previous_month", "2024-04-15", "2024-05-15", "America/New_York", "2024-03-01T05:00:00+00:00", "2024-04-01T04:00:00+00:00"),
])
def test_calendar_comparisons_have_exact_timezone_and_leap_provenance(mode, start, end, zone, expected_start, expected_end):
    metric = MetricConfig(**{**config(), "comparison_mode": mode, "period_start": start, "period_end": end, "timezone": zone})
    frame = pd.DataFrame({"date": [expected_start, expected_end], "value": [7, 11]})
    result = metric_result(frame, metric, [])
    period = result["period"]
    assert period["previous_start_utc"] == expected_start
    assert period["previous_end_utc"] == expected_end
    assert period["comparison_mode"] == mode
    assert period["comparison_label"]
    assert result["previous"]["value"] == 7
    assert result["provenance"]["comparison"] == period


def test_default_comparison_preserves_elapsed_duration_across_dst():
    result = metric_result(pd.DataFrame({"date": ["2024-03-10"], "value": [1]}), MetricConfig(**{**config(), "period_start": "2024-03-10", "period_end": "2024-03-11", "timezone": "America/New_York"}), [])
    assert result["period"]["previous_start_utc"] == "2024-03-09T06:00:00+00:00"
    assert result["period"]["comparison_mode"] == "previous_period"


def test_edit_workflow_versions_conflict_immutable_runs_and_legacy_rename(business):
    client, store = business
    identifier = dataset(store)
    saved = workflow(client, identifier)
    wid = saved["id"]
    assert saved["definition_revision"] == 1
    assert client.get(f"/api/business/workflows/{wid}").json() == saved
    run = client.post(f"/api/business/workflows/{wid}/run", json={}).json()
    edited = client.patch(f"/api/business/workflows/{wid}", json={"expected_revision": 1, "question": "Changed?", "findings": ["Verified"], "config": {"metrics": config(comparison_mode="previous_month")}})
    assert edited.status_code == 200, edited.text
    assert edited.json()["definition_revision"] == 2
    assert edited.json()["version"] == saved["version"]
    assert client.patch(f"/api/business/workflows/{wid}", json={"expected_revision": 1, "question": "Lost update"}).status_code == 409
    assert client.patch(f"/api/business/workflows/{wid}", json={"question": "Missing revision"}).status_code == 409
    assert client.patch(f"/api/business/workflows/{wid}", json={"name": "Renamed"}).status_code == 200
    versions = client.get(f"/api/business/workflows/{wid}/versions").json()
    assert [row["definition_revision"] for row in versions] == [3, 2, 1]
    assert versions[-1] == saved
    assert client.get("/api/business/runs").json()[0] == run
    assert run["definition_revision"] == 1
    assert client.patch(f"/api/business/workflows/{wid}", json={"expected_revision": 3, "config": {"metrics": {**config(), "value_column": "absent"}}}).status_code == 422
    assert client.get(f"/api/business/workflows/{wid}").json()["definition_revision"] == 3


def test_quality_gate_persists_failed_evidence_and_compares_runs(business):
    client, store = business
    identifier = dataset(store)
    saved = workflow(client, identifier)
    left = client.post(f"/api/business/workflows/{saved['id']}/run", json={}).json()
    update = {"expected_revision": 1, "config": {"metrics": config(), "quality": {"rules": [{"kind": "range", "column": "value", "min": 0}]}, "gate_on_quality": True}, "findings": ["Investigate negative amount"]}
    assert client.patch(f"/api/business/workflows/{saved['id']}", json=update).status_code == 200
    right = client.post(f"/api/business/workflows/{saved['id']}/run", json={}).json()
    assert right["quality_gate"] == {"enabled": True, "passed": False, "blocked": True}
    assert right["result"]["quality_gate"] == right["quality_gate"]
    assert right["result"]["quality"]["rules"][0]["failure_count"] == 1
    comparison = client.get("/api/business/runs/compare", params={"left_id": left["id"], "right_id": right["id"]})
    assert comparison.status_code == 200, comparison.text
    result = comparison.json()
    assert result["delta_label"] == "Right minus left"
    assert set(result["diffs"]) == {"configuration", "sources", "metrics", "exclusions", "quality", "notes"}
    assert result["diffs"]["configuration"]
    assert result["diffs"]["quality"]
    assert result["diffs"]["notes"]
    assert left["quality_gate"] == {"enabled": False, "passed": True, "blocked": False}


def test_full_exception_csv_reuses_rules_preserves_ids_and_checks_reference_versions(business):
    client, store = business
    identifier = dataset(store, "id,value,Failed rules\n" + "".join(f"{number:03},-1,source\n" for number in range(20)))
    reference = dataset(store, "id\n999\n")
    body = {"dataset_id": identifier, "rules": [{"kind": "range", "column": "value", "min": 0}, {"kind": "foreign_key", "column": "id", "reference_dataset_id": reference, "reference_column": "id"}]}
    evidence = client.post("/api/business/quality", json=body).json()
    assert evidence["rules"][0]["failure_count"] == 20
    response = client.post("/api/business/quality/exceptions", json=body)
    assert response.status_code == 200, response.text
    rows = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert len(rows) == 20
    assert rows[0]["id"] == "000"
    assert rows[0]["Failed rules"] == "source"
    assert "range" in rows[0]["Failed rules (2)"] and "foreign_key" in rows[0]["Failed rules (2)"]
    saved = workflow(client, identifier, config={"quality": {"rules": body["rules"]}, "gate_on_quality": True})
    run = client.post(f"/api/business/workflows/{saved['id']}/run", json={}).json()
    assert client.get(f"/api/business/runs/{run['id']}/exceptions").status_code == 200
    store.clean(store.path(reference), Cleaning(operation="convert", column="id", dtype="text", confirmed=True))
    assert client.get(f"/api/business/runs/{run['id']}/exceptions").status_code == 409
    assert client.post("/api/business/quality/exceptions", json={**body, "expected_versions": {identifier: "original", reference: "original"}}).status_code == 409


def test_workflow_routes_are_tenant_scoped(business):
    client, store = business
    identifier = dataset(store)
    saved = workflow(client, identifier)
    run = client.post(f"/api/business/workflows/{saved['id']}/run", json={}).json()
    token = workspace_user.set({"id": "other", "role": "analyst"})
    try:
        assert client.get(f"/api/business/workflows/{saved['id']}").status_code == 404
        assert client.get(f"/api/business/workflows/{saved['id']}/versions").status_code == 404
        assert client.get("/api/business/runs/compare", params={"left_id": run["id"], "right_id": run["id"]}).status_code == 404
        assert client.get(f"/api/business/runs/{run['id']}/exceptions").status_code == 404
    finally:
        workspace_user.reset(token)


def test_legacy_rename_keeps_saved_definition_when_source_is_deleted(business):
    client, store = business
    identifier = dataset(store)
    saved = workflow(client, identifier)
    store.path(identifier).rename(store.root / f"removed-{identifier}")
    renamed = client.patch(f"/api/business/workflows/{saved['id']}", json={"name": "Archived workflow"})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["version"] == saved["version"]
    assert renamed.json()["definition_revision"] == 2


def test_deleted_run_source_requires_new_quality_check(business):
    client, store = business
    identifier = dataset(store)
    saved = workflow(client, identifier, config={"quality": {"rules": [{"kind": "range", "column": "value", "min": 0}]}})
    run = client.post(f"/api/business/workflows/{saved['id']}/run", json={}).json()
    store.path(identifier).rename(store.root / f"removed-{identifier}")
    assert client.get(f"/api/business/runs/{run['id']}/exceptions").status_code == 409


def test_numeric_metric_source_and_exclusion_run_differences(business):
    client, store = business
    left_source = dataset(store)
    right_source = dataset(store, "date,value,id\n2024-03-01,15,001\nbad,8,002\n")
    saved = workflow(client, left_source)
    left = client.post(f"/api/business/workflows/{saved['id']}/run", json={}).json()
    assert client.patch(f"/api/business/workflows/{saved['id']}", json={"expected_revision": 1, "dataset_id": right_source, "recommendations": ["Check date"], "limitations": "Invalid date excluded"}).status_code == 200
    right = client.post(f"/api/business/workflows/{saved['id']}/run", json={}).json()
    response = client.get("/api/business/runs/compare", params={"left_id": left["id"], "right_id": right["id"]})
    differences = response.json()["diffs"]
    value = next(change for change in differences["metrics"] if change["path"] == "metrics.current.value")
    assert value["left"] == 4 and value["right"] == 15 and value["delta"] == 11
    assert next(change for change in differences["exclusions"] if change["path"] == "metrics.invalid_date")["delta"] == 1
    assert differences["sources"] and differences["notes"]


@pytest.mark.parametrize("patch", [{}, {"name": None}, {"name": "   "}, {"config": None}, {"findings": None}])
def test_invalid_workflow_edits_return_actionable_validation(business, patch):
    client, store = business
    saved = workflow(client, dataset(store))
    response = client.patch(f"/api/business/workflows/{saved['id']}", json=patch)
    assert response.status_code == 422, response.text


def test_workflow_job_freezes_gate_revision_and_notes_before_edit(business, monkeypatch):
    from api.operations import build_router
    from core.jobs import JobManager
    from test_accounts_jobs import wait_status
    client, store = business
    identifier = dataset(store)
    saved = workflow(client, identifier, config={"quality": {"rules": [{"kind": "range", "column": "value", "min": 0}]}, "gate_on_quality": True})
    app = FastAPI()
    app.include_router(build_router(store))
    operations = TestClient(app)
    manager = JobManager(max_workers=1, max_active_per_root=3)
    started, release = threading.Event(), threading.Event()

    def blocker(event, progress):
        started.set()
        release.wait(10)
        return {}

    root = store.root / ".system"
    manager.submit(root, "blocker", blocker)
    assert started.wait(2)
    monkeypatch.setattr("api.operations.jobs.submit", manager.submit)
    try:
        response = operations.post("/api/jobs", json={"kind": "workflow", "dataset_id": identifier, "workflow_id": saved["id"]})
        assert response.status_code == 202, response.text
        assert client.patch(f"/api/business/workflows/{saved['id']}", json={"expected_revision": 1, "config": {"metrics": config()}, "findings": ["After queue"]}).status_code == 200
        release.set()
        job = wait_status(manager, root, response.json()["id"], {"succeeded", "failed"})
        assert job["status"] == "succeeded", job
        run = job["result"]["workflow_run"]
        assert run["quality_gate"]["blocked"] is True
        assert run["definition_revision"] == 1
        assert run["findings"] == []
        assert job["metadata"]["workflow"]["config"]["gate_on_quality"] is True
    finally:
        release.set()
        manager.executor.shutdown(wait=True)
