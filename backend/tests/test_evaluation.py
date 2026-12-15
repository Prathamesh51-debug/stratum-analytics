import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from services.datasets import DatasetStore


@pytest.fixture
def evaluation(tmp_path):
    from api.evaluation import build_router
    store = DatasetStore(tmp_path)
    app = FastAPI()
    app.include_router(build_router(store))
    return TestClient(app), store


def test_evaluation_matches_references_without_touching_user_datasets(evaluation, monkeypatch):
    client, store = evaluation
    original = store.create('my-data.csv', b'value\n42\n')
    monkeypatch.setattr('core.agent.API_KEY', 'present-but-never-used')
    def unexpected_call(*args, **kwargs):
        raise AssertionError('Evaluation must not make a paid model call')
    monkeypatch.setattr('core.agent.Analyst.openai', unexpected_call)
    assert client.get('/api/evaluation/latest').json() is None
    response = client.post('/api/evaluation/run')
    assert response.status_code == 201, response.text
    result = response.json()
    assert result['status'] == 'passed', json.dumps(result['checks'], indent=2)
    assert result['summary']['total'] >= 10
    assert result['summary']['failed'] == 0
    assert len([row for row in result['checks'] if row['engine'].startswith('local')]) >= 6
    assert result['live_openai']['status'] == 'not_run'
    assert result['live_openai']['api_key_configured'] is True
    checks = {row['id']: row for row in result['checks']}
    assert checks['sql_net_revenue']['actual'] == [{'month': '2026-01', 'net_revenue': 470.0}, {'month': '2026-02', 'net_revenue': 330.0}]
    assert checks['join_multiplication_guard']['actual']['blocked'] is True
    assert len(result['provenance']['fixture_sha256']) == 64
    assert len(result['provenance']['fixtures']) == 3
    assert client.get('/api/evaluation/latest').json() == result
    assert client.get('/api/evaluation').json() == [result]
    assert store.list() == [original]
    assert 'present-but-never-used' not in json.dumps(result)
    assert len(list((store.root / '.system' / 'evaluations').glob('*.json'))) == 1


def test_evaluation_reports_real_failures_and_tenant_local_snapshots(evaluation, monkeypatch, tmp_path):
    client, store = evaluation
    from core.agent import Analyst
    original_run = Analyst.run
    def wrong_count(self, tool, payload):
        result = original_run(self, tool, payload)
        return {**result, 'rows': 999} if tool == 'get_dataset_info' else result
    monkeypatch.setattr(Analyst, 'run', wrong_count)
    failed = client.post('/api/evaluation/run').json()
    assert failed['status'] == 'failed'
    assert failed['summary']['failed'] >= 1
    check = next(row for row in failed['checks'] if row['id'] == 'local_row_count')
    assert check['expected'] == 12 and check['actual'] == 999 and check['passed'] is False
    store.root = tmp_path / 'another-tenant'
    assert client.get('/api/evaluation').json() == []
    assert client.get('/api/evaluation/latest').json() is None


def test_fixture_generator_is_reproducible_and_has_deliberate_defects(tmp_path):
    from api.evaluation import load_fixture_module
    fixture = load_fixture_module()
    first = fixture.write_fixtures(tmp_path)
    before = {path.name: path.read_bytes() for path in first}
    second = fixture.write_fixtures(tmp_path)
    assert before == {path.name: path.read_bytes() for path in second}
    assert len(before) == 3
    assert b'not-a-date' in before['business_orders.csv']
    assert before['business_customers.csv'].count(b'c001,') == 2
    assert before['business_refunds.csv'].count(b'r002,') == 2
