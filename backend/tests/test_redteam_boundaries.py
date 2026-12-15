"""Regression probes for authentication, SQL and quota resource boundaries."""
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from core import access
from core.accounts import AccountStore, audit
from core.usage import UsageLedger
from services import sql_workspace as sql
from services.datasets import DatasetStore


@pytest.fixture
def boundary_client(tmp_path, monkeypatch):
    monkeypatch.delenv('EDA_USERNAME', raising=False)
    monkeypatch.delenv('EDA_PASSWORD', raising=False)
    monkeypatch.setattr('config.PASSWORD', '')
    with access.attempt_lock:
        access.attempts.clear()
    store = DatasetStore(tmp_path)
    app = FastAPI()
    access.install_access(app, store)
    app.include_router(access.build_router(store))
    from api.sql_workspace import build_router
    app.include_router(build_router(store))
    @app.get('/api/protected')
    def protected():
        return {'ok': True}
    return TestClient(app), store


def test_sql_rejects_duplicate_canonical_dataset_selection(boundary_client):
    client, store = boundary_client
    identifier = store.create('one.csv', b'amount\n1\n')['id']
    response = client.post('/api/sql/query', json={'dataset_ids': [identifier, identifier.upper()], 'query': 'SELECT * FROM dataset_1'})
    assert response.status_code == 422
    assert 'once' in response.json()['detail']


def test_sql_rejects_case_colliding_columns_with_actionable_error(boundary_client):
    client, store = boundary_client
    identifier = store.create('case.csv', b'Value,value\n1,2\n')['id']
    response = client.post('/api/sql/query', json={'dataset_ids': [identifier], 'query': 'SELECT * FROM dataset_1'})
    assert response.status_code == 422
    assert 'case' in response.json()['detail'].lower()


def test_sql_preparation_rejects_oversized_inputs_before_reading(boundary_client, monkeypatch):
    client, store = boundary_client
    identifier = store.create('one.csv', b'amount\n1\n')['id']
    monkeypatch.setattr(sql, 'MAX_INPUT_BYTES', 1, raising=False)
    response = client.post('/api/sql/query', json={'dataset_ids': [identifier], 'query': 'SELECT * FROM dataset_1'})
    assert response.status_code == 422
    assert 'input' in response.json()['detail'].lower()


def test_sql_deadline_includes_dataset_preparation(boundary_client, monkeypatch):
    client, store = boundary_client
    identifier = store.create('one.csv', b'amount\n1\n')['id']
    original = store.frame
    clock = [0.0]
    monkeypatch.setattr(sql.time, 'monotonic', lambda: clock[0])
    def prepare(folder):
        frame = original(folder)
        clock[0] = 10.0
        return frame
    monkeypatch.setattr(store, 'frame', prepare)
    response = client.post('/api/sql/query', json={'dataset_ids': [identifier], 'query': 'SELECT 1'})
    assert response.status_code == 422
    assert '5 second' in response.json()['detail']


def test_sql_rejects_concurrent_work_and_releases_capacity(boundary_client, monkeypatch):
    client, _ = boundary_client
    monkeypatch.setattr(sql, '_query_slots', threading.BoundedSemaphore(1), raising=False)
    original = sql._snapshot
    started, release = threading.Event(), threading.Event()
    def wait_snapshot(*args, **kwargs):
        if not started.is_set():
            started.set()
            assert release.wait(3)
        return original(*args, **kwargs)
    monkeypatch.setattr(sql, '_snapshot', wait_snapshot)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(client.post, '/api/sql/query', json={'query': 'SELECT 1'})
        try:
            assert started.wait(2)
            second = client.post('/api/sql/query', json={'query': 'SELECT 2'})
            assert second.status_code == 429
        finally:
            release.set()
        assert first.result().status_code == 200
    assert client.post('/api/sql/query', json={'query': 'SELECT 3'}).status_code == 200


@pytest.mark.parametrize('setting', ['EDA_DAILY_CHAT_LIMIT', 'EDA_DAILY_TOKEN_LIMIT'])
def test_zero_usage_limit_blocks_first_request(tmp_path, monkeypatch, setting):
    monkeypatch.setenv(setting, '0')
    ledger = UsageLedger(tmp_path)
    with pytest.raises(HTTPException) as rejected:
        ledger.reserve()
    assert rejected.value.status_code == 429
    assert ledger.snapshot()['requests'] == 0


def test_usage_rejects_negative_and_invalid_counts_atomically(tmp_path):
    ledger = UsageLedger(tmp_path)
    ledger.reserve()
    ledger.record({'input_tokens': 10, 'output_tokens': 5})
    for invalid in [-1, 1.5, True, '5', 2**63]:
        with pytest.raises(ValueError):
            ledger.record({'input_tokens': invalid, 'output_tokens': 100})
        assert ledger.snapshot()['input_tokens'] == 10
        assert ledger.snapshot()['output_tokens'] == 5


def test_audit_events_have_retention_and_payload_bounds(tmp_path, monkeypatch):
    import core.accounts as accounts
    monkeypatch.setattr(accounts, 'MAX_AUDIT_EVENTS', 3, raising=False)
    monkeypatch.setattr(accounts, 'MAX_AUDIT_DETAIL_BYTES', 1024, raising=False)
    for index in range(5):
        audit(tmp_path, f'event-{index}', {'large': 'x' * 5000, 'password': 'never-store'})
    with sqlite3.connect(tmp_path / 'audit.sqlite3') as connection:
        rows = connection.execute('SELECT event, details FROM events ORDER BY id').fetchall()
    assert [row[0] for row in rows] == ['event-2', 'event-3', 'event-4']
    assert all(len(details.encode()) <= 1024 for _, details in rows)
    assert all('never-store' not in details for _, details in rows)


def test_basic_auth_cannot_bypass_failed_login_limit(boundary_client):
    client, _ = boundary_client
    assert client.post('/api/auth/setup', json={'username': 'owner', 'password': 'strong-password-123'}).status_code == 200
    client.cookies.clear()
    for _ in range(10):
        assert client.post('/api/auth/login', json={'username': 'owner', 'password': 'wrong-password'}).status_code == 401
    response = client.get('/api/protected', auth=('owner', 'strong-password-123'))
    assert response.status_code == 429


def test_cross_origin_setup_does_not_create_admin(boundary_client):
    client, store = boundary_client
    response = client.post('/api/auth/setup', headers={'Origin': 'https://unrelated.example'}, json={'username': 'owner', 'password': 'strong-password-123'})
    assert response.status_code == 403
    assert access.accounts(store).list_users() == []


def test_setup_race_returns_conflict_without_session(boundary_client, monkeypatch):
    client, store = boundary_client
    bootstrap = AccountStore.bootstrap
    def competing_setup(service, username, password):
        bootstrap(service, 'winner', 'strong-password-123')
        return bootstrap(service, username, password)
    monkeypatch.setattr(AccountStore, 'bootstrap', competing_setup)
    client = TestClient(client.app, raise_server_exceptions=False)
    response = client.post('/api/auth/setup', json={'username': 'loser', 'password': 'another-password-123'})
    assert response.status_code == 409
    assert access.COOKIE not in client.cookies
    assert [user['username'] for user in access.accounts(store).list_users()] == ['winner']


def test_sql_distinct_non_ascii_column_names_remain_queryable(boundary_client):
    client, store = boundary_client
    identifier = store.create('unicode.csv', 'Ö,ö\n1,2\n'.encode())['id']
    response = client.post('/api/sql/query', json={'dataset_ids': [identifier], 'query': 'SELECT "Ö", "ö" FROM dataset_1'})
    assert response.status_code == 200, response.text
    assert response.json()['rows'] == [{'Ö': 1, 'ö': 2}]
