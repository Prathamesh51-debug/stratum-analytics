import contextvars
import json
import sqlite3
import threading
import time
from uuid import uuid4

import pytest

from core.accounts import AccountStore, audit
from core.jobs import JobManager, check_cancelled


@pytest.fixture(autouse=True)
def no_bootstrap(monkeypatch):
    monkeypatch.delenv("EDA_USERNAME", raising=False)
    monkeypatch.delenv("EDA_PASSWORD", raising=False)


def test_accounts_hash_password_and_persist_session_revocation(tmp_path):
    store = AccountStore(tmp_path)
    assert store.list_users() == []
    user = store.create_user("alice", "a-secure-password", "admin")
    assert set(user) == {"id", "username", "role", "created_at"}
    assert store.authenticate("ALICE", "a-secure-password") == user
    assert store.authenticate("alice", "wrong-password") is None
    assert store.authenticate("unknown", "a-secure-password") is None
    token = store.create_session(user["id"])
    assert AccountStore(tmp_path).session_user(token) == user
    assert b"a-secure-password" not in store.path.read_bytes()
    assert token.encode() not in store.path.read_bytes()
    AccountStore(tmp_path).revoke_session(token)
    assert AccountStore(tmp_path).session_user(token) is None


def test_account_validation_and_unique_username(tmp_path):
    store = AccountStore(tmp_path)
    for username, password, role in [("../x", "long-password", "admin"), ("alice", "short", "admin"),
                                     ("alice", "long-password", "superuser")]:
        with pytest.raises(ValueError):
            store.create_user(username, password, role)
    store.create_user("alice", "long-password", "viewer")
    with pytest.raises(ValueError, match="already exists"):
        store.create_user("ALICE", "long-password", "analyst")


def test_bootstrap_only_empty_store_and_sessions_expire(tmp_path, monkeypatch):
    monkeypatch.setenv("EDA_USERNAME", "configured-admin")
    monkeypatch.setenv("EDA_PASSWORD", "configured-password")
    store = AccountStore(tmp_path)
    user = store.authenticate("configured-admin", "configured-password")
    assert user["role"] == "admin"
    monkeypatch.setenv("EDA_PASSWORD", "changed-password")
    assert len(AccountStore(tmp_path).list_users()) == 1
    assert store.authenticate("configured-admin", "changed-password") is None
    token = store.create_session(user["id"])
    with sqlite3.connect(store.path) as connection:
        connection.execute("UPDATE sessions SET expires_at='2000-01-01T00:00:00+00:00'")
    assert store.session_user(token) is None
    assert AccountStore(tmp_path / "other").session_user(token) is None


def test_audit_scrubs_nested_credentials(tmp_path):
    audit(tmp_path, "test", {"username": "alice", "password": "hidden", "nested": {"access_token": "hidden"}})
    with sqlite3.connect(tmp_path / "audit.sqlite3") as connection:
        details = json.loads(connection.execute("SELECT details FROM events").fetchone()[0])
    assert details == {"username": "alice", "nested": {}}


def wait_status(manager, root, job_id, statuses):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        job = manager.get(root, job_id)
        if job["status"] in statuses:
            return job
        time.sleep(.01)
    pytest.fail(f"Job did not reach {statuses}: {manager.get(root, job_id)}")


def test_jobs_context_progress_persistence_and_tenant_isolation(tmp_path):
    tenant = contextvars.ContextVar("tenant")
    tenant.set("tenant-a")
    manager = JobManager()
    def work(cancel, progress):
        progress(.5, "Halfway")
        return {"tenant": tenant.get()}
    try:
        job = manager.submit(tmp_path / "a", "analysis", work)
        result = wait_status(manager, tmp_path / "a", job["id"], {"succeeded"})
        assert result["result"] == {"tenant": "tenant-a"}
        assert result["progress"] == 1
        with pytest.raises(KeyError):
            manager.get(tmp_path / "b", job["id"])
        assert manager.list(tmp_path / "b") == []
        with pytest.raises(ValueError):
            manager.get(tmp_path / "a", "../jobs")
    finally:
        manager.shutdown()
    restarted = JobManager()
    try:
        assert restarted.get(tmp_path / "a", job["id"])["status"] == "succeeded"
    finally:
        restarted.shutdown()


def test_queue_limit_and_cooperative_running_cancel(tmp_path):
    manager = JobManager(max_workers=1)
    started, release = threading.Event(), threading.Event()
    def blocking(cancel, progress):
        started.set()
        release.wait(5)
        check_cancelled(cancel)
        return "done"
    try:
        first = manager.submit(tmp_path, "first", blocking)
        assert started.wait(2)
        second = manager.submit(tmp_path, "second", lambda cancel, progress: "unexpected")
        with pytest.raises(ValueError, match="maximum"):
            manager.submit(tmp_path, "third", blocking)
        assert manager.cancel(tmp_path, second["id"])["status"] == "cancelled"
        pending = manager.cancel(tmp_path, first["id"])
        assert pending["status"] == "running"
        assert pending["cancel_requested"] is True
        release.set()
        assert wait_status(manager, tmp_path, first["id"], {"cancelled"})["result"] is None
    finally:
        release.set()
        manager.shutdown()


def test_cancel_after_work_commits_keeps_success(tmp_path):
    manager = JobManager()
    committed, release = threading.Event(), threading.Event()
    def work(cancel, progress):
        committed.set()
        release.wait(5)
        return {"committed": True}
    try:
        job = manager.submit(tmp_path, "report", work)
        assert committed.wait(2)
        manager.cancel(tmp_path, job["id"])
        release.set()
        result = wait_status(manager, tmp_path, job["id"], {"succeeded"})
        assert result["result"] == {"committed": True}
        assert manager.cancel(tmp_path, job["id"])["status"] == "succeeded"
    finally:
        release.set()
        manager.shutdown()


def test_restarted_manager_marks_unfinished_jobs_interrupted(tmp_path):
    manager = JobManager()
    manager.list(tmp_path)
    manager.shutdown()
    unfinished = {"id": str(uuid4()), "status": "running", "created_at": "2026-01-01T00:00:00+00:00"}
    with sqlite3.connect(tmp_path / "jobs.sqlite3") as connection:
        connection.execute("INSERT INTO jobs VALUES(?,?)", (unfinished["id"], json.dumps(unfinished)))
    restarted = JobManager()
    try:
        assert restarted.get(tmp_path, unfinished["id"])["status"] == "interrupted"
    finally:
        restarted.shutdown()


def test_job_failure_is_durable(tmp_path):
    manager = JobManager()
    def broken(cancel, progress):
        raise RuntimeError("Analysis failed")
    try:
        job = manager.submit(tmp_path, "analysis", broken)
        failed = wait_status(manager, tmp_path, job["id"], {"failed"})
        assert failed["error"] == "Analysis failed"
        assert failed["finished_at"]
    finally:
        manager.shutdown()
