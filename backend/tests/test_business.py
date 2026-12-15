import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from services.datasets import DatasetStore


@pytest.fixture
def business(tmp_path):
    from api.business import build_router
    store = DatasetStore(tmp_path)
    app = FastAPI()
    app.include_router(build_router(store))
    return TestClient(app), store


def dataset(store, csv):
    return store.create("data.csv", csv.encode())["id"]


def test_join_predicts_duplicates_excludes_nulls_and_requires_consent(business):
    client, store = business
    left = dataset(store, "id,value\na,10\na,20\n,30\nb,40\n")
    right = dataset(store, "id,value\na,x\na,y\n,z\nc,w\n")
    body = dict(left_dataset_id=left, right_dataset_id=right, left_key="id", right_key="id", how="left")
    preview = client.post("/api/business/join/preview", json=body)
    assert preview.status_code == 200, preview.text
    result = preview.json()
    assert result["predicted_rows"] == 6
    assert result["cardinality"] == "many_to_many"
    assert result["left_unmatched_rows"] == 2
    assert result["reconciliation"]["value"]["source_sum"] == 100
    assert result["reconciliation"]["value"]["result_sum"] == 130
    assert len(set(result["columns"])) == len(result["columns"])
    assert client.post("/api/business/join", json=body).status_code == 409
    body.update(confirmed=True, left_version="original", right_version="original")
    assert client.post("/api/business/join", json=body).status_code == 409
    materialized = client.post("/api/business/join", json={**body, "allow_many_to_many": True})
    assert materialized.status_code == 200, materialized.text
    assert materialized.json()["result_rows"] == 6
    assert materialized.json()["dataset"]["provenance"]["operation"] == "join"


def test_metrics_filter_invalids_compare_and_keep_full_segment_denominator(business):
    client, store = business
    source = dataset(store, "date,value,customer,segment,status\n2026-01-01,50,a,X,paid\n2026-01-03,100,a,X,paid\n2026-01-04,200,b,Y,paid\n2026-01-04,1000,c,X,cancelled\n2026-01-04,oops,d,X,paid\nbad,400,e,X,paid\n")
    body = dict(dataset_id=source, date_column="date", value_column="value", entity_column="customer",
                segment_column="segment", status_column="status", allowed_statuses=["paid"],
                period_start="2026-01-03", period_end="2026-01-05", timezone="UTC")
    response = client.post("/api/business/metrics", json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["current"]["value"] == 300
    assert result["previous"]["value"] == 50
    assert result["difference"] == 250
    assert result["percent_change"] == 500
    assert result["exclusions"]["invalid_numeric"] == 1
    assert result["exclusions"]["invalid_date"] == 1
    assert result["exclusions"]["status"] == 1
    assert result["segments"][0]["contribution_percent"] == pytest.approx(100 / 3)
    assert result["provenance"]["sources"][0]["version"] == "original"


def test_timezone_boundaries_and_zero_comparison(business):
    client, store = business
    source = dataset(store, "date,value\n2026-01-01T18:29:59Z,5\n2026-01-01T18:30:00Z,10\n2026-01-02T18:30:00Z,30\n")
    response = client.post("/api/business/metrics", json=dict(dataset_id=source, date_column="date", value_column="value",
                           timezone="Asia/Kolkata", period_start="2026-01-02", period_end="2026-01-03"))
    assert response.status_code == 200, response.text
    assert response.json()["current"]["value"] == 10
    assert response.json()["previous"]["value"] == 5
    assert response.json()["period"]["start_utc"] == "2026-01-01T18:30:00+00:00"


def test_cohorts_unique_customers_and_observable_months(business):
    client, store = business
    source = dataset(store, "date,customer\n2026-01-01,a\n2026-01-02,a\n2026-01-03,b\n2026-02-01,a\n2026-02-02,c\n2026-03-01,b\n")
    response = client.post("/api/business/cohorts", json=dict(dataset_id=source, date_column="date", entity_column="customer",
                           aggregation="count", period_start="2026-01-01", period_end="2026-04-01"))
    assert response.status_code == 200, response.text
    cohorts = response.json()["cohorts"]
    assert cohorts[0]["size"] == 2
    assert [cell["active_customers"] for cell in cohorts[0]["retention"]] == [2, 1, 1]
    assert cohorts[0]["retention"][1]["retention_percent"] == 50


def test_quality_saved_definitions_and_immutable_workflow_run(business):
    client, store = business
    reference = dataset(store, "id\na\n")
    source = dataset(store, "date,value,id\n2026-01-01,10,a\nbad,-1,a\n2026-01-02,100,b\n2026-01-03,,\n")
    rules = [dict(kind="required", column="id"), dict(kind="unique", column="id"),
             dict(kind="range", column="value", min=0, max=50), dict(kind="date", column="date"),
             dict(kind="foreign_key", column="id", reference_dataset_id=reference, reference_column="id")]
    response = client.post("/api/business/quality", json=dict(dataset_id=source, rules=rules))
    assert response.status_code == 200, response.text
    assert [row["failure_count"] for row in response.json()["rules"]] == [1, 2, 3, 1, 1]
    config = dict(date_column="date", value_column="value", period_start="2026-01-01", period_end="2026-02-01")
    definition = client.post("/api/business/definitions", json=dict(dataset_id=source, name="Revenue", config=config))
    assert definition.status_code == 201, definition.text
    assert definition.json()["version"] == "original"
    assert len(client.get("/api/business/definitions", params={"dataset_id": source}).json()) == 1
    workflow = client.post("/api/business/workflows", json=dict(dataset_id=source, name="Monthly", config={"metrics": config}))
    assert workflow.status_code == 201, workflow.text
    workflow_id = workflow.json()["id"]
    run = client.post(f"/api/business/workflows/{workflow_id}/run", json={})
    assert run.status_code == 201, run.text
    assert run.json()["result"]["metrics"]["current"]["value"] == 110
    alternate = dataset(store, "x,y\na,1\n")
    assert client.post(f"/api/business/workflows/{workflow_id}/run", json={"dataset_id": alternate}).status_code == 422
    assert client.get("/api/business/runs").json()[0] == run.json()


def test_join_rejects_stale_versions_and_oversized_output(business):
    client, store = business
    left = dataset(store, "id,value\na,1\n")
    right = dataset(store, "id,label\na,x\n")
    body = dict(left_dataset_id=left, right_dataset_id=right, left_key="id", right_key="id",
                confirmed=True, left_version="stale", right_version="original")
    assert client.post("/api/business/join", json=body).status_code == 409
    large = dataset(store, "id\n" + "a\n" * 450)
    response = client.post("/api/business/join/preview", json={**body, "left_dataset_id": large,
                           "right_dataset_id": large, "left_version": None})
    assert response.status_code == 422
    assert response.json()["detail"]["predicted_rows"] == 202500


def test_inner_join_warns_when_matching_rows_multiply_even_if_other_rows_drop(business):
    client, store = business
    left = dataset(store, "id,value\na,10\nb,20\nc,30\n")
    right = dataset(store, "id,label\na,x\na,y\n")
    response = client.post("/api/business/join/preview", json=dict(left_dataset_id=left, right_dataset_id=right,
                           left_key="id", right_key="id", how="inner"))
    assert response.status_code == 200, response.text
    assert response.json()["predicted_rows"] == 2
    assert response.json()["warnings"]


def test_workflow_column_mapping_and_tenant_local_saved_state(business, tmp_path):
    client, store = business
    source = dataset(store, "date,value\n2026-01-01,10\n")
    alternate = dataset(store, "day,amount\n2026-01-01,42\n")
    config = dict(date_column="date", value_column="value", period_start="2026-01-01", period_end="2026-02-01")
    workflow = client.post("/api/business/workflows", json=dict(dataset_id=source, name="Revenue", config={"metrics": config})).json()
    response = client.post(f"/api/business/workflows/{workflow['id']}/run", json=dict(dataset_id=alternate,
                           column_mapping={"date": "day", "value": "amount"}))
    assert response.status_code == 201, response.text
    assert response.json()["result"]["metrics"]["current"]["value"] == 42
    next_month = dataset(store, "day,amount\n2026-02-01,70\n")
    repeated = client.post(f"/api/business/workflows/{workflow['id']}/run", json=dict(
        dataset_id=next_month, column_mapping={"date": "day", "value": "amount"},
        period_start="2026-02-01", period_end="2026-03-01"))
    assert repeated.status_code == 201
    assert repeated.json()["result"]["metrics"]["current"]["value"] == 70
    assert client.get("/api/business/workflows").json()[0]["config"]["metrics"]["date_column"] == "date"
    store.root = tmp_path / "other-tenant"
    assert client.get("/api/business/workflows").json() == []
    assert client.get("/api/business/runs").json() == []
    assert client.post(f"/api/business/workflows/{workflow['id']}/run", json={}).status_code == 404


def test_zero_denominator_and_strict_numbers(business):
    client, store = business
    source = dataset(store, 'date,value\n2026-01-01,0\n2026-01-02,"1,000"\n2026-01-02,10\n2026-01-02,inf\n')
    response = client.post("/api/business/metrics", json=dict(dataset_id=source, date_column="date", value_column="value",
                           period_start="2026-01-02", period_end="2026-01-03"))
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["current"]["value"] == 10
    assert result["percent_change"] is None
    assert result["exclusions"]["invalid_numeric"] == 2


def test_cohort_denominator_excludes_future_entities_in_partial_month(business):
    client, store = business
    source = dataset(store, "date,customer\n2026-01-01,a\n2026-01-25,b\n")
    response = client.post("/api/business/cohorts", json=dict(dataset_id=source, date_column="date", entity_column="customer",
                           aggregation="count", period_start="2026-01-01", period_end="2026-01-15"))
    assert response.status_code == 200, response.text
    assert response.json()["cohorts"][0]["size"] == 1


def test_quality_uses_lexical_values_and_reports_missing_reference(business):
    client, store = business
    source = dataset(store, "id,value\na,1\nb,\n")
    response = client.post("/api/business/quality", json=dict(dataset_id=source,
                           rules=[dict(kind="allowed", column="value", allowed_values=["1"])]))
    assert response.status_code == 200, response.text
    assert response.json()["rules"][0]["failure_count"] == 1
    response = client.post("/api/business/quality", json=dict(dataset_id=source, rules=[dict(kind="foreign_key", column="id",
                           reference_dataset_id="00000000-0000-0000-0000-000000000000", reference_column="id")]))
    assert response.status_code == 404


def test_metric_filters_mixed_currencies_explicitly(business):
    client, store = business
    identifier = dataset(store, "date,value,currency\n2026-01-01,10,USD\n2026-01-01,1000,INR\n")
    response = client.post("/api/business/metrics", json={
        "dataset_id": identifier, "date_column": "date", "value_column": "value",
        "currency_column": "currency", "currency": "USD",
        "period_start": "2026-01-01", "period_end": "2026-02-01",
    })
    assert response.status_code == 200
    assert response.json()["current"]["value"] == 10
    assert response.json()["exclusions"]["currency"] == 1
