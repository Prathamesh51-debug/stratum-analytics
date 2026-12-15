import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.sql_workspace import build_router
from services.datasets import DatasetStore


@pytest.mark.skipif(not os.getenv("EDA_TEST_POSTGRES_DSN"), reason="Set EDA_TEST_POSTGRES_DSN to test a live PostgreSQL server")
def test_live_postgres_readonly_and_window_query(tmp_path, monkeypatch):
    monkeypatch.setenv("EDA_POSTGRES_DSN", os.environ["EDA_TEST_POSTGRES_DSN"])
    app = FastAPI()
    app.include_router(build_router(DatasetStore(tmp_path)))
    client = TestClient(app)
    response = client.post("/api/sql/connection/test", json={})
    assert response.status_code == 200, response.text
    assert response.json() == {"connected": True, "read_only": True}
    response = client.post("/api/sql/query", json={
        "source": "postgres",
        "query": "WITH sales AS (SELECT * FROM (VALUES ('A',10),('B',20)) AS t(category,revenue)) SELECT category, revenue, SUM(revenue) OVER () AS total FROM sales ORDER BY category",
        "materialize": True,
    })
    assert response.status_code == 200, response.text
    assert response.json()["rows"] == [{"category": "A", "revenue": 10, "total": 30}, {"category": "B", "revenue": 20, "total": 30}]
    assert "provenance" in response.json()["dataset"]
    assert client.post("/api/sql/query", json={"source": "postgres", "query": "DELETE FROM sales"}).status_code == 422
    assert client.get("/api/sql/schema", params={"source": "postgres"}).status_code == 200
