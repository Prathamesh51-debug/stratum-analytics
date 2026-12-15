from typing import Literal
from fastapi import APIRouter, Query
from fastapi.responses import Response
from services.analyst_delivery import (AnalystDeliveryService, MetricDefinitionRequest, MetricDefinitionUpdate,
    MetricRunRequest, FunnelRequest, DecisionRequest, DecisionUpdate, PilotRequest, PilotUpdate)


def build_router(store):
    router = APIRouter(prefix='/api/delivery', tags=['analyst delivery'])
    service = AnalystDeliveryService(store)

    @router.get('/metrics')
    def metrics(dataset_id: str | None = None):
        return service.list_metrics(dataset_id)

    @router.post('/metrics',status_code=201)
    def save_metric(request: MetricDefinitionRequest):
        return service.save_metric(request)

    @router.get('/metrics/{metric_id}')
    def metric(metric_id: str):
        return service.load_metric(metric_id)

    @router.get('/metrics/{metric_id}/versions')
    def versions(metric_id: str):
        return service.metric_versions(metric_id)

    @router.patch('/metrics/{metric_id}')
    def update_metric(metric_id: str, request: MetricDefinitionUpdate):
        return service.save_metric(request,metric_id)

    @router.post('/metrics/{metric_id}/run',status_code=201)
    def run_metric(metric_id: str, request: MetricRunRequest):
        return service.run_metric(metric_id,request)

    @router.get('/runs')
    def runs(dataset_id: str | None = None):
        return service.list_items('runs',dataset_id)

    @router.get('/runs/{run_id}')
    def run(run_id: str):
        return service.load('runs',run_id)

    @router.get('/runs/{run_id}/records')
    def drill(run_id: str, scope: Literal['current','previous','exclusions','outside']='current', segment: str | None=Query(None,max_length=500),
              segment_missing: bool=False, offset: int=Query(0,ge=0), limit: int=Query(100,ge=1,le=1000)):
        return service.drill(run_id,scope,segment,segment_missing,offset,limit)

    @router.get('/runs/{run_id}/records.csv')
    def drill_csv(run_id: str, scope: Literal['current','previous','exclusions','outside']='current', segment: str | None=Query(None,max_length=500), segment_missing: bool=False):
        return Response(service.drill(run_id,scope,segment,segment_missing,csv=True),media_type='text/csv',
            headers={'Content-Disposition':'attachment; filename="metric-records.csv"'})

    @router.get('/runs/{run_id}/reconciliation')
    def reconcile(run_id: str):
        return service.reconcile(run_id)

    @router.get('/runs/{run_id}/variance')
    def variance(run_id: str):
        return service.variance(run_id)

    @router.post('/funnel')
    def funnel(request: FunnelRequest):
        return service.funnel(request)

    @router.get('/decisions')
    def decisions():
        return service.list_items('decisions')

    @router.post('/decisions',status_code=201)
    def decision(request: DecisionRequest):
        return service.save_evidence('decisions',request)

    @router.get('/decisions/{identifier}')
    def load_decision(identifier: str):
        return service.load('decisions',identifier)

    @router.patch('/decisions/{identifier}')
    def update_decision(identifier: str,request: DecisionUpdate):
        return service.save_evidence('decisions',request,identifier)

    @router.get('/pilots')
    def pilots():
        return service.list_items('pilots')

    @router.post('/pilots',status_code=201)
    def pilot(request: PilotRequest):
        return service.save_evidence('pilots',request)

    @router.get('/pilots/{identifier}')
    def load_pilot(identifier: str):
        return service.load('pilots',identifier)

    @router.patch('/pilots/{identifier}')
    def update_pilot(identifier: str,request: PilotUpdate):
        return service.save_evidence('pilots',request,identifier)

    return router
