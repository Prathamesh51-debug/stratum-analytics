import hashlib
import json
import os
import sqlite3
import time
import zipfile
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from services import connectors, platform, recovery
from api.platform import build_router
from tests.test_platform4 import client_store
from core import access
from core.workspace_context import workspace_user


def test_platform_admin_boundaries_and_secret_reference(client_store):
    client, store, app = client_store
    app.include_router(build_router(store))
    assert client.get('/api/platform/readiness').status_code == 200
    assert client.get('/api/platform/readiness').json()['ready']
    assert client.post('/api/platform/connectors',json={'name':'a','customer_label':'Acme','secret_env':'EDA_PASSWORD','query':'SELECT 1 AS id','contract':{'id':'number'},'key_columns':['id']}).status_code == 422
    user = access.accounts(store).create_user('analyst','analyst-password-123')
    other = TestClient(app)
    assert other.post('/api/auth/login',json={'username':'analyst','password':'analyst-password-123'}).status_code == 200
    for method,path in [('get','/metrics'),('get','/readiness'),('get','/backups'),('post','/backups'),('get','/connectors')]:
        assert getattr(other,method)('/api/platform'+path).status_code == 403


def test_connector_incremental_checkpoint_replay_and_drift(client_store,monkeypatch):
    client, store, app = client_store
    app.include_router(build_router(store))
    monkeypatch.setenv('EDA_CONNECTOR_ACME','postgresql://test:never-persist@localhost/synthetic')
    request = {'name':'Orders','customer_label':'Acme','secret_env':'EDA_CONNECTOR_ACME','query':'SELECT id, amount, changed FROM orders',
               'contract':{'id':'text','amount':'number','changed':'number'},'key_columns':['id'],'watermark_column':'changed','interval_seconds':0}
    response = client.post('/api/platform/connectors',json=request)
    assert response.status_code == 201, response.text
    identifier = response.json()['id']
    records = [{'id':'001','amount':10,'changed':1},{'id':'002','amount':20,'changed':1}]
    checkpoints=[]
    def fetch(profile,checkpoint):
        checkpoints.append(checkpoint)
        return records.copy()
    monkeypatch.setattr(connectors,'fetch',fetch)
    first = client.post(f'/api/platform/connectors/{identifier}/refresh').json()
    assert first['rows'] == 2 and first['checkpoint'] == 1
    replay = client.post(f'/api/platform/connectors/{identifier}/refresh').json()
    assert replay['dataset_id'] == first['dataset_id'] and replay['replayed']
    records[:] = [{'id':'002','amount':21,'changed':2},{'id':'003','amount':30,'changed':2}]
    second = client.post(f'/api/platform/connectors/{identifier}/refresh').json()
    assert second['rows'] == 3 and second['checkpoint'] == 2
    assert checkpoints == [None,1,1]
    assert len(store.list()) == 2
    frame = store.frame(store.path(second['dataset_id']))
    assert frame['id'].tolist() == ['001','002','003']
    assert b'never-persist' not in (store._base_root/'.system'/'connectors.sqlite3').read_bytes()
    records[:] = [{'id':'003','amount':30,'changed':1}]
    assert client.post(f'/api/platform/connectors/{identifier}/refresh').status_code == 409
    assert connectors.get(store._base_root,identifier)[1]['checkpoint'] == 2
    records[:] = [{'id':'003','different_column':30,'changed':3}]
    assert client.post(f'/api/platform/connectors/{identifier}/refresh').status_code == 409
    records[:] = [{'id':'004','amount':30,'changed':3},{'id':'004','amount':50,'changed':3}]
    assert client.post(f'/api/platform/connectors/{identifier}/refresh').status_code == 409
    other = access.accounts(store).create_user('other-admin','other-admin-password','admin')
    access.accounts(store).update_user(response.json()['owner_id'],other['id'],disabled=True)
    with pytest.raises(HTTPException) as denied:
        connectors.refresh(store,identifier)
    assert denied.value.status_code == 403


def test_recovery_clean_restore_data_accounts_and_checksums(client_store):
    client, store, app = client_store
    app.include_router(build_router(store))
    dataset = store.create('synthetic.csv',b'id,value\n001,3\n')
    service = access.accounts(store)
    session = service.create_session(service.list_users()[0]['id'])
    response = client.post('/api/platform/backups',json={})
    assert response.status_code == 201, response.text
    backup = response.json()
    assert client.post(f"/api/platform/backups/{backup['id']}/verify").json()['verified']
    assert client.get(f"/api/platform/backups/{backup['id']}/download").status_code == 200
    result = client.post('/api/platform/restore',json={'backup_id':backup['id'],'staging_name':'staging-clean','confirmed':True})
    assert result.status_code == 200, result.text
    staging = store._base_root/'.system'/'recovery'/'staging-clean'
    assert (staging/dataset['id']/'working.csv').read_bytes() == (store.path(dataset['id'])/'working.csv').read_bytes()
    from core.accounts import AccountStore
    restored = AccountStore(staging/'.system')
    assert restored.authenticate('admin','admin-password-123')
    assert restored.session_user(session) is None
    assert service.session_user(session)
    assert client.post('/api/platform/restore',json={'backup_id':backup['id'],'staging_name':'staging-clean','confirmed':True}).status_code == 409
    with pytest.raises(HTTPException):
        recovery.restore_archive(recovery.backup_path(store._base_root,backup['id']),store._base_root,live_root=store._base_root)
    archive = recovery.backup_path(store._base_root,backup['id'])
    with archive.open('ab') as stream:
        stream.write(b'tamper')
    assert client.post(f"/api/platform/backups/{backup['id']}/verify").status_code == 422


@pytest.mark.parametrize('name',['../escape','/absolute','a\\b','C:/escape','CON.txt','a/../../b'])
def test_restore_rejects_traversal_and_windows_special_names(tmp_path,name):
    archive = tmp_path/'bad.zip'
    with zipfile.ZipFile(archive,'w') as output:
        output.writestr(name,'synthetic')
        output.writestr('backup-manifest.json',json.dumps({'format':1,'files':[{'path':name,'size':9,'sha256':hashlib.sha256(b'synthetic').hexdigest()}]}))
    with pytest.raises(HTTPException):
        recovery.restore_archive(archive,tmp_path/'staging')
    assert not (tmp_path/'staging').exists()


def test_restore_rejects_bomb_checksum_and_duplicate(tmp_path):
    archive = tmp_path/'bad.zip'
    with zipfile.ZipFile(archive,'w',compression=zipfile.ZIP_DEFLATED) as output:
        output.writestr('data.txt','a'*1000000)
        output.writestr('backup-manifest.json','{}')
    with pytest.raises(HTTPException):
        recovery.verify_archive(archive)
    with zipfile.ZipFile(archive,'w') as output:
        output.writestr('file','bad')
        output.writestr('backup-manifest.json',json.dumps({'format':1,'files':[{'path':'file','size':3,'sha256':'0'*64}]}))
    with pytest.raises(HTTPException):
        recovery.verify_archive(archive)


def test_retention_excludes_sources_and_undo_and_revalidates(client_store):
    client, store, app = client_store
    app.include_router(build_router(store))
    dataset = store.create('synthetic.csv',b'value\n1\n')
    folder=store.path(dataset['id'])
    for path in [folder/'reports'/'old.pdf',folder/'generated_charts'/'old.png',folder/'undo'/'required.pdf']:
        path.write_bytes(b'synthetic')
        os.utime(path,(time.time()-86400*40,)*2)
    preview=client.post('/api/platform/retention/preview',json={'older_than_days':30}).json()
    assert len(preview['files']) == 2
    (folder/'reports'/'old.pdf').write_bytes(b'changed')
    assert client.post('/api/platform/retention/confirm',json={'token':preview['token']}).status_code == 409
    assert (folder/'generated_charts'/'old.png').exists()
    preview=client.post('/api/platform/retention/preview',json={'older_than_days':30}).json()
    assert client.post('/api/platform/retention/confirm',json={'token':preview['token']}).json()['deleted_files'] == 1
    assert (folder/'undo'/'required.pdf').exists()
    assert (folder/'working.csv').exists()

def test_capacity_limits_readiness_and_atomic_reservations(client_store,monkeypatch):
    client, store, app = client_store
    app.include_router(build_router(store))
    acquired=[]
    try:
        for _ in range(platform.MAX_HEAVY_REQUESTS):
            platform.acquire(); acquired.append(True)
        assert client.post('/api/create',json={'value':1}).status_code == 429
        assert client.get('/api/auth/session').status_code == 200
        assert client.get('/api/platform/storage').status_code == 200
    finally:
        for _ in acquired:
            platform.release()
    real_usage=platform.usage
    monkeypatch.setattr(platform,'MAX_STORAGE_BYTES',100)
    monkeypatch.setattr(platform,'MIN_FREE_BYTES',1)
    monkeypatch.setattr(platform,'usage',lambda root:{'used_bytes':10,'free_bytes':10000,'quota_bytes':100,'over_quota':False})
    with platform.storage_reservation(store._base_root,60):
        with pytest.raises(HTTPException) as exc:
            with platform.storage_reservation(store._base_root,40):
                pass
        assert exc.value.status_code == 507
    with platform.storage_reservation(store._base_root,40):
        pass
    assert not platform._reserved_storage


def test_request_ids_early_auth_and_automatic_receipts(client_store):
    client, store, app = client_store
    anonymous=TestClient(app)
    response=anonymous.get('/api/auth/users')
    assert response.status_code == 401 and response.headers['x-request-id']
    response=client.post('/api/create',json={'value':9})
    assert response.status_code == 201
    receipts=client.get('/api/auth/operations').json()
    assert any(r['request_id'] == response.headers['x-operation-id'] and r['status'] == 201 for r in receipts)
    response=client.post('/api/create',json={'value':9},headers={'origin':'https://hostile.example'})
    assert response.status_code == 403 and response.headers['x-request-id']


def test_backup_repetitive_csv_and_busy_guard(client_store):
    client, store, app = client_store
    app.include_router(build_router(store))
    store.create('repetitive.csv',('text\n' + ('X'*100000)+'\n').encode())
    platform.acquire()
    try:
        assert client.post('/api/platform/backups').status_code == 409
    finally:
        platform.release()
    response=client.post('/api/platform/backups')
    assert response.status_code == 201, response.text
    assert client.post('/api/platform/backups/'+response.json()['id']+'/verify').status_code == 200


def test_scheduler_refresh_backup_retention_and_failure_backoff(client_store,monkeypatch):
    from api.platform import schedule, _save_schedule
    client, store, app=client_store
    router=build_router(store)
    app.include_router(router)
    monkeypatch.setenv('EDA_CONNECTOR_CLOCK','postgresql://test@localhost/synthetic')
    body={'name':'clock','customer_label':'Clock','secret_env':'EDA_CONNECTOR_CLOCK','query':'SELECT id FROM example',
          'contract':{'id':'number'},'key_columns':['id'],'interval_seconds':60}
    profile=client.post('/api/platform/connectors',json=body).json()
    def due():
        with connectors.connect(store._base_root) as db:
            row=db.execute('SELECT state FROM profiles WHERE id=?',(profile['id'],)).fetchone()
            state=json.loads(row['state']); state['next_refresh_at']=0
            db.execute('UPDATE profiles SET state=? WHERE id=?',(json.dumps(state),profile['id']))
    due()
    monkeypatch.setattr(connectors,'fetch',lambda *args:[{'id':1}])
    value={'enabled':True,'interval_hours':1,'retain_count':1,'next_run_at':0,'last_backup_id':None,'last_error':None}
    _save_schedule(store._base_root,value)
    router.run_scheduled_once()
    assert len(connectors.runs(store._base_root,profile['id'])) == 1
    assert schedule(store._base_root)['last_backup_id']
    assert schedule(store._base_root)['last_error'] is None
    assert len(recovery.list_backups(store._base_root)) == 1
    value=schedule(store._base_root); value['next_run_at']=0
    _save_schedule(store._base_root,value)
    router.run_scheduled_once()
    assert len(recovery.list_backups(store._base_root)) == 1
    due()
    def fail(*args):
        raise HTTPException(422,'synthetic unavailable')
    monkeypatch.setattr(connectors,'fetch',fail)
    router.run_scheduled_once()
    state=connectors.get(store._base_root,profile['id'])[1]
    assert state['next_refresh_at'] > time.time()
    assert state['checkpoint'] is None
    assert client.patch('/api/platform/connectors/'+profile['id'],json={'interval_seconds':0}).json()['next_refresh_at'] is None
    assert client.delete('/api/platform/connectors/'+profile['id']).json()['output_datasets_retained']


def test_idempotency_pending_and_role_change_cannot_replay(client_store):
    client, store, app=client_store
    headers={'idempotency-key':'role-bound'}
    first=client.post('/api/create',json={'value':7},headers=headers)
    assert first.status_code == 201
    service=access.accounts(store)
    admin=service.list_users()[0]
    other=service.create_user('second-admin','second-admin-password','admin')
    service.update_user(admin['id'],other['id'],role='analyst')
    assert client.post('/api/auth/login',json={'username':'admin','password':'admin-password-123'}).status_code == 200
    assert client.post('/api/create',json={'value':7},headers=headers).status_code == 409
    assert platform.receipt_start(store._base_root,admin['id'],'pending','hash','synthetic-request') is None
    with pytest.raises(HTTPException) as exc:
        platform.receipt_start(store._base_root,admin['id'],'pending','hash','synthetic-retry')
    assert exc.value.status_code == 409

def test_binary_receipts_replay_bytes_headers_and_large_terminal_status(client_store):
    from fastapi.responses import Response
    client, store, app=client_store
    payload=b'%PDF-1.4\n%\x93\x8c\x8b\x9e\n'
    @app.post('/api/synthetic-report')
    def binary():
        return Response(payload,media_type='application/pdf',headers={'Content-Disposition':'attachment; filename="synthetic.pdf"'})
    first=client.post('/api/synthetic-report',headers={'Idempotency-Key':'binary'})
    second=client.post('/api/synthetic-report',headers={'Idempotency-Key':'binary'})
    assert first.status_code == second.status_code == 200
    assert first.content == second.content == payload
    assert 'x-operation-warning' not in first.headers
    assert second.headers['content-type'] == 'application/pdf'
    assert second.headers['content-disposition'] == first.headers['content-disposition']
    assert second.headers['x-operation-id'] == first.headers['x-operation-id']
    assert second.headers['cache-control'] == 'no-store'
    @app.post('/api/large-report')
    def large():
        return Response(b'x'*(platform.MAX_RECEIPT_BYTES+1),media_type='application/pdf')
    assert client.post('/api/large-report',headers={'Idempotency-Key':'large'}).status_code == 200
    response=client.post('/api/large-report',headers={'Idempotency-Key':'large'})
    assert response.status_code == 409 and 'committed' in response.text
    with platform.connect(store._base_root) as db:
        assert db.execute("SELECT status FROM receipts WHERE key='large'").fetchone()['status'] == 200


def test_schema_initialization_concurrency_and_safe_close(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    def init(root):
        with platform.connect(root) as db:
            assert {'encoding','headers'}.issubset({r[1] for r in db.execute('PRAGMA table_info(receipts)')})
        return True
    with ThreadPoolExecutor(max_workers=4) as workers:
        results=list(workers.map(init,[tmp_path/'fresh']*20))
    assert all(results)
    # All SQLite handles close, so a copied store can be moved/deleted on Windows.
    path=tmp_path/'fresh'/'.system'/'platform.sqlite3'
    path.rename(path.with_suffix('.moved'))


def test_backup_reserves_duplicate_and_scratch_growth_before_write(client_store,monkeypatch):
    client, store, app=client_store
    app.include_router(build_router(store))
    (store._base_root/'synthetic.bin').write_bytes(b's'*65536)
    current=platform.usage(store._base_root)['used_bytes']
    monkeypatch.setattr(platform,'MAX_STORAGE_BYTES',current+40000)
    monkeypatch.setattr(platform,'MIN_FREE_BYTES',0)
    assert client.post('/api/platform/backups').status_code == 507
    assert recovery.list_backups(store._base_root) == []
    assert not list(recovery.backup_dir(store._base_root).glob('*.tmp'))
    assert not platform._reserved_storage


def test_backup_delete_requires_confirmation_and_works_above_quota(client_store,monkeypatch):
    client, store, app=client_store
    app.include_router(build_router(store))
    store.create('synthetic.csv',b'x\n1\n')
    backup=client.post('/api/platform/backups').json()
    monkeypatch.setattr(platform,'MAX_STORAGE_BYTES',1)
    assert client.delete('/api/platform/backups/'+backup['id']).status_code == 409
    assert client.delete('/api/platform/backups/'+backup['id']+'?confirmed=true').status_code == 200
    assert not recovery.list_backups(store._base_root)

def test_sqlite_wal_backup_captures_committed_rows_and_checks_integrity(client_store):
    client, store, app=client_store
    app.include_router(build_router(store))
    from contextlib import closing
    database=store._base_root/'.system'/'synthetic-wal.sqlite3'
    with closing(sqlite3.connect(database)) as writer:
        writer.execute('PRAGMA journal_mode=WAL')
        writer.execute('CREATE TABLE source(id INTEGER PRIMARY KEY,value TEXT)')
        writer.execute("INSERT INTO source VALUES(1,'committed-in-wal')")
        writer.commit()
        assert database.with_name(database.name+'-wal').exists()
        backup=client.post('/api/platform/backups').json()
        assert client.post('/api/platform/restore',json={'backup_id':backup['id'],'staging_name':'staging-wal','confirmed':True}).status_code == 200
    restored=store._base_root/'.system'/'recovery'/'staging-wal'/'.system'/'synthetic-wal.sqlite3'
    with closing(sqlite3.connect(restored)) as db:
        assert db.execute('SELECT value FROM source WHERE id=1').fetchone()[0] == 'committed-in-wal'
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'

def test_connector_rejects_unsafe_numeric_materialization_without_checkpoint(client_store,monkeypatch):
    client, store, app=client_store
    app.include_router(build_router(store))
    monkeypatch.setenv('EDA_CONNECTOR_NUMERIC','postgresql://test@localhost/synthetic')
    request={'name':'Numeric','customer_label':'Synthetic','secret_env':'EDA_CONNECTOR_NUMERIC','query':'SELECT id, amount FROM example',
             'contract':{'id':'text','amount':'number'},'key_columns':['id']}
    profile=client.post('/api/platform/connectors',json=request).json()
    monkeypatch.setattr(connectors,'fetch',lambda *args:[{'id':'001','amount':'1e1000'}])
    response=client.post('/api/platform/connectors/'+profile['id']+'/refresh')
    assert response.status_code == 409
    assert connectors.get(store._base_root,profile['id'])[1]['last_dataset_id'] is None
    assert store.list() == []
    assert not platform._reserved_storage

def test_share_uses_deployment_quota_even_for_member_destination(client_store,monkeypatch):
    client, store, app=client_store
    dataset=store.create('synthetic.csv',('value\n'+('x'*10000)+'\n').encode())
    user=access.accounts(store).create_user('recipient','recipient-password-123')
    before=(store.path(dataset['id'])/'working.csv').read_bytes()
    current=platform.usage(store._base_root)['used_bytes']
    monkeypatch.setattr(platform,'MAX_STORAGE_BYTES',current+15000)
    monkeypatch.setattr(platform,'MIN_FREE_BYTES',0)
    response=client.post('/api/auth/users/'+user['id']+'/datasets',json={'dataset_id':dataset['id']})
    assert response.status_code == 507
    assert (store.path(dataset['id'])/'working.csv').read_bytes() == before
    member=store._base_root/'workspaces'/user['id']/'datasets'
    assert not list(member.glob('*/metadata.json'))
    assert not platform._reserved_storage

def test_scheduler_starts_and_stops_with_service_lifespan(client_store):
    import threading
    client, store, app=client_store
    app.include_router(build_router(store))
    before={thread.ident for thread in threading.enumerate() if thread.name == 'eda-platform-scheduler'}
    with TestClient(app) as running:
        assert running.get('/api/auth/session').status_code == 200
        created=[thread for thread in threading.enumerate() if thread.name == 'eda-platform-scheduler' and thread.ident not in before]
        assert len(created) == 1 and created[0].is_alive()
    assert not created[0].is_alive()

def test_staging_restore_reserves_live_capacity_before_any_copy(client_store,monkeypatch):
    client, store, app=client_store
    app.include_router(build_router(store))
    dataset=store.create('synthetic.csv',('value\n'+'x'*100000+'\n').encode())
    backup=client.post('/api/platform/backups').json()
    source=(store.path(dataset['id'])/'working.csv').read_bytes()
    archive=recovery.backup_path(store._base_root,backup['id'])
    archive_hash=hashlib.sha256(archive.read_bytes()).hexdigest()
    used=platform.usage(store._base_root)['used_bytes']
    monkeypatch.setattr(platform,'MAX_STORAGE_BYTES',used+10000)
    monkeypatch.setattr(platform,'MIN_FREE_BYTES',0)
    with pytest.raises(HTTPException) as exc:
        recovery.restore_backup(store._base_root,backup['id'],'staging-quota')
    assert exc.value.status_code == 507
    assert not (store._base_root/'.system'/'recovery').exists()
    assert (store.path(dataset['id'])/'working.csv').read_bytes() == source
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == archive_hash
    assert not platform._reserved_storage


def test_external_staging_restore_checks_target_free_space_without_live_quota(client_store,monkeypatch,tmp_path):
    from types import SimpleNamespace
    client, store, app=client_store
    app.include_router(build_router(store))
    store.create('synthetic.csv',b'x\n1\n')
    backup=client.post('/api/platform/backups').json()
    archive=recovery.backup_path(store._base_root,backup['id'])
    monkeypatch.setattr(platform,'MAX_STORAGE_BYTES',1)
    target=tmp_path/'external-staging'
    with monkeypatch.context() as patch:
        patch.setattr(recovery.shutil,'disk_usage',lambda root:SimpleNamespace(free=0))
        with pytest.raises(HTTPException) as exc:
            recovery.restore_archive(archive,target,live_root=store._base_root,expected_sha256=backup['sha256'])
        assert exc.value.status_code == 507
        assert not target.exists()
    assert recovery.restore_archive(archive,target,live_root=store._base_root,expected_sha256=backup['sha256'])['restored']
    assert not platform._reserved_storage

def test_structured_request_logging_emits_with_default_warning_root():
    import subprocess
    import sys
    result=subprocess.run([sys.executable,'-c',
        "import logging; logging.getLogger().setLevel(logging.WARNING); from services import platform; "
        "platform.record('synthetic-request-id','POST','/api/synthetic',201,12.3); "
        "platform.record('synthetic-second-id','GET','/api/synthetic',200,1.0)"],
        capture_output=True,text=True,check=True)
    events=[json.loads(line) for line in result.stderr.splitlines()]
    assert len(events) == 2
    assert events[0] == {'request_id':'synthetic-request-id','method':'POST','path':'/api/synthetic','status':201,'elapsed_ms':12.3}
    assert events[1]['request_id'] == 'synthetic-second-id'
    assert all(set(event) == {'request_id','method','path','status','elapsed_ms'} for event in events)
