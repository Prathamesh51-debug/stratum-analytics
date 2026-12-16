import pytest
from fastapi.testclient import TestClient

from core.response_parser import ChatReply, ReplyText
from core.usage import UsageLedger
from main import app, store


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "root", tmp_path)
    monkeypatch.setattr("config.PASSWORD", "")
    return TestClient(app)


def reservation_spy(monkeypatch):
    recorded = []
    monkeypatch.setattr(UsageLedger, "reserve", lambda self: "2026-11-30")
    monkeypatch.setattr(UsageLedger, "record", lambda self, usage, day=None: recorded.append((usage, day)))
    return recorded


def test_chat_records_tokens_against_reserved_day(client, monkeypatch):
    recorded = reservation_spy(monkeypatch)
    monkeypatch.setattr("main.chat", lambda folder, frame, request: ChatReply(
        session_id="test-session", mode="local", summary="Reference response", artifacts=[], steps=[],
        usage={"input_tokens": 7, "output_tokens": 3}))
    dataset = client.post("/api/dataset/upload", files={"file": ("date-boundary.csv", b"Value\n1\n")}).json()["id"]
    response = client.post("/api/agent/chat", json={"dataset_id": dataset, "message": "Summarize this dataset"})
    assert response.status_code == 200, response.text
    assert recorded == [({"input_tokens": 7, "output_tokens": 3}, "2026-11-30")]


def test_live_evaluation_records_each_response_against_its_reservation_day(client, monkeypatch):
    recorded = reservation_spy(monkeypatch)
    monkeypatch.setattr("core.agent.API_KEY", "test-only-no-network")
    monkeypatch.setattr("core.agent.Analyst.openai", lambda self, request: (ReplyText(summary="Provider double"), {"input_tokens": 5, "output_tokens": 2}))
    response = client.post("/api/evaluation/live", json={"confirmed": True})
    assert response.status_code == 201, response.text
    # Each provider response is charged to both its account and the site budget.
    assert len(recorded) == 6
    assert all(day == "2026-11-30" for _, day in recorded)
