from fastapi import APIRouter
from fastapi.responses import Response

from services.business import (BusinessService, DefinitionRequest, JoinRequest, MetricRequest,
                               QualityRequest, RunRequest, WorkflowRequest, WorkflowUpdate)


def build_router(store):
    router = APIRouter(prefix="/api/business", tags=["business"])
    service = BusinessService(store)

    @router.post("/join/preview")
    def preview_join(request: JoinRequest):
        return service.join(request)

    @router.post("/join")
    def materialize_join(request: JoinRequest):
        return service.join(request, materialize=True)

    @router.post("/metrics")
    def metrics(request: MetricRequest):
        return service.metrics(request)

    @router.post("/cohorts")
    def cohorts(request: MetricRequest):
        return service.metrics(request, cohort=True)

    @router.post("/quality")
    def quality(request: QualityRequest):
        return service.quality(request)

    @router.post("/quality/exceptions")
    def quality_exceptions(request: QualityRequest):
        return Response(service.quality_exceptions(request), media_type="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="quality-exceptions.csv"'})

    @router.get("/definitions")
    def definitions(dataset_id: str | None = None):
        return service.list_saved("definitions", dataset_id)

    @router.post("/definitions", status_code=201)
    def save_definition(request: DefinitionRequest):
        return service.save_definition(request)

    @router.get("/workflows")
    def workflows(dataset_id: str | None = None):
        return service.list_saved("workflows", dataset_id)

    @router.post("/workflows", status_code=201)
    def save_workflow(request: WorkflowRequest):
        return service.save_workflow(request)

    @router.get("/workflows/{workflow_id}")
    def load_workflow(workflow_id: str):
        return service.load_workflow(workflow_id)

    @router.get("/workflows/{workflow_id}/versions")
    def workflow_versions(workflow_id: str):
        return service.workflow_versions(workflow_id)

    @router.patch("/workflows/{workflow_id}")
    def update_workflow(workflow_id: str, request: WorkflowUpdate):
        return service.update_workflow(workflow_id, request)

    @router.delete("/workflows/{workflow_id}", status_code=204)
    def delete_workflow(workflow_id: str):
        service.delete_workflow(workflow_id)

    @router.post("/workflows/{workflow_id}/run", status_code=201)
    def run_workflow(workflow_id: str, request: RunRequest):
        return service.run_workflow(workflow_id, request)

    @router.get("/runs")
    def runs(dataset_id: str | None = None):
        return service.list_saved("runs", dataset_id)

    @router.get("/runs/compare")
    def compare_runs(left_id: str, right_id: str):
        return service.compare_runs(left_id, right_id)

    @router.get("/runs/{run_id}/exceptions")
    def run_exceptions(run_id: str):
        return Response(service.run_exceptions(run_id), media_type="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="quality-exceptions.csv"'})

    return router
