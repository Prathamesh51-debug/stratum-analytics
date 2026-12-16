"""Durability tests run against disposable PostgreSQL in CI, never local uploads."""
from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
import threading
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import psycopg
import pytest

from core import cloud_workspace as cloud


@pytest.fixture
def database():
    dsn = os.getenv('EDA_TEST_POSTGRES_DSN')
    if not dsn:
        pytest.skip('Requires disposable PostgreSQL')
    name = 'test-' + str(uuid4())
    yield dsn, name
    with psycopg.connect(dsn) as db:
        db.execute('DELETE FROM eda_workspace_directories WHERE workspace=%s', (name,))
        db.execute('DELETE FROM eda_workspace_files WHERE workspace=%s', (name,))
        db.execute('DELETE FROM eda_workspace_state WHERE workspace=%s', (name,))


def start(tmp_path, database, suffix='cache'):
    dsn, name = database
    instance = cloud.PostgresWorkspace(tmp_path / suffix, dsn, name)
    instance.start()
    return instance


@pytest.mark.parametrize('name', ['../outside', '/absolute', 'a/../../b', 'a\\b', 'C:/data', './a', '.cloud-cache.json'])
def test_checkpoint_paths_are_validated(name):
    with pytest.raises(cloud.PersistenceUnavailable):
        cloud.safe_relative(name)


def test_existing_local_datasets_are_never_overwritten_or_uploaded(tmp_path):
    root = tmp_path / 'private'
    root.mkdir()
    (root / 'original.csv').write_text('private\n1\n')
    instance = cloud.PostgresWorkspace(root, 'not-a-connection-string')
    with pytest.raises(cloud.PersistenceUnavailable, match='not empty'):
        instance.start()
    assert (root / 'original.csv').read_text() == 'private\n1\n'


def test_storage_preflight_uses_shared_cloud_quota(tmp_path, monkeypatch):
    from services import platform
    instance = cloud.PostgresWorkspace(tmp_path / 'cloud', 'unused', max_bytes=100)
    instance.root.mkdir()
    (instance.root / 'used.json').write_bytes(b'x' * 70)
    monkeypatch.setattr(cloud, 'active', instance)
    tenant = instance.root / 'workspaces' / 'synthetic'
    assert platform.usage(tenant)['quota_bytes'] == 100
    assert platform.usage(tenant)['used_bytes'] == 70
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as error:
        platform.check_quota(tenant, incoming=11)
    assert error.value.status_code == 507


def test_pooler_connection_uses_transaction_timeouts_not_startup_options(tmp_path, monkeypatch):
    calls, statements = [], []

    class Connection:
        def execute(self, sql):
            statements.append(sql)

    def connect(dsn, **kwargs):
        calls.append(kwargs)
        return Connection()

    monkeypatch.setattr(cloud.psycopg, 'connect', connect)
    cloud.PostgresWorkspace(tmp_path / 'cache', 'synthetic').connect()
    assert 'options' not in calls[0]
    assert statements == ["SET LOCAL statement_timeout = '30s'", "SET LOCAL lock_timeout = '10s'"]


def test_files_sqlite_wal_and_deletions_survive_empty_host_restart(tmp_path, database):
    first = start(tmp_path, database)
    folder = first.root / 'dataset'
    folder.mkdir()
    (folder / 'undo').mkdir()
    (folder / 'original.csv').write_text('amount\n12\n')
    (folder / 'working.csv').write_text('amount\n12\n')
    (folder / 'metadata.json').write_text('{"name":"Synthetic"}')
    connection = sqlite3.connect(first.root / 'accounts.sqlite3')
    connection.execute('PRAGMA journal_mode=WAL')
    connection.execute('CREATE TABLE users (name text)')
    connection.execute("INSERT INTO users VALUES ('synthetic-admin')")
    connection.commit()
    first.checkpoint()
    second = start(tmp_path, database, 'fresh-host')
    assert (second.root / 'dataset/original.csv').read_text() == 'amount\n12\n'
    assert (second.root / 'dataset/undo').is_dir()
    assert not (second.root / 'accounts.sqlite3-wal').exists()
    with sqlite3.connect(second.root / 'accounts.sqlite3') as restored:
        assert restored.execute('SELECT name FROM users').fetchone()[0] == 'synthetic-admin'
    (second.root / 'dataset/working.csv').unlink()
    second.checkpoint()
    third = start(tmp_path, database, 'third-host')
    assert not (third.root / 'dataset/working.csv').exists()
    assert (third.root / 'dataset/original.csv').exists()
    connection.close()


def test_older_deployment_cannot_overwrite_newer_state(tmp_path, database):
    first = start(tmp_path, database)
    (first.root / 'data.json').write_text('old')
    first.checkpoint()
    second = start(tmp_path, database, 'newer')
    (second.root / 'data.json').write_text('new')
    second.checkpoint()
    (first.root / 'data.json').write_text('stale')
    with pytest.raises(cloud.PersistenceUnavailable):
        first.checkpoint()
    assert not first.healthy
    third = start(tmp_path, database, 'latest')
    assert (third.root / 'data.json').read_text() == 'new'


def test_quota_failure_preserves_last_committed_data(tmp_path, database):
    first = start(tmp_path, database)
    (first.root / 'value.json').write_text('committed')
    first.checkpoint()
    first.max_bytes = 3
    (first.root / 'value.json').write_text('too large to commit')
    with pytest.raises(cloud.PersistenceUnavailable):
        first.checkpoint()
    recovered = start(tmp_path, database, 'recovered')
    assert (recovered.root / 'value.json').read_text() == 'committed'


def test_corrupt_remote_content_stops_restore(tmp_path, database):
    first = start(tmp_path, database)
    (first.root / 'value.json').write_text('valid')
    first.checkpoint()
    with first.connect() as db:
        db.execute('UPDATE eda_workspace_files SET content=%s WHERE workspace=%s', (b'tampered', first.workspace))
    with pytest.raises(cloud.PersistenceUnavailable, match='verification'):
        start(tmp_path, database, 'corrupt')


def test_database_transaction_failure_rolls_back_all_file_changes(tmp_path, database, monkeypatch):
    first = start(tmp_path, database)
    (first.root / 'keep.json').write_text('old')
    (first.root / 'remove.json').write_text('still saved')
    first.checkpoint()
    original_connect = first.connect

    @contextmanager
    def failing_commit():
        with original_connect() as db:
            yield db
            raise RuntimeError('Synthetic failure before transaction commit')

    monkeypatch.setattr(first, 'connect', failing_commit)
    (first.root / 'keep.json').write_text('new')
    (first.root / 'remove.json').unlink()
    with pytest.raises(cloud.PersistenceUnavailable):
        first.checkpoint()
    recovered = start(tmp_path, database, 'after-failure')
    assert (recovered.root / 'keep.json').read_text() == 'old'
    assert (recovered.root / 'remove.json').read_text() == 'still saved'


def test_marked_cache_discards_uncommitted_changes_on_restart(tmp_path, database):
    first = start(tmp_path, database)
    (first.root / 'value.json').write_text('saved')
    first.checkpoint()
    (first.root / 'value.json').write_text('unsaved')
    (first.root / 'unsaved.json').write_text('not committed')
    replacement = start(tmp_path, database)
    assert (replacement.root / 'value.json').read_text() == 'saved'
    assert not (replacement.root / 'unsaved.json').exists()


def test_successful_mutation_is_durable_before_response(tmp_path, database):
    instance = start(tmp_path, database)
    app = FastAPI()

    @app.post('/api/save')
    def save():
        (instance.root / 'report.json').write_text('{"saved":true}')
        return {'saved': True}

    app.add_middleware(cloud.CloudWorkspaceMiddleware, workspace=instance)
    with TestClient(app) as client:
        assert client.post('/api/save').json() == {'saved': True}
    replacement = start(tmp_path, database, 'replacement')
    assert (replacement.root / 'report.json').read_text() == '{"saved":true}'


def test_failed_commit_never_sends_success_or_session_cookie(tmp_path, monkeypatch):
    instance = cloud.PostgresWorkspace(tmp_path / 'cache', 'unused')
    instance.root.mkdir()
    app = FastAPI()

    @app.post('/api/auth/login')
    def login():
        from fastapi.responses import JSONResponse
        response = JSONResponse({'success': True})
        response.set_cookie('session', 'synthetic')
        return response

    def fail():
        instance.healthy = False
        raise cloud.PersistenceUnavailable('Synthetic storage outage')

    monkeypatch.setattr(instance, 'checkpoint', fail)
    app.add_middleware(cloud.CloudWorkspaceMiddleware, workspace=instance)
    with TestClient(app) as client:
        response = client.post('/api/auth/login')
        assert response.status_code == 503
        assert 'set-cookie' not in response.headers
        assert client.get('/api/health').status_code == 503
    assert not instance.gate.locked()


def test_background_result_is_hidden_until_cloud_commit(tmp_path, monkeypatch):
    from core.jobs import JobManager
    manager = JobManager(max_workers=1)
    root = tmp_path / 'jobs'
    entered, release = threading.Event(), threading.Event()

    class SlowCloud:
        @contextmanager
        def transaction(self):
            yield
            entered.set()
            assert release.wait(5)

    monkeypatch.setattr(cloud, 'active', SlowCloud())
    try:
        job = manager.submit(root, 'report', lambda event, progress: {'synthetic': True})
        assert entered.wait(5)
        visible = manager.visible(root, manager.get(root, job['id']))
        assert visible['status'] == 'running' and visible['result'] is None
        release.set()
        manager.shutdown()
        assert manager.visible(root, manager.get(root, job['id']))['status'] == 'succeeded'
    finally:
        release.set()
        manager.shutdown()
