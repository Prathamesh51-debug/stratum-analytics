"""Bounded background work with tenant-scoped durable status and cancellation."""

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import threading
from uuid import UUID, uuid4


class JobCancelled(Exception):
    """Raise only before committing a result when cancellation was requested."""


def check_cancelled(event):
    if event.is_set():
        raise JobCancelled("Cancellation requested.")


def _now():
    return datetime.now(timezone.utc).isoformat()


class JobManager:
    def __init__(self, max_workers=2, max_active_per_root=2, max_active_global=8):
        self.executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="eda-job")
        self.max_active_per_root = max_active_per_root
        self.max_active_global = max_active_global
        self._lock = threading.RLock()
        self._initialized = set()
        self._tasks = {}
        self._cloud_pending = set()

    def _root(self, root):
        root = Path(root).resolve()
        with self._lock:
            if root not in self._initialized:
                root.mkdir(parents=True, exist_ok=True)
                with self._connect(root) as connection:
                    connection.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
                    for row in connection.execute("SELECT id,data FROM jobs").fetchall():
                        job = json.loads(row[1])
                        if job["status"] in {"queued", "running"}:
                            job.update(status="interrupted", finished_at=_now(), error="Server restarted before this job finished.")
                            self._save(connection, job)
                self._initialized.add(root)
        return root

    @staticmethod
    @contextmanager
    def _connect(root):
        connection = sqlite3.connect(root / "jobs.sqlite3", timeout=30)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    @staticmethod
    def _save(connection, job):
        connection.execute("INSERT OR REPLACE INTO jobs(id,data) VALUES(?,?)", (job["id"], json.dumps(job, allow_nan=False)))

    @staticmethod
    def _id(job_id):
        try:
            if str(UUID(str(job_id))) != job_id:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise ValueError("Invalid job ID.") from None
        return job_id

    def get(self, root, job_id):
        job_id = self._id(job_id)
        root = self._root(root)
        with self._connect(root) as connection:
            row = connection.execute("SELECT data FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise KeyError("Job not found.")
        return json.loads(row[0])

    def list(self, root):
        root = self._root(root)
        with self._connect(root) as connection:
            jobs = [json.loads(row[0]) for row in connection.execute("SELECT data FROM jobs")]
        return sorted(jobs, key=lambda job: job["created_at"], reverse=True)

    def _update(self, root, job_id, **values):
        with self._lock:
            job = self.get(root, job_id)
            job.update(values)
            with self._connect(root) as connection:
                self._save(connection, job)
            return job

    def submit(self, root, kind, work, metadata=None):
        """Call work(cancel_event, progress(value, message='')) in a copied ContextVar context."""
        if not callable(work):
            raise ValueError("Job work must be callable.")
        root = self._root(root)
        context = copy_context()
        event = threading.Event()
        with self._lock:
            if len(self._tasks) >= self.max_active_global:
                raise ValueError("The server already has the maximum number of active jobs.")
            if sum(job["status"] in {"queued", "running"} for job in self.list(root)) >= self.max_active_per_root:
                raise ValueError("This workspace already has the maximum number of active jobs.")
            job = {"id": str(uuid4()), "kind": str(kind)[:64], "status": "queued", "created_at": _now(),
                   "started_at": None, "finished_at": None, "progress": 0, "message": "", "cancel_requested": False,
                   "result": None, "error": None, "metadata": metadata or {}}
            with self._connect(root) as connection:
                self._save(connection, job)
            key = (root, job["id"])
            self._tasks[key] = {"event": event, "future": None}
            try:
                future = self.executor.submit(context.run, self._run, root, job["id"], work, event)
            except Exception:
                self._tasks.pop(key, None)
                self._update(root, job["id"], status="failed", finished_at=_now(), error="Unable to start the job.")
                raise
            self._tasks[key]["future"] = future
        return job

    def _run(self, root, job_id, work, event):
        from core import cloud_workspace
        if cloud_workspace.active is None:
            return self._run_local(root, job_id, work, event)
        with self._lock:
            self._cloud_pending.add((root, job_id))
        try:
            with cloud_workspace.active.transaction():
                return self._run_local(root, job_id, work, event)
        finally:
            with self._lock:
                self._cloud_pending.discard((root, job_id))

    def visible(self, root, job):
        """Do not expose terminal results before the cloud commit completes."""
        with self._lock:
            pending = (Path(root).resolve(), job['id']) in self._cloud_pending
        if pending and job['status'] in {'succeeded', 'failed', 'cancelled'}:
            return {**job, 'status': 'running', 'progress': .99,
                    'message': 'Saving workspace securely', 'result': None}
        return job

    def _run_local(self, root, job_id, work, event):
        with self._lock:
            if self.get(root, job_id)["status"] == "cancelled":
                self._tasks.pop((root, job_id), None)
                return
            self._update(root, job_id, status="running", started_at=_now())

        def progress(value, message=""):
            value = float(value)
            if not 0 <= value <= 1:
                raise ValueError("Progress must be between 0 and 1.")
            self._update(root, job_id, progress=value, message=str(message)[:500])

        try:
            check_cancelled(event)
            result = work(event, progress)
            # A return means work committed successfully, even if cancellation arrived late.
            json.dumps(result, allow_nan=False)
            self._update(root, job_id, status="succeeded", result=result, progress=1, finished_at=_now())
        except JobCancelled:
            self._update(root, job_id, status="cancelled", finished_at=_now())
        except Exception as exc:
            self._update(root, job_id, status="failed", error=str(exc)[:1000], finished_at=_now())
        finally:
            with self._lock:
                self._tasks.pop((root, job_id), None)

    def cancel(self, root, job_id):
        root = self._root(root)
        with self._lock:
            job = self.get(root, job_id)
            task = self._tasks.get((root, job_id))
            if job["status"] not in {"queued", "running"}:
                return job
            if task is None:
                return self._update(root, job_id, status="interrupted", finished_at=_now())
            task["event"].set()
            values = {"cancel_requested": True}
            if task["future"] is not None and task["future"].cancel():
                values.update(status="cancelled", finished_at=_now())
                self._tasks.pop((root, job_id), None)
            return self._update(root, job_id, **values)

    def shutdown(self, wait=True):
        self.executor.shutdown(wait=wait)


manager = JobManager()
submit = manager.submit
get = manager.get
list_jobs = manager.list
cancel = manager.cancel
