from contextvars import ContextVar

# Request context is copied into FastAPI's worker threads and submitted jobs.
workspace_user = ContextVar("workspace_user", default=None)
