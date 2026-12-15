import math

import pandas as pd
import pytest

from core.agent import Analyst, ToolArgs
from services.datasets import Cleaning, DatasetStore, outlier_bounds, read_csv


def test_analyst_grouped_and_local_totals_do_not_wrap_int64(tmp_path):
    frame = pd.DataFrame({'group': ['a', 'a'], 'amount': [6000000000000000000, 6000000000000000000]})
    analyst = Analyst(tmp_path, frame)
    rows = analyst.aggregate(ToolArgs(x='group', y='amount'))
    assert rows == [{'label': 'a', 'value': 12000000000000000000.0, 'share': 100.0}]
    analyst.local('summarize amount')
    assert next(a.data['value'] for a in analyst.artifacts if a.type == 'kpi' and a.title == 'Total amount') == 12000000000000000000.0


@pytest.mark.parametrize('operation', ['mean', 'median'])
def test_extreme_imputation_stays_finite(tmp_path, operation):
    store = DatasetStore(tmp_path)
    info = store.create('x.csv', b'x,id\n1e308,a\n1e308,b\n,c\n')
    folder = store.path(info['id'])
    store.clean(folder, Cleaning(operation=operation, column='x', confirmed=True))
    result = pd.to_numeric(read_csv(folder / 'working.csv')['x'])
    assert result.tolist() == [1e308, 1e308, 1e308]


@pytest.mark.parametrize('method', ['iqr', 'zscore'])
def test_extreme_outlier_bounds_are_finite_and_ordered(method):
    low, high = outlier_bounds(pd.Series([-1e308, -1e308, 1e308, 1e308]), method)
    assert math.isfinite(low) and math.isfinite(high)
    assert low <= -1e308 and high >= 1e308


def test_outlier_bounds_ignore_nonfinite_source_values():
    assert outlier_bounds(pd.Series([1., 1., 1., float('inf')]), 'zscore') == (1., 1.)


@pytest.mark.parametrize('aggregate', ['mean', 'median'])
def test_empty_numeric_group_does_not_break_other_group_results(tmp_path, aggregate):
    frame = pd.DataFrame({'group': ['a', 'b'], 'amount': [None, 4.]})
    rows = Analyst(tmp_path, frame).aggregate(ToolArgs(x='group', y='amount', aggregate=aggregate))
    assert rows == [{'label': 'b', 'value': 4.}]


def test_finite_total_preserves_small_residual_after_large_cancellation():
    from services.numeric import safe_sum
    assert safe_sum(pd.Series([1e308, 1e-308, -1e308])) == 1e-308


def test_local_analysis_explains_unrepresentable_total_without_crashing(tmp_path):
    frame = pd.DataFrame({'amount': [1e308, 1e308]})
    analyst = Analyst(tmp_path, frame)
    reply = analyst.local('summarize amount')
    assert any('finite numeric range' in finding for finding in reply.findings)
    assert not any(a.type == 'kpi' and a.title == 'Total amount' for a in analyst.artifacts)


def test_mixed_magnitude_median_preserves_middle_order_statistic():
    from services.numeric import stable_median
    assert stable_median(pd.Series([1e-300, 2e-300, 3e-300, 4e-300, 1e308])) == 3e-300


def test_mixed_magnitude_iqr_uses_unscaled_order_statistics():
    low, high = outlier_bounds(pd.Series([1e-300, 2e-300, 3e-300, 4e-300, 1e308]), 'iqr')
    assert low == pytest.approx(-1e-300, rel=1e-12, abs=0)
    assert high == pytest.approx(7e-300, rel=1e-12, abs=0)


def test_even_median_interpolation_rounds_subnormal_values_correctly():
    from services.numeric import stable_median
    smallest = math.ulp(0.)
    assert stable_median(pd.Series([smallest, 2 * smallest])) == 2 * smallest


@pytest.mark.parametrize('operation', ['median', 'cap_outliers', 'drop_outliers'])
def test_mixed_magnitude_cleaning_preserves_small_distribution(tmp_path, operation):
    store = DatasetStore(tmp_path)
    info = store.create('x.csv', b'id,x\na,1e-300\nb,2e-300\nc,3e-300\nd,4e-300\ne,1e308\nf,\n')
    folder = store.path(info['id'])
    store.clean(folder, Cleaning(operation=operation, column='x', confirmed=True))
    frame = store.frame(folder)
    if operation == 'median':
        assert frame.loc[frame['id'] == 'f', 'x'].iloc[0] == 3e-300
    elif operation == 'cap_outliers':
        assert frame.loc[frame['id'] == 'e', 'x'].iloc[0] == pytest.approx(7e-300, rel=1e-12, abs=0)
        assert frame.loc[frame['id'] == 'a', 'x'].iloc[0] == 1e-300
    else:
        assert frame['id'].tolist() == ['a', 'b', 'c', 'd', 'f']


def test_mean_preserves_small_residual_after_extreme_cancellation():
    from services.numeric import stable_mean
    assert stable_mean(pd.Series([1e308, -1e308, 1e-300])) == pytest.approx(3.333333333333333e-301, rel=1e-15, abs=0)


def test_sum_preserves_small_residual_after_intermediate_overflow():
    from services.numeric import safe_sum
    assert safe_sum(pd.Series([1e308, 1e308, -1e308, -1e308, 1e-300])) == 1e-300


def test_mean_divides_exact_total_when_sum_exceeds_float_range():
    from services.numeric import stable_mean
    assert stable_mean(pd.Series([1e308, 1e308])) == 1e308


@pytest.mark.parametrize('aggregate', ['mean', 'median', 'min', 'max'])
def test_independent_group_statistics_do_not_require_combined_total(tmp_path, aggregate):
    frame = pd.DataFrame({'group': ['a', 'b'], 'amount': [1e308, 1e308]})
    rows = Analyst(tmp_path, frame).aggregate(ToolArgs(x='group', y='amount', aggregate=aggregate))
    assert rows == [{'label': 'a', 'value': 1e308}, {'label': 'b', 'value': 1e308}]


def test_monthly_sums_do_not_require_combined_total(tmp_path):
    frame = pd.DataFrame({'date': ['2026-01-01', '2026-02-01'], 'amount': [1e308, 1e308]})
    rows = Analyst(tmp_path, frame).aggregate(ToolArgs(x='date', y='amount'), monthly=True)
    assert rows == [{'label': '2026-01', 'value': 1e308}, {'label': '2026-02', 'value': 1e308}]


def test_mean_imputation_preserves_residual_after_cancellation(tmp_path):
    store = DatasetStore(tmp_path)
    info = store.create('x.csv', b'id,x\na,1e308\nb,-1e308\nc,1e-300\nd,\n')
    folder = store.path(info['id'])
    store.clean(folder, Cleaning(operation='mean', column='x', confirmed=True))
    result = store.frame(folder)
    assert result.loc[result['id'] == 'd', 'x'].iloc[0] == pytest.approx(3.333333333333333e-301, rel=1e-15, abs=0)
