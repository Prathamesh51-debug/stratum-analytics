import json
import sqlite3

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import SecretStr

from core import access
from core.accounts import AccountStore
from core.usage import UsageLedger
from core.workspace_context import workspace_user
from services.database_boundary import connection_parameters
from services.datasets import DatasetStore


@pytest.fixture
def public_app(tmp_path, monkeypatch):
    monkeypatch.delenv('EDA_USERNAME', raising=False)
    monkeypatch.delenv('EDA_PASSWORD', raising=False)
    monkeypatch.setattr('config.PASSWORD', '')
    monkeypatch.setenv('EDA_ALLOW_SIGNUP', 'true')
    access.registration_attempts.clear()
    store = DatasetStore(tmp_path)
    AccountStore(tmp_path / '.system').create_user('owner', 'owner-password-for-tests', 'admin')
    app = FastAPI()
    access.install_access(app, store)
    app.include_router(access.build_router(store))
    from api.sql_workspace import build_router
    app.include_router(build_router(store))
    @app.get('/api/test/private')
    def private():
        return {'root': str(store.root)}
    return TestClient(app), store


def test_registration_is_public_but_never_grants_admin(public_app):
    client, store = public_app
    assert client.get('/api/test/private').status_code == 401
    assert client.get('/api/auth/session').json()['registration_enabled']
    body = {'username':'new-analyst','password':'a-strong-test-password'}
    assert client.post('/api/auth/register', json={**body,'role':'admin'}).status_code == 422
    reply = client.post('/api/auth/register', json=body)
    assert reply.status_code == 201 and reply.json()['role'] == 'analyst'
    assert body['password'] not in reply.text
    root = client.get('/api/test/private').json()['root']
    assert 'workspaces' in root and reply.json()['id'] in root
    assert client.get('/api/auth/users').status_code == 403
    assert client.post('/api/sql/connection/test',json={}).status_code == 403
    assert client.post('/api/auth/register',json=body).status_code == 409


def test_signup_can_be_closed_and_never_bootstraps_admin(public_app, monkeypatch, tmp_path):
    client, _ = public_app
    monkeypatch.setenv('EDA_ALLOW_SIGNUP','false')
    assert client.post('/api/auth/register',json={'username':'alice','password':'a-strong-test-password'}).status_code == 403
    with pytest.raises(ValueError, match='administrator'):
        AccountStore(tmp_path/'empty').register_user('alice','a-strong-test-password')


def test_registration_rejects_cross_origin_requests(public_app):
    client, _ = public_app
    assert client.post('/api/auth/register',headers={'Origin':'https://attacker.example'},json={'username':'alice','password':'a-strong-test-password'}).status_code == 403


def test_signup_limit_and_atomic_account_capacity(public_app, monkeypatch):
    client, store = public_app
    monkeypatch.setenv('EDA_MAX_ACCOUNTS','1')
    for _ in range(5):
        assert client.post('/api/auth/register',json={'username':'alice','password':'a-strong-test-password'}).status_code == 422
    assert client.post('/api/auth/register',json={'username':'alice','password':'a-strong-test-password'}).status_code == 429
    assert len(AccountStore(store._base_root/'.system').list_users()) == 1


@pytest.mark.parametrize('address', ['127.0.0.1','10.1.2.3','169.254.169.254','192.168.1.1','::1','::ffff:127.0.0.1','fe80::1','100.64.0.1','fec0::1','ff02::1','64:ff9b::7f00:1'])
def test_user_database_connections_block_internal_networks(monkeypatch,address):
    monkeypatch.setattr('services.database_boundary.socket.getaddrinfo',lambda *a,**kw:[(2,1,6,'',(address,5432))])
    with pytest.raises(HTTPException) as failure:
        connection_parameters('postgresql://readonly:private-password@db.example/db')
    assert failure.value.status_code == 422 and 'private-password' not in failure.value.detail


@pytest.mark.parametrize('suffix', ['?sslmode=disable','?hostaddr=127.0.0.1','?sslkey=/etc/passwd','?options=-c+default_transaction_read_only=off','?service=secret','?sslmode=require&sslmode=require'])
def test_dsn_options_cannot_read_server_files_or_bypass_tls(suffix):
    with pytest.raises(HTTPException):
        connection_parameters('postgresql://readonly:private-password@db.example/db'+suffix)


def test_public_database_connection_pins_dns_and_verifies_hostname(monkeypatch):
    monkeypatch.setattr('services.database_boundary.socket.getaddrinfo',lambda *a,**kw:[(2,1,6,'',('93.184.216.34',5432))])
    result=connection_parameters('postgresql://reader:p%40ssword@db.example/reporting?sslmode=require')
    assert result['hostaddr']=='93.184.216.34' and result['host']=='db.example'
    assert result['sslmode']=='verify-full' and result['sslrootcert']=='system'
    assert result['password']=='p@ssword'


def test_customer_database_attempts_are_rate_limited(monkeypatch):
    from services import database_boundary as boundary
    boundary._attempts.clear()
    monkeypatch.setattr(boundary.socket,'getaddrinfo',lambda *a,**kw:[(2,1,6,'',('93.184.216.34',5432))])
    token=workspace_user.set({'id':'connection-rate-test','role':'analyst','username':'alice'})
    try:
        for _ in range(20):
            connection_parameters('postgresql://reader:password@db.example/reporting')
        with pytest.raises(HTTPException) as failure:
            connection_parameters('postgresql://reader:password@db.example/reporting')
        assert failure.value.status_code==429 and failure.value.headers['Retry-After']=='60'
    finally:
        workspace_user.reset(token)
        boundary._attempts.clear()


def test_mixed_public_and_private_dns_answers_fail_closed(monkeypatch):
    monkeypatch.setattr('services.database_boundary.socket.getaddrinfo',lambda *a,**kw:[(2,1,6,'',('93.184.216.34',5432)),(2,1,6,'',('10.0.0.1',5432))])
    with pytest.raises(HTTPException):
        connection_parameters('postgresql://reader:password@db.example/reporting')


def test_analyst_can_test_own_database_but_not_server_credentials(public_app,monkeypatch):
    client,_=public_app
    client.post('/api/auth/register',json={'username':'alice','password':'a-strong-test-password'})
    assert client.post('/api/sql/connection/test',json={}).status_code==403
    seen=[]
    monkeypatch.setattr('services.sql_workspace.test_postgres',lambda secret: seen.append(secret.get_secret_value()) or {'connected':True,'read_only':True})
    reply=client.post('/api/sql/connection/test',json={'dsn':'postgresql://reader:private-password@public.example/reporting'})
    assert reply.status_code==200 and len(seen)==1 and 'private-password' not in reply.text
    assert client.post('/api/sql/connection/test',json={'dsn':'postgresql://reader:password@localhost/reporting','trusted':True}).status_code==422


def test_non_admin_storage_has_an_account_limit(tmp_path):
    store=DatasetStore(tmp_path)
    token=workspace_user.set({'id':'analyst-test','role':'analyst','username':'alice'})
    try:
        folder=tmp_path/'workspaces'/'analyst-test'
        folder.mkdir(parents=True)
        (folder/'padding').write_bytes(b'0'*(8*1024**2))
        with pytest.raises(HTTPException) as failure:
            store.create('small.csv',b'value\n1\n')
        assert failure.value.status_code==507
    finally:
        workspace_user.reset(token)


def test_site_usage_limit_is_independent_of_account_limit(tmp_path,monkeypatch):
    monkeypatch.setenv('EDA_DAILY_CHAT_LIMIT','1')
    monkeypatch.setenv('EDA_SITE_DAILY_CHAT_LIMIT','2')
    account=UsageLedger(tmp_path/'account')
    site=UsageLedger(tmp_path/'site',site=True)
    account.reserve(); site.reserve(); site.reserve()
    with pytest.raises(HTTPException):account.reserve()
    with pytest.raises(HTTPException):site.reserve()


def test_only_internal_callers_can_use_approved_private_database_profiles(monkeypatch):
    from services import sql_workspace as sql
    called=[]
    class Cursor:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def execute(self,query):pass
        def fetchone(self):return ('on',)
    class Connection:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def transaction(self):return self
        def cursor(self):return Cursor()
    def connect(dsn,**options):
        called.append((dsn,options))
        return Connection()
    monkeypatch.setattr(sql.psycopg,'connect',connect)
    def forbidden(dsn):raise AssertionError('A server-approved source should not use the public-DSN boundary')
    monkeypatch.setattr('services.database_boundary.connection_parameters',forbidden)
    assert sql.test_postgres(SecretStr('postgresql://operator:test-only@localhost/reporting'),trusted=True)['read_only']
    assert called[0][0].startswith('postgresql://operator:')


def test_global_provider_budget_blocks_paid_calls_across_workspaces(tmp_path,monkeypatch):
    from main import app,store
    from core.response_parser import ChatReply
    monkeypatch.setattr(store,'root',tmp_path)
    monkeypatch.setattr('main.API_KEY','test-only')
    monkeypatch.setattr('config.PASSWORD','')
    monkeypatch.delenv('EDA_USERNAME',raising=False)
    monkeypatch.delenv('EDA_PASSWORD',raising=False)
    monkeypatch.setenv('EDA_DAILY_CHAT_LIMIT','100')
    monkeypatch.setenv('EDA_SITE_DAILY_CHAT_LIMIT','1')
    calls=[]
    def fake_chat(folder,frame,request):
        calls.append(request.message)
        return ChatReply(summary='Two rows.',mode='openai',model='gpt-6-luna',session_id=request.session_id,
                         artifacts=[],steps=[],usage={'input_tokens':10,'output_tokens':5})
    monkeypatch.setattr('main.chat',fake_chat)
    client=TestClient(app)
    dataset=store.create('tiny.csv',b'value\n1\n2\n')
    body={'dataset_id':dataset['id'],'message':'Count the rows.'}
    assert client.post('/api/agent/chat',json=body).status_code==200
    assert client.post('/api/agent/chat',json=body).status_code==429
    assert len(calls)==1
