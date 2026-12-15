import sqlite3
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict
from pydantic import Field

from core import jobs
from services.business import BusinessService, RunRequest, source
from services.datasets import read_json
from services.exports import make_report


class JobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["report", "workflow"]
    dataset_id: str
    workflow_id: str | None = None
    column_mapping: dict[str, str] = Field(default_factory=dict)
    period_start: str | None = Field(None, min_length=1)
    period_end: str | None = Field(None, min_length=1)


def build_router(store):
    router = APIRouter(tags=["Operations"])

    @router.get("/api/jobs")
    def list_jobs():
        root = store.root / ".system"
        return [jobs.manager.visible(root, job) for job in jobs.list_jobs(root)]

    @router.get("/api/jobs/{job_id}")
    def get_job(job_id: str):
        try:
            root = store.root / ".system"
            return jobs.manager.visible(root, jobs.get(root, job_id))
        except (ValueError, KeyError) as exc:
            raise HTTPException(404, "Job not found.") from exc

    @router.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: str):
        try:
            return jobs.cancel(store.root / ".system", job_id)
        except (ValueError, KeyError) as exc:
            raise HTTPException(404, "Job not found.") from exc

    @router.post("/api/jobs", status_code=202)
    def submit_job(request: JobRequest):
        if request.kind == "workflow" and not request.workflow_id:
            raise HTTPException(422, "Choose a saved workflow.")
        if request.kind == "report" and (request.workflow_id is not None or request.column_mapping
                                        or request.period_start is not None or request.period_end is not None):
            raise HTTPException(422, "Workflow IDs, column mappings, and period overrides require a workflow job.")
        identifier = store.identifier(request.dataset_id)
        service = BusinessService(store)
        workflow = service.load_workflow(request.workflow_id) if request.kind == "workflow" else None
        run_request = RunRequest(dataset_id=identifier, column_mapping=request.column_mapping,
                                 period_start=request.period_start, period_end=request.period_end)
        config = service.workflow_config(workflow, run_request) if workflow else None
        identifiers = service.workflow_sources(identifier, config) if workflow else [identifier]
        with service.snapshots(identifiers) as frames:
            versions = {key: source(key, frame)["version"] for key, frame in frames.items()}
        version = versions[identifier]

        def work(event, progress):
            jobs.check_cancelled(event)
            if request.kind == "workflow":
                jobs.check_cancelled(event)
                progress(.3, "Running saved business calculations")
                result = service.run_workflow(request.workflow_id, run_request,
                    workflow=workflow, expected_versions=versions, cancel_event=event)
                return {"workflow_run": result}
            with store.lock(identifier):
                folder = store.path(identifier)
                frame = store.frame(folder)
                if frame.attrs["dataset_version"] != version:
                    raise HTTPException(409, "The dataset changed while the job was queued. Submit it again.")
                progress(.1, "Loading the versioned dataset")
                jobs.check_cancelled(event)
                progress(.3, "Generating the analytical report")
                report_name = f"{identifier}-{frame.attrs['dataset_version']}.pdf"
                make_report(folder / "reports" / report_name, read_json(folder / "metadata.json"), frame, folder)
                return {"download": f"/api/dataset/{request.dataset_id}/reports/{report_name}", "version": frame.attrs["dataset_version"]}

        try:
            return jobs.submit(store.root / ".system", request.kind, work,
                               metadata={"request": request.model_dump(), "source_version": version,
                                         "source_versions": versions,
                                         "workflow": workflow})
        except ValueError as exc:
            raise HTTPException(429, str(exc)) from exc

    @router.get("/api/audit")
    def audit_events():
        path = store.root / ".system" / "audit.sqlite3"
        if not path.exists():
            return []
        import json
        connection = sqlite3.connect(path)
        connection.row_factory = sqlite3.Row
        try:
            rows = connection.execute("SELECT * FROM events ORDER BY id DESC LIMIT 100").fetchall()
            return [{**dict(row), "details": json.loads(row["details"])} for row in rows]
        finally:
            connection.close()

    return router
