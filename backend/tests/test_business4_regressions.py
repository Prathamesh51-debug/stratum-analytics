import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from services.business import aggregate, MetricConfig, metric_result, BusinessService, JoinRequest
from services.datasets import DatasetStore


def test_business4_reducer_subnormal_and_cancellation():
    assert aggregate(pd.Series([5e-324, 5e-324]), pd.Series([True, True]), 'mean') == 5e-324
    assert aggregate(pd.Series([1e308, 1e308, -1e308, -1e308, 1e-300]), pd.Series([True] * 5), 'sum') == 1e-300


def test_business4_date_only_uses_source_timezone():
    frame = pd.DataFrame({'date':['2026-01-01'], 'value':[10]})
    frame.attrs.update(logical_types={'date':'date'}, column_timezones={'date':'America/Los_Angeles'})
    result = metric_result(frame, MetricConfig(date_column='date', value_column='value', timezone='America/Los_Angeles', period_start='2026-01-01', period_end='2026-02-01'), [])
    assert result['current']['value'] == 10


def test_business4_join_preserves_explicit_text_and_renamed_types(tmp_path):
    store = DatasetStore(tmp_path)
    left = store.create('left.csv', b'id,value\na,10\n', column_types={'value':'text'})
    right = store.create('right.csv', b'id,value,date\na,42.00,2026-01-01\n', column_types={'value':'text','date':'date'}, import_options={'timezone':'America/Los_Angeles'})
    result = BusinessService(store).join(JoinRequest(left_dataset_id=left['id'], right_dataset_id=right['id'], left_key='id', right_key='id', confirmed=True, left_version='original', right_version='original'), materialize=True)
    frame = store.frame(store.path(result['dataset']['id']))
    assert frame['value'].iloc[0] == '10'
    assert frame['right.value'].iloc[0] == '42.00'
    assert frame.attrs['logical_types']['right.date'] == 'date'
    assert frame.attrs['column_timezones']['right.date'] == 'America/Los_Angeles'
