import io
import json

import httpx
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from openai import OpenAI

from core.agent import Analyst
from services.datasets import write_json
from main import app, store


CSV = b"Category,Revenue,Date\nHome,10,2025-01-01\nTech,20,2025-02-01\nTech,20,2025-02-01\nHome,,2025-03-01\n"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "root", tmp_path)
    monkeypatch.setattr("core.agent.API_KEY", "")
    return TestClient(app)


def upload(client, content=CSV):
    response = client.post("/api/dataset/upload", files={"file": ("data.csv", content)})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_upload_eda_and_preview(client):
    dataset = upload(client)
    base = f"/api/dataset/{dataset}"
    assert client.get("/api/dataset").json()[0]["id"] == dataset
    assert client.get(base + "/info").json()["rows"] == 4
    eda = client.get(base + "/eda").json()
    assert (eda["quality"]["missing"], eda["quality"]["duplicates"]) == (1, 1)
    assert client.get(base + "/statistics").json()["Revenue"]["mean"] == pytest.approx(50 / 3)
    assert client.get(base + "/quality").json()["duplicates"] == 1
    assert client.get(base + "/preview", params={"search": "tech", "size": 1, "page": 2}).json()["total"] == 2


def test_clean_undo_and_preserve_original(client):
    dataset = upload(client)
    base = f"/api/dataset/{dataset}"
    body = {"operation": "duplicates"}
    assert client.post(base + "/clean", json=body).status_code == 409
    response = client.post(base + "/clean", json={**body, "confirmed": True})
    assert response.json()["after"]["rows"] == 3
    assert (store.root / dataset / "original.csv").read_bytes() == CSV
    assert len(client.get(base + "/cleaning-history").json()) == 1
    assert client.post(base + "/undo", json={"confirmed": True}).status_code == 200
    assert client.get(base + "/info").json()["rows"] == 4


def test_local_analysis_and_exports(client):
    dataset = upload(client)
    base = f"/api/dataset/{dataset}"
    response = client.post("/api/agent/chat", json={
        "dataset_id": dataset, "message": "Show monthly revenue and sales by category"
    })
    assert response.status_code == 200, response.text
    analysis = response.json()
    assert analysis["mode"] == "local"
    charts = client.get(base + "/charts").json()
    assert len(charts) == 2
    assert client.get(charts[0]["data"]["image"]).content.startswith(b"\x89PNG")
    assert len(pd.read_csv(io.BytesIO(client.get(base + "/export/csv").content))) == 4
    assert len(pd.read_excel(io.BytesIO(client.get(base + "/export/excel").content))) == 4
    assert client.post(base + "/report").content.startswith(b"%PDF")
    assert client.post(base + "/clean", json={"operation": "duplicates", "confirmed": True}).status_code == 200
    assert client.get(base + "/charts").json() == []
    assert client.post(base + "/undo", json={"confirmed": True}).status_code == 200
    assert len(client.get(base + "/charts").json()) == 2


def test_isolation_and_deletion(client):
    first = upload(client)
    second = upload(client, b"a,b\nx,3\n")
    assert client.delete(f"/api/dataset/{first}").status_code == 204
    assert not (store.root / first).exists()
    assert client.get(f"/api/dataset/{first}/info").status_code == 404
    assert client.get(f"/api/dataset/{second}/info").json()["rows"] == 1


def test_invalid_upload(client):
    response = client.post("/api/dataset/upload", files={"file": ("empty.csv", b"")})
    assert response.status_code == 422
    assert client.get("/api/dataset").json() == []


def test_production_access_control(client, monkeypatch):
    monkeypatch.setattr("config.PASSWORD", "test-password")
    monkeypatch.setattr("config.USERNAME", "analyst")
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/dataset").status_code == 401
    assert client.get("/api/dataset", auth=("analyst", "wrong")).status_code == 401
    response = client.get("/api/dataset", auth=("analyst", "test-password"))
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert client.get("/api/dataset", headers={"Authorization": "Basic !!!!"}).status_code == 401


@pytest.mark.parametrize("operation", ["mean", "median", "mode", "cap_outliers", "drop_outliers", "convert", "drop_missing"])
def test_cleaning_operations_roundtrip(client, operation):
    content = b"Value,Code\n1,001\n2,002\n3,003\n4,004\n100,005\n,006\n"
    dataset = upload(client, content)
    base = f"/api/dataset/{dataset}"
    result = client.post(base + "/clean", json={
        "operation": operation, "column": "Value", "dtype": "text", "confirmed": True,
    })
    assert result.status_code == 200, result.text
    assert client.get(base + "/eda").status_code == 200
    assert (store.root / dataset / "original.csv").read_bytes() == content
    assert client.post(base + "/undo", json={"confirmed": True}).status_code == 200
    assert client.get(base + "/export/csv").content == content


@pytest.mark.parametrize("kind", ["bar", "line", "area", "pie", "scatter", "histogram", "box", "heatmap"])
def test_all_chart_types(client, kind):
    dataset = upload(client)
    folder = store.path(dataset)
    analyst = Analyst(folder, store.frame(folder))
    result = analyst.run("generate_chart", {
        "kind": kind, "x": "Date" if kind in {"line", "area"} else "Revenue" if kind == "scatter" else "Category",
        "y": "Revenue",
    })
    assert result.get("chart_created"), result
    image = analyst.artifacts[0].data["image"]
    assert client.get(image).content.startswith(b"\x89PNG")


def test_eda_version_changes_with_cleaning(client):
    dataset = upload(client)
    base = f"/api/dataset/{dataset}"
    assert client.get(base + "/eda").json()["version"] == "original"
    entry = client.post(base + "/clean", json={"operation": "duplicates", "confirmed": True}).json()
    assert client.get(base + "/eda").json()["version"] == entry["id"]


def test_recovers_interrupted_cleaning_on_next_access(client):
    dataset = upload(client)
    folder = store.path(dataset)
    previous = (folder / "working.csv").read_bytes()
    (folder / "transaction.csv").write_bytes(previous)
    write_json(folder / "transaction.json", {"history": []})
    (folder / "working.csv").write_bytes(b"Category,Revenue,Date\nHome,10,2025-01-01\n")
    write_json(folder / "cleaning_history.json", [{"incomplete": True}])
    assert client.get(f"/api/dataset/{dataset}/info").json()["rows"] == 4
    assert client.get(f"/api/dataset/{dataset}/cleaning-history").json() == []
    assert (folder / "working.csv").read_bytes() == previous
    assert not (folder / "transaction.json").exists()


def test_upload_accepts_blank_index_header_and_preserves_original(client):
    content = b",Date/Time,Lat,Lon,Base\n0,2014-04-01 00:11:00,40.7,-73.9,B02512\n"
    dataset = upload(client, content)
    base = f"/api/dataset/{dataset}"
    assert client.get(base + "/info").json()["columns"] == ["Column 1", "Date/Time", "Lat", "Lon", "Base"]
    assert (store.root / dataset / "original.csv").read_bytes() == content
    row = client.get(base + "/preview").json()["rows"][0]
    assert row["Column 1"] == 0
    assert row["Base"] == "B02512"


def test_upload_renames_duplicate_headers_without_collisions(client):
    dataset = upload(client, b"Fare,Fare,Fare (2), ,Column 4\n10,20,30,40,50\n")
    base = f"/api/dataset/{dataset}"
    columns = client.get(base + "/info").json()["columns"]
    assert columns == ["Fare", "Fare (3)", "Fare (2)", "Column 4 (2)", "Column 4"]
    row = client.get(base + "/preview").json()["rows"][0]
    assert list(row.values()) == [10, 20, 30, 40, 50]


def test_text_conversion_remains_in_effect_after_reload(client):
    dataset = upload(client)
    base = f"/api/dataset/{dataset}"
    response = client.post(base + "/clean", json={
        "operation": "convert", "column": "Revenue", "dtype": "text", "confirmed": True,
    })
    assert response.status_code == 200
    assert "Revenue" in client.get(base + "/eda").json()["types"]["categorical"]
    assert client.post(base + "/undo", json={"confirmed": True}).status_code == 200
    assert "Revenue" in client.get(base + "/eda").json()["types"]["numeric"]


def test_csv_with_extra_fields_is_rejected(client):
    response = client.post("/api/dataset/upload", files={"file": ("bad.csv", b"a,b\nx,1,unexpected\n")})
    assert response.status_code == 422


def test_cleaning_preserves_identifiers_and_literal_missing_markers(client):
    dataset = upload(client, b"Postal,Code,Amount\n00123,NA,10.00\n123,NULL,10.0\n00123,NA,10.00\n")
    base = f"/api/dataset/{dataset}"
    quality = client.get(base + "/quality").json()
    assert quality["missing"] == 0
    assert quality["duplicates"] == 1
    response = client.post(base + "/clean", json={"operation": "duplicates", "confirmed": True})
    assert response.json()["after"]["rows"] == 2
    export = client.get(base + "/export/csv").text
    assert "00123,NA,10.00" in export
    assert "123,NULL,10.0" in export


def test_dashboard_histogram_handles_extreme_finite_values(client):
    dataset = upload(client, b"Measure\n1.7e308\n-1.7e308\n")
    response = client.get(f"/api/dataset/{dataset}/eda")
    assert response.status_code == 200
    assert sum(bin["value"] for bin in response.json()["histograms"]["Measure"]) == 2


def test_analyst_filters_numeric_values_and_validates_dates(client):
    folder = store.path(upload(client))
    analyst = Analyst(folder, store.frame(folder))
    assert analyst.run("filter_dataset", {"column": "Revenue", "value": 10}) == {"matching_rows": 1}
    incorrect = analyst.run("get_trend_analysis", {"x": "Revenue", "y": "Revenue"})
    assert "date column" in incorrect["error"]
    correct = analyst.run("get_trend_analysis", {"x": "Date", "y": "Revenue"})
    assert [row["label"] for row in correct["rows"]] == ["2025-01", "2025-02", "2025-03"]


def test_openai_tool_exchange_returns_data_backed_reply(client, monkeypatch):
    dataset = upload(client)
    requests = []

    def transport(request):
        payload = json.loads(request.content)
        requests.append(payload)
        index = len(requests)
        if index <= 2:
            name = "get_dataset_info" if index == 1 else "group_and_aggregate"
            arguments = {} if index == 1 else {"x": "Category", "y": "Revenue", "limit": 1}
            message = {"role": "assistant", "tool_calls": [{
                "id": f"call_{index}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }]}
        else:
            results = json.loads(payload["messages"][-1]["content"])["rows"]
            message = {"role": "assistant", "content": json.dumps({
                "summary": f"{results[0]['label']} leads with {results[0]['share']:g}% of revenue.",
                "findings": ["Grouped revenue by category."],
                "next_step": "Check for duplicate sales.",
            })}
        return httpx.Response(200, json={
            "id": f"completion_{index}", "object": "chat.completion", "created": 0,
            "model": "gpt-6-luna",
            "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if index <= 2 else "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
        })

    http_client = httpx.Client(transport=httpx.MockTransport(transport))
    with OpenAI(api_key="test-key", http_client=http_client) as sdk:
        monkeypatch.setattr("core.agent.API_KEY", "test-key")
        monkeypatch.setattr("core.agent.MODEL", "gpt-6-luna")
        monkeypatch.setattr("core.agent.OpenAI", lambda **kwargs: sdk)
        response = client.post("/api/agent/chat", json={
            "dataset_id": dataset, "message": "What is the top category by revenue?",
        })
    assert response.status_code == 200, response.text
    assert requests[0]["model"] == "gpt-6-luna"
    assert all(request['reasoning_effort'] == 'none' for request in requests)
    assert all(request['response_format']['json_schema']['strict'] for request in requests)
    assert json.loads(requests[1]["messages"][-1]["content"])["rows"] == 4
    reply = response.json()
    assert reply["summary"] == "Tech leads with 80% of revenue."
    assert reply["mode"] == "openai"
    assert reply["usage"]["input_tokens"] == 30
    assert reply["artifacts"][0]["data"]["rows"][0]["value"] == 40
