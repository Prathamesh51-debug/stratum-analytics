"""Tenant-local canonical metrics, sales diagnostics and explicit pilot evidence."""
from contextlib import contextmanager
from math import sqrt
from uuid import UUID, uuid4
import sqlite3
from heapq import nlargest

import pandas as pd
from fastapi import HTTPException
from pydantic import Field, field_validator, model_validator
from core.workspace_context import workspace_user
from services.analysis import records
from services.business import (BusinessService, StrictModel, MetricConfig, aggregate, comparison_bounds,
    finite, metric_dates, metric_result, period_bounds, prepare_metric, require_columns, source, utc_now)
from services.datasets import read_csv, read_json, write_json
from services.numeric import safe_sum, stable_mean


class MetricDefinitionRequest(StrictModel):
    dataset_id: str
    name: str = Field(min_length=1, max_length=150)
    config: MetricConfig
    expected_version: str = Field(min_length=1, max_length=100)

    @field_validator('name')
    @classmethod
    def nonblank_name(cls, value):
        if not value.strip():
            raise ValueError('Metric name cannot be blank.')
        return value.strip()


class MetricDefinitionUpdate(MetricDefinitionRequest):
    expected_revision: int = Field(ge=1)


class MetricRunRequest(StrictModel):
    expected_version: str = Field(min_length=1, max_length=100)
    period_start: str | None = Field(None, max_length=100)
    period_end: str | None = Field(None, max_length=100)


class FunnelRequest(StrictModel):
    dataset_id: str
    expected_version: str = Field(min_length=1, max_length=100)
    date_column: str = Field(min_length=1, max_length=500)
    entity_column: str = Field(min_length=1, max_length=500)
    stage_column: str = Field(min_length=1, max_length=500)
    stages: list[str] = Field(min_length=2, max_length=12)
    period_start: str = Field(min_length=1, max_length=100)
    period_end: str = Field(min_length=1, max_length=100)
    timezone: str = Field('UTC', max_length=100)

    @model_validator(mode='after')
    def unique_stages(self):
        if any(not value.strip() or len(value) > 200 for value in self.stages) or len(set(self.stages)) != len(self.stages):
            raise ValueError('Choose distinct, nonblank stage names (at most 200 characters).')
        return self


class EvidenceRef(StrictModel):
    kind: str = Field(pattern=r'^(metric_run|workflow_run)$')
    id: str = Field(max_length=100)


class DecisionRequest(StrictModel):
    title: str = Field(min_length=1, max_length=200)
    owner: str = Field(min_length=1, max_length=200)
    action: str = Field(min_length=1, max_length=3000)
    expected_outcome: str = Field(min_length=1, max_length=3000)
    measured_outcome: str = Field('', max_length=3000)
    status: str = Field('proposed', pattern=r'^(proposed|active|complete)$')
    review_status: str = Field('pending', pattern=r'^(pending|approved|changes_requested)$')
    evidence: list[EvidenceRef] = Field(min_length=1, max_length=30)
    evidence_mode: str = Field('synthetic', pattern=r'^(synthetic|real)$')

    @model_validator(mode='after')
    def complete_requires_outcome(self):
        if self.status == 'complete' and (not self.measured_outcome.strip() or self.review_status != 'approved'):
            raise ValueError('Completion requires a measured outcome and review approval.')
        return self


class DecisionUpdate(DecisionRequest):
    expected_revision: int = Field(ge=1)


class AcceptanceRequirement(StrictModel):
    requirement: str = Field(min_length=1, max_length=2000)
    mapping: str = Field(min_length=1, max_length=2000)
    expected_outcome: str = Field(min_length=1, max_length=2000)
    actual_outcome: str = Field('', max_length=2000)
    status: str = Field('pending', pattern=r'^(pending|passed|failed)$')
    evidence: list[EvidenceRef] = Field(default_factory=list, max_length=30)

    @model_validator(mode='after')
    def evidence_for_result(self):
        if any(not value.strip() for value in (self.requirement,self.mapping,self.expected_outcome)):
            raise ValueError('Requirements, mappings and expected outcomes cannot be blank.')
        if self.status != 'pending' and (not self.actual_outcome.strip() or not self.evidence):
            raise ValueError('Completed acceptance checks require actual outcomes and saved evidence.')
        return self


class PilotRequest(StrictModel):
    name: str = Field(min_length=1, max_length=200)
    customer: str = Field(min_length=1, max_length=200)
    owner: str = Field(min_length=1, max_length=200)
    evidence_mode: str = Field('synthetic', pattern=r'^(synthetic|real)$')
    requirements: list[AcceptanceRequirement] = Field(min_length=1, max_length=50)
    stakeholder_feedback: str = Field('', max_length=5000)
    incident_evidence: str = Field('', max_length=5000)
    onboarding_minutes: float | None = Field(None, ge=0, le=1000000, allow_inf_nan=False)


class PilotUpdate(PilotRequest):
    expected_revision: int = Field(ge=1)


class AnalystDeliveryService:
    def __init__(self, store):
        self.store = store
        self.business = BusinessService(store)
        self.lock = self.business.persistence_lock

    def directory(self, kind):
        folder = self.store.root / '.delivery' / kind
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def load(self, kind, identifier):
        try:
            identifier = str(UUID(identifier))
        except (ValueError, TypeError, AttributeError) as exc:
            raise HTTPException(404, 'Saved delivery item not found.') from exc
        with self.lock:
            path = self.directory(kind) / (identifier + '.json')
            if not path.is_file():
                raise HTTPException(404, 'Saved delivery item not found.')
            return read_json(path)

    def list_items(self, kind, dataset_id=None):
        if dataset_id is not None:
            dataset_id = self.store.identifier(dataset_id)
        with self.lock:
            # Bound response bytes as well as rows: do not embed stored calculation bodies in lists.
            entries = (read_json(path) for path in self.directory(kind).glob('*.json'))
            entries = nlargest(100, (entry for entry in entries if dataset_id is None or entry.get('dataset_id') == dataset_id), key=lambda entry:entry['created_at'])
            return [{key: value for key, value in item.items() if key not in {'result','requirements'}} for item in entries[:100]]

    def save(self, kind, payload, identifier=None, expected_revision=None):
        with self.lock:
            now = utc_now()
            if identifier:
                old = self.load(kind, identifier)
                if old['revision'] != expected_revision:
                    raise HTTPException(409, 'This item changed. Reload before saving.')
                saved = {**payload, 'id':old['id'], 'revision':old['revision'] + 1, 'created_at':old['created_at'], 'updated_at':now}
            else:
                saved = {**payload, 'id':str(uuid4()), 'revision':1, 'created_at':now, 'updated_at':now}
            if kind == 'metrics':
                # Publish definition then append history; readers never see an unpublished revision.
                write_json(self.directory(kind) / (saved['id'] + '.json'), saved)
                folder = self.directory('metric_versions') / saved['id']
                folder.mkdir(exist_ok=True)
                if identifier:
                    write_json(folder / f"{old['revision']}.json", old)
                write_json(folder / f"{saved['revision']}.json", saved)
            else:
                write_json(self.directory(kind) / (saved['id'] + '.json'), saved)
            return saved

    def check_version(self, identifier, frame, expected):
        if source(identifier, frame)['version'] != expected:
            raise HTTPException(409, 'The source dataset changed. Review its current version and save the definition again.')

    def save_metric(self, request, identifier=None):
        dataset_id = self.store.identifier(request.dataset_id)
        with self.business.snapshots([dataset_id]) as frames:
            frame = self.business.metric_frame(dataset_id, frames[dataset_id], [request.config])
            self.bound_frame(frame, request.config)
            self.check_version(dataset_id, frame, request.expected_version)
            metric_result(frame, request.config, [source(dataset_id, frame)])
            payload = request.model_dump(exclude={'expected_revision','expected_version'})
            payload.update(dataset_id=dataset_id, source_version=request.expected_version)
            return self.save('metrics', payload, identifier, getattr(request, 'expected_revision', None))

    def load_metric(self, metric_id):
        return self.load('metrics', metric_id)

    def list_metrics(self, dataset_id=None):
        return self.list_items('metrics', dataset_id)

    def metric_versions(self, metric_id):
        with self.lock:
            current = self.load_metric(metric_id)
            folder = self.directory('metric_versions') / current['id']
            versions = [read_json(path) for path in folder.glob('*.json')] if folder.exists() else []
            return sorted([entry for entry in versions if entry['revision'] <= current['revision']], key=lambda entry:entry['revision'], reverse=True)

    def run_metric(self, metric_id, request):
        definition = self.load_metric(metric_id)
        identifier = definition['dataset_id']
        config = MetricConfig(**{**definition['config'], **request.model_dump(exclude={'expected_version'}, exclude_none=True)})
        with self.business.snapshots([identifier]) as frames:
            frame = self.business.metric_frame(identifier, frames[identifier], [config])
            self.bound_frame(frame, config)
            if request.expected_version != definition['source_version']:
                raise HTTPException(409, 'The requested version differs from the saved definition source. Review and update the definition.')
            self.check_version(identifier, frame, request.expected_version)
            result = metric_result(frame, config, [source(identifier, frame)])
            return self.save('runs', dict(metric_id=definition['id'], metric_name=definition['name'], definition_revision=definition['revision'],
                dataset_id=identifier, source_version=request.expected_version, config=config.model_dump(), result=result,
                sources=[source(identifier, frame)]))

    @contextmanager
    def run_snapshot(self, run_id):
        run = self.load('runs', run_id)
        identifier = run['dataset_id']
        config = MetricConfig(**run['config'])
        with self.business.snapshots([identifier]) as frames:
            frame = self.business.metric_frame(identifier, frames[identifier], [config])
            self.check_version(identifier, frame, run['source_version'])
            yield run, frame, config

    @staticmethod
    def bound_frame(frame, config=None):
        if len(frame) > 200000 or len(frame.columns) > 500:
            raise HTTPException(422, 'Delivery analysis supports at most 200,000 rows and 500 columns. Use a narrower source dataset.')
        if config and config.segment_column and config.segment_column in frame and frame[config.segment_column].nunique(dropna=False) > 500:
            raise HTTPException(422, 'Delivery metrics support at most 500 segments. Use a narrower source dataset.')

    def masks(self, frame, config):
        dates, values, valid, exclusions, start, end = prepare_metric(frame, config)
        prev_start, prev_end, _ = comparison_bounds(config,start,end)
        current = valid & dates.ge(start) & dates.lt(end)
        previous = valid & dates.ge(prev_start) & dates.lt(prev_end)
        return dates, values, valid, {'current':current, 'previous':previous, 'exclusions':~valid,
            'outside':valid & ~(current | previous)}

    def drill(self, run_id, scope='current', segment=None, segment_missing=False, offset=0, limit=100, csv=False):
        if scope not in {'current','previous','exclusions','outside'} or offset < 0 or not 1 <= limit <= 1000:
            raise HTTPException(422, 'Choose a valid scope, nonnegative offset and page size 1–1000.')
        if segment is not None and segment_missing:
            raise HTTPException(422, 'Choose a literal segment or missing segments, not both.')
        with self.run_snapshot(run_id) as (run,frame,config):
            dates, values, valid, masks = self.masks(frame,config)
            mask = masks[scope]
            if segment is not None or segment_missing:
                if not config.segment_column:
                    raise HTTPException(422, 'The saved metric has no segment mapping.')
                labels = frame[config.segment_column].astype('string')
                mask &= labels.isna() if segment_missing else labels.eq(segment).fillna(False)
            selected = frame.loc[mask].copy()
            selected.insert(0, self.row_column(frame), frame.index[mask] + 2)
            if scope == 'exclusions':
                selected[self.reason_column(selected)] = self.exclusion_reasons(frame, config).loc[mask]
            if csv:
                if len(selected) > 100000:
                    raise HTTPException(422, 'CSV export is limited to 100,000 rows. Narrow the metric period or segment.')
                return selected.to_csv(index=False)
            return {'run_id':run['id'], 'source_version':run['source_version'], 'scope':scope, 'total':len(selected),
                'offset':offset, 'limit':limit, 'columns':selected.columns.tolist(), 'rows':records(selected.iloc[offset:offset+limit]),
                'row_number_policy':'Original working CSV row number, header is row 1.', 'exclusion_scope':'All source rows rejected by filters or invalid date/value; valid rows outside both periods are not exclusions.'}

    @staticmethod
    def row_column(frame):
        label = '_source_row'
        while label in frame:
            label = '_' + label
        return label

    @staticmethod
    def reason_column(frame):
        label = '_exclusion_reason'
        while label in frame:
            label = '_' + label
        return label

    def exclusion_reasons(self, frame, config):
        dates, values, valid, _, _, _ = prepare_metric(frame,config)
        reasons = pd.Series('',index=frame.index)
        def mark(mask, reason):
            reasons.loc[mask & reasons.eq('')] = reason
        if config.allowed_statuses:
            mark(~frame[config.status_column].astype('string').isin(config.allowed_statuses),'status')
        if config.currency_column:
            mark(~frame[config.currency_column].astype('string').str.strip().str.upper().eq(config.currency.upper()).fillna(False),'currency')
        mark(dates.isna(),'invalid_date')
        if config.aggregation != 'count':
            mark(values.isna(),'invalid_numeric')
        return reasons

    def reconcile(self, run_id):
        with self.run_snapshot(run_id) as (run,frame,config):
            dates, values, valid, masks = self.masks(frame,config)
            _, _, _, _, start, end = prepare_metric(frame,config)
            previous_start, previous_end, _ = comparison_bounds(config,start,end)
            # SQL executes period and eligibility selection; exact reducers share the canonical numerical policy.
            class ExactReducer:
                def __init__(self): self.values = []
                def step(self, value):
                    if value is not None:
                        self.values.append(int(value) if value.lstrip('+-').isdigit() else float(value))
                def finalize(self):
                    if not self.values: return None
                    series = pd.Series(self.values)
                    return stable_mean(series) if config.aggregation == 'mean' else safe_sum(series)
            operation = 'COUNT(*)' if config.aggregation == 'count' else ('exact_mean(value)' if config.aggregation == 'mean' else 'exact_sum(value)')
            sql = f'SELECT {operation} AS value, COUNT(*) AS rows FROM normalized_source WHERE eligible = 1 AND date_utc >= :start AND date_utc < :end'
            with sqlite3.connect(':memory:') as connection:
                connection.create_aggregate('exact_sum',1,ExactReducer)
                connection.create_aggregate('exact_mean',1,ExactReducer)
                connection.execute('CREATE TABLE normalized_source (source_row INTEGER, date_utc TEXT, value TEXT, eligible INTEGER)')
                connection.executemany('INSERT INTO normalized_source VALUES (?,?,?,?)', ((index+2, None if pd.isna(date) else date.isoformat(), None if pd.isna(value) else str(value), int(ok)) for index,(date,value,ok) in enumerate(zip(dates,values,valid))))
                results = []
                for a,b in ((start,end),(previous_start,previous_end)):
                    value, count = connection.execute(sql, {'start':a.isoformat(),'end':b.isoformat()}).fetchone()
                    results.append((0.0 if value is None and config.aggregation == 'sum' else value,count))
                union_sql = 'eligible = 1 AND ((date_utc >= :start AND date_utc < :end) OR (date_utc >= :previous_start AND date_utc < :previous_end))'
                union_count = connection.execute('SELECT COUNT(*) FROM normalized_source WHERE '+union_sql,
                    {'start':start.isoformat(),'end':end.isoformat(),'previous_start':previous_start.isoformat(),'previous_end':previous_end.isoformat()}).fetchone()[0]
            expected = run['result']
            matched = all(value == expected[key]['value'] and count == expected[key]['rows'] for key,(value,count) in zip(('current','previous'),results))
            excluded = int(masks['exclusions'].sum())
            outside = int(masks['outside'].sum())
            accounted = excluded + outside + union_count
            accounting = {'source_rows':len(frame),'excluded_rows':excluded,'valid_outside_periods_rows':outside,
                'eligible_current_rows':results[0][1],'eligible_previous_rows':results[1][1],
                'eligible_period_union_rows':union_count,'period_overlap_rows':int((masks['current'] & masks['previous']).sum()),
                'accounted_rows':accounted,'reconciled':accounted == len(frame)}
            return {'run_id':run['id'], 'source_version':run['source_version'], 'sql':sql,
                'parameters':{'current':{'start':start.isoformat(),'end':end.isoformat()},'previous':{'start':previous_start.isoformat(),'end':previous_end.isoformat()}},
                'sql_current':results[0][0], 'sql_previous':results[1][0], 'sql_current_rows':results[0][1], 'sql_previous_rows':results[1][1], 'matched':matched,
                'record_accounting':accounting,
                'normalization':'normalized_source contains every source row with canonical timezone-normalized UTC date, finite numeric value, and eligibility under the saved status/currency/invalid-value filters.',
                'precision':'exact_sum/exact_mean use the same original-value stable reducers as saved reports; native SQLite floating SUM/AVG is deliberately not used.',
                'independence':'Reconciles SQL row selection against the saved canonical result; normalization and arithmetic are shared, so this is not an independent validation of those policies.'}

    def variance(self, run_id):
        with self.run_snapshot(run_id) as (run,frame,config):
            if not config.segment_column or config.aggregation == 'mean':
                raise HTTPException(422, 'Additive variance drivers require a segment column and sum or count aggregation.')
            _, values, _, masks = self.masks(frame,config)
            labels = frame[config.segment_column].astype('string')
            selected = masks['current'] | masks['previous']
            identities = [(False,label) for label in sorted(labels.loc[selected].dropna().unique())]
            if (selected & labels.isna()).any(): identities.append((True,None))
            if len(identities) > 500:
                raise HTTPException(422,'Variance analysis supports at most 500 segments; narrow the metric.')
            total_delta = run['result']['difference']
            drivers = []
            for missing,label in identities:
                mask = labels.isna() if missing else labels.eq(label).fillna(False)
                current = aggregate(values,masks['current'] & mask,config.aggregation)
                previous = aggregate(values,masks['previous'] & mask,config.aggregation)
                delta = finite(current-previous)
                drivers.append({'segment':label,'is_missing':missing,'current':current,'previous':previous,'delta':delta,
                    'percent_change':finite(delta/abs(previous)*100) if previous else None,
                    'zero_baseline':previous == 0,'share_of_total_change':finite(delta/total_delta) if total_delta else None})
            drivers.sort(key=lambda row:abs(row['delta']),reverse=True)
            deltas = pd.Series([row['delta'] for row in drivers], dtype='float64')
            driver_delta = aggregate(deltas,pd.Series(True,index=deltas.index),'sum')
            # Float rounding can leave a small residual after independent segment aggregation; expose it.
            residual = finite(total_delta-driver_delta)
            return {'run_id':run['id'],'source_version':run['source_version'],'drivers':drivers,'total_delta':total_delta,
                'driver_delta':driver_delta,'rounding_residual':residual,'reconciled':residual == 0,
                'definition':'Current minus previous, partitioned over the union of both periods, including missing segments. Percent change is unavailable at a zero baseline; shares are unavailable when total change is zero.'}

    def funnel(self, request):
        identifier = self.store.identifier(request.dataset_id)
        config = MetricConfig(date_column=request.date_column, entity_column=request.entity_column, aggregation='count',
            period_start=request.period_start, period_end=request.period_end, timezone=request.timezone)
        with self.business.snapshots([identifier]) as frames:
            frame = self.business.metric_frame(identifier,frames[identifier],[config])
            self.bound_frame(frame)
            require_columns(frame,[request.stage_column])
            # Stage labels, like entity IDs, are always lexical.
            frame[request.stage_column] = read_csv(self.store.path(identifier)/'working.csv')[request.stage_column]
            self.check_version(identifier,frame,request.expected_version)
            start,end = period_bounds(config)
            dates = metric_dates(frame[request.date_column],frame,request.date_column)
            entities = frame[request.entity_column].astype('string')
            stages = frame[request.stage_column].astype('string')
            eligible = dates.notna() & entities.notna() & stages.isin(request.stages)
            events = pd.DataFrame({'entity':entities,'date':dates,'stage':stages,'row':frame.index})[eligible & dates.lt(end)].sort_values(['date','row'],kind='stable')
            counts = [0] * len(request.stages)
            population = 0
            for _,group in events.groupby('entity',sort=False):
                entries = group.loc[group['stage'].eq(request.stages[0])]
                if entries.empty or not start <= entries.iloc[0]['date'] < end: continue
                population += 1
                reached = 0
                for event in group.itertuples():
                    if event.stage == request.stages[reached]:
                        counts[reached] += 1
                        reached += 1
                        if reached == len(request.stages): break
            rows = []
            for index,(stage,count) in enumerate(zip(request.stages,counts)):
                denominator = population if index == 0 else counts[index-1]
                rate = count/denominator if denominator else None
                interval = None
                if denominator and index > 0:
                    z = 1.959963984540054
                    center = (rate+z*z/(2*denominator))/(1+z*z/denominator)
                    margin = z*sqrt(rate*(1-rate)/denominator+z*z/(4*denominator**2))/(1+z*z/denominator)
                    interval = [max(0,center-margin),min(1,center+margin)]
                rows.append({'stage':stage,'entities':count,'previous_entities':denominator,'conversion_rate':rate,
                    'overall_rate':count/population if population else None,'confidence_interval_95':interval})
            return {'dataset_id':identifier,'source_version':request.expected_version,'population':population,'stages':rows,
                'policy':'Population: entities whose first observed first-stage event is within [start,end). Use all earlier history to exclude prior entrants. Each entity is counted once; re-entry is ignored. Ordered stages must appear chronologically before end; skipped and out-of-order events do not advance. Equal timestamps follow source row order. Later observations beyond end are censored.',
                'uncertainty':'Wilson 95% binomial interval for each conditional conversion; descriptive, assumes independent entities and does not correct right censoring or establish causation.',
                'exclusions':{'invalid_date':int(dates.isna().sum()),'missing_entity':int((dates.notna() & entities.isna()).sum()),'unmapped_stage':int((dates.notna() & entities.notna() & ~stages.isin(request.stages)).sum())},
                'config':request.model_dump(),'calculated_at':utc_now()}

    def attach_evidence(self, references):
        attached = []
        for reference in references:
            kind,id_ = reference['kind'],reference['id']
            saved = self.load('runs',id_) if kind == 'metric_run' else self.business.load_saved('runs',id_,'Workflow run')
            sources = saved.get('sources',saved.get('provenance',{}).get('sources',[]))
            attached.append({'kind':kind,'id':saved['id'],'source_versions':[{key:value for key,value in item.items() if key in {'dataset_id','version','rows'}} for item in sources],
                'definition_revision':saved.get('definition_revision',1),'captured_at':utc_now()})
        return attached

    def save_evidence(self, kind, request, identifier=None):
        payload = request.model_dump(exclude={'expected_revision'})
        for key,value in payload.items():
            if isinstance(value,str) and key in {'name','title','owner','customer','action','expected_outcome'} and not value.strip():
                raise HTTPException(422,'Names, owners, actions and expected outcomes cannot be blank.')
        if kind == 'decisions':
            payload['evidence'] = self.attach_evidence(payload['evidence'])
            actor = workspace_user.get()
            payload['reviewed_by'] = (actor.get('id') if actor else 'local-session') if request.review_status != 'pending' else None
            payload['reviewed_at'] = utc_now() if request.review_status != 'pending' else None
        else:
            for requirement in payload['requirements']:
                requirement['evidence'] = self.attach_evidence(requirement['evidence'])
        payload['evidence_notice'] = 'Synthetic demonstration; no customer adoption or measured business impact is asserted.' if payload['evidence_mode'] == 'synthetic' else 'User-supplied real evidence; customer outcomes and feedback are reported as entered and require stakeholder review.'
        return self.save(kind,payload,identifier,getattr(request,'expected_revision',None))
