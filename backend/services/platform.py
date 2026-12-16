"""Bounded platform diagnostics, operation receipts and conservative artifact retention."""
from contextlib import contextmanager, closing
from datetime import datetime, timezone, timedelta
import hashlib
import base64
import json
import logging
from pathlib import Path
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time

from fastapi import HTTPException

MAX_STORAGE_BYTES = 2 * 1024**3
MIN_FREE_BYTES = 100 * 1024**2
MAX_HEAVY_REQUESTS = 4
MAX_RECEIPT_BYTES = 1024**2
MAX_RECEIPTS = 10000
_lock = threading.RLock()
_slots = threading.BoundedSemaphore(MAX_HEAVY_REQUESTS)
_metrics = {"requests": 0, "errors": 0, "active": 0, "total_ms": 0., "audit_failures": 0}
_maintenance = False
_reserved_storage = {}


def _request_logger():
    """Emit structured request events even when the host root logger defaults to WARNING."""
    logger = logging.getLogger('eda.requests')
    with _lock:
        if not any(getattr(handler, '_eda_request_handler', False) for handler in logger.handlers):
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter('%(message)s'))
            handler._eda_request_handler = True
            logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger


def now():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def connect(root):
    folder = Path(root) / '.system'
    folder.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(folder / 'platform.sqlite3', timeout=5)
    try:
        db.row_factory = sqlite3.Row
        with _lock:
            db.executescript('''CREATE TABLE IF NOT EXISTS receipts (
        actor TEXT,key TEXT,fingerprint TEXT,request_id TEXT,status INTEGER,body TEXT,
        created_at TEXT, PRIMARY KEY(actor,key));
        CREATE TABLE IF NOT EXISTS warnings (id INTEGER PRIMARY KEY,request_id TEXT,event TEXT,created_at TEXT);
        CREATE TABLE IF NOT EXISTS retention (token TEXT PRIMARY KEY,manifest TEXT,created REAL);''')
            columns = {row[1] for row in db.execute('PRAGMA table_info(receipts)')}
            if 'encoding' not in columns:
                db.execute("ALTER TABLE receipts ADD COLUMN encoding TEXT NOT NULL DEFAULT 'utf8'")
            if 'headers' not in columns:
                db.execute("ALTER TABLE receipts ADD COLUMN headers TEXT NOT NULL DEFAULT '{}'")
        with db:
            yield db
    finally:
        db.close()


def receipt_start(root, actor, key, fingerprint, request_id):
    if not key or len(key) > 128 or any(ord(c) < 33 or ord(c) > 126 for c in key):
        raise HTTPException(422, 'Idempotency-Key must contain 1–128 printable characters without spaces.')
    with _lock, connect(root) as db:
        # Named retry receipts last 30 days; request-only receipts retain the latest 1,000.
        db.execute("DELETE FROM receipts WHERE status IS NOT NULL AND created_at<?", ((datetime.now(timezone.utc)-timedelta(days=30)).isoformat(),))
        db.execute("DELETE FROM receipts WHERE key LIKE 'operation:%' AND status IS NOT NULL AND rowid NOT IN (SELECT rowid FROM receipts WHERE key LIKE 'operation:%' ORDER BY rowid DESC LIMIT 1000)")
        row = db.execute('SELECT * FROM receipts WHERE actor=? AND key=?', (actor, key)).fetchone()
        if row:
            if row['fingerprint'] != fingerprint:
                raise HTTPException(409, 'This idempotency key was already used for a different request.')
            if row['status'] is None:
                raise HTTPException(409, 'The previous request is in progress or was interrupted. Reconcile its operation receipt before retrying.')
            return dict(row)
        if db.execute('SELECT COUNT(*) FROM receipts').fetchone()[0] >= MAX_RECEIPTS:
            raise HTTPException(503, 'The durable operation receipt limit is reached. Archive receipts before accepting new keys.')
        db.execute('INSERT INTO receipts(actor,key,fingerprint,request_id,status,body,created_at) VALUES(?,?,?,?,NULL,NULL,?)', (actor, key, fingerprint, request_id, now()))
    return None


def receipt_finish(root, actor, key, status, body, headers=None):
    # Do not store response values from credential routes; access middleware excludes those routes.
    with connect(root) as db:
        safe_headers = {key.lower(): value for key, value in (headers or {}).items()
                        if key.lower() in {'content-type', 'content-disposition'}}
        db.execute('UPDATE receipts SET status=?,body=?,encoding=?,headers=? WHERE actor=? AND key=?',
                   (status, base64.b64encode(body).decode('ascii') if len(body) <= MAX_RECEIPT_BYTES else None,
                    'base64', json.dumps(safe_headers), actor, key))


def warning(root, request_id, event):
    with _lock:
        _metrics['audit_failures'] += int(event == 'audit_append_failed')
    try:
        with connect(root) as db:
            db.execute('INSERT INTO warnings(request_id,event,created_at) VALUES(?,?,?)', (request_id, event, now()))
            db.execute('DELETE FROM warnings WHERE id NOT IN (SELECT id FROM warnings ORDER BY id DESC LIMIT 10000)')
    except Exception:
        logging.getLogger('eda.platform').error('durable_warning_failed request_id=%s event=%s', request_id, event)


def record(request_id, method, route, status, elapsed):
    with _lock:
        _metrics['requests'] += 1
        _metrics['errors'] += int(status >= 500)
        _metrics['total_ms'] += elapsed
    _request_logger().info(json.dumps({'request_id': request_id, 'method': method,
        'path': route, 'status': status, 'elapsed_ms': round(elapsed, 2)}))


def acquire():
    with _lock:
        if _maintenance or not _slots.acquire(False):
            raise HTTPException(429, 'The server is at its heavy-work limit or taking a protected backup. Retry shortly.', headers={'Retry-After': '2'})
        _metrics['active'] += 1


def release():
    with _lock:
        _metrics['active'] -= 1
    _slots.release()


@contextmanager
def maintenance():
    """The caller owns one admission slot; reject new work until the snapshot completes."""
    global _maintenance
    with _lock:
        if _maintenance or _metrics['active'] != 1:
            raise HTTPException(409, 'Wait for other API operations to finish before taking a protected backup.')
        _maintenance = True
    try:
        yield
    finally:
        with _lock:
            _maintenance = False


def usage(root):
    root = Path(root)
    from core.cloud_workspace import active
    cloud = active if active is not None and root.resolve().is_relative_to(active.root) else None
    if cloud is not None:
        root = cloud.root
    quota = min(MAX_STORAGE_BYTES, cloud.max_bytes) if cloud is not None else MAX_STORAGE_BYTES
    root.mkdir(parents=True, exist_ok=True)
    size = 0
    for path in root.rglob('*'):
        try:
            if path.is_file() and not path.is_symlink():
                size += path.stat().st_size
        except FileNotFoundError:
            # A concurrent retention/deletion can only reduce actual usage.
            continue
    disk = shutil.disk_usage(root)
    return {'used_bytes': size, 'quota_bytes': quota, 'free_bytes': disk.free,
            'minimum_free_bytes': MIN_FREE_BYTES, 'over_quota': size >= quota}


def check_quota(root, incoming=0):
    state = usage(root)
    if state['used_bytes'] + incoming * 3 >= state['quota_bytes'] or state['free_bytes'] - incoming * 3 < MIN_FREE_BYTES:
        raise HTTPException(507, 'Storage capacity is insufficient. Review retention or increase available disk space.')


@contextmanager
def storage_reservation(root, expected_growth):
    """Reserve filesystem growth across concurrent dataset writers in this process."""
    namespace = str(Path(root).resolve())
    expected_growth = max(0, int(expected_growth))
    from core.workspace_context import workspace_user
    actor = workspace_user.get()
    account_namespace = None
    with _lock:
        state = usage(root)
        reserved = _reserved_storage.get(namespace, 0)
        if state['used_bytes'] + reserved + expected_growth >= state['quota_bytes'] or state['free_bytes'] - reserved - expected_growth < MIN_FREE_BYTES:
            raise HTTPException(507, 'Storage capacity is insufficient for this dataset change.')
        if actor and actor['role'] != 'admin':
            account_root = Path(root) / 'workspaces' / actor['id']
            account_namespace = namespace + ':' + actor['id']
            used = 0
            for path in account_root.rglob('*'):
                try:
                    if path.is_file() and not path.is_symlink():
                        used += path.stat().st_size
                except FileNotFoundError:
                    continue
            account_reserved = _reserved_storage.get(account_namespace, 0)
            if used + account_reserved + expected_growth > 8 * 1024**2:
                raise HTTPException(507, 'This demo account has an 8 MB storage limit. Delete unused datasets or import a smaller query result.')
            _reserved_storage[account_namespace] = account_reserved + expected_growth
        _reserved_storage[namespace] = reserved + expected_growth
    try:
        yield
    finally:
        with _lock:
            remaining = _reserved_storage.get(namespace, 0) - expected_growth
            if remaining > 0:
                _reserved_storage[namespace] = remaining
            else:
                _reserved_storage.pop(namespace, None)
            if account_namespace:
                remaining = _reserved_storage.get(account_namespace, 0) - expected_growth
                if remaining > 0:
                    _reserved_storage[account_namespace] = remaining
                else:
                    _reserved_storage.pop(account_namespace, None)


def metrics(root):
    from core.jobs import manager
    with _lock:
        values = dict(_metrics)
    with manager._lock:
        values['active_jobs_global'] = len(manager._tasks)
        values['maximum_active_jobs_global'] = manager.max_active_global
    values.update(maximum_heavy_requests=MAX_HEAVY_REQUESTS,
                  mean_latency_ms=round(values['total_ms'] / max(values['requests'], 1), 2))
    with connect(root) as db:
        values['recent_warnings'] = [dict(r) for r in db.execute('SELECT * FROM warnings ORDER BY id DESC LIMIT 25')]
    return values


def readiness(root):
    checks = {}
    try:
        with tempfile.TemporaryFile(dir=Path(root)) as probe:
            probe.write(b'readiness'); probe.flush()
        checks['storage_writable'] = True
    except OSError:
        checks['storage_writable'] = False
    try:
        with connect(root) as db:
            checks['database'] = db.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
        for path in (Path(root)/'.system').glob('*.sqlite3'):
            with closing(sqlite3.connect(f'file:{path.as_posix()}?mode=ro', uri=True, timeout=1)) as db:
                checks['database_' + path.stem] = db.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
    except (OSError, sqlite3.Error):
        checks['database'] = False
    from core.jobs import manager
    checks['queue'] = not manager.executor._shutdown
    from services import connectors
    import os
    checks['connector_secrets_configured'] = all(bool(os.getenv(profile['secret_env'])) for profile in connectors.profiles(root))
    checks['capacity'] = not usage(root)['over_quota'] and usage(root)['free_bytes'] >= MIN_FREE_BYTES
    return {'ready': all(checks.values()), 'checks': checks, 'storage': usage(root)}


def retention_preview(root, older_than_days):
    # Only regenerable dataset reports/charts are eligible. Sources, workflows, history and undo are never candidates.
    if not 1 <= older_than_days <= 3650:
        raise HTTPException(422, 'Retention age must be 1–3650 days.')
    root = Path(root).resolve()
    cutoff = time.time() - older_than_days * 86400
    candidates = []
    for p in root.rglob('*'):
        if p.is_symlink() or not p.is_file() or p.suffix.lower() not in {'.pdf', '.png'}:
            continue
        if p.parent.name not in {'reports', 'generated_charts'} or not (p.parent.parent / 'metadata.json').is_file():
            continue
        if not p.resolve().is_relative_to(root):
            continue
        stat = p.stat()
        if stat.st_mtime < cutoff:
            candidates.append({'path': p.relative_to(root).as_posix(), 'size': stat.st_size,
                               'sha256': hashlib.sha256(p.read_bytes()).hexdigest(), 'mtime_ns': stat.st_mtime_ns})
    token = secrets.token_urlsafe(32)
    with connect(root) as db:
        db.execute('DELETE FROM retention WHERE created<?', (time.time() - 900,))
        db.execute('INSERT INTO retention VALUES(?,?,?)', (token, json.dumps(candidates), time.time()))
    return {'token': token, 'expires_in_seconds': 900, 'files': candidates, 'reclaim_bytes': sum(c['size'] for c in candidates),
            'protected': ['original and working sources', 'workflow records', 'undo and cleaning history', 'connector checkpoints', 'backups']}


def retention_confirm(root, token, store):
    root = Path(root).resolve()
    with _lock, connect(root) as db:
        row = db.execute('SELECT * FROM retention WHERE token=?', (token,)).fetchone()
        if not row or row['created'] < time.time() - 900:
            raise HTTPException(409, 'Retention preview expired. Preview again.')
        manifest = json.loads(row['manifest'])
        # Validate every candidate before deleting any; take dataset locks to avoid deleting live report generation.
        from contextlib import ExitStack
        with ExitStack() as locks:
            for identifier in sorted({Path(c['path']).parts[-3] for c in manifest}):
                locks.enter_context(store.lock(identifier))
            for item in manifest:
                p = root / item['path']
                if p.is_symlink() or not p.resolve().is_relative_to(root) or not p.is_file() or p.stat().st_mtime_ns != item['mtime_ns'] or hashlib.sha256(p.read_bytes()).hexdigest() != item['sha256']:
                    raise HTTPException(409, 'An artifact changed after the preview. Preview again.')
            for item in manifest:
                (root / item['path']).unlink()
            db.execute('DELETE FROM retention WHERE token=?', (token,))
    return {'deleted_files': len(manifest), 'reclaimed_bytes': sum(c['size'] for c in manifest)}
