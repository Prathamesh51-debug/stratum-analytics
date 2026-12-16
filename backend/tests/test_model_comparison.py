import json

import httpx
import pytest

from benchmarks.compare_models import build_suite, estimated_cost, grade
from benchmarks.providers import run_question
from core.agent import Analyst
from services.datasets import DatasetStore


def test_all_100_pdf_questions_have_reproducible_tool_evidence(tmp_path):
    manifest, cases = build_suite(tmp_path / "documents")
    assert len(manifest) == 10
    assert len(cases) == len({c["id"] for c in cases}) == 100
    assert len({d["sha256"] for d in manifest}) == 10
    store = DatasetStore(tmp_path / "isolated")
    for document in manifest:
        metadata = store.create(document["id"] + ".csv", __import__("pathlib").Path(document["csv"]).read_bytes())
        folder = store.path(metadata["id"])
        for case in [c for c in cases if c["document"] == document["id"]]:
            analyst = Analyst(folder, store.frame(folder))
            trace = [{"tool": case["tool"], "arguments": case["arguments"], "result": analyst.run(case["tool"], case["arguments"])}]
            assert grade(case, {"trace": trace}), case["id"]
            assert not grade(case, {"trace": []})


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_provider_tool_roundtrip_and_token_accounting(provider):
    requests = []
    class AnalystStub:
        def run(self, tool, args):
            assert tool == "get_dataset_info" and args == {}
            return {"rows": 12}
    def handler(request):
        payload = json.loads(request.content)
        requests.append(payload)
        text = json.dumps({"summary": "There are 12 records.", "findings": [], "next_step": ""})
        if provider == "openai":
            assert payload["reasoning_effort"] == "none"
            assert payload['response_format']['json_schema']['strict'] is True
            message = {"role": "assistant", "content": text}
            if len(requests) == 1:
                message.update(content=None, tool_calls=[{"id": "call_1", "type": "function", "function": {"name": "get_dataset_info", "arguments": "{}"}}])
            else:
                assert payload["messages"][-1]["role"] == "tool"
            body = {"choices": [{"message": message}], "usage": {"prompt_tokens": 100, "completion_tokens": 20}}
        else:
            assert payload["thinking"] == {"type": "disabled"}
            assert payload['output_config']['format']['type'] == 'json_schema'
            content = [{"type": "text", "text": text}]
            if len(requests) == 1:
                content = [{"type": "tool_use", "id": "call_1", "name": "get_dataset_info", "input": {}}]
            else:
                assert payload["messages"][-1]["content"][0]["type"] == "tool_result"
            body = {"content": content, "usage": {"input_tokens": 100, "output_tokens": 20}}
        return httpx.Response(200, json=body)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = run_question(provider, "model", "fake-test-key", "How many rows?", AnalystStub(), client=client)
    assert result["error"] is None
    assert result["reply"]["summary"] == "There are 12 records."
    assert result["api_calls"] == 2
    assert result["usage"]["input_tokens"] == 200
    assert result["usage"]["output_tokens"] == 40
    assert "fake-test-key" not in json.dumps(result)


@pytest.mark.parametrize("status", [401, 429, 500])
def test_http_errors_do_not_leak_bodies_or_retry(status):
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(status, json={"error": "DO_NOT_LOG_SECRET"})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = run_question("openai", "gpt-6-luna", "fake-test-key", "Question", None, client=client)
    assert result["error"] == f"http_{status}"
    assert len(calls) == 1
    assert "DO_NOT_LOG_SECRET" not in json.dumps(result)


def test_price_estimates_use_actual_reported_tokens():
    usage = {"input_tokens": 3000, "output_tokens": 800, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    for provider in ("openai", "anthropic"):
        assert estimated_cost(provider, usage) == pytest.approx(.0007)


def test_grader_accepts_default_sum_but_rejects_wrong_group():
    case = {"tool": "group_and_aggregate", "arguments": {"x": "Region", "aggregate": "sum"}, "path": ["rows"], "expected": {"North": 42}}
    entry = {"tool": case["tool"], "arguments": {"x": "Region"}, "result": {"rows": [{"label": "North", "value": 42}]}}
    assert grade(case, {"trace": [entry]})
    entry["arguments"]["x"] = "Other"
    assert not grade(case, {"trace": [entry]})


def test_benchmark_keys_override_app_blank_environment(monkeypatch):
    from benchmarks import compare_models
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setattr(compare_models, "dotenv_values", lambda path: {"OPENAI_API_KEY": "benchmark-test-only"})
    assert compare_models.load_config()["OPENAI_API_KEY"] == "benchmark-test-only"


def test_row_count_from_quality_is_valid_evidence():
    case = {"category": "rows", "tool": "get_dataset_info", "arguments": {}, "path": ["rows"], "expected": 20}
    trace = [{"tool": "get_missing_values", "arguments": {}, "result": {"rows": 20}}]
    assert grade(case, {"trace": trace})
    trace[0]["result"]["rows"] = 19
    assert not grade(case, {"trace": trace})


def test_equivalent_chart_data_can_support_regional_totals():
    case = {"category": "regions", "tool": "group_and_aggregate", "arguments": {"x": "Region", "y": "Revenue", "aggregate": "sum"}, "path": ["rows"], "expected": {"North": 42}}
    trace = [{"tool": "generate_chart", "arguments": {"kind": "bar", "x": "Region", "y": "Revenue"}, "result": {"points": [{"label": "North", "value": 42}], "chart_created": True}}]
    assert grade(case, {"trace": trace})
