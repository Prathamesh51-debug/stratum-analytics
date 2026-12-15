"""Second-cycle boundary regressions, using synthetic temporary stores only."""
import json
import base64
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from api.sql_workspace import build_router
from core import access, accounts, usage
from core.accounts import AccountStore
from core.usage import UsageLedger
from services.datasets import DatasetStore


@pytest.fixture
def client_store(tmp_path, monkeypatch):
    monkeypatch.delenv('EDA_USERNAME', raising=False)
    monkeypatch.delenv('EDA_PASSWORD', raising=False)
    monkeypatch.setattr('config.PASSWORD', '')
    with access.attempt_lock:
        access.attempts.clear()
    store = DatasetStore(tmp_path)
    app = FastAPI()
    access.install_access(app, store)
    app.include_router(access.build_router(store))
    app.include_router(build_router(store))
    return TestClient(app, raise_server_exceptions=False), store


@pytest.mark.parametrize('query', ['SELECT 1\x00', "SELECT '\ud800'"])
def test_sql_invalid_character_input_returns_client_error(client_store, query):
    client, _ = client_store
    response = client.post('/api/sql/query', content=json.dumps({'query': query}), headers={'Content-Type': 'application/json'})
    assert response.status_code == 422
    assert client.post('/api/sql/query', json={'query': 'SELECT 1 AS value'}).json()['rows'] == [{'value': 1}]


def test_sql_unsigned_integer_overflow_is_actionable_and_preserves_csv(client_store):
    client, store = client_store
    identifier = store.create('large.csv', b'value\n18446744073709551615\n')['id']
    before = (store.path(identifier) / 'working.csv').read_bytes()
    response = client.post('/api/sql/query', json={'query': 'SELECT * FROM dataset_1', 'dataset_ids': [identifier]})
    assert response.status_code == 422
    assert 'integer' in response.json()['detail'].lower()
    assert (store.path(identifier) / 'working.csv').read_bytes() == before


@pytest.mark.parametrize('path', ['/api/sql/query', '/api/sql/saved'])
def test_sql_excessive_nesting_returns_client_error_and_recovers(client_store, path):
    client, _ = client_store
    response = client.post(path, json={'name': 'nested', 'query': 'SELECT ' + '(' * 100 + '1' + ')' * 100})
    assert response.status_code == 422
    assert client.post('/api/sql/query', json={'query': 'SELECT 2 AS value'}).json()['rows'] == [{'value': 2}]
    assert client.get('/api/sql/saved').json() == []


@pytest.mark.parametrize('field', ['username', 'password'])
def test_account_setup_rejects_unencodable_credentials_without_partial_account(client_store, field):
    client, store = client_store
    body = {'username': 'admin', 'password': 'valid-password-123'}
    body[field] = 'admin\ud800password'
    response = client.post('/api/auth/setup', content=json.dumps(body), headers={'Content-Type': 'application/json'})
    assert response.status_code == 422
    assert AccountStore(store._base_root / '.system').list_users() == []


@pytest.mark.parametrize('path,body,secret', [
    ('/api/auth/login', {'username': 'admin', 'password': {'secret': 'password-should-stay-private'}}, 'password-should-stay-private'),
    ('/api/sql/connection/test', {'dsn': {'password': 'dsn-should-stay-private'}}, 'dsn-should-stay-private'),
])
def test_validation_errors_do_not_echo_credentials(client_store, path, body, secret):
    client, _ = client_store
    response = client.post(path, json=body)
    assert response.status_code == 422
    assert secret not in response.text
    assert response.json()['detail'][0]['loc'][0] == 'body'


def test_basic_oversized_username_does_not_consume_unbounded_limiter_key(client_store):
    client, store = client_store
    AccountStore(store._base_root / '.system').bootstrap('admin', 'admin-password-123')
    encoded = base64.b64encode(('x' * 10000 + ':wrong').encode()).decode()
    response = client.get('/api/sql/saved', headers={'Authorization': 'Basic ' + encoded})
    assert response.status_code == 401
    assert not access.attempts


def test_sessions_evict_oldest_per_user_but_preserve_other_users(tmp_path, monkeypatch):
    monkeypatch.delenv('EDA_USERNAME', raising=False)
    monkeypatch.delenv('EDA_PASSWORD', raising=False)
    monkeypatch.setattr(accounts, 'MAX_SESSIONS_PER_USER', 3, raising=False)
    store = AccountStore(tmp_path)
    alice = store.create_user('alice', 'alice-password-123')
    bob = store.create_user('bobby', 'bobby-password-123')
    other = store.create_session(bob['id'])
    tokens = [store.create_session(alice['id']) for _ in range(4)]
    assert store.session_user(tokens[0]) is None
    assert all(store.session_user(token) == alice for token in tokens[1:])
    assert store.session_user(other) == bob


def test_usage_record_keeps_reservation_day_across_utc_midnight(tmp_path, monkeypatch):
    class Clock:
        current = datetime(2026, 12, 1, 23, 59, tzinfo=timezone.utc)

        @classmethod
        def now(cls, tz):
            return cls.current

    monkeypatch.setattr(usage, 'datetime', Clock)
    ledger = UsageLedger(tmp_path)
    reservation = ledger.reserve()
    Clock.current = datetime(2026, 12, 2, 0, 1, tzinfo=timezone.utc)
    ledger.record({'input_tokens': 7, 'output_tokens': 3}, day=reservation)
    with ledger.connection() as connection:
        row = dict(connection.execute('SELECT * FROM daily WHERE day=?', ('2026-12-01',)).fetchone())
    assert row == {'day': '2026-12-01', 'requests': 1, 'input_tokens': 7, 'output_tokens': 3}
    assert ledger.snapshot()['input_tokens'] == 0
