import base64
import json
import secrets
import time
import hashlib
import logging
import os
from uuid import uuid4
from collections import defaultdict
from threading import Lock
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

import config
from core.accounts import AccountStore, audit, safe_audit
from core.workspace_context import workspace_user
from services.datasets import DatasetStore, write_json

COOKIE = "eda_session"
attempts = defaultdict(list)
attempt_lock = Lock()
MAX_ATTEMPT_KEYS = 4096
registration_attempts = defaultdict(list)


def signup_enabled():
    return os.getenv('EDA_ALLOW_SIGNUP', 'true').lower() == 'true'


def _authenticate(request, service, username, password):
    """Share failure budgets across cookie and Basic authentication transports."""
    if not 3 <= len(username) <= 64 or not 1 <= len(password) <= 1024:
        return None
    address = request.client.host if request.client else "unknown"
    namespace = str(service.path.resolve())
    key = (namespace, address, username.casefold())
    address_key = (namespace, address, None)
    now = time.monotonic()
    with attempt_lock:
        for current in list(attempts):
            recent = [stamp for stamp in attempts[current] if now - stamp < 300]
            if recent:
                attempts[current] = recent
            else:
                del attempts[current]
        if (len(attempts.get(key, [])) >= 10 or len(attempts.get(address_key, [])) >= 50 or
                len(attempts) + sum(current not in attempts for current in (key, address_key)) > MAX_ATTEMPT_KEYS):
            raise HTTPException(429, "Too many login attempts. Try again in five minutes.", headers={"Retry-After": "300"})
        attempts[key].append(now)
        attempts[address_key].append(now)
    user = service.authenticate(username, password)
    if user:
        with attempt_lock:
            attempts.pop(key, None)
            # Successful authentication does not consume the address failure budget.
            history = attempts.get(address_key, [])
            if now in history:
                history.remove(now)
            if not history:
                attempts.pop(address_key, None)
    return user


def accounts(store):
    directory = store._base_root / ".system"
    service = AccountStore(directory)
    if config.PASSWORD:
        service.bootstrap(config.USERNAME, config.PASSWORD)
    return service


def resolve_user(request, store):
    service = accounts(store)
    token = request.cookies.get(COOKIE)
    user = service.session_user(token) if token else None
    if user:
        return user
    authorization = request.headers.get("authorization", "")
    if authorization:
        try:
            scheme, encoded = authorization.split(" ", 1)
            username, password = base64.b64decode(encoded, validate=True).decode().split(":", 1)
            if scheme.lower() == "basic":
                return _authenticate(request, service, username, password)
        except (ValueError, UnicodeError):
            pass
    if not service.list_users() and not config.PASSWORD:
        return {"id": "local", "username": "Local workspace", "role": "admin"}
    return None


def install_access(app, store):
    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # Framework defaults echo raw inputs, including malformed passwords/DSNs.
        # ASCII escaping also makes errors containing lone surrogates serializable.
        details = [{key: error[key] for key in ("type", "loc", "msg") if key in error}
                   for error in exc.errors()]
        return Response(status_code=422, content=json.dumps({"detail": details}, ensure_ascii=True), media_type="application/json")

    @app.middleware("http")
    async def access_control(request, call_next):
        from services import platform
        from fastapi.responses import JSONResponse
        started = time.monotonic()
        request_id = str(uuid4())
        request.state.request_id = request_id
        def finish(response):
            response.headers['X-Request-ID'] = request_id
            if request.method in {'POST', 'PUT', 'PATCH', 'DELETE'} and 'X-Operation-ID' not in response.headers:
                response.headers['X-Operation-ID'] = request_id
            response.headers['X-Content-Type-Options'] = 'nosniff'
            response.headers['Referrer-Policy'] = 'same-origin'
            response.headers['X-Frame-Options'] = 'DENY'
            if request.url.path.startswith('/api/'):
                response.headers['Cache-Control'] = 'no-store'
            platform.record(request_id, request.method, request.url.path, response.status_code, (time.monotonic() - started) * 1000)
            return response
        public = request.url.path in {"/", "/favicon.png", "/favicon.svg", "/api/health", "/api/auth/login", "/api/auth/register", "/api/auth/session", "/api/auth/setup"} or request.url.path.startswith("/assets/")
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            allowed = {str(request.base_url).rstrip("/")}
            allowed.update(config.ALLOWED_ORIGINS)
            if not config.PRODUCTION:
                allowed.update({"http://localhost:5173", "http://127.0.0.1:5173"})
            if origin and origin not in allowed:
                return finish(Response(status_code=403, content='{"detail":"This request origin is not allowed."}', media_type="application/json"))
        try:
            # Password derivation and SQLite waits must not block the ASGI event loop.
            user = await run_in_threadpool(resolve_user, request, store)
        except HTTPException as exc:
            from fastapi.responses import JSONResponse
            return finish(JSONResponse(status_code=exc.status_code, content={"detail": exc.detail}, headers=exc.headers))
        except Exception:
            logging.getLogger('eda.requests').error('authentication_dependency_failed request_id=%s', request_id)
            return finish(JSONResponse(status_code=503, content={'detail': 'Account storage is unavailable. Retry after checking readiness.'}))
        if not user and not public:
            return finish(Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="Stratum Analytics"'}))
        if user and user["role"] == "viewer" and request.method not in {"GET", "HEAD", "OPTIONS"} and request.url.path not in {"/api/auth/logout", "/api/auth/password"}:
            return finish(Response(status_code=403, content='{"detail":"Viewer accounts have read-only access."}', media_type="application/json"))
        token = workspace_user.set(user)
        request.state.user = user
        heavy = False
        mutating = request.method in {'POST', 'PUT', 'PATCH', 'DELETE'} and request.url.path.startswith('/api/') and not request.url.path.startswith('/api/auth/')
        supplied_key = request.headers.get('idempotency-key') if mutating else None
        key = supplied_key if supplied_key is not None else ('operation:' + request_id if mutating else None)
        actor = user['id'] if user else 'anonymous'
        try:
            expensive_get = request.method == 'GET' and any(part in request.url.path.split('/') for part in {'eda', 'preview', 'statistics', 'correlation', 'export', 'download', 'reports', 'charts'})
            if expensive_get or request.method in {'POST', 'PUT', 'PATCH', 'DELETE'}:
                platform.acquire()
                heavy = True
            if user and request.method in {'POST', 'PUT', 'PATCH'} and not request.url.path.startswith(('/api/auth/', '/api/platform/retention/')):
                try:
                    length = int(request.headers.get('content-length', '0'))
                    if length < 0:
                        raise ValueError
                except ValueError:
                    raise HTTPException(400, 'Invalid Content-Length header.') from None
                await run_in_threadpool(platform.check_quota, store._base_root, length)
            if request.method in {'POST', 'PUT', 'PATCH', 'DELETE'} and request.url.path.startswith('/api/'):
                chunks = bytearray()
                async for chunk in request.stream():
                    if len(chunks) + len(chunk) > 27 * 1024**2:
                        raise HTTPException(413, 'The request body exceeds the 27 MB platform limit.')
                    chunks.extend(chunk)
                body = bytes(chunks)
                request._body = body
            if key:
                if supplied_key is not None and supplied_key.startswith('operation:'):
                    raise HTTPException(422, 'The operation: idempotency key prefix is reserved for server receipts.')
                fingerprint = hashlib.sha256((user['role'] if user else '').encode() + b'\0' + request.method.encode() + b'\0' + request.url.path.encode() + b'\0' + request.url.query.encode() + b'\0' + request.headers.get('content-type', '').encode() + b'\0' + body).hexdigest()
                receipt = await run_in_threadpool(platform.receipt_start, store._base_root, actor, key, fingerprint, request_id)
                if receipt:
                    if receipt['body'] is None:
                        raise HTTPException(409, 'The operation committed but its response is too large to replay. Inspect the operation receipt.')
                    content = base64.b64decode(receipt['body']) if receipt.get('encoding') == 'base64' else receipt['body'].encode('utf-8')
                    headers = {'content-type': 'application/json', **json.loads(receipt.get('headers') or '{}'), 'X-Operation-ID': receipt['request_id'], 'Idempotency-Replayed': 'true'}
                    return finish(Response(content=content, status_code=receipt['status'], headers=headers))
            response = await call_next(request)
            if key:
                content = b''.join([chunk async for chunk in response.body_iterator])
                response = Response(content=content, status_code=response.status_code, headers=dict(response.headers), media_type=response.media_type)
                try:
                    await run_in_threadpool(platform.receipt_finish, store._base_root, actor, key, response.status_code, content, dict(response.headers))
                except Exception:
                    platform.warning(store._base_root, request_id, 'receipt_finalize_failed')
                    response.headers['X-Operation-Warning'] = 'Receipt finalization unavailable; reconcile before retrying.'
            if request.method in {"POST", "PUT", "DELETE", "PATCH"}:
                try:
                    await run_in_threadpool(audit, store.root / '.system', 'request', {'request_id': request_id, 'user': user['username'] if user else None, 'method': request.method, 'path': request.url.path, 'status': response.status_code})
                except Exception:
                    platform.warning(store._base_root, request_id, 'audit_append_failed')
                    response.headers['X-Operation-Warning'] = 'Operation completed; audit publication failed. Preserve this operation ID.'
        except HTTPException as exc:
            response = JSONResponse(status_code=exc.status_code, content={'detail': exc.detail}, headers=exc.headers)
        except Exception:
            logging.getLogger('eda.requests').exception('request_failed request_id=%s', request_id)
            response = JSONResponse(status_code=500, content={'detail': 'The request could not be completed. Preserve the request ID for support.', 'request_id': request_id})
        finally:
            if heavy:
                platform.release()
            workspace_user.reset(token)
        return finish(response)


class Login(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=1, max_length=1024)


class NewAccount(Login):
    role: Literal["admin", "analyst", "viewer"] = "analyst"


class Registration(Login):
    model_config = {'extra': 'forbid'}
    password: str = Field(min_length=12, max_length=1024)


class ShareDataset(BaseModel):
    dataset_id: str


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=1024)
    new_password: str = Field(min_length=12, max_length=1024)


class PasswordReset(BaseModel):
    new_password: str = Field(min_length=12, max_length=1024)


class AccountUpdate(BaseModel):
    role: Literal['admin', 'analyst', 'viewer'] | None = None
    disabled: bool | None = None


def build_router(store):
    router = APIRouter(prefix="/api/auth", tags=["Accounts"])

    def cookie(response, service, user, request, password=None):
        try:
            token = service.create_session(user["id"], password=password)
        except ValueError as exc:
            raise HTTPException(401, 'The account changed while signing in. Sign in again.') from exc
        response.set_cookie(COOKIE, token, httponly=True, secure=config.SECURE_COOKIES or request.url.scheme == "https", samesite="lax", max_age=8 * 3600)

    @router.get("/session")
    def session(request: Request):
        return {"user": request.state.user, "authentication_enabled": bool(accounts(store).list_users()),
                "registration_enabled": signup_enabled() and bool(accounts(store).list_users())}

    @router.post('/register', status_code=201)
    def register(body: Registration, request: Request, response: Response):
        if not signup_enabled():
            raise HTTPException(403, 'Public registration is closed. Ask an administrator for an account.')
        if request.state.user and request.state.user['id'] != 'local':
            raise HTTPException(409, 'Sign out before creating a different account.')
        address = request.client.host if request.client else 'unknown'
        key = (str(store._base_root.resolve()), address)
        now = time.monotonic()
        with attempt_lock:
            for current in list(registration_attempts):
                registration_attempts[current] = [stamp for stamp in registration_attempts[current] if now - stamp < 3600]
                if not registration_attempts[current]:
                    del registration_attempts[current]
            if len(registration_attempts.get(key, [])) >= 5 or len(registration_attempts) >= MAX_ATTEMPT_KEYS:
                raise HTTPException(429, 'Registration limit reached. Please retry later.', headers={'Retry-After': '3600'})
            registration_attempts[key].append(now)
        service = accounts(store)
        try:
            user = service.register_user(body.username, body.password, limit=int(os.getenv('EDA_MAX_ACCOUNTS', '50')))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        cookie(response, service, user, request, body.password)
        return user

    @router.post("/login")
    def login(body: Login, request: Request, response: Response):
        service = accounts(store)
        user = _authenticate(request, service, body.username, body.password)
        if not user:
            raise HTTPException(401, "Username or password is incorrect.")
        cookie(response, service, user, request, body.password)
        safe_audit(service.root, "login", {"user": user["username"]})
        return user

    @router.post("/setup")
    def setup(body: Login, request: Request, response: Response):
        service = accounts(store)
        if config.PRODUCTION or service.list_users() or not request.state.user or request.state.user["id"] != "local":
            raise HTTPException(403, "Initial setup is unavailable.")
        try:
            user = service.bootstrap(body.username, body.password)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if user is None:
            raise HTTPException(409, "Initial setup was completed by another request. Sign in to continue.")
        cookie(response, service, user, request, body.password)
        return user

    @router.post("/logout")
    def logout(request: Request, response: Response):
        token = request.cookies.get(COOKIE)
        if token:
            accounts(store).revoke_session(token)
        response.delete_cookie(COOKIE)
        return {"signed_out": True}

    def require_admin(request):
        if not request.state.user or request.state.user["role"] != "admin" or request.state.user["id"] == "local":
            raise HTTPException(403, "Administrator access is required.")

    @router.get("/users")
    def users(request: Request):
        require_admin(request)
        return accounts(store).list_users()

    @router.get('/operations')
    def own_operation_receipts(request: Request):
        if not request.state.user:
            raise HTTPException(401, 'Sign in to inspect operation receipts.')
        from services import platform
        with platform.connect(store._base_root) as db:
            return [dict(row) for row in db.execute('SELECT key,request_id,status,created_at FROM receipts WHERE actor=? ORDER BY rowid DESC LIMIT 100', (request.state.user['id'],))]

    @router.post("/users", status_code=201)
    def create_user(body: NewAccount, request: Request):
        require_admin(request)
        try:
            user = accounts(store).create_user(body.username, body.password, body.role)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        safe_audit(accounts(store).root, "create_user", {"actor": request.state.user["username"], "user": user["username"], "role": user["role"]})
        return user

    @router.post('/password')
    def password_change(body: PasswordChange, request: Request, response: Response):
        if not request.state.user or request.state.user['id'] == 'local':
            raise HTTPException(403, 'Sign in to a configured account first.')
        try:
            result = accounts(store).change_password(request.state.user['id'], body.new_password, body.current_password)
        except (ValueError, UnicodeError) as exc:
            raise HTTPException(422, str(exc)) from exc
        response.delete_cookie(COOKIE)
        return result

    @router.patch('/users/{user_id}')
    def update_user(user_id: str, body: AccountUpdate, request: Request):
        require_admin(request)
        try:
            return accounts(store).update_user(user_id, request.state.user['id'], **body.model_dump())
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post('/users/{user_id}/reset-password')
    def reset_password(user_id: str, body: PasswordReset, request: Request):
        require_admin(request)
        try:
            return accounts(store).change_password(user_id, body.new_password, admin_reset=True)
        except (ValueError, UnicodeError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.post('/users/{user_id}/revoke-sessions')
    def revoke_sessions(user_id: str, request: Request):
        require_admin(request)
        return {'revoked_sessions': accounts(store).revoke_all_sessions(user_id)}

    @router.post("/users/{user_id}/datasets", status_code=201)
    def share_dataset(user_id: str, body: ShareDataset, request: Request):
        require_admin(request)
        user = next((item for item in accounts(store).list_users() if item["id"] == user_id), None)
        if not user:
            raise HTTPException(404, "User not found.")
        with store.lock(body.dataset_id):
            folder = store.path(body.dataset_id)
            content = (folder / "working.csv").read_bytes()
            destination = store._base_root if user["role"] == "admin" else store._base_root / "workspaces" / user["id"] / "datasets"
            target = DatasetStore(destination)
            from services.platform import storage_reservation
            with storage_reservation(store._base_root, len(content)*2 + 16*1024):
                shared = target.create("shared-working-copy.csv", content)
            shared["provenance"] = {"operation": "shared_working_copy", "source_dataset": body.dataset_id, "shared_by": request.state.user["username"]}
            write_json(target.path(shared["id"]) / "metadata.json", shared)
        return shared

    return router
