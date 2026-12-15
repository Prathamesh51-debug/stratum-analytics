import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from services.datasets import DatasetStore, Cleaning

@pytest.fixture
def delivery(tmp_path):
    from api.analyst_delivery import build_router
    store = DatasetStore(tmp_path)
    app = FastAPI()
    app.include_router(build_router(store))
    return TestClient(app), store

def fixture_metric(client, store):
    data = store.create('sales.csv', b'date,amount,segment,status\n2026-01-01,10,A,paid\n2026-01-02,5,B,paid\n2026-02-01,20,A,paid\n2026-02-02,7,B,paid\n2026-02-03,99,A,cancelled\nbad,5,A,paid\n2026-02-04,oops,B,paid\n')
    body = dict(dataset_id=data['id'], name='Revenue', expected_version='original', config=dict(date_column='date',value_column='amount',segment_column='segment',status_column='status',allowed_statuses=['paid'],period_start='2026-02-01',period_end='2026-03-01',comparison_mode='previous_month'))
    definition = client.post('/api/delivery/metrics',json=body)
    assert definition.status_code == 201, definition.text
    run = client.post('/api/delivery/metrics/'+definition.json()['id']+'/run',json={'expected_version':'original'})
    assert run.status_code == 201, run.text
    return data, body, definition.json(), run.json()

def test_business4_delivery_canonical_drill_sql_variance_and_conflict(delivery):
    client, store = delivery
    data, body, definition, run = fixture_metric(client, store)
    assert run['result']['current']['value'] == 27
    base = '/api/delivery/runs/'+run['id']
    current = client.get(base+'/records').json()
    assert current['total'] == 2 and current['rows'][0]['amount'] == '20'
    assert client.get(base+'/records?scope=previous').json()['total'] == 2
    assert client.get(base+'/records?scope=exclusions').json()['total'] == 3
    assert client.get(base+'/records?segment=A&limit=1').json()['total'] == 1
    sql = client.get(base+'/reconciliation')
    assert sql.status_code == 200, sql.text
    assert sql.json()['matched'] and sql.json()['sql_current'] == 27
    variance = client.get(base+'/variance').json()
    assert variance['reconciled'] and variance['total_delta'] == 12
    assert sum(d['delta'] for d in variance['drivers']) == 12
    assert '20' in client.get(base+'/records.csv').text
    edit = client.patch('/api/delivery/metrics/'+definition['id'],json={**body,'expected_revision':1,'name':'Revised'})
    assert edit.status_code == 200, edit.text
    assert edit.json()['revision'] == 2
    assert client.patch('/api/delivery/metrics/'+definition['id'],json={**body,'expected_revision':1}).status_code == 409
    assert client.get('/api/delivery/metrics/'+definition['id']+'/versions').json()[0]['revision'] == 2
    store.clean(store.path(data['id']),Cleaning(operation='duplicates',confirmed=True))
    assert client.get(base+'/records').status_code == 409
    assert client.post('/api/delivery/metrics/'+definition['id']+'/run',json={'expected_version':'original'}).status_code == 409
    assert client.get(base).json()['result']['current']['value'] == 27

def test_business4_funnel_chronology_reentry_and_uncertainty(delivery):
    client, store = delivery
    source = store.create('events.csv',b'id,date,stage\na,2026-01-01,Lead\na,2026-01-02,Won\na,2026-01-03,Qualified\na,2026-01-04,Won\na,2026-01-05,Lead\nb,2026-01-01,Lead\nb,2026-01-02,Won\nc,2025-12-01,Lead\nc,2026-01-03,Qualified\n')
    result = client.post('/api/delivery/funnel',json=dict(dataset_id=source['id'],expected_version='original',date_column='date',entity_column='id',stage_column='stage',stages=['Lead','Qualified','Won'],period_start='2026-01-01',period_end='2026-02-01'))
    assert result.status_code == 200, result.text
    result = result.json()
    assert result['population'] == 2
    assert [row['entities'] for row in result['stages']] == [2,1,1]
    assert result['stages'][1]['conversion_rate'] == .5
    assert 0 < result['stages'][1]['confidence_interval_95'][0] < .5

def test_business4_evidence_valid_refs_revision_and_honesty(delivery):
    client, store = delivery
    _, _, _, run = fixture_metric(client,store)
    body = dict(title='Follow up',owner='Analyst',action='Contact segment A',expected_outcome='Improve paid revenue', evidence=[{'kind':'metric_run','id':run['id']}])
    decision = client.post('/api/delivery/decisions',json=body)
    assert decision.status_code == 201, decision.text
    saved = decision.json()
    assert saved['evidence_mode'] == 'synthetic'
    assert saved['evidence'][0]['source_versions'][0]['version'] == 'original'
    assert client.patch('/api/delivery/decisions/'+saved['id'],json={**body,'expected_revision':7}).status_code == 409
    assert client.post('/api/delivery/decisions',json={**body,'evidence':[{'kind':'metric_run','id':'missing'}]}).status_code == 404
    assert client.post('/api/delivery/decisions',json={**body,'status':'complete'}).status_code == 422
    pilot = client.post('/api/delivery/pilots',json=dict(name='Demo',customer='Synthetic customer',owner='Tester',requirements=[dict(requirement='Revenue reconciles',mapping='amount -> revenue',expected_outcome='27',actual_outcome='27',status='passed',evidence=[{'kind':'metric_run','id':run['id']}])]))
    assert pilot.status_code == 201, pilot.text
    assert pilot.json()['evidence_mode'] == 'synthetic'
    assert pilot.json()['requirements'][0]['evidence'][0]['source_versions']


def test_business4_sql_preserves_integer_cancellation(delivery):
    client,store = delivery
    source = store.create('large.csv',b'date,amount\n2026-01-01,9007199254740993\n2026-01-02,-9007199254740992\n')
    definition = client.post('/api/delivery/metrics',json=dict(dataset_id=source['id'],name='Exact',expected_version='original',config=dict(date_column='date',value_column='amount',period_start='2026-01-01',period_end='2026-02-01'))).json()
    run = client.post('/api/delivery/metrics/'+definition['id']+'/run',json={'expected_version':'original'}).json()
    assert run['result']['current']['value'] == 1
    result = client.get('/api/delivery/runs/'+run['id']+'/reconciliation')
    assert result.status_code == 200,result.text
    assert result.json()['matched'] and result.json()['sql_current'] == 1


def test_business4_cross_tenant_evidence_and_definition_ids_are_hidden(delivery):
    from core.workspace_context import workspace_user
    from services.analyst_delivery import AnalystDeliveryService, MetricRunRequest
    client,store = delivery
    _,_,definition,run = fixture_metric(client,store)
    token = workspace_user.set({'id':'another-user','role':'analyst'})
    try:
        service = AnalystDeliveryService(store)
        assert service.list_metrics() == []
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as caught:
            service.load_metric(definition['id'])
        assert caught.value.status_code == 404
        with pytest.raises(HTTPException) as caught:
            service.attach_evidence([{'kind':'metric_run','id':run['id']}])
        assert caught.value.status_code == 404
    finally:
        workspace_user.reset(token)


def test_business4_funnel_zero_population_and_invalid_inputs(delivery):
    client,store = delivery
    source = store.create('empty-entry.csv',b'id,date,stage\na,2026-01-01,Won\n,bad,Lead\n')
    body = dict(dataset_id=source['id'],expected_version='original',date_column='date',entity_column='id',stage_column='stage',stages=['Lead','Won'],period_start='2026-01-01',period_end='2026-02-01')
    response = client.post('/api/delivery/funnel',json=body)
    assert response.status_code == 200,response.text
    assert response.json()['population'] == 0
    assert response.json()['stages'][1]['confidence_interval_95'] is None
    assert client.post('/api/delivery/funnel',json={**body,'stages':['Lead','Lead']}).status_code == 422
    assert client.post('/api/delivery/funnel',json={**body,'expected_version':'stale'}).status_code == 409


def test_business4_count_and_missing_segments_reconcile(delivery):
    client,store = delivery
    source = store.create('count.csv',b'date,amount,segment\n2026-01-01,bad,\n2026-02-01,bad,\n2026-02-02,bad,(missing)\n')
    definition = client.post('/api/delivery/metrics',json=dict(dataset_id=source['id'],name='Count',expected_version='original',config=dict(date_column='date',value_column='amount',segment_column='segment',aggregation='count',period_start='2026-02-01',period_end='2026-03-01',comparison_mode='previous_month'))).json()
    run = client.post('/api/delivery/metrics/'+definition['id']+'/run',json={'expected_version':'original'}).json()
    base = '/api/delivery/runs/'+run['id']
    assert client.get(base+'/reconciliation').json()['matched']
    assert client.get(base+'/records?segment_missing=true').json()['total'] == 1
    assert client.get(base+'/records?segment=(missing)').json()['total'] == 1
    variance = client.get(base+'/variance').json()
    assert variance['reconciled'] and variance['total_delta'] == 1
    assert len(variance['drivers']) == 2
    assert any(item['zero_baseline'] and item['percent_change'] is None for item in variance['drivers'])
    assert client.get(base+'/records?limit=1001').status_code == 422
    assert client.get(base+'/records?scope=invalid').status_code == 422

def test_business4_complete_source_row_accounting_and_outside_drill(delivery):
    client,store = delivery
    source = store.create('accounting.csv',b'date,amount\n2026-01-01,1\n2026-02-01,2\n2024-01-01,3\nbad,4\n')
    definition = client.post('/api/delivery/metrics',json=dict(dataset_id=source['id'],name='Accounting',expected_version='original',config=dict(date_column='date',value_column='amount',period_start='2026-02-01',period_end='2026-03-01',comparison_mode='previous_month'))).json()
    run = client.post('/api/delivery/metrics/'+definition['id']+'/run',json={'expected_version':'original'}).json()
    base = '/api/delivery/runs/'+run['id']
    accounting = client.get(base+'/reconciliation').json()['record_accounting']
    assert accounting['source_rows'] == accounting['accounted_rows'] == 4
    assert accounting['excluded_rows'] == 1
    assert accounting['valid_outside_periods_rows'] == 1
    assert accounting['eligible_period_union_rows'] == 2
    assert accounting['period_overlap_rows'] == 0
    assert accounting['reconciled']
    assert client.get(base+'/records?scope=outside').json()['total'] == 1

def test_business4_review_records_actor_and_rejects_forged_or_incomplete_approval(delivery):
    from core.workspace_context import workspace_user
    from services.analyst_delivery import AnalystDeliveryService, DecisionRequest, DecisionUpdate
    client,store = delivery
    token = workspace_user.set({'id':'reviewer','role':'admin'})
    try:
        _,_,_,run = fixture_metric(client,store)
        body = dict(title='Decision',owner='Operator',action='Change outreach',expected_outcome='Revenue improves',evidence=[{'kind':'metric_run','id':run['id']}],review_status='approved')
        service = AnalystDeliveryService(store)
        approved = service.save_evidence('decisions',DecisionRequest(**body))
        assert approved['reviewed_by'] == 'reviewer' and approved['reviewed_at']
        complete = service.save_evidence('decisions',DecisionUpdate(**{**body,'expected_revision':1,'status':'complete','measured_outcome':'Observed 27, attribution unproven'}),approved['id'])
        assert complete['revision'] == 2 and complete['status'] == 'complete'
        assert client.post('/api/delivery/decisions',json={**body,'reviewed_by':'forged'}).status_code == 422
        assert client.post('/api/delivery/decisions',json={**body,'status':'complete','measured_outcome':'   '}).status_code == 422
    finally:
        workspace_user.reset(token)


def test_business4_overlapping_period_accounting_uses_union(delivery):
    client,store = delivery
    source = store.create('overlap.csv',b'date,amount\n2025-01-01,1\n2026-01-01,2\n2026-06-01,3\n')
    definition = client.post('/api/delivery/metrics',json=dict(dataset_id=source['id'],name='Overlap',expected_version='original',config=dict(date_column='date',value_column='amount',period_start='2026-01-01',period_end='2027-07-01',comparison_mode='year_over_year'))).json()
    run = client.post('/api/delivery/metrics/'+definition['id']+'/run',json={'expected_version':'original'}).json()
    result = client.get('/api/delivery/runs/'+run['id']+'/reconciliation').json()
    assert result['matched']
    assert result['record_accounting']['eligible_period_union_rows'] == 3
    assert result['record_accounting']['period_overlap_rows'] == 2
    assert result['record_accounting']['accounted_rows'] == 3


def test_business4_sql_reconciliation_retains_subnormal_mean(delivery):
    client,store = delivery
    source = store.create('tiny.csv',b'date,amount\n2026-01-01,5e-324\n2026-01-02,5e-324\n')
    definition = client.post('/api/delivery/metrics',json=dict(dataset_id=source['id'],name='Tiny',expected_version='original',config=dict(date_column='date',value_column='amount',aggregation='mean',period_start='2026-01-01',period_end='2026-02-01'))).json()
    run = client.post('/api/delivery/metrics/'+definition['id']+'/run',json={'expected_version':'original'}).json()
    assert run['result']['current']['value'] == 5e-324
    result = client.get('/api/delivery/runs/'+run['id']+'/reconciliation').json()
    assert result['matched'] and result['sql_current'] == 5e-324
