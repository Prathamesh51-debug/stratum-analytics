import json

import httpx
import pytest
from fastapi import HTTPException
from openai import OpenAI

from core import agent
from services.datasets import DatasetStore


def analyst(tmp_path):
    store = DatasetStore(tmp_path)
    metadata = store.create('luna-test.csv', b'Category,Revenue\nA,10\nB,20\n')
    folder = store.path(metadata['id'])
    return agent.Analyst(folder, store.frame(folder)), agent.ChatRequest(dataset_id=metadata['id'], message='How many rows?')


def completion(message, finish='stop'):
    return {'id': 'completion-test', 'object': 'chat.completion', 'created': 0, 'model': 'gpt-6-luna',
            'choices': [{'index': 0, 'message': message, 'finish_reason': finish}],
            'usage': {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120}}


def sdk_for(monkeypatch, handler):
    sdk = OpenAI(api_key='test-only', max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(agent, 'OpenAI', lambda **kwargs: sdk)
    monkeypatch.setattr(agent, 'MODEL', 'gpt-6-luna')
    monkeypatch.setattr(agent, 'API_KEY', 'test-only')


@pytest.mark.parametrize(('status', 'expected'), [(429, 429), (401, 502), (500, 502)])
def test_provider_errors_are_actionable_and_do_not_expose_provider_bodies(tmp_path, monkeypatch, status, expected):
    sdk_for(monkeypatch, lambda request: httpx.Response(status, json={'error': {'message': 'PRIVATE_CREDENTIAL_DO_NOT_ECHO', 'type': 'api_error'}}))
    instance, request = analyst(tmp_path)
    with pytest.raises(HTTPException) as failure:
        instance.openai(request)
    assert failure.value.status_code == expected
    assert 'PRIVATE_CREDENTIAL' not in failure.value.detail
    if status == 429:
        assert failure.value.headers['Retry-After'] == '60'


@pytest.mark.parametrize(('exception', 'expected'), [(httpx.ReadTimeout, 504), (httpx.ConnectError, 503)])
def test_timeout_and_connection_failures_are_distinguished(tmp_path, monkeypatch, exception, expected):
    def handler(request):
        raise exception('PRIVATE_CREDENTIAL_DO_NOT_ECHO', request=request)
    sdk_for(monkeypatch, handler)
    instance, request = analyst(tmp_path)
    with pytest.raises(HTTPException) as failure:
        instance.openai(request)
    assert failure.value.status_code == expected
    assert 'PRIVATE_CREDENTIAL' not in failure.value.detail


def test_truncated_reply_does_not_appear_as_success(tmp_path, monkeypatch):
    message = {'role': 'assistant', 'content': '{"summary":"partial'}
    sdk_for(monkeypatch, lambda request: httpx.Response(200, json=completion(message, 'length')))
    instance, request = analyst(tmp_path)
    with pytest.raises(HTTPException, match='length limit'):
        instance.openai(request)


def test_invalid_tool_arguments_return_a_tool_error_instead_of_crashing(tmp_path, monkeypatch):
    payloads = []
    def handler(request):
        payload = json.loads(request.content)
        payloads.append(payload)
        assert payload['reasoning_effort'] == 'none'
        assert payload['response_format']['json_schema']['strict'] is True
        if len(payloads) == 1:
            message = {'role': 'assistant', 'tool_calls': [{'id': 'call_test', 'type': 'function',
                        'function': {'name': 'get_dataset_info', 'arguments': 'null'}}]}
            return httpx.Response(200, json=completion(message, 'tool_calls'))
        assert json.loads(payload['messages'][-1]['content']) == {'error': 'Invalid tool arguments.'}
        message = {'role': 'assistant', 'content': json.dumps({'summary': 'Please retry this calculation.', 'findings': [], 'next_step': ''})}
        return httpx.Response(200, json=completion(message))
    sdk_for(monkeypatch, handler)
    instance, request = analyst(tmp_path)
    reply, usage = instance.openai(request)
    assert len(payloads) == 2 and usage == {'input_tokens': 200, 'output_tokens': 40}
    assert reply.summary == 'Please retry this calculation.'
