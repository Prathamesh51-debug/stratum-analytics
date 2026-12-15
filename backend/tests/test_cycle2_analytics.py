"""Second-cycle analytics regressions; all source data lives in pytest's disposable store."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from services.datasets import DatasetStore, read_csv


@pytest.fixture
def analytics(tmp_path):
    from api.business import build_router
    from api.operations import build_router as operations_router
    store = DatasetStore(tmp_path)
    app = FastAPI()
    app.include_router(build_router(store))
    app.include_router(operations_router(store))
    return TestClient(app), store


def upload(store, csv):
    return store.create("cycle2.csv", csv.encode())["id"]


def metric_config(**overrides):
    return {"date_column": "date", "value_column": "amount", "period_start": "2026-01-01",
            "period_end": "2026-02-01", **overrides}


def test_materialized_join_preserves_nonkey_lexical_fields(analytics):
    client, store = analytics
    left = upload(store, "id,account,amount\na,1.00,10.00\nb,1.0,20.00\n")
    right = upload(store, "id,external_id\na,9007199254740993.0\nb,9007199254740992.0\n")
    response = client.post("/api/business/join", json={"left_dataset_id": left,
        "right_dataset_id": right, "left_key": "id", "right_key": "id", "confirmed": True,
        "left_version": "original", "right_version": "original"})
    assert response.status_code == 200, response.text
    result = response.json()
    joined = read_csv(store.path(result["dataset"]["id"]) / "working.csv")
    assert joined["account"].tolist() == ["1.00", "1.0"]
    assert joined["right.external_id"].tolist() == ["9007199254740993.0", "9007199254740992.0"]
    assert joined["amount"].tolist() == ["10.00", "20.00"]
    assert result["reconciliation"]["amount"]["source_sum"] == 30
    assert result["reconciliation"]["amount"]["result_sum"] == 30


@pytest.mark.parametrize("override", [{"column_mapping": {"date": "other"}},
    {"period_start": "2026-01-01"}, {"period_end": "2026-02-01"},
    {"workflow_id": "11111111-1111-1111-1111-111111111111"}])
def test_report_jobs_reject_workflow_only_arguments(analytics, monkeypatch, override):
    from api import operations
    client, store = analytics
    identifier = upload(store, "date,amount\n2026-01-01,10\n")
    # Submission would start a PDF worker; keep queueing inert while testing argument validation.
    monkeypatch.setattr(operations.jobs, "submit", lambda *args, **kwargs: {"status": "queued"})
    response = client.post("/api/jobs", json={"kind": "report", "dataset_id": identifier, **override})
    assert response.status_code == 422, response.text


@pytest.mark.parametrize("background", [False, True])
def test_quality_only_workflow_rejects_ignored_period_override(analytics, monkeypatch, background):
    from api import operations
    client, store = analytics
    identifier = upload(store, "id\na\n")
    response = client.post("/api/business/workflows", json={"dataset_id": identifier,
        "name": "Required ID", "config": {"quality": {"rules": [{"kind": "required", "column": "id"}]}}})
    assert response.status_code == 201, response.text
    workflow = response.json()
    if background:
        monkeypatch.setattr(operations.jobs, "submit", lambda *args, **kwargs: {"status": "queued"})
        response = client.post("/api/jobs", json={"kind": "workflow", "dataset_id": identifier,
            "workflow_id": workflow["id"], "period_start": "2026-01-01"})
    else:
        response = client.post(f"/api/business/workflows/{workflow['id']}/run", json={"period_end": "2026-02-01"})
    assert response.status_code == 422, response.text
    assert client.get("/api/business/runs").json() == []


def test_cohorts_include_activity_before_nanosecond_exclusive_end(analytics):
    client, store = analytics
    identifier = upload(store, "date,customer\n2026-01-01,a\n2026-02-01T00:00:00Z,a\n2026-02-01T00:00:00Z,b\n")
    response = client.post("/api/business/cohorts", json={"dataset_id": identifier,
        **metric_config(value_column=None, entity_column="customer", aggregation="count",
                        period_end="2026-02-01T00:00:00.000000001Z")})
    assert response.status_code == 200, response.text
    cohorts = response.json()["cohorts"]
    assert [row["cohort"] for row in cohorts] == ["2026-01", "2026-02"]
    assert [row["active_customers"] for row in cohorts[0]["retention"]] == [1, 1]
    assert cohorts[1]["retention"][0]["active_customers"] == 1
    assert cohorts[0]["retention"][1]["observation_end_utc"] == "2026-02-01T00:00:00.000000001+00:00"
