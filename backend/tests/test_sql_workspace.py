import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from services.datasets import DatasetStore, read_json


@pytest.fixture
def sql_client(tmp_path):
    from api.sql_workspace import build_router
    store = DatasetStore(tmp_path)
    app = FastAPI()
    app.include_router(build_router(store))
    return TestClient(app), store


def test_sql_joins_ctes_windows_and_schema(sql_client):
    client, store = sql_client
    first = store.create('sales.csv', b'category,value\na,10\nb,20\n')
    second = store.create('names.csv', b'category,label\na,Alpha\nb,Beta\n')
    ids = [first['id'], second['id']]
    schema = client.get('/api/sql/schema', params={'dataset_ids': ','.join(ids)}).json()
    assert [item['name'] for item in schema['tables']] == ['dataset_1', 'dataset_2']
    response = client.post('/api/sql/query', json={
        'dataset_ids': ids,
        'query': 'WITH joined AS (SELECT n.label, s.value FROM dataset_1 s JOIN dataset_2 n USING(category)) SELECT label, SUM(value) OVER () AS total FROM joined ORDER BY label',
    })
    assert response.status_code == 200, response.text
    assert response.json()['rows'] == [{'label': 'Alpha', 'total': 30}, {'label': 'Beta', 'total': 30}]
    assert response.json()['sources'][0]['version'] == 'original'


@pytest.mark.parametrize('query', [
    '-- benign\nDELETE FROM dataset_1', 'SELECT 1; SELECT 2',
    'WITH deleted AS (DELETE FROM dataset_1 RETURNING *) SELECT * FROM deleted',
    'SELECT * INTO hidden FROM dataset_1', "ATTACH DATABASE '/tmp/x' AS x",
    'PRAGMA writable_schema=1', 'SELECT load_extension(\'bad\')',
    "SELECT pg_read_file('/etc/passwd')", 'SELECT 1 FOR UPDATE',
])
def test_sql_rejects_mutation_and_unsafe_commands(sql_client, query):
    client, store = sql_client
    dataset = store.create('one.csv', b'value\n1\n')
    result = client.post('/api/sql/query', json={'query': query, 'dataset_ids': [dataset['id']]})
    assert result.status_code == 422, result.text
    assert store.frame(store.path(dataset['id'])).iloc[0, 0] == 1


def test_sql_missing_dataset_and_unknown_table(sql_client):
    client, _ = sql_client
    assert client.post('/api/sql/query', json={'query': 'SELECT * FROM dataset_1', 'dataset_ids': ['bad']}).status_code == 404
    assert client.post('/api/sql/query', json={'query': 'SELECT * FROM sqlite_master'}).status_code == 422


def test_sql_bounds_columns_and_materialization(sql_client):
    client, store = sql_client
    dataset = store.create('large.csv', ('value\n' + '\n'.join(str(i) for i in range(1100))).encode())
    body = {'dataset_ids': [dataset['id']], 'query': 'SELECT value AS x, value AS x, value AS "x (2)" FROM dataset_1', 'materialize': True, 'name': 'Result'}
    result = client.post('/api/sql/query', json=body)
    assert result.status_code == 200, result.text
    payload = result.json()
    assert len(payload['rows']) == 1000 and payload['truncated']
    assert len(set(payload['columns'])) == 3
    assert list(payload['rows'][0]) == payload['columns']
    materialized = store.path(payload['dataset']['id'])
    assert len(store.frame(materialized)) == 1000
    provenance = read_json(materialized / 'metadata.json')['provenance']
    assert provenance['sources'][0]['id'] == dataset['id']
    assert provenance['truncated'] is True


def test_sql_saved_queries_are_tenant_local_and_reject_secrets(sql_client, tmp_path):
    client, store = sql_client
    body = {'name': 'Count', 'query': 'SELECT COUNT(*) AS total FROM dataset_1', 'dataset_ids': [], 'source': 'uploads'}
    saved = client.post('/api/sql/saved', json=body)
    assert saved.status_code == 201, saved.text
    identifier = saved.json()['id']
    assert client.get('/api/sql/saved').json()[0]['name'] == 'Count'
    assert client.post('/api/sql/saved', json={**body, 'dsn': 'postgresql://secret'}).status_code == 422
    assert client.put('/api/sql/saved/' + identifier, json={**body, 'name': 'New count'}).json()['name'] == 'New count'
    store.root = tmp_path / 'another-tenant'
    assert client.get('/api/sql/saved').json() == []
    store.root = tmp_path
    assert client.delete('/api/sql/saved/' + identifier).status_code == 204
    assert client.get('/api/sql/saved').json() == []


def test_sql_postgres_configuration_is_private(sql_client, monkeypatch):
    client, _ = sql_client
    monkeypatch.delenv('EDA_POSTGRES_DSN', raising=False)
    assert client.get('/api/sql/connection').json() == {'configured': False}
    assert client.post('/api/sql/connection/test', json={}).status_code == 422
    monkeypatch.setenv('EDA_POSTGRES_DSN', 'postgresql://user:secret@localhost/db')
    assert client.get('/api/sql/connection').json() == {'configured': True}


def test_sql_timeout_and_result_size_are_bounded(sql_client, monkeypatch):
    client, _ = sql_client
    monkeypatch.setattr('services.sql_workspace.TIMEOUT_SECONDS', 0)
    result = client.post('/api/sql/query', json={'query': 'WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<100000) SELECT sum(x) FROM n'})
    assert result.status_code == 422
    assert '5 second' in result.json()['detail']
    monkeypatch.setattr('services.sql_workspace.TIMEOUT_SECONDS', 5)
    monkeypatch.setattr('services.sql_workspace.MAX_RESULT_BYTES', 100)
    result = client.post('/api/sql/query', json={'query': "SELECT printf('%1000s', 'x') AS result"})
    assert result.status_code == 422


def test_sql_postgres_uses_read_only_transaction_and_private_credentials(sql_client, monkeypatch):
    client, store = sql_client
    from services import sql_workspace as sql
    statements = []
    connection_arguments = []

    class Cursor:
        description = [('value',)]
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def execute(self, query): statements.append(query)
        def fetchone(self): return ('on',)
        def fetchmany(self, amount): return [(123,)]

    class Connection:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def transaction(self): return self
        def cursor(self): return Cursor()

    def connect(dsn, **options):
        connection_arguments.append((dsn, options))
        return Connection()

    monkeypatch.setattr(sql.psycopg, 'connect', connect)
    monkeypatch.setattr('services.database_boundary.socket.getaddrinfo', lambda *args, **kwargs: [(2,1,6,'',('93.184.216.34',5432))])
    secret = 'postgresql://analyst:secret-password@database.example/db'
    assert client.post('/api/sql/connection/test', json={'dsn': secret}).json() == {'connected': True, 'read_only': True}
    result = client.post('/api/sql/query', json={'source': 'postgres', 'dsn': secret, 'query': 'SELECT 123 AS value', 'materialize': True})
    assert result.status_code == 200, result.text
    assert result.json()['rows'] == [{'value': 123}]
    assert 'secret-password' not in result.text
    assert 'SET TRANSACTION READ ONLY' in statements
    assert "SET LOCAL statement_timeout = '5000ms'" in statements
    assert connection_arguments[0][1]['connect_timeout'] == 5
    assert 'secret-password' not in json.dumps(store.list())

    def fail(*args, **kwargs):
        raise sql.psycopg.OperationalError('connection secret-password failed')
    monkeypatch.setattr(sql.psycopg, 'connect', fail)
    failed = client.post('/api/sql/connection/test', json={'dsn': secret})
    assert failed.status_code == 422
    assert 'secret-password' not in failed.text
