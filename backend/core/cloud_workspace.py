"""Bounded, single-writer PostgreSQL checkpoints for an ephemeral demo host.

Pandas and SQLite keep their local working formats. Successful mutations are
acknowledged only after the whole workspace checkpoint commits in PostgreSQL.
This is deliberately not a multi-replica filesystem or a data warehouse.
"""
from contextlib import closing, contextmanager
from functools import wraps
import hashlib
import json
import logging
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import tempfile
import threading
from uuid import uuid4

import anyio
import psycopg
from starlette.responses import JSONResponse

MAX_BYTES = 64 * 1024**2
MAX_FILES = 2000
MARKER = '.cloud-cache.json'
active = None
log = logging.getLogger('eda.cloud')


class PersistenceUnavailable(RuntimeError):
    pass


def safe_relative(value):
    path = PurePosixPath(value)
    if (not value or path.is_absolute() or '..' in path.parts or '\\' in value
            or ':' in value or str(path) != value or value == MARKER):
        raise PersistenceUnavailable('Invalid checkpoint path.')
    return path


def included(value):
    return (value != MARKER
            and not value.startswith(('.system/backups/', '.system/recovery/'))
            and not value.endswith(('-wal', '-shm', '-journal', '.tmp')))


class PostgresWorkspace:
    def __init__(self, root, dsn, workspace='default', max_bytes=MAX_BYTES):
        self.root = Path(root).resolve()
        if self.root == Path(self.root.anchor) or len(self.root.parts) < 3:
            raise PersistenceUnavailable('Use a dedicated cloud cache directory.')
        if not workspace or len(workspace) > 100:
            raise PersistenceUnavailable('Invalid workspace name.')
        self.dsn, self.workspace = dsn, workspace
        self.owner = str(uuid4())
        self.max_bytes = max_bytes
        self.gate = threading.Lock()
        self.healthy = True
        self.hashes = {}
        self.directories = set()

    def connect(self):
        # Transaction poolers reject session startup options. Set timeouts within
        # the transaction so they cannot leak to another pooled client.
        connection = psycopg.connect(self.dsn, connect_timeout=15)
        try:
            connection.execute("SET LOCAL statement_timeout = '30s'")
            connection.execute("SET LOCAL lock_timeout = '10s'")
            return connection
        except Exception:
            connection.close()
            raise

    def start(self):
        """Restore before routers open SQLite files; refuse unmarked local data."""
        self.root.mkdir(parents=True, exist_ok=True)
        marker = self.root / MARKER
        if any(self.root.iterdir()):
            if not marker.is_file() or marker.is_symlink():
                raise PersistenceUnavailable('Cloud cache is not empty. Use a new dedicated directory; local data will not be migrated automatically.')
            if json.loads(marker.read_text()) != {'workspace': self.workspace}:
                raise PersistenceUnavailable('Cloud cache belongs to a different workspace.')
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS eda_workspace_state (workspace text PRIMARY KEY, owner uuid NOT NULL, revision bigint NOT NULL DEFAULT 0)')
            db.execute('CREATE TABLE IF NOT EXISTS eda_workspace_files (workspace text NOT NULL REFERENCES eda_workspace_state(workspace), path text NOT NULL, sha256 text NOT NULL, content bytea NOT NULL, PRIMARY KEY(workspace,path))')
            db.execute('CREATE TABLE IF NOT EXISTS eda_workspace_directories (workspace text NOT NULL REFERENCES eda_workspace_state(workspace), path text NOT NULL, PRIMARY KEY(workspace,path))')
            db.execute('INSERT INTO eda_workspace_state(workspace,owner) VALUES(%s,%s) ON CONFLICT(workspace) DO NOTHING', (self.workspace, self.owner))
            db.execute('SELECT revision FROM eda_workspace_state WHERE workspace=%s FOR UPDATE', (self.workspace,)).fetchone()
            count, size = db.execute('SELECT count(*), coalesce(sum(octet_length(content)),0) FROM eda_workspace_files WHERE workspace=%s', (self.workspace,)).fetchone()
            if count > MAX_FILES or size > self.max_bytes:
                raise PersistenceUnavailable('Stored workspace exceeds this demo instance capacity.')
            with tempfile.TemporaryDirectory(prefix='eda-restore-', dir=self.root.parent) as scratch:
                stage = Path(scratch)
                rows = db.execute('SELECT path FROM eda_workspace_directories WHERE workspace=%s', (self.workspace,)).fetchall()
                if len(rows) > MAX_FILES:
                    raise PersistenceUnavailable('Too many workspace directories.')
                for (name,) in rows:
                    relative = safe_relative(name)
                    if not included(name + '/'):
                        raise PersistenceUnavailable('Invalid checkpoint directory.')
                    stage.joinpath(*relative.parts).mkdir(parents=True, exist_ok=True)
                    self.directories.add(name)
                for name, digest, content in db.execute('SELECT path,sha256,content FROM eda_workspace_files WHERE workspace=%s ORDER BY path', (self.workspace,)):
                    relative = safe_relative(name)
                    data = bytes(content)
                    if not included(name) or hashlib.sha256(data).hexdigest() != digest:
                        raise PersistenceUnavailable('Checkpoint verification failed.')
                    target = stage.joinpath(*relative.parts)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                    self.hashes[name] = digest
                # Only a marked cloud cache can be replaced; all paths stay under it.
                for path in self.root.rglob('*'):
                    if path.is_symlink() or not path.resolve().is_relative_to(self.root):
                        raise PersistenceUnavailable('Cloud cache cannot contain links.')
                for path in self.root.iterdir():
                    if path.is_dir():
                        shutil.rmtree(path)
                    else:
                        path.unlink()
                for path in stage.iterdir():
                    shutil.move(str(path), str(self.root / path.name))
                marker.write_text(json.dumps({'workspace': self.workspace}))
            # A new process fences older processes during Render's deploy overlap.
            db.execute('UPDATE eda_workspace_state SET owner=%s WHERE workspace=%s', (self.owner, self.workspace))

    def capture(self):
        files, directories, total = {}, set(), 0
        for path in sorted(self.root.rglob('*')):
            if path.is_symlink() or not path.resolve().is_relative_to(self.root):
                raise PersistenceUnavailable('Cloud cache cannot contain links.')
            name = path.relative_to(self.root).as_posix()
            if path.is_dir() and included(name + '/'):
                safe_relative(name)
                directories.add(name)
                if len(directories) > MAX_FILES:
                    raise PersistenceUnavailable('Too many workspace directories.')
            if not path.is_file() or not included(name):
                continue
            safe_relative(name)
            if len(files) >= MAX_FILES or path.stat().st_size > self.max_bytes - total:
                raise PersistenceUnavailable('Workspace exceeds the 64 MiB cloud demo limit. Delete data or use a larger deployment.')
            if path.suffix == '.sqlite3':
                # SQLite's backup API includes committed WAL pages, never torn copies.
                with closing(sqlite3.connect(path, timeout=10)) as source, closing(sqlite3.connect(':memory:')) as target:
                    source.backup(target)
                    content = target.serialize()
            else:
                content = path.read_bytes()
            total += len(content)
            if total > self.max_bytes:
                raise PersistenceUnavailable('Workspace exceeds the 64 MiB cloud demo limit.')
            files[name] = (hashlib.sha256(content).hexdigest(), content)
        return files, directories

    def checkpoint(self, verify_owner=True):
        if not self.healthy:
            raise PersistenceUnavailable('Cloud storage requires a service restart.')
        try:
            files, directories = self.capture()
            hashes = {name: value[0] for name, value in files.items()}
            changed = hashes != self.hashes or directories != self.directories
            if not changed and not verify_owner:
                return
            with self.connect() as db:
                row = db.execute('SELECT owner FROM eda_workspace_state WHERE workspace=%s FOR UPDATE', (self.workspace,)).fetchone()
                if row is None or str(row[0]) != self.owner:
                    raise PersistenceUnavailable('This process has been replaced by a newer deployment.')
                for name, (digest, content) in files.items():
                    if self.hashes.get(name) != digest:
                        db.execute('INSERT INTO eda_workspace_files(workspace,path,sha256,content) VALUES(%s,%s,%s,%s) ON CONFLICT(workspace,path) DO UPDATE SET sha256=excluded.sha256,content=excluded.content', (self.workspace, name, digest, content))
                for name in self.hashes.keys() - hashes.keys():
                    db.execute('DELETE FROM eda_workspace_files WHERE workspace=%s AND path=%s', (self.workspace, name))
                for name in directories - self.directories:
                    db.execute('INSERT INTO eda_workspace_directories(workspace,path) VALUES(%s,%s) ON CONFLICT DO NOTHING', (self.workspace, name))
                for name in self.directories - directories:
                    db.execute('DELETE FROM eda_workspace_directories WHERE workspace=%s AND path=%s', (self.workspace, name))
                if changed:
                    db.execute('UPDATE eda_workspace_state SET revision=revision+1 WHERE workspace=%s', (self.workspace,))
            self.hashes = hashes
            self.directories = directories
        except Exception as exc:
            self.healthy = False
            # Provider exception strings can contain credentials. Log the type only.
            log.error('workspace_checkpoint_failed exception_type=%s', type(exc).__name__)
            raise PersistenceUnavailable('Cloud storage could not save this change. Restart the service to recover the last committed workspace.') from None

    @contextmanager
    def transaction(self, verify_owner=True):
        with self.gate:
            if not self.healthy:
                raise PersistenceUnavailable('Cloud storage is unavailable.')
            try:
                yield
            finally:
                self.checkpoint(verify_owner=verify_owner)


def durable_operation(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        if active is None:
            return function(*args, **kwargs)
        with active.transaction(verify_owner=False):
            return function(*args, **kwargs)
    return wrapped


def configure(root):
    global active
    dsn = os.getenv('EDA_WORKSPACE_DSN', '')
    if not dsn:
        return None
    # Explicit opt-in ensures normal local datasets are never silently uploaded.
    if not os.getenv('EDA_STORAGE_DIR'):
        raise PersistenceUnavailable('Set a dedicated EDA_STORAGE_DIR for the cloud cache.')
    active = PostgresWorkspace(root, dsn, os.getenv('EDA_WORKSPACE_NAME', 'default'))
    try:
        active.start()
    except Exception as exc:
        message = str(exc).lower()
        reason = ('dns_resolution' if any(part in message for part in ['resolve host', 'translate host', 'name or service not known'])
                  else 'authentication' if 'password authentication' in message
                  else 'unsupported_startup_parameter' if 'unsupported startup' in message
                  else 'connection_timeout' if 'timeout' in message or 'timed out' in message
                  else 'tls' if 'ssl' in message or 'tls' in message
                  else 'connection_or_storage')
        log.error('workspace_restore_failed exception_type=%s reason=%s', type(exc).__name__, reason)
        raise PersistenceUnavailable('Cloud workspace restore failed; startup stopped to protect stored data.') from None
    return active


class CloudWorkspaceMiddleware:
    def __init__(self, app, workspace):
        self.app, self.workspace = app, workspace

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        path = scope.get('path', '')
        if not self.workspace.healthy and (path.startswith('/api/') or path == '/'):
            return await JSONResponse({'detail': 'Cloud storage is unavailable. The service must restart to recover saved data.'}, status_code=503)(scope, receive, send)
        mutation = path.startswith('/api/') and scope['method'] not in {'GET', 'HEAD', 'OPTIONS'}
        cancellation = path.startswith('/api/jobs/') and path.endswith('/cancel')
        if not mutation or cancellation:
            # Cancellation remains responsive during a job. Its final state is
            # checkpointed with the job, or recovered as interrupted on restart.
            return await self.app(scope, receive, send)
        acquired = await anyio.to_thread.run_sync(lambda: self.workspace.gate.acquire(timeout=10))
        if not acquired:
            return await JSONResponse({'detail': 'A workspace change is still running. Try again shortly.'}, status_code=503)(scope, receive, send)
        messages = []

        async def buffer(message):
            messages.append(message)

        try:
            if not self.workspace.healthy:
                raise PersistenceUnavailable('Cloud storage unavailable.')
            try:
                await self.app(scope, receive, buffer)
            finally:
                await anyio.to_thread.run_sync(self.workspace.checkpoint)
            for message in messages:
                await send(message)
        except PersistenceUnavailable as exc:
            await JSONResponse({'detail': str(exc)}, status_code=503)(scope, receive, send)
        finally:
            self.workspace.gate.release()
