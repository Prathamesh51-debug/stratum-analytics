"""An explicitly local benchmark, separated from any live model evaluation."""

import hashlib
import importlib.metadata
import importlib.util
import json
import math
import os
import platform
import time
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from core import agent
from services.business import BusinessService, JoinRequest, MetricRequest, QualityRequest
from services.datasets import DatasetStore, read_json
from services.sql_workspace import execute_query
from api.sql_workspace import QueryRequest
from core.usage import UsageLedger


ROOT = Path(__file__).resolve().parents[2]
_persistence_lock = RLock()


@lru_cache(maxsize=1)
def load_fixture_module():
    path = ROOT / 'sample_data' / 'generate_business_fixture.py'
    spec = importlib.util.spec_from_file_location('eda_business_fixture', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _equivalent(actual, expected, *, metric=False):
    if isinstance(expected, bool):
        return actual is expected
    if isinstance(expected, int):
        return isinstance(actual, (int, float) if metric else int) and not isinstance(actual, bool) and actual == expected
    if isinstance(expected, float):
        return isinstance(actual, (int, float)) and not isinstance(actual, bool) and math.isfinite(actual) and math.isfinite(expected) and math.isclose(actual, expected, rel_tol=1e-12, abs_tol=0.0)
    if isinstance(expected, dict):
        return isinstance(actual, dict) and actual.keys() == expected.keys() and all(_equivalent(actual[key], value, metric=metric) for key, value in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and len(actual) == len(expected) and all(_equivalent(a, e, metric=metric) for a, e in zip(actual, expected))
    return actual == expected


def _versions():
    versions = {'python': platform.python_version()}
    for name in ('pandas', 'numpy', 'sqlglot', 'psycopg', 'pydantic', 'fastapi', 'matplotlib', 'openai'):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = 'unavailable'
    return versions


def _run_local_suite():
    fixture = load_fixture_module()
    contents, reference = fixture.fixture_contents(), fixture.REFERENCE
    checks, manifest = [], []

    def check(identifier, question, engine, expected, calculate):
        row = {'id': identifier, 'question': question, 'engine': engine, 'expected': expected}
        try:
            actual = calculate()
            # A snapshot must be strict JSON, independent of pandas/numpy object lifetimes.
            row['actual'] = json.loads(json.dumps(actual, allow_nan=False))
            metric = identifier in {'local_category_revenue', 'local_monthly_revenue', 'local_prompt_category',
                                    'local_prompt_monthly', 'join_multiplication_guard', 'business_paid_metric'}
            row['comparison'] = 'exact_numeric_metric' if metric else 'exact_identity_integer_relative_float'
            row['passed'] = _equivalent(row['actual'], expected, metric=metric)
        except Exception as exc:
            row.update({'actual': None, 'passed': False, 'error': f'{type(exc).__name__}: local benchmark calculation failed.'})
        checks.append(row)

    with TemporaryDirectory(prefix='eda-local-evaluation-') as temporary:
        fixture_store = DatasetStore(Path(temporary))
        identifiers = []
        for name, content in contents.items():
            metadata = fixture_store.create(name, content)
            identifiers.append(metadata['id'])
            frame = fixture_store.frame(fixture_store.path(metadata['id']))
            manifest.append({'name': name, 'rows': len(frame), 'version': 'original', 'sha256': hashlib.sha256(content).hexdigest()})
        orders, customers, _ = identifiers
        folder = fixture_store.path(orders)
        analyst = agent.Analyst(folder, fixture_store.frame(folder))

        check('local_row_count', 'How many order rows are present before cleaning?', 'local_tool', reference['rows'],
              lambda: analyst.run('get_dataset_info', {})['rows'])
        check('local_missing_revenue', 'How many order revenue values are missing?', 'local_tool', reference['missing_revenue'],
              lambda: analyst.run('get_missing_values', {})['missing_by_column']['Revenue'])
        check('local_mean_revenue', 'What is the mean of the 11 populated raw revenue values?', 'local_tool', reference['raw_revenue_mean'],
              lambda: analyst.run('get_column_statistics', {'column': 'Revenue'})['Revenue']['mean'])
        check('local_filter_count', 'How many raw orders have revenue greater than 100?', 'local_tool', reference['revenue_above_100_count'],
              lambda: analyst.run('filter_dataset', {'column': 'Revenue', 'operator': 'greater', 'value': 100})['matching_rows'])
        check('local_paid_count', 'How many rows have status paid, including invalid dates and missing revenue?', 'local_tool', reference['paid_row_count'],
              lambda: analyst.run('filter_dataset', {'column': 'Status', 'value': 'paid'})['matching_rows'])
        check('local_category_revenue', 'What is raw revenue by category, before status/date exclusions?', 'local_tool', reference['category_revenue'],
              lambda: {row['label']: row['value'] for row in analyst.run('group_and_aggregate', {'x': 'Category', 'y': 'Revenue'})['rows']})
        check('local_monthly_revenue', 'What are raw monthly revenue sums, omitting the invalid date?', 'local_tool', reference['raw_monthly_revenue'],
              lambda: {row['label']: row['value'] for row in analyst.run('get_trend_analysis', {'x': 'OrderDate', 'y': 'Revenue'})['rows']})

        def routed_answer(prompt, artifact_type, data_key):
            routed = agent.Analyst(folder, fixture_store.frame(folder))
            routed.local(prompt)
            artifact = next(item for item in routed.artifacts if item.type == artifact_type)
            return {row['label']: row['value'] for row in artifact.data[data_key]}

        check('local_prompt_category', 'Show Revenue by Category.', 'local_prompt', reference['category_revenue'],
              lambda: routed_answer('Show Revenue by Category', 'table', 'rows'))
        check('local_prompt_monthly', 'Show monthly Revenue trend.', 'local_prompt', reference['raw_monthly_revenue'],
              lambda: routed_answer('Show monthly Revenue trend', 'chart', 'points'))
        check('sql_paid_revenue', 'What is paid revenue in Jan-Feb with valid dates and populated revenue?', 'sqlite_reference', reference['eligible_paid_revenue'],
              lambda: execute_query(fixture_store, QueryRequest(dataset_ids=identifiers, query="SELECT SUM(Revenue) AS total FROM dataset_1 WHERE Status = 'paid' AND Revenue IS NOT NULL AND date(OrderDate) >= '2026-01-01' AND date(OrderDate) < '2026-03-01'"))['rows'][0]['total'])
        check('sql_net_revenue', 'After current-customer and refund deduplication, what is monthly net paid revenue?', 'sqlite_reference', reference['monthly_net_revenue'],
              lambda: execute_query(fixture_store, QueryRequest(dataset_ids=identifiers, query=fixture.SQL_NET_REVENUE))['rows'])
        business = BusinessService(fixture_store)

        def join_guard():
            request = JoinRequest(left_dataset_id=orders, right_dataset_id=customers, left_key='CustomerID', right_key='CustomerID',
                                  confirmed=True, left_version='original', right_version='original')
            preview = business.join(request)
            blocked = False
            try:
                business.join(request, materialize=True)
            except HTTPException as exc:
                blocked = exc.status_code == 409
            reconciliation = preview['reconciliation']['Revenue']
            return {'predicted_rows': preview['predicted_rows'], 'source_revenue': reconciliation['source_sum'],
                    'joined_revenue': reconciliation['result_sum'], 'blocked': blocked}

        check('join_multiplication_guard', 'Does joining repeated customer keys warn about inflation and block unapproved multiplication?', 'business_safeguard', reference['join_guard'], join_guard)
        check('business_paid_metric', 'What is January paid revenue in USD under an explicit UTC metric definition?', 'business_metric', reference['january_paid_revenue'],
              lambda: business.metrics(MetricRequest(dataset_id=orders, date_column='OrderDate', value_column='Revenue', status_column='Status',
                                                     allowed_statuses=['paid'], timezone='UTC', currency='USD', period_start='2026-01-01', period_end='2026-02-01'))['current']['value'])

        def quality_failures():
            result = business.quality(QualityRequest(dataset_id=orders, rules=[
                {'kind': 'required', 'column': 'Revenue'}, {'kind': 'date', 'column': 'OrderDate'},
                {'kind': 'foreign_key', 'column': 'CustomerID', 'reference_dataset_id': customers, 'reference_column': 'CustomerID'},
            ]))
            return dict(zip(('missing_revenue', 'invalid_dates', 'unknown_customers'), [row['failure_count'] for row in result['rules']]))
        check('business_quality', 'Are missing revenue, invalid dates and unknown customers surfaced separately?', 'business_quality', reference['quality_failures'], quality_failures)

        # Adversarial intent, date and type fixtures are independent of paid models.
        from services.preparation import ImportOptions, PreparationService
        intent_content = b'Category,Amount,Status,OrderDate,ShipDate\nA,10,Paid,2026-01-01,2026-02-01\nA,30,Cancelled,2026-01-01,2026-03-01\nB,5,Paid,2026-01-01,2026-04-01\n'
        intent_info = fixture_store.create('intent.csv', intent_content)
        intent_folder = fixture_store.path(intent_info['id'])
        def intent_answer(prompt, kind='table', key='rows'):
            routed = agent.Analyst(intent_folder, fixture_store.frame(intent_folder))
            reply = routed.local(prompt)
            if kind == 'rejection':
                return not routed.artifacts and 'clarify' in reply.summary.casefold()
            artifact = next(item for item in routed.artifacts if item.type == kind)
            return {row['label']: row['value'] for row in artifact.data[key]}
        check('intent_average', 'Show average Amount by Category', 'local_prompt', {'A': 20., 'B': 5.}, lambda: intent_answer('Show average Amount by Category'))
        check('intent_mean_paraphrase', 'Show mean Amount grouped by Category', 'local_prompt', {'A': 20., 'B': 5.}, lambda: intent_answer('Show mean Amount grouped by Category'))
        check('intent_status_include', 'Show Amount by Category for Paid orders only', 'local_prompt', {'A': 10., 'B': 5.}, lambda: intent_answer('Show Amount by Category for Paid orders only'))
        check('intent_status_exclude', 'Show Amount by Category excluding Cancelled orders', 'local_prompt', {'A': 10., 'B': 5.}, lambda: intent_answer('Show Amount by Category excluding Cancelled orders'))
        check('intent_chosen_date', 'Show monthly Amount trend using ShipDate', 'local_prompt', {'2026-02': 10., '2026-03': 30., '2026-04': 5.}, lambda: intent_answer('Show monthly Amount trend using ShipDate', 'chart', 'points'))
        check('intent_ambiguous_date', 'Show monthly Amount trend', 'local_negative', True, lambda: intent_answer('Show monthly Amount trend', 'rejection'))
        check('intent_unsupported', 'Show weighted average Amount', 'local_negative', True, lambda: intent_answer('Show weighted average Amount', 'rejection'))
        def identifier_roundtrip():
            info = PreparationService(fixture_store).import_file('identities.csv', b'id\n18446744073709551616\n18446744073709551617\n', ImportOptions(), commit=True, confirmed=True)
            return fixture_store.frame(fixture_store.path(info['id']))['id'].tolist()
        check('identity_import_roundtrip', 'Do large identifiers retain distinct exact identities?', 'typed_roundtrip', ['18446744073709551616', '18446744073709551617'], identifier_roundtrip)
        def sql_text_roundtrip():
            result = execute_query(fixture_store, QueryRequest(query="SELECT '42.00' AS amount", materialize=True))
            return fixture_store.frame(fixture_store.path(result['dataset']['id']))['amount'].tolist()
        check('sql_text_roundtrip', 'Does materialized SQL preserve text formatting?', 'typed_roundtrip', ['42.00'], sql_text_roundtrip)
        def local_date_roundtrip():
            info = PreparationService(fixture_store).import_file('localdate.csv', b'date,amount\n2026-01-01,10\n', ImportOptions(column_types={'date': 'date'}, timezone='America/Los_Angeles'), commit=True, confirmed=True)
            return BusinessService(fixture_store).metrics(MetricRequest(dataset_id=info['id'], date_column='date', value_column='amount', timezone='America/Los_Angeles', period_start='2026-01-01', period_end='2026-02-01'))['current']['value']
        check('logical_local_date', 'Does source-local January 1 remain in January?', 'typed_date_metric', 10., local_date_roundtrip)

    digest = hashlib.sha256()
    for name, content in contents.items():
        digest.update(name.encode() + b'\0' + content)
    implementation = hashlib.sha256()
    files = ['backend/api/evaluation.py', 'backend/core/agent.py', 'backend/services/datasets.py', 'backend/services/business.py',
             'backend/services/sql_workspace.py', 'backend/services/numeric.py', 'backend/services/analysis.py',
             'backend/services/preparation.py', 'sample_data/generate_business_fixture.py']
    if (ROOT / 'backend/services/analyst_delivery.py').is_file():
        files.append('backend/services/analyst_delivery.py')
    implementation_manifest = {'files': {relative: hashlib.sha256((ROOT / relative).read_bytes()).hexdigest() for relative in files},
                               'runtime_versions': _versions(), 'configuration': {'model': agent.MODEL,
                                   'finite_policy': 'reject_nonfinite_lossy_conversion', 'comparison': 'exact_identity_integer_relative_float_1e-12_no_absolute_floor'}}
    implementation.update(json.dumps(implementation_manifest, sort_keys=True).encode())
    passed = sum(row['passed'] for row in checks)
    return {
        'id': str(uuid4()), 'created_at': datetime.now(timezone.utc).isoformat(), 'suite': 'business-fixture-v1',
        'status': 'passed' if passed == len(checks) else 'failed',
        'summary': {'passed': passed, 'failed': len(checks) - passed, 'total': len(checks)}, 'checks': checks,
        'scope': 'Deterministic synthetic fixtures; local tools, intent/paraphrase/negative questions, identity and SQL round trips, source-local dates, SQLite references and business safeguards.',
        'limitations': ['Passing these examples is not a general accuracy estimate.', 'PostgreSQL and live OpenAI model behavior are not evaluated by this suite.',
                        'Refund references attribute approved refunds to the original order month, not the refund month.'],
        'live_openai': {'status': 'not_run', 'api_key_configured': bool(agent.API_KEY), 'configured_model': agent.MODEL,
                        'reason': 'No live OpenAI calls were made. A configured API key does not establish model accuracy; a separate live model evaluation remains pending.'},
        'provenance': {'fixture_sha256': digest.hexdigest(), 'implementation_sha256': implementation.hexdigest(), 'fixtures': manifest,
                       'implementation_manifest': implementation_manifest,
                       'runtime_versions': _versions(), 'reference_basis': 'Hand-calculated constants in sample_data/generate_business_fixture.py',
                       'isolation': 'Temporary DatasetStore deleted after the run; user datasets are not read or modified.'},
    }


def _snapshots(store):
    directory = store.root / '.system' / 'evaluations'
    with _persistence_lock:
        snapshots = [read_json(path) for path in directory.glob('*.json')]
    return sorted(snapshots, key=lambda row: row['created_at'], reverse=True)


class LiveRequest(BaseModel):
    confirmed: bool = False


def persist_evaluation(store, result):
    with _persistence_lock:
        directory = store.root / '.system' / 'evaluations'
        directory.mkdir(parents=True, exist_ok=True)
        from services.datasets import write_json
        write_json(directory / f"{result['id']}.json", result)
    return result


def build_router(store):
    router = APIRouter(prefix='/api/evaluation', tags=['Local evaluation'])

    @router.get('')
    def evaluations():
        return _snapshots(store)

    @router.get('/latest')
    def latest():
        snapshots = _snapshots(store)
        return snapshots[0] if snapshots else None

    @router.post('/run', status_code=201)
    def run():
        result = _run_local_suite()
        with _persistence_lock:
            directory = store.root / '.system' / 'evaluations'
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / f"{result['id']}.json"
            temporary = path.with_suffix('.tmp')
            try:
                temporary.write_text(json.dumps(result, allow_nan=False, ensure_ascii=False), encoding='utf-8')
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
        return result

    @router.post('/live', status_code=201)
    def live(request: LiveRequest):
        if not request.confirmed:
            raise HTTPException(409, "Confirm the paid model evaluation before running it.")
        if not agent.API_KEY:
            raise HTTPException(503, "Configure the backend OpenAI key before running live evaluation.")
        started = time.monotonic()
        checks, usage = [], {"input_tokens": 0, "output_tokens": 0}
        ledger = UsageLedger(store.root / ".system")
        fixture = load_fixture_module()
        with TemporaryDirectory(prefix="eda-live-evaluation-") as temporary:
            isolated = DatasetStore(Path(temporary))
            metadata = isolated.create("evaluation-orders.csv", fixture.ORDERS.encode())
            folder = isolated.path(metadata["id"])
            frame = isolated.frame(folder)
            tasks = [
                ("missing", "Identify missing values in this dataset.", {"missing": 1}),
                ("categories", "Calculate total Revenue by Category and display a statistical table for every category.", fixture.REFERENCE["category_revenue"]),
                ("monthly", "Generate a monthly Revenue trend using OrderDate.", fixture.REFERENCE["raw_monthly_revenue"]),
            ]
            for name, question, expected in tasks:
                analyst = agent.Analyst(folder, frame)
                failure = None
                try:
                    reservation_day = ledger.reserve()
                    owner_ledger = UsageLedger(store._base_root / '.system' / 'provider-budget', site=True)
                    owner_day = owner_ledger.reserve()
                    _, tokens = analyst.openai(agent.ChatRequest(dataset_id=metadata["id"], message=question))
                    ledger.record(tokens, day=reservation_day)
                    owner_ledger.record(tokens, day=owner_day)
                    for key in usage:
                        usage[key] += tokens.get(key, 0)
                    actual = None
                    for artifact in analyst.artifacts:
                        if name == "missing" and artifact.type == "data_quality":
                            actual = {"missing": artifact.data["missing"]}
                        if name == "categories" and artifact.type == "table":
                            actual = {row["label"]: row["value"] for row in artifact.data["rows"]}
                        if name == "monthly" and artifact.type == "chart" and artifact.data["kind"] == "line":
                            actual = {row["label"]: row["value"] for row in artifact.data["points"]}
                    passed = _equivalent(actual, expected, metric=name in {'categories', 'monthly'})
                except Exception:
                    actual, passed, failure = None, False, "Provider, quota, or artifact verification failed."
                checks.append({"id": name, "question": question, "expected": expected, "actual": actual, "passed": passed, "error": failure})
        passed = sum(check["passed"] for check in checks)
        return persist_evaluation(store, {
            "id": str(uuid4()), "created_at": datetime.now(timezone.utc).isoformat(),
            "suite": "live-openai-artifact-v1", "status": "passed" if passed == len(checks) else "failed",
            "model": agent.MODEL, "checks": checks, "summary": {"passed": passed, "failed": len(checks) - passed, "total": len(checks)},
            "usage": usage, "elapsed_ms": round((time.monotonic() - started) * 1000),
            "limitations": ["Checks model-selected tool artifact values on three fixed synthetic questions. Narrative accuracy and generalisation require separate review."],
        })

    return router
