"""Adversarial regressions for reproducible analytics and saved workflows."""
import threading
from contextlib import contextmanager

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from services.business import BusinessService
from services.datasets import DatasetStore, Cleaning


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
    return store.create("adversarial.csv", csv.encode())["id"]


def metric_config(**overrides):
    return {"date_column": "date", "value_column": "amount", "period_start": "2026-01-01",
            "period_end": "2026-02-01", **overrides}


@pytest.mark.parametrize("csv,want", [
    ("date,amount\n2026-01-01,9223372036854775807\n2026-01-02,1\n", 9223372036854775808),
    ("date,amount\n2026-01-01,1e16\n2026-01-02,1\n2026-01-03,-1e16\n", 1),
])
def test_financial_sum_never_wraps_or_discards_small_net_amounts(analytics, csv, want):
    client, store = analytics
    identifier = upload(store, csv)
    response = client.post("/api/business/metrics", json={"dataset_id": identifier, **metric_config(segment_column="date")})
    assert response.status_code == 200, response.text
    assert response.json()["current"]["value"] == want
    assert sum(segment["value"] for segment in response.json()["segments"]) == pytest.approx(want, abs=2)


@pytest.mark.parametrize("segment", [None, "date", "amount"])
def test_large_finite_mean_does_not_overflow(analytics, segment):
    client, store = analytics
    identifier = upload(store, "date,amount\n2026-01-01,1e308\n2026-01-02,1e308\n")
    response = client.post("/api/business/metrics", json={"dataset_id": identifier, **metric_config(aggregation="mean", segment_column=segment)})
    assert response.status_code == 200, response.text
    assert response.json()["current"]["value"] == 1e308
    if segment:
        assert [row["contribution_percent"] for row in response.json()["segments"]] == ([100] if segment == "amount" else [50, 50])


def test_cohort_entity_ids_preserve_uploaded_lexical_identity(analytics):
    client, store = analytics
    identifier = upload(store, "date,customer\n2026-01-01,1.00\n2026-01-01,1.0\n")
    response = client.post("/api/business/cohorts", json={"dataset_id": identifier,
        **metric_config(value_column=None, entity_column="customer", aggregation="count")})
    assert response.status_code == 200, response.text
    assert response.json()["cohorts"][0]["size"] == 2


def test_job_rejects_empty_period_override_as_validation_error(analytics):
    client, store = analytics
    identifier = upload(store, "date,amount\n2026-01-01,10\n")
    workflow = save_workflow(client, identifier)
    response = client.post("/api/jobs", json={"kind": "workflow", "dataset_id": identifier,
        "workflow_id": workflow["id"], "period_start": ""})
    assert response.status_code == 422


@pytest.mark.parametrize("typo", [{"period_strat": "2026-02-01"}, {"column_mappng": {"date": "day"}}])
def test_job_rejects_unknown_override_fields_instead_of_silently_ignoring_them(analytics, monkeypatch, typo):
    from api import operations
    client, store = analytics
    identifier = upload(store, "date,amount\n2026-01-01,10\n")
    workflow = save_workflow(client, identifier)
    # Avoid starting background work when exercising the previously accepted invalid request.
    monkeypatch.setattr(operations.jobs, "submit", lambda *args, **kwargs: {"status": "queued"})
    response = client.post("/api/jobs", json={"kind": "workflow", "dataset_id": identifier,
        "workflow_id": workflow["id"], **typo})
    assert response.status_code == 422, response.text
    assert response.json()["detail"][0]["type"] == "extra_forbidden"


def test_quality_allowed_values_preserve_uploaded_lexical_identity(analytics):
    client, store = analytics
    identifier = upload(store, "code\n1.00\n1.0\n")
    response = client.post("/api/business/quality", json={"dataset_id": identifier,
        "rules": [{"kind": "allowed", "column": "code", "allowed_values": ["1.00"]}]})
    assert response.status_code == 200, response.text
    assert response.json()["rules"][0]["failure_count"] == 1
    assert response.json()["rules"][0]["samples"][0]["code"] == "1.0"


def test_partial_month_retention_is_explicitly_marked(analytics):
    client, store = analytics
    identifier = upload(store, "date,customer\n2026-01-01,a\n2026-01-20,b\n2026-02-01,a\n")
    response = client.post("/api/business/cohorts", json={"dataset_id": identifier,
        **metric_config(value_column=None, entity_column="customer", aggregation="count", period_start="2026-01-15", period_end="2026-02-15")})
    assert response.status_code == 200, response.text
    cells = response.json()["cohorts"][0]["retention"]
    assert [cell["partial_period"] for cell in cells] == [True, True]
    assert cells[0]["observation_start_utc"] == "2026-01-15T00:00:00+00:00"
    assert cells[1]["observation_end_utc"] == "2026-02-15T00:00:00+00:00"


@pytest.mark.parametrize("zone,start,end,event,expected_boundary", [
    ("America/Havana", "2020-11-02", "2020-12-02", "2020-11-02T13:00:00Z", None),
    ("Asia/Amman", "2011-04-02", "2011-05-02", "2011-04-02T13:00:00Z", None),
    ("America/Havana", "2020-10-02", "2020-11-02", "2020-10-03T13:00:00Z", "2020-11-01T04:00:00+00:00"),
    ("Asia/Amman", "2011-03-02", "2011-04-02", "2011-03-03T13:00:00Z", "2011-03-31T22:00:00+00:00"),
])
def test_cohort_month_boundaries_use_first_valid_instant_during_dst(analytics, zone, start, end, event, expected_boundary):
    client, store = analytics
    identifier = upload(store, f"date,customer\n{event},x\n")
    response = client.post("/api/business/cohorts", json={"dataset_id": identifier,
        **metric_config(value_column=None, entity_column="customer", aggregation="count", timezone=zone,
                        period_start=start, period_end=end)})
    assert response.status_code == 200, response.text
    cells = response.json()["cohorts"][0]["retention"]
    assert len(cells) == 2
    if expected_boundary is not None:
        assert cells[0]["observation_end_utc"] == expected_boundary
        assert cells[1]["observation_start_utc"] == expected_boundary


def save_workflow(client, identifier, **overrides):
    response = client.post("/api/business/workflows", json={"dataset_id": identifier,
        "name": "Monthly", "config": {"metrics": metric_config()}, **overrides})
    assert response.status_code == 201, response.text
    return response.json()


def test_workflow_rename_delete_preserves_historical_run(analytics):
    client, store = analytics
    identifier = upload(store, "date,amount\n2026-01-01,10\n")
    workflow = save_workflow(client, identifier)
    run = client.post(f"/api/business/workflows/{workflow['id']}/run", json={}).json()
    renamed = client.patch(f"/api/business/workflows/{workflow['id']}", json={"name": " Revenue "})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == "Revenue"
    assert client.patch(f"/api/business/workflows/{workflow['id']}", json={"name": "  "}).status_code == 422
    assert client.delete(f"/api/business/workflows/{workflow['id']}").status_code == 204
    assert client.get("/api/business/workflows").json() == []
    assert client.post(f"/api/business/workflows/{workflow['id']}/run", json={}).status_code == 404
    assert client.get("/api/business/runs").json() == [run]


@pytest.mark.parametrize("override", [{"column_mapping": {"ammount": "amount"}}, {"period_start": ""}])
def test_workflow_rejects_unused_mapping_and_empty_period_override(analytics, override):
    client, store = analytics
    identifier = upload(store, "date,amount\n2026-01-01,10\n")
    workflow = save_workflow(client, identifier)
    route = f"/api/business/workflows/{workflow['id']}/run"
    assert client.post(route, json=override).status_code == 422
    assert client.get("/api/business/runs").json() == []


def test_queued_workflow_rejects_changed_reference_dataset(analytics, monkeypatch):
    from api import operations
    client, store = analytics
    identifier = upload(store, "date,amount,id\n2026-01-01,10,a\n")
    reference = upload(store, "id\na\na\n")
    workflow = save_workflow(client, identifier, config={"quality": {"rules": [{
        "kind": "foreign_key", "column": "id", "reference_dataset_id": reference, "reference_column": "id"}]}})
    captured = {}
    def queue(root, kind, work, metadata=None):
        captured.update(work=work, metadata=metadata)
        return {"status": "queued"}
    monkeypatch.setattr(operations.jobs, "submit", queue)
    response = client.post("/api/jobs", json={"kind": "workflow", "dataset_id": identifier, "workflow_id": workflow["id"]})
    assert response.status_code == 202, response.text
    with store.lock(reference):
        store.clean(store.path(reference), Cleaning(operation="duplicates", confirmed=True))
    with pytest.raises(Exception) as failure:
        captured["work"](threading.Event(), lambda *args: None)
    assert getattr(failure.value, "status_code", None) == 409
    assert client.get("/api/business/runs").json() == []


def test_queued_report_cannot_change_source_between_check_and_calculation(analytics, monkeypatch):
    from api import operations
    client, store = analytics
    identifier = upload(store, "date,amount\n2026-01-01,10\n2026-01-01,10\n")
    captured, mutation_finished = {}, threading.Event()
    threads = []
    def queue(root, kind, work, metadata=None):
        captured.update(work=work)
        return {"status": "queued"}
    monkeypatch.setattr(operations.jobs, "submit", queue)
    monkeypatch.setattr(operations, "make_report", lambda *args: None)
    assert client.post("/api/jobs", json={"kind": "report", "dataset_id": identifier}).status_code == 202
    def mutate():
        with store.lock(identifier):
            store.clean(store.path(identifier), Cleaning(operation="duplicates", confirmed=True))
        mutation_finished.set()
    def progress(value, message=""):
        if value == .1:
            thread = threading.Thread(target=mutate)
            threads.append(thread)
            thread.start()
            mutation_finished.wait(.2)
    result = captured["work"](threading.Event(), progress)
    for thread in threads:
        thread.join(3)
    assert result["version"] == "original"
    assert mutation_finished.is_set()


def test_queued_workflow_uses_submitted_definition(analytics, monkeypatch):
    from api import operations
    client, store = analytics
    identifier = upload(store, "date,amount\n2026-01-01,10\n")
    workflow = save_workflow(client, identifier)
    captured = {}
    def queue(root, kind, work, metadata=None):
        captured.update(work=work)
        return {"status": "queued"}
    monkeypatch.setattr(operations.jobs, "submit", queue)
    assert client.post("/api/jobs", json={"kind": "workflow", "dataset_id": identifier, "workflow_id": workflow["id"]}).status_code == 202
    # Simulate an administrative update of a saved definition after enqueueing.
    from services.datasets import read_json, write_json
    path = store.root / ".business" / "workflows" / f"{workflow['id']}.json"
    saved = read_json(path)
    saved["config"]["metrics"]["period_start"] = "2026-02-01"
    saved["config"]["metrics"]["period_end"] = "2026-03-01"
    write_json(path, saved)
    run = captured["work"](threading.Event(), lambda *args: None)["workflow_run"]
    assert run["result"]["metrics"]["current"]["value"] == 10


def test_cancelled_workflow_does_not_persist_a_run(analytics, monkeypatch):
    from api import operations
    client, store = analytics
    identifier = upload(store, "date,amount\n2026-01-01,10\n")
    workflow = save_workflow(client, identifier)
    captured, event = {}, threading.Event()
    def queue(root, kind, work, metadata=None):
        captured.update(work=work)
        return {"status": "queued"}
    monkeypatch.setattr(operations.jobs, "submit", queue)
    assert client.post("/api/jobs", json={"kind": "workflow", "dataset_id": identifier, "workflow_id": workflow["id"]}).status_code == 202
    original = BusinessService.execute
    def execute(self, *args):
        result = original(self, *args)
        event.set()
        return result
    monkeypatch.setattr(BusinessService, "execute", execute)
    from core.jobs import JobCancelled
    with pytest.raises(JobCancelled):
        captured["work"](event, lambda *args: None)
    assert client.get("/api/business/runs").json() == []


def test_saved_listing_does_not_deadlock_a_concurrent_snapshot_save(analytics, monkeypatch):
    client, store = analytics
    identifier = upload(store, "date,amount\n2026-01-01,10\n")
    service = BusinessService(store)
    snapshot_held, listing_waits = threading.Event(), threading.Event()
    errors = []
    real_lock = store.lock
    @contextmanager
    def bounded_lock(dataset_id):
        lock = real_lock(dataset_id)
        if threading.current_thread().name == "analytics-lister":
            listing_waits.set()
        if not lock.acquire(timeout=2):
            raise TimeoutError("Dataset and persistence locks were acquired in opposite order")
        try:
            yield
        finally:
            lock.release()
    monkeypatch.setattr(store, "lock", bounded_lock)
    def save():
        try:
            with service.snapshots([identifier]):
                snapshot_held.set()
                assert listing_waits.wait(2)
                service.persist("definitions", {"dataset_id": identifier})
        except Exception as exc:
            errors.append(exc)
    def listing():
        try:
            assert snapshot_held.wait(2)
            service.list_saved("definitions", identifier)
        except Exception as exc:
            errors.append(exc)
    threads = [threading.Thread(target=save), threading.Thread(target=listing, name="analytics-lister")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert not errors, errors
    assert all(not thread.is_alive() for thread in threads)
