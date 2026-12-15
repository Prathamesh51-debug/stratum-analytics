import math
import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from services.datasets import Cleaning, DatasetStore
from services.preparation import ImportOptions, PreparationService
from services.analysis import statistics, correlations, quality
from api.sql_workspace import QueryRequest
from services.sql_workspace import execute_query
from core.agent import Analyst

@pytest.fixture
def store(tmp_path):
    return DatasetStore(tmp_path)

def test_large_identifier_roundtrip_defaults_text(store):
    svc = PreparationService(store)
    content=b'id\n18446744073709551616\n18446744073709551617\n'
    preview=svc.import_file('ids.csv',content,ImportOptions())
    assert preview['column_types']['id']=='text'
    assert preview['warnings']
    info=svc.import_file('ids.csv',content,ImportOptions(),commit=True,confirmed=True)
    assert store.frame(store.path(info['id']))['id'].tolist()==['18446744073709551616','18446744073709551617']
    explicit=svc.import_file('ids.csv',content,ImportOptions(column_types={'id':'number'}))
    assert explicit['invalid_counts']['id']>=1

def test_direct_upload_large_identity_is_lossless(store):
    info=store.create('ids.csv',b'id\n18446744073709551616\n18446744073709551617\n')
    assert store.frame(store.path(info['id']))['id'].tolist()==['18446744073709551616','18446744073709551617']

def test_nonfinite_conversion_missing_consistency(store):
    info=store.create('x.csv',b'x\nInfinity\n3\n')
    folder=store.path(info['id'])
    entry=store.clean(folder,Cleaning(operation='convert',column='x',dtype='number',confirmed=True))
    frame=store.frame(folder)
    assert entry['after']['missing']==1
    assert quality(frame)['missing']==1
    assert frame['x'].isna().sum()==1
    assert entry['invalid_count']==1

def test_statistics_preserve_original_order_and_subnormals():
    frame=pd.DataFrame({'x':[1e-300,2e-300,3e-300,4e-300,1e308]})
    result=statistics(frame)['x']
    assert result['min']==1e-300
    assert result['50%']==3e-300
    assert statistics(pd.DataFrame({'x':[5e-324,5e-324]}))['x']['mean']==5e-324

@pytest.mark.parametrize('scale',[1e200,1e-200])
def test_pairwise_correlations_scale_and_missing(scale):
    frame=pd.DataFrame({'x':[scale,2*scale,3*scale,None], 'y':[scale,2*scale,3*scale,8*scale], 'constant':[1,1,1,1]})
    result=correlations(frame)['values']
    assert result[0][1]==pytest.approx(1)
    assert result[0][2] is None

def test_sql_materialization_preserves_text_result(store):
    result=execute_query(store,QueryRequest(query="SELECT '42.00' AS amount, 7 AS quantity",materialize=True))
    frame=store.frame(store.path(result['dataset']['id']))
    assert frame['amount'].tolist()==['42.00']
    assert frame['quantity'].tolist()==[7]

def test_logical_date_attrs(store):
    svc=PreparationService(store)
    info=svc.import_file('x.csv',b'date,x\n2026-01-01,10\n',ImportOptions(column_types={'date':'date'},timezone='America/Los_Angeles'),commit=True,confirmed=True)
    frame=store.frame(store.path(info['id']))
    assert frame.attrs['logical_types']['date']=='date'
    assert frame.attrs['column_timezones']['date']=='America/Los_Angeles'

def test_recipe_validation_lifecycle_and_stale_preview(store):
    from api.preparation import build_router
    app=FastAPI(); app.include_router(build_router(store)); client=TestClient(app)
    assert client.post('/api/recipes',json={'name':'bad','steps':[{'operation':'median'}]}).status_code==422
    info=store.create('x.csv',b'x\n1\n1\n')
    recipe=client.post('/api/recipes',json={'name':'dedup','steps':[{'operation':'duplicates'}]}).json()
    assert recipe['revision']==1
    preview=client.post(f"/api/recipes/{recipe['id']}/preview",json={'dataset_id':info['id']}).json()
    update={'name':'text','steps':[{'operation':'convert','column':'x','dtype':'text'}],'expected_revision':1}
    changed=client.put(f"/api/recipes/{recipe['id']}",json=update)
    assert changed.status_code==200
    assert changed.json()['revision']==2
    assert client.put(f"/api/recipes/{recipe['id']}",json=update).status_code==409
    payload={'dataset_id':info['id'],'expected_version':'original','expected_recipe_revision':preview['recipe_revision'],'confirmed':True}
    assert client.post(f"/api/recipes/{recipe['id']}/apply",json=payload).status_code==409
    payload['expected_recipe_revision']=2
    applied=client.post(f"/api/recipes/{recipe['id']}/apply",json=payload)
    assert applied.status_code==200,applied.text
    assert applied.json()['recipe_snapshot']['name']=='text'
    assert client.delete(f"/api/recipes/{recipe['id']}?expected_revision=1").status_code==409
    assert client.delete(f"/api/recipes/{recipe['id']}?expected_revision=2").status_code==204
    assert applied.json()['recipe_snapshot']['revision']==2

@pytest.mark.parametrize('prompt,expected',[
    ('Show average Amount by Category',{'A':20.,'B':5.}),
    ('Show mean Amount grouped by Category',{'A':20.,'B':5.}),
    ('Show Amount by Category for Paid orders only',{'A':10.,'B':5.}),
    ('Show Amount by Category excluding Cancelled orders',{'A':10.,'B':5.}),
])
def test_local_intent_aggregate_and_status(store,prompt,expected):
    info=store.create('orders.csv',b'Category,Amount,Status,OrderDate,ShipDate\nA,10,Paid,2026-01-01,2026-02-01\nA,30,Cancelled,2026-01-01,2026-03-01\nB,5,Paid,2026-01-01,2026-04-01\n')
    folder=store.path(info['id']); analyst=Analyst(folder,store.frame(folder)); reply=analyst.local(prompt)
    table=next(a for a in analyst.artifacts if a.type=='table')
    assert {r['label']:r['value'] for r in table.data['rows']}==expected
    assert 'assumption' in ' '.join(reply.findings).lower() or 'filter' in ' '.join(reply.findings).lower() or 'mean' in ' '.join(reply.findings).lower()

def test_local_explicit_date_and_unsupported_constraints(store):
    info=store.create('orders.csv',b'Amount,OrderDate,ShipDate\n10,2026-01-01,2026-02-01\n30,2026-01-01,2026-03-01\n')
    folder=store.path(info['id'])
    analyst=Analyst(folder,store.frame(folder)); analyst.local('Show monthly Amount trend using ShipDate')
    chart=next(a for a in analyst.artifacts if a.type=='chart')
    assert {r['label']:r['value'] for r in chart.data['points']}=={'2026-02':10.,'2026-03':30.}
    for prompt in ['Show monthly Amount trend','Show Amount for orders above 20','Show weighted average Amount']:
        analyst=Analyst(folder,store.frame(folder)); reply=analyst.local(prompt)
        assert not any(a.type in {'chart','table','kpi'} for a in analyst.artifacts),prompt
        assert any(w in reply.summary.lower() for w in ['clarify','unsupported','specify'])

def test_evaluation_numeric_comparator_and_manifest():
    from api.evaluation import _equivalent, _run_local_suite
    assert not _equivalent(0,1e-10)
    assert not _equivalent(9007199254740992,9007199254740993)
    assert not _equivalent(1.0,1)
    suite=_run_local_suite()
    assert 'backend/services/numeric.py' in suite['provenance']['implementation_manifest']['files']
    assert suite['summary']['total']>=20
    assert suite['status']=='passed',suite['checks']


def test_metric_comparator_accepts_exact_integral_amounts_preserves_identity_rules():
    from api.evaluation import _equivalent
    assert _equivalent({'A':10.0},{'A':10},metric=True)
    assert not _equivalent({'A':10.1},{'A':10},metric=True)
    assert not _equivalent(True,1,metric=True)
    assert not _equivalent(9007199254740992.0,9007199254740993,metric=True)
    assert not _equivalent({'identity':10.0},{'identity':10})


def test_sql_derived_nullable_int_and_date_schema(store):
    svc=PreparationService(store)
    info=svc.import_file('source.csv',b'id,date\n9007199254740993,2026-01-01\n,2026-01-02\n',ImportOptions(column_types={'id':'number','date':'date'},timezone='America/Los_Angeles'),commit=True,confirmed=True)
    result=execute_query(store,QueryRequest(dataset_ids=[info['id']],query='SELECT id, date AS renamed_date FROM dataset_1',materialize=True))
    frame=store.frame(store.path(result['dataset']['id']))
    assert frame['id'].iloc[0]==9007199254740993
    assert frame.attrs['logical_types']['renamed_date']=='date'
    assert frame.attrs['column_timezones']['renamed_date']=='America/Los_Angeles'


def test_canonical_saved_metric_tool_and_local_route(store):
    from services.analyst_delivery import AnalystDeliveryService, MetricDefinitionRequest
    from services.business import MetricConfig
    info=store.create('orders.csv',b'date,amount,status\n2026-01-01,10,paid\n2026-01-02,30,cancelled\n')
    service=AnalystDeliveryService(store)
    definition=service.save_metric(MetricDefinitionRequest(dataset_id=info['id'],name='Paid revenue',expected_version='original',config=MetricConfig(date_column='date',value_column='amount',status_column='status',allowed_statuses=['paid'],period_start='2026-01-01',period_end='2026-02-01')))
    folder=store.path(info['id']); analyst=Analyst(folder,store.frame(folder))
    result=analyst.run('run_saved_metric',{'metric_id':definition['id']})
    assert result['result']['current']['value']==10
    assert result['definition_revision']==1
    assert any(a.type=='kpi' and a.data['value']==10 for a in analyst.artifacts)
    analyst=Analyst(folder,store.frame(folder)); analyst.local('Run metric Paid revenue')
    assert any(a.type=='kpi' and a.data['value']==10 for a in analyst.artifacts)
    other=store.create('other.csv',b'x\n1\n'); wrong=Analyst(store.path(other['id']),store.frame(store.path(other['id'])))
    assert 'error' in wrong.run('run_saved_metric',{'metric_id':definition['id']})


def test_status_grouping_and_unsupported_group_clarify(store):
    info=store.create('orders.csv',b'Status,Category,Amount\nPaid,A,10\nCancelled,A,30\n')
    folder=store.path(info['id'])
    analyst=Analyst(folder,store.frame(folder)); analyst.local('Show Amount by Status')
    assert next(a for a in analyst.artifacts if a.type=='table').data['rows'][0]['label']=='Cancelled'
    analyst=Analyst(folder,store.frame(folder)); analyst.local('Show Amount by Category where Status Paid')
    table=next(a for a in analyst.artifacts if a.type=='table')
    assert table.data['rows'][0]['label']=='A'
    assert table.data['rows'][0]['value']==10


def test_canonical_metric_tools_use_member_workspace_without_double_scoping(store):
    from core.workspace_context import workspace_user
    from services.analyst_delivery import AnalystDeliveryService, MetricDefinitionRequest
    from services.business import MetricConfig
    token=workspace_user.set({'id':'integrity-member','role':'member'})
    try:
        info=store.create('orders.csv',b'date,amount\n2026-01-01,10\n')
        definition=AnalystDeliveryService(store).save_metric(MetricDefinitionRequest(dataset_id=info['id'],name='Own amount',expected_version='original',config=MetricConfig(date_column='date',value_column='amount',period_start='2026-01-01',period_end='2026-02-01')))
        folder=store.path(info['id']); analyst=Analyst(folder,store.frame(folder))
        assert analyst.run('list_saved_metrics',{})['metrics'][0]['id']==definition['id']
        result=analyst.run('run_saved_metric',{'metric_id':definition['id']})
        assert result['result']['current']['value']==10
        analyst.local('Run metric Own amount')
        assert any(a.type=='kpi' and a.data['value']==10 for a in analyst.artifacts)
        outsider=workspace_user.set({'id':'integrity-outsider','role':'member'})
        try:
            assert 'error' in analyst.run('run_saved_metric',{'metric_id':definition['id']})
        finally:
            workspace_user.reset(outsider)
    finally:
        workspace_user.reset(token)


def test_correlations_center_before_scaling_close_large_values():
    from services.numeric import stable_correlation
    left=pd.Series([1e200, math.nextafter(1e200, math.inf)])
    right=pd.Series([1e200, math.nextafter(math.nextafter(1e200, math.inf), math.inf)])
    assert stable_correlation(left,right)==pytest.approx(1,abs=1e-15)
    integers=pd.Series([9007199254740992,9007199254740993,9007199254740994],dtype='int64')
    assert stable_correlation(integers,pd.Series([1,2,3]))==pytest.approx(1,abs=1e-15)


def test_local_monthly_datetime_uses_declared_source_timezone(store):
    svc=PreparationService(store)
    info=svc.import_file('source.csv',b'date,amount\n2026-01-31 23:30,10\n',ImportOptions(column_types={'date':'datetime'},timezone='America/Los_Angeles'),commit=True,confirmed=True)
    folder=store.path(info['id']); analyst=Analyst(folder,store.frame(folder))
    reply=analyst.local('Show monthly amount trend using date')
    chart=next(a for a in analyst.artifacts if a.type=='chart')
    assert chart.data['points']==[{'label':'2026-01','value':10.}]
    assert 'America/Los_Angeles' in ' '.join(reply.findings)


def test_local_row_counts_include_missing_numeric_values_and_reject_extra_groups(store):
    info=store.create('orders.csv',b'Category,Status,Amount,date\nA,Paid,10,2026-01-01\nA,Paid,,2026-01-02\nB,Cancelled,5,2026-02-01\n')
    folder=store.path(info['id'])
    analyst=Analyst(folder,store.frame(folder)); analyst.local('Show count orders by Category')
    table=next(a for a in analyst.artifacts if a.type=='table')
    assert {r['label']:r['value'] for r in table.data['rows']}=={'A':2.,'B':1.}
    analyst=Analyst(folder,store.frame(folder)); analyst.local('Show count orders')
    assert any(a.type=='kpi' and a.data['value']==3 for a in analyst.artifacts)
    for prompt in ['Show Amount by Category and Status','Show Amount by date',
                   'Show monthly Amount trend by Category','Show top 50 Amount by Category']:
        analyst=Analyst(folder,store.frame(folder)); reply=analyst.local(prompt)
        assert not analyst.artifacts,prompt
        assert 'clarify' in reply.summary.casefold()


def test_dataset_creation_reserves_expanded_working_copy_before_writing(store,monkeypatch):
    from fastapi import HTTPException
    from services import platform
    monkeypatch.setattr(platform,'MAX_STORAGE_BYTES',100000)
    monkeypatch.setattr(platform,'MIN_FREE_BYTES',0)
    with pytest.raises(HTTPException) as rejected:
        store.create('expanded.csv',b'x\n1\n',working_content=b'x\n'+b'a'*120000+b'\n')
    assert rejected.value.status_code==507
    assert store.list()==[]
    assert not list(store._base_root.rglob('original.csv'))


def test_dataset_version_quota_rejection_preserves_files_and_read_access(store,monkeypatch):
    from fastapi import HTTPException
    from services import platform
    from services.datasets import read_json
    info=store.create('x.csv',b'x\n1\n1\n')
    folder=store.path(info['id']); before=(folder/'working.csv').read_bytes()
    monkeypatch.setattr(platform,'MAX_STORAGE_BYTES',1)
    with pytest.raises(HTTPException) as rejected:
        store.clean(folder,Cleaning(operation='duplicates',confirmed=True))
    assert rejected.value.status_code==507
    assert (folder/'working.csv').read_bytes()==before
    assert read_json(folder/'cleaning_history.json')==[]
    assert list((folder/'undo').iterdir())==[]
    assert len(store.frame(folder))==2


def test_member_dataset_reservations_account_against_base_store(store,monkeypatch):
    from contextlib import contextmanager
    from core.workspace_context import workspace_user
    from services import platform
    calls=[]
    @contextmanager
    def capture(root,expected_growth):
        calls.append((root,expected_growth))
        yield
    monkeypatch.setattr(platform,'storage_reservation',capture)
    token=workspace_user.set({'id':'quota-member','role':'analyst'})
    try:
        info=store.create('x.csv',b'x\n1\n1\n')
        store.clean(store.path(info['id']),Cleaning(operation='duplicates',confirmed=True))
        assert len(calls)==2
        assert all(root==store._base_root and growth>len(b'x\n1\n1\n') for root,growth in calls)
    finally:
        workspace_user.reset(token)


@pytest.mark.parametrize('category_phrase',['category-wise','categorywise'])
def test_supported_sample_multi_analysis_prompt_retains_six_artifacts(store,monkeypatch,category_phrase):
    from pathlib import Path
    from core import agent
    monkeypatch.setattr(agent,'API_KEY','')
    content=(Path(__file__).resolve().parents[2]/'sample_data'/'sales_dataset.csv').read_bytes()
    info=store.create('sales_dataset.csv',content)
    folder=store.path(info['id']); frame=store.frame(folder)
    prompt=f'Generate a monthly revenue trend, a {category_phrase} sales comparison, and a correlation heatmap.'
    reply=agent.chat(folder,frame,agent.ChatRequest(dataset_id=info['id'],message=prompt))
    assert 'clarify' not in reply.summary.casefold()
    assert len(reply.artifacts)==6
    assert {a.data['kind'] for a in reply.artifacts if a.type=='chart'}=={'line','bar','heatmap'}
    assert any(a.type=='table' for a in reply.artifacts)
    for unsupported in [prompt.replace('sales comparison','sales comparison above 20'),'Show Revenue comparison']:
        analyst=Analyst(folder,frame); rejected=analyst.local(unsupported)
        assert not analyst.artifacts
        assert 'clarify' in rejected.summary.casefold()
