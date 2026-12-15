import io

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from main import app, store


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "root", tmp_path)
    monkeypatch.setattr("config.PASSWORD", "")
    monkeypatch.setattr("core.agent.API_KEY", "")
    return TestClient(app)


def login(client, username, password="strong-password-123"):
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text


def test_account_and_dataset_isolation(client):
    setup = client.post("/api/auth/setup", json={"username": "owner", "password": "strong-password-123"})
    assert setup.status_code == 200, setup.text
    users = {}
    for username, role in [("alice", "analyst"), ("bob", "analyst"), ("reader", "viewer")]:
        response = client.post("/api/auth/users", json={"username": username, "password": "strong-password-123", "role": role})
        assert response.status_code == 201
        users[username] = response.json()
    response = client.post("/api/dataset/upload", files={"file": ("owner.csv", b"ID,Amount\n001,42\n")})
    owner_dataset = response.json()["id"]
    shared = client.post(f"/api/auth/users/{users['reader']['id']}/datasets", json={"dataset_id": owner_dataset})
    assert shared.status_code == 201, shared.text
    shared_id = shared.json()["id"]
    client.post("/api/auth/logout")
    login(client, "alice")
    assert client.get(f"/api/dataset/{owner_dataset}/info").status_code == 404
    own = client.post("/api/dataset/upload", files={"file": ("alice.csv", b"a,b\nx,3\n")}).json()["id"]
    assert len(client.get("/api/dataset").json()) == 1
    assert client.post("/api/auth/users", json={"username": "evil", "password": "strong-password-123"}).status_code == 403
    client.post("/api/auth/logout")
    login(client, "bob")
    assert client.get("/api/dataset").json() == []
    assert client.delete(f"/api/dataset/{own}").status_code == 404
    client.post("/api/auth/logout")
    login(client, "reader")
    assert client.get(f"/api/dataset/{shared_id}/info").status_code == 200
    assert client.get(f"/api/dataset/{owner_dataset}/info").status_code == 404
    assert client.delete(f"/api/dataset/{shared_id}").status_code == 403
    assert client.post("/api/dataset/upload", files={"file": ("bad.csv", b"a\n1\n")}).status_code == 403


def test_sql_result_enters_normal_dataset_lifecycle(client):
    identifier = client.post("/api/dataset/upload", files={"file": ("sales.csv", b"Group,Revenue\nA,10\nA,20\nB,5\n")}).json()["id"]
    result = client.post("/api/sql/query", json={
        "source": "uploads", "dataset_ids": [identifier], "query": 'SELECT "Group", SUM(Revenue) AS Total FROM dataset_1 GROUP BY "Group"',
        "materialize": True, "name": "group-totals",
    })
    assert result.status_code == 200, result.text
    dataset = result.json()["dataset"]["id"]
    assert client.get(f"/api/dataset/{dataset}/info").json()["rows"] == 2
    csv = client.get(f"/api/dataset/{dataset}/export/csv").content
    assert pd.read_csv(io.BytesIO(csv)).Total.sum() == 35
    assert result.json()["sources"][0]["version"] == "original"


def test_usage_limits_and_job_report(client, monkeypatch):
    import time
    monkeypatch.setenv("EDA_DAILY_CHAT_LIMIT", "1")
    identifier = client.post("/api/dataset/upload", files={"file": ("sales.csv", b"Revenue\n10\n20\n")}).json()["id"]
    body = {"dataset_id": identifier, "message": "Summarize this dataset"}
    assert client.post("/api/agent/chat", json=body).status_code == 200
    assert client.post("/api/agent/chat", json=body).status_code == 429
    assert client.get("/api/usage").json()["requests"] == 1
    submitted = client.post("/api/jobs", json={"kind": "report", "dataset_id": identifier})
    assert submitted.status_code == 202, submitted.text
    job_id = submitted.json()["id"]
    for _ in range(100):
        result = client.get(f"/api/jobs/{job_id}").json()
        if result["status"] not in {"queued", "running"}:
            break
        time.sleep(.05)
    assert result["status"] == "succeeded", result
    assert result["metadata"]["request"]["dataset_id"] == identifier
    assert client.get(result["result"]["download"]).content.startswith(b"%PDF")


def test_live_evaluation_requires_confirmation_and_key(client):
    assert client.post("/api/evaluation/live", json={}).status_code == 409
    assert client.post("/api/evaluation/live", json={"confirmed": True}).status_code == 503


def test_live_evaluation_uses_verified_artifacts_with_provider_double(client, monkeypatch):
    from core.response_parser import ReplyText
    monkeypatch.setattr("core.agent.API_KEY", "test-only")
    def simulated_provider(analyst, request):
        if "missing" in request.message:
            analyst.run("get_missing_values", {})
        elif "Category" in request.message:
            analyst.run("group_and_aggregate", {"x": "Category", "y": "Revenue"})
        else:
            analyst.run("generate_chart", {"kind": "line", "x": "OrderDate", "y": "Revenue"})
        return ReplyText(summary="Evaluation provider double."), {"input_tokens": 10, "output_tokens": 5}
    monkeypatch.setattr("core.agent.Analyst.openai", simulated_provider)
    response = client.post("/api/evaluation/live", json={"confirmed": True})
    assert response.status_code == 201, response.text
    result = response.json()
    assert result["summary"] == {"passed": 3, "failed": 0, "total": 3}
    assert result["usage"] == {"input_tokens": 30, "output_tokens": 15}
    assert client.get("/api/dataset").json() == []


def test_business_narrative_is_preserved_in_workflow_run_and_pdf(client):
    identifier = client.post("/api/dataset/upload", files={"file": ("sales.csv", b"date,value\n2026-01-01,10\n")}).json()["id"]
    response = client.post("/api/business/workflows", json={
        "dataset_id": identifier, "name": "Revenue investigation",
        "question": "How did revenue change?", "findings": ["Revenue is 10 in this sample."],
        "recommendations": ["Check coverage before comparing."], "limitations": "One observed row.",
        "config": {"metrics": {"date_column": "date", "value_column": "value", "period_start": "2026-01-01", "period_end": "2026-02-01"}},
    })
    assert response.status_code == 201, response.text
    run = client.post(f"/api/business/workflows/{response.json()['id']}/run", json={}).json()
    assert run["question"] == "How did revenue change?"
    assert run["result"]["metrics"]["current"]["value"] == 10
    assert client.post(f"/api/dataset/{identifier}/report").content.startswith(b"%PDF")


def test_authenticated_mutation_rejects_cross_origin(client):
    assert client.post("/api/auth/setup", json={"username": "owner", "password": "strong-password-123"}).status_code == 200
    response = client.post("/api/dataset/upload", files={"file": ("data.csv", b"a\n1\n")},
                           headers={"Origin": "https://unrelated.example"})
    assert response.status_code == 403
    assert client.get("/api/dataset").json() == []


def test_successful_signins_do_not_exhaust_failure_limit(client):
    assert client.post("/api/auth/setup", json={"username": "rate_test_owner", "password": "strong-password-123"}).status_code == 200
    for _ in range(12):
        assert client.post("/api/auth/login", json={"username": "rate_test_owner", "password": "strong-password-123"}).status_code == 200
    for _ in range(10):
        assert client.post("/api/auth/login", json={"username": "rate_test_owner", "password": "wrong-password"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "rate_test_owner", "password": "wrong-password"}).status_code == 429
