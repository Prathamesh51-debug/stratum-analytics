import base64
import sqlite3
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from core import access
from core.accounts import AccountStore
from services.datasets import DatasetStore

@pytest.fixture
def client_store(tmp_path, monkeypatch):
    monkeypatch.delenv('EDA_USERNAME', raising=False)
    monkeypatch.delenv('EDA_PASSWORD', raising=False)
    monkeypatch.setattr('config.PASSWORD', '')
    with access.attempt_lock:
        access.attempts.clear()
    store = DatasetStore(tmp_path / 'store')
    app = FastAPI()
    access.install_access(app, store)
    app.include_router(access.build_router(store))
    @app.post('/api/create', status_code=201)
    def create(body: dict):
        return store.create('synthetic.csv', f"value\n{body['value']}\n".encode())
    client = TestClient(app, raise_server_exceptions=False)
    assert client.post('/api/auth/setup', json={'username':'admin','password':'admin-password-123'}).status_code == 200
    return client, store, app

def test_identity_lifecycle_and_basic_disabled(client_store):
    client, store, _ = client_store
    service = access.accounts(store)
    admin = service.list_users()[0]
    for change in [{'disabled':True},{'role':'viewer'}]:
        assert client.patch('/api/auth/users/' + admin['id'], json=change).status_code == 409
    user = client.post('/api/auth/users', json={'username':'worker','password':'worker-password-123','role':'analyst'}).json()
    session = service.create_session(user['id'])
    assert client.patch('/api/auth/users/' + user['id'], json={'role':'viewer'}).status_code == 200
    assert service.session_user(session) is None
    assert client.post('/api/auth/users/' + user['id'] + '/reset-password', json={'new_password':'rotated-password-123'}).status_code == 200
    assert service.authenticate('worker','worker-password-123') is None
    assert service.authenticate('worker','rotated-password-123')
    assert client.patch('/api/auth/users/' + user['id'], json={'disabled':True}).status_code == 200
    assert service.authenticate('worker','rotated-password-123') is None
    basic = base64.b64encode(b'worker:rotated-password-123').decode()
    assert TestClient(client.app).get('/api/auth/users', headers={'authorization':'Basic ' + basic}).status_code == 401

def test_password_requires_current_and_revokes_all(client_store):
    client, store, _ = client_store
    service = access.accounts(store)
    another = service.create_session(service.list_users()[0]['id'])
    assert client.post('/api/auth/password', json={'current_password':'wrong','new_password':'replacement-password-123'}).status_code == 422
    assert client.post('/api/auth/password', json={'current_password':'admin-password-123','new_password':'replacement-password-123'}).status_code == 200
    assert service.session_user(another) is None
    assert client.get('/api/auth/users').status_code == 401

def test_idempotency_audit_failure_and_tenant_boundaries(client_store, monkeypatch):
    client, store, _ = client_store
    def fail(*args):
        raise OSError('synthetic audit failure')
    monkeypatch.setattr(access, 'audit', fail)
    headers = {'Idempotency-Key':'create-1'}
    first = client.post('/api/create', json={'value':1}, headers=headers)
    assert first.status_code == 201
    assert first.headers['x-operation-warning']
    second = client.post('/api/create', json={'value':1}, headers=headers)
    assert second.status_code == 201
    assert second.json()['id'] == first.json()['id']
    assert second.headers['idempotency-replayed'] == 'true'
    assert len(store.list()) == 1
    assert client.post('/api/create', json={'value':2}, headers=headers).status_code == 409
    access.accounts(store).create_user('analyst','analyst-password-123')
    other = TestClient(client.app)
    assert other.post('/api/auth/login',json={'username':'analyst','password':'analyst-password-123'}).status_code == 200
    assert other.post('/api/create',json={'value':1},headers=headers).json()['id'] != first.json()['id']
    assert b'admin-password-123' not in (store._base_root / '.system' / 'platform.sqlite3').read_bytes()

def test_migration_existing_database(tmp_path):
    with sqlite3.connect(tmp_path / 'accounts.sqlite3') as db:
        db.executescript('CREATE TABLE users(id TEXT PRIMARY KEY,username TEXT UNIQUE,role TEXT,salt BLOB,password_hash BLOB,created_at TEXT);')
    service = AccountStore(tmp_path)
    service.create_user('migrated','migrated-password-123','admin')
    assert service.authenticate('migrated','migrated-password-123')
    assert service.list_users()[0]['disabled'] is False
