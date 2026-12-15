"""Administrator-only deployment operations. One scheduler per service process."""
from datetime import datetime, timezone
import json
from pathlib import Path
import threading
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from core import jobs
from services import connectors, platform, recovery
from services.datasets import read_json, write_json

class RetentionPreview(BaseModel):
    older_than_days: int = Field(default=30,ge=1,le=3650)

class RetentionConfirm(BaseModel):
    token: str = Field(min_length=1,max_length=128)

class Restore(BaseModel):
    backup_id: str
    staging_name: str
    confirmed: bool = False

class BackupSchedule(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: bool = False
    interval_hours: int = Field(default=24,ge=1,le=720)
    retain_count: int = Field(default=7,ge=1,le=30)


class ConnectorSchedule(BaseModel):
    model_config = ConfigDict(extra='forbid')
    interval_seconds: int = Field(ge=0,le=86400*30)


def _schedule_path(root):
    return Path(root)/'.system'/'backup-schedule.json'


def schedule(root):
    path = _schedule_path(root)
    return read_json(path) if path.exists() else {**BackupSchedule().model_dump(),'next_run_at':None,'last_backup_id':None,'last_error':None}


def _save_schedule(root, value):
    path = _schedule_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path,value)


def build_router(store):
    def admin(request: Request):
        user = getattr(request.state,'user',None)
        if not user or user['role'] != 'admin' or user['id'] == 'local':
            raise HTTPException(403,'Sign in as a configured administrator to use deployment operations.')
        return user
    router = APIRouter(prefix='/api/platform',tags=['Platform'],dependencies=[Depends(admin)])
    root = store._base_root
    scheduler_stop = threading.Event()
    scheduler_lock = threading.RLock()
    scheduler_thread = None

    @router.get('/metrics')
    def metrics():
        return platform.metrics(root)

    @router.get('/readiness')
    def readiness():
        value = platform.readiness(root)
        return JSONResponse(status_code=200 if value['ready'] else 503,content=value)

    @router.get('/storage')
    def storage():
        return platform.usage(root)

    @router.get('/receipts')
    def receipts(request: Request):
        with platform.connect(root) as db:
            return [dict(r) for r in db.execute('SELECT key,request_id,status,created_at FROM receipts WHERE actor=? ORDER BY rowid DESC LIMIT 100',(request.state.user['id'],))]

    @router.post('/retention/preview')
    def retention_preview(body: RetentionPreview):
        return platform.retention_preview(root,body.older_than_days)

    @router.post('/retention/confirm')
    def retention_confirm(body: RetentionConfirm):
        return platform.retention_confirm(root,body.token,store)

    @router.get('/connectors')
    def connector_list():
        return connectors.profiles(root)

    @router.post('/connectors',status_code=201)
    def connector_create(body: connectors.Profile,request: Request):
        return connectors.create(root,body,request.state.user['id'])

    @router.post('/connectors/{identifier}/test')
    def connector_test(identifier: str):
        return connectors.test(root,identifier)

    @router.post('/connectors/{identifier}/refresh')
    def connector_refresh(identifier: str):
        return connectors.refresh(store,identifier)

    @router.get('/connectors/{identifier}/runs')
    def connector_runs(identifier: str):
        return connectors.runs(root,identifier)

    @router.patch('/connectors/{identifier}')
    def connector_schedule(identifier: str, body: ConnectorSchedule):
        return connectors.set_interval(root,identifier,body.interval_seconds)

    @router.delete('/connectors/{identifier}')
    def connector_delete(identifier: str):
        return connectors.delete(root,identifier)

    @router.get('/backups')
    def backup_list():
        return recovery.list_backups(root)

    def safe_backup():
        with platform.maintenance(), jobs.manager._lock:
            if jobs.manager._tasks:
                raise HTTPException(409,'Wait for background jobs to finish before taking a deployment backup.')
            platform.check_quota(root)
            return recovery.create_backup(root,store)

    @router.post('/backups',status_code=201)
    def backup_create():
        with scheduler_lock:
            return safe_backup()

    @router.get('/backups/{identifier}/download')
    def backup_download(identifier: str):
        recovery.verify_backup(root,identifier)
        return FileResponse(recovery.backup_path(root,identifier),media_type='application/zip',filename='eda-backup-' + identifier + '.zip')

    @router.post('/backups/{identifier}/verify')
    def backup_verify(identifier: str):
        return recovery.verify_backup(root,identifier)

    @router.delete('/backups/{identifier}')
    def backup_delete(identifier: str, confirmed: bool = False):
        if not confirmed:
            raise HTTPException(409, 'Confirm deletion of this protected backup.')
        with scheduler_lock:
            path = recovery.backup_path(root, identifier)
            path.unlink()
            path.with_suffix('.json').unlink(missing_ok=True)
        return {'deleted': True, 'id': identifier}

    @router.post('/restore')
    def backup_restore(body: Restore):
        if not body.confirmed:
            raise HTTPException(409,'Confirm restoration into an empty isolated staging store.')
        with scheduler_lock:
            with platform.maintenance():
                return recovery.restore_backup(root,body.backup_id,body.staging_name)

    @router.get('/backup-schedule')
    def backup_schedule():
        with scheduler_lock:
            return schedule(root)

    @router.patch('/backup-schedule')
    def backup_schedule_update(body: BackupSchedule):
        with scheduler_lock:
            old = schedule(root)
            value = {**old,**body.model_dump(),'next_run_at':time.time()+body.interval_hours*3600 if body.enabled else None}
            _save_schedule(root,value)
            return value

    from core.cloud_workspace import durable_operation

    @durable_operation
    def run_scheduled_once():
        try:
            # Background work shares the same admission limit as foreground requests.
            platform.acquire()
        except HTTPException:
            return
        try:
            for profile in connectors.profiles(root):
                if profile['interval_seconds'] and profile.get('next_refresh_at',0) <= time.time():
                    try:
                        connectors.refresh(store,profile['id'])
                    except Exception:
                        platform.warning(root,'scheduler','connector_refresh_failed:' + profile['id'])
                        # Back off errors to the configured interval rather than retrying every tick.
                        with connectors.connect(root) as db:
                            row = db.execute('SELECT state FROM profiles WHERE id=?',(profile['id'],)).fetchone()
                            if row:
                                state = json.loads(row['state'])
                                state['next_refresh_at'] = time.time()+profile['interval_seconds']
                                db.execute('UPDATE profiles SET state=? WHERE id=?',(json.dumps(state),profile['id']))
            with scheduler_lock:
                value = schedule(root)
                if value['enabled'] and value.get('next_run_at',0) <= time.time():
                    try:
                        result = safe_backup()
                        value.update(last_backup_id=result['id'],last_error=None)
                        for old in recovery.list_backups(root)[value['retain_count']:]:
                            path = recovery.backup_path(root,old['id'])
                            path.unlink()
                            path.with_suffix('.json').unlink(missing_ok=True)
                    except Exception:
                        value['last_error'] = 'Scheduled backup failed. Check readiness and active jobs.'
                        platform.warning(root,'scheduler','backup_failed')
                    value['next_run_at'] = time.time()+value['interval_hours']*3600
                    _save_schedule(root,value)
        except Exception:
            platform.warning(root,'scheduler','scheduler_tick_failed')
        finally:
            platform.release()

    # Kept on the router for deterministic stopped-clock acceptance checks and operator diagnostics.
    router.run_scheduled_once = run_scheduled_once

    def tick():
        while not scheduler_stop.wait(10):
            run_scheduled_once()

    @router.on_event('startup')
    def start_scheduler():
        nonlocal scheduler_thread
        with scheduler_lock:
            # Some FastAPI router/lifespan combinations invoke legacy startup hooks twice.
            if scheduler_thread is not None and scheduler_thread.is_alive():
                return
            scheduler_stop.clear()
            scheduler_thread = threading.Thread(target=tick,name='eda-platform-scheduler',daemon=True)
            scheduler_thread.start()

    @router.on_event('shutdown')
    def stop_scheduler():
        scheduler_stop.set()
        if scheduler_thread:
            scheduler_thread.join(timeout=6)

    return router
