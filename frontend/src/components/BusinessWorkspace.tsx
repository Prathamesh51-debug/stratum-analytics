import { useEffect, useRef, useState } from 'react'
import type { FormEvent, SetStateAction } from 'react'
import { GitMerge, Save, Play } from 'lucide-react'
import { client, errorText } from '../services/api'
import type { Metadata, Row } from '../types'
import { format as formatNumber } from './Charts'
import { DataTable } from './ArtifactManager'
import { Dialog } from './Dialog'
import { mergeDraft, useDraft } from '../services/drafts'
import { downloadFile } from '../services/api'

type ObjectValue = Record<string, unknown>
type MetricConfig = {
  dataset_id: string; date_column: string; value_column: string; entity_column: string
  segment_column: string; status_column: string; allowed_statuses: string[]
  currency: string; currency_column: string; timezone: string; aggregation: 'sum' | 'count' | 'mean'; period_start: string; period_end: string
  comparison_mode: 'previous_period' | 'previous_month' | 'previous_quarter' | 'previous_year' | 'year_over_year'
}
type ReportDraft = { separateCohorts: boolean; cohortDefinition: ObjectValue; config: MetricConfig; name: string; question: string; findings: string; recommendations: string; limitations: string; mappings: Record<string, Record<string, string>>; includeMetrics: boolean; includeCohorts: boolean; qualityRules: ObjectValue[]; overridePeriod: boolean; gateOnQuality: boolean; editing: { id: string; revision: number } }
const title = (key: string) => key.replaceAll('_', ' ').replace(/^./, char => char.toUpperCase())
function cell(value: unknown): string | number | boolean | null {
  if (value === undefined || value === null) return null
  if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') return value
  if (Array.isArray(value)) return value.map(item => typeof item === 'object' ? 'See details' : String(item)).join(', ')
  return 'See details'
}

export function ResultView({ value }: { value: unknown }) {
  if (value === null || value === undefined) return <span className="muted">Unavailable</span>
  if (Array.isArray(value)) {
    if (!value.length) return <p className="muted">No records.</p>
    if (value.every(item => item !== null && typeof item === 'object' && !Array.isArray(item))) {
      const columns = [...new Set(value.flatMap(item => Object.keys(item as ObjectValue)))]
      const rows: Row[] = value.slice(0, 100).map(item => Object.fromEntries(columns.map(key => [key, cell((item as ObjectValue)[key])])))
      const labels = Object.fromEntries(columns.map(key => [key, columns.filter(other => title(other) === title(key)).length > 1 ? key : title(key)]))
      return <><DataTable rows={rows} columns={columns} labels={labels} />
        {value.slice(0, 100).map((item, index) => {
          const nested = Object.fromEntries(Object.entries(item as ObjectValue).filter(([, entry]) => entry !== null && typeof entry === 'object'))
          return Object.keys(nested).length ? <details key={index}><summary>Record {index + 1} details</summary><ResultView value={nested} /></details> : null
        })}
        {value.length > 100 && <p className="muted">Showing the first 100 records.</p>}</>
    }
    return <ul className="insight-list">{value.map((item, index) => <li key={index}>{String(cell(item))}</li>)}</ul>
  }
  if (typeof value !== 'object') return <p>{typeof value === 'number' ? formatNumber(value) : String(value)}</p>
  const entries = Object.entries(value as ObjectValue)
  const simple = entries.filter(([, item]) => item === null || typeof item !== 'object')
  const nested = entries.filter(([, item]) => item !== null && typeof item === 'object')
  return <div className="result-view">
    {!!simple.length && <dl className="result-facts">{simple.map(([key, item]) => <div key={key}><dt>{title(key)}</dt><dd>{item === null ? 'Unavailable' : typeof item === 'number' ? formatNumber(item) : typeof item === 'boolean' ? item ? 'Yes' : 'No' : String(item)}</dd></div>)}</dl>}
    {nested.map(([key, item]) => <details key={key} open={!['sources', 'provenance', 'config', 'mapping'].includes(key)}><summary>{title(key)}</summary><ResultView value={item} /></details>)}
  </div>
}

function useColumns(id: string, revision = 0) {
  const [columns, setColumns] = useState<string[]>([])
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setColumns([])
    setError('')
    if (id) client.get<{ columns: string[] }>(`/dataset/${id}/info`, { signal: controller.signal }).then(response => setColumns(response.data.columns)).catch(failure => { if (!controller.signal.aborted) setError(errorText(failure)) })
    return () => controller.abort()
  }, [id, revision, attempt])
  return { columns, error, retry: () => setAttempt(current => current + 1) }
}

export function JoinWorkspace({ datasets, activeId, onDataset, revision = 0 }: { datasets: Metadata[]; activeId?: string; onDataset: (dataset: Metadata) => void; revision?: number }) {
  const [left, setLeft] = useState(activeId ?? '')
  const [right, setRight] = useState('')
  const [leftKey, setLeftKey] = useState('')
  const [rightKey, setRightKey] = useState('')
  const [how, setHow] = useState('left')
  const [preview, setPreview] = useState<ObjectValue>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [allow, setAllow] = useState(false)
  const [completed, setCompleted] = useState<Metadata>()
  const { columns: leftColumns, error: leftError, retry: retryLeft } = useColumns(left, revision), { columns: rightColumns, error: rightError, retry: retryRight } = useColumns(right, revision)
  const generation = useRef(0)
  useEffect(() => { generation.current += 1; setPreview(undefined); setAllow(false); setCompleted(undefined) }, [left, right, leftKey, rightKey, how, revision])
  useEffect(() => {
    if (left && !datasets.some(dataset => dataset.id === left)) { setLeft(''); setLeftKey(''); setPreview(undefined) }
    if (right && !datasets.some(dataset => dataset.id === right)) { setRight(''); setRightKey(''); setPreview(undefined) }
  }, [datasets, left, right])
  function datasetField(label: string, value: string, set: (id: string) => void) {
    return <label>{label}<select aria-label={label} disabled={busy} value={value} onChange={event => set(event.target.value)} required><option value="">Choose dataset</option>{datasets.map(item => <option key={item.id} value={item.id}>{item.filename}</option>)}</select></label>
  }
  async function run(confirmed: boolean) {
    if (busy || !datasets.some(dataset => dataset.id === left) || !datasets.some(dataset => dataset.id === right)) return
    const epoch = generation.current
    setBusy(true); setError('')
    try {
      const response = await client.post<ObjectValue>(confirmed ? '/business/join' : '/business/join/preview', {
        left_dataset_id: left, right_dataset_id: right, left_key: leftKey, right_key: rightKey, how,
        confirmed, allow_many_to_many: allow,
        left_version: preview?.left_version ?? (preview?.sources as ObjectValue[] | undefined)?.[0]?.version,
        right_version: preview?.right_version ?? (preview?.sources as ObjectValue[] | undefined)?.[1]?.version,
      })
      if (epoch === generation.current) {
        if (confirmed) { const dataset = response.data.dataset as Metadata | undefined; if (dataset) { setCompleted(dataset); setPreview(undefined); setAllow(false); onDataset(dataset) } }
        else { setPreview(response.data); setCompleted(undefined) }
      }
    } catch (failure) { setError(errorText(failure)) }
    finally { setBusy(false) }
  }
  return <section className="tool-workspace" aria-label="Join datasets"><h3><GitMerge size={17} /> Join datasets</h3>
    <p className="muted">Review key uniqueness, unmatched records, row multiplication, and totals before creating a joined working dataset. Empty keys remain unmatched.</p>
    {(error || leftError || rightError) && <p className="notice error" role="alert">{error || leftError || rightError}{(leftError || rightError) && <button onClick={() => { retryLeft(); retryRight() }}>Retry join columns</button>}</p>}
    {completed && <p className="notice success" role="status">Created {completed.filename}. This confirmation has been consumed. Preview again to create another joined dataset.</p>}
    <form onSubmit={event => { event.preventDefault(); void run(false) }} className="tool-form">
      {datasetField('Left dataset', left, id => { setLeft(id); setLeftKey('') })}
      <label>Left key<select aria-label="Left key" required disabled={busy} value={leftKey} onChange={event => setLeftKey(event.target.value)}><option value="">Choose key</option>{leftColumns.map(column => <option key={column} value={column}>{column}</option>)}</select></label>
      {datasetField('Right dataset', right, id => { setRight(id); setRightKey('') })}
      <label>Right key<select aria-label="Right key" required disabled={busy} value={rightKey} onChange={event => setRightKey(event.target.value)}><option value="">Choose key</option>{rightColumns.map(column => <option key={column} value={column}>{column}</option>)}</select></label>
      <label>Join type<select aria-label="Join type" disabled={busy} value={how} onChange={event => setHow(event.target.value)}><option value="left">Keep all left records</option><option value="inner">Matching records only</option></select></label>
      <button disabled={busy || datasets.length < 2}>Preview join</button>
    </form>
    {preview && <div className="analysis-result"><ResultView value={preview} /><label className="check-label"><input type="checkbox" checked={allow} onChange={event => setAllow(event.target.checked)} />I reviewed any many-to-many row multiplication</label><button disabled={busy} className="primary" onClick={() => void run(true)}>Confirm and create joined dataset</button></div>}
  </section>
}

export function BusinessWorkspace({ id, datasets, revision = 0, draftKey = `local:report:${id}` }: { id: string; datasets: Metadata[]; revision?: number; draftKey?: string }) {
  const { columns, error: columnError, retry: retryColumns } = useColumns(id, revision)
  const initialConfig: MetricConfig = {
    dataset_id: id, date_column: '', value_column: '', entity_column: '', segment_column: '',
    status_column: '', allowed_statuses: [], currency: 'USD', currency_column: '', timezone: 'UTC',
    aggregation: 'sum', period_start: '', period_end: '', comparison_mode: 'previous_period',
  }
  const defaults: ReportDraft = { separateCohorts: false, cohortDefinition: {}, config: initialConfig, name: 'Monthly business report', question: '', findings: '', recommendations: '', limitations: '', mappings: {}, includeMetrics: true, includeCohorts: false, qualityRules: [], overridePeriod: false, gateOnQuality: false, editing: { id: '', revision: 0 } }
  const [draft, setDraft, draftState] = useDraft<ReportDraft>(draftKey, defaults, value => {
    const restored = mergeDraft(defaults, value)
    return { ...restored, config: { ...restored.config, dataset_id: id, allowed_statuses: restored.config.allowed_statuses.filter(value => typeof value === 'string') }, qualityRules: restored.qualityRules.filter(rule => rule && typeof rule === 'object' && typeof rule.column === 'string' && typeof rule.kind === 'string') }
  })
  const { separateCohorts, cohortDefinition, config, name, question, findings, recommendations, limitations, mappings, includeMetrics, includeCohorts, qualityRules, overridePeriod, gateOnQuality, editing } = draft
  const draftField = <K extends keyof ReportDraft>(key: K) => (next: SetStateAction<ReportDraft[K]>) => setDraft(current => ({ ...current, [key]: typeof next === 'function' ? (next as (value: ReportDraft[K]) => ReportDraft[K])(current[key]) : next }))
  const setConfig = draftField('config'), setName = draftField('name'), setQuestion = draftField('question'), setFindings = draftField('findings'), setRecommendations = draftField('recommendations'), setLimitations = draftField('limitations'), setMappings = draftField('mappings'), setIncludeMetrics = draftField('includeMetrics'), setIncludeCohorts = draftField('includeCohorts'), setQualityRules = draftField('qualityRules'), setOverridePeriod = draftField('overridePeriod')
  const [result, setResult] = useState<unknown>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [ruleKind, setRuleKind] = useState('required')
  const [ruleColumn, setRuleColumn] = useState('')
  const [ruleValue, setRuleValue] = useState('')
  const [ruleMaximum, setRuleMaximum] = useState('')
  const [referenceId, setReferenceId] = useState('')
  const [referenceColumn, setReferenceColumn] = useState('')
  const { columns: referenceColumns, error: referenceError, retry: retryReference } = useColumns(referenceId, revision)
  const [notice, setNotice] = useState('')
  const [sharedMetrics, setSharedMetrics] = useState<{id: string; name: string; config: ObjectValue}[]>([])
  const [sharedMetricId, setSharedMetricId] = useState('')
  useEffect(() => { const controller = new AbortController(); client.get('/delivery/metrics', {params: {dataset_id:id}, signal:controller.signal}).then(response=>setSharedMetrics(response.data)).catch(()=>{}); return ()=>controller.abort() }, [id, revision])
  const [workflows, setWorkflows] = useState<{ id: string; name: string; config: ObjectValue }[]>([])
  const [runs, setRuns] = useState<ObjectValue[]>()
  const [renames, setRenames] = useState<Record<string, string>>({})
  const [deleteWorkflow, setDeleteWorkflow] = useState<{ id: string; name: string }>()
  const [versions, setVersions] = useState<unknown>()
  const [compareLeft, setCompareLeft] = useState('')
  const [compareRight, setCompareRight] = useState('')
  const [comparison, setComparison] = useState<unknown>()
  const calculationEpoch = useRef(0)
  useEffect(() => {
    calculationEpoch.current += 1
    setResult(undefined)
  }, [config, revision, ruleKind, ruleColumn, ruleValue, ruleMaximum, referenceId, referenceColumn, mappings, overridePeriod, qualityRules])
  useEffect(() => () => { calculationEpoch.current += 1 }, [])
  async function refresh() {
    try { setWorkflows((await client.get('/business/workflows')).data) }
    catch (failure) { setError(errorText(failure)) }
  }
  useEffect(() => { void refresh() }, [])
  function field(label: string, key: keyof MetricConfig, required = false) {
    return <label>{label}<select aria-label={label} value={String(config[key])} required={required} onChange={event => setConfig(current => ({ ...current, [key]: event.target.value }))}><option value="">Choose column</option>{columns.map(column => <option key={column} value={column}>{column}</option>)}</select></label>
  }
  function payload() {
    return Object.fromEntries(Object.entries(config).filter(([, value]) => value !== ''))
  }
  async function execute(path: string, body: unknown) {
    if (busy) return
    const epoch = calculationEpoch.current
    setBusy(true); setError(''); setNotice('')
    if (path !== '/jobs') setResult(undefined)
    try {
      const response = await client.post(path, body)
      if (path === '/jobs') setNotice('Report job queued. Open Jobs & activity to follow its progress.')
      else if (epoch === calculationEpoch.current) { setResult(response.data); if (path.includes('/workflows/')) setRuns(undefined) }
      else setNotice('The source or inputs changed during calculation. Calculate again to use the current values.')
    }
    catch (failure) { setError(errorText(failure)) }
    finally { setBusy(false) }
  }
  async function save() {
    if (busy) return
    setError(''); setBusy(true)
    try {
      const { dataset_id: _dataset, ...definition } = payload()
      if (!includeMetrics && !includeCohorts && !qualityRules.length) throw new Error('Include metrics, cohorts, or at least one quality rule in the report.')
      if (!name.trim()) throw new Error('Give the report a name.')
      if (gateOnQuality && !qualityRules.length) throw new Error('Add at least one quality rule before enabling a quality gate.')
      const body = {
        dataset_id: id, name: name.trim(), config: { ...(includeMetrics ? { metrics: definition } : {}), ...(includeCohorts ? { cohorts: separateCohorts ? cohortDefinition : definition } : {}), ...(qualityRules.length ? { quality: { rules: qualityRules } } : {}), gate_on_quality: gateOnQuality }, question,
        findings: findings.split('\n').filter(line => line.trim()),
        recommendations: recommendations.split('\n').filter(line => line.trim()), limitations,
      }
      if (editing.id) {
        const response = await client.patch(`/business/workflows/${editing.id}`, { ...body, expected_revision: editing.revision })
        setDraft(current => ({ ...current, editing: { id: editing.id, revision: response.data.definition_revision } }))
      } else {
        const response = await client.post('/business/workflows', body)
        setDraft(current => ({ ...current, editing: { id: response.data.id, revision: response.data.definition_revision ?? 1 } }))
      }
      await refresh(); setNotice(editing.id ? 'New report definition revision saved. Earlier revisions and runs are preserved.' : 'Report workflow saved with the selected analyses and quality rules.')
    } catch (failure) { setError(errorText(failure)) }
    finally { setBusy(false) }
  }
  function submit(event: FormEvent) { event.preventDefault(); void execute('/business/metrics', payload()) }
  function currentRule(): ObjectValue | undefined {
    if (ruleKind === 'range' && !ruleValue.trim() && !ruleMaximum.trim()) { setError('Enter at least one range bound. Blank bounds are not zero.'); return }
    if (ruleKind === 'range' && ruleValue.trim() && ruleMaximum.trim() && Number(ruleValue) > Number(ruleMaximum)) { setError('Minimum must be less than or equal to maximum.'); return }
    return { kind: ruleKind, column: ruleColumn, ...(ruleKind === 'allowed' ? { allowed_values: ruleValue.split(',').map(value => value.trim()).filter(Boolean) } : {}), ...(ruleKind === 'range' ? { ...(ruleValue.trim() ? { min: Number(ruleValue) } : {}), ...(ruleMaximum.trim() ? { max: Number(ruleMaximum) } : {}) } : {}), ...(ruleKind === 'foreign_key' ? { reference_dataset_id: referenceId, reference_column: referenceColumn } : {}) }
  }
  function checkRule(event: FormEvent) {
    event.preventDefault(); const rule = currentRule()
    if (rule) void execute('/business/quality', { dataset_id: id, rules: [rule] })
  }
  function mappedColumns(workflow: { config: ObjectValue }): string[] {
    const values: string[] = []
    for (const key of ['metrics', 'cohorts']) for (const [field, value] of Object.entries((workflow.config[key] ?? {}) as ObjectValue)) if (field.endsWith('_column') && typeof value === 'string' && value) values.push(value)
    const quality = workflow.config.quality as { rules?: { column: string }[] } | undefined
    for (const rule of quality?.rules ?? []) values.push(rule.column)
    return [...new Set(values)]
  }
  function runSaved(workflow: { id: string; config: ObjectValue }, background: boolean) {
    if (overridePeriod && (!config.period_start || !config.period_end)) { setError('Enter both period bounds before overriding a saved report.'); return }
    if (overridePeriod && !workflow.config.metrics && !workflow.config.cohorts) { setError('A quality-only report has no reporting period to override.'); return }
    const body = { dataset_id: id, column_mapping: mappings[workflow.id] ?? {}, ...(overridePeriod ? { period_start: config.period_start, period_end: config.period_end } : {}) }
    void execute(background ? '/jobs' : `/business/workflows/${workflow.id}/run`, background ? { ...body, kind: 'workflow', workflow_id: workflow.id } : body)
  }
  async function editWorkflow(workflowId: string) {
    setBusy(true); setError(''); setVersions(undefined)
    try {
      const response = await client.get(`/business/workflows/${workflowId}`)
      const workflow = response.data
      setDraft(current => ({ ...current, separateCohorts: Boolean(workflow.config.metrics && workflow.config.cohorts), cohortDefinition: workflow.config.cohorts ?? {}, config: { ...initialConfig, ...(workflow.config.metrics ?? workflow.config.cohorts ?? {}), dataset_id: id }, name: workflow.name, question: workflow.question ?? '', findings: (workflow.findings ?? []).join('\n'), recommendations: (workflow.recommendations ?? []).join('\n'), limitations: workflow.limitations ?? '', includeMetrics: Boolean(workflow.config.metrics), includeCohorts: Boolean(workflow.config.cohorts), qualityRules: workflow.config.quality?.rules ?? [], gateOnQuality: Boolean(workflow.config.gate_on_quality), editing: { id: workflow.id, revision: workflow.definition_revision ?? 1 } }))
      setResult(undefined); setNotice('Report loaded for editing. Saving creates a new definition revision on the active dataset.')
    } catch (failure) { setError(errorText(failure)) } finally { setBusy(false) }
  }
  return <section className="tool-workspace" aria-label="Business reporting">
    <h3>Business metrics and repeatable reporting</h3><p className="muted">Define the reporting period and business meaning of your fields. Compare against the preceding equal-length period and inspect included and excluded records.</p>
    <p className="draft-note">{draftState.recovered ? 'Recovered report draft. ' : ''}Drafts are saved on this device for your account and dataset, and cleared on sign out. {editing.id ? `Editing definition revision ${editing.revision}.` : 'Creating a new report.'} <button className="text-button" disabled={busy} onClick={() => { setDraft(defaults); setResult(undefined); setVersions(undefined); setNotice('Started a new report draft.') }}>New report draft</button></p>
    {draftState.error && <p className="notice error" role="alert">{draftState.error}</p>}
    {(error || columnError || referenceError) && <p className="notice error" role="alert">{error || columnError || referenceError}{(columnError || referenceError) && <button onClick={() => { retryColumns(); retryReference() }}>Retry report columns</button>}</p>}{notice && <p className="notice success" role="status">{notice}</p>}
    <fieldset className="workspace-controls" disabled={busy}>
    {includeCohorts && Object.keys(cohortDefinition).length > 0 && <div className="notice"><label className="check-label"><input type="checkbox" checked={separateCohorts} onChange={event => setDraft(current => ({ ...current, separateCohorts: event.target.checked }))} />Preserve saved cohort settings separately</label><p>The shared form below edits the metric settings. Keep this checked to retain the saved cohort definition, or uncheck to apply the shared settings to both analyses.</p><details><summary>Saved cohort settings</summary><ResultView value={cohortDefinition} /></details></div>}
    <div className="tool-form"><label>Shared metric definition<select aria-label="Shared metric definition" value={sharedMetricId} onChange={event=>setSharedMetricId(event.target.value)}><option value="">Choose saved KPI</option>{sharedMetrics.map(metric=><option key={metric.id} value={metric.id}>{metric.name}</option>)}</select></label><button type="button" disabled={busy || !sharedMetricId} onClick={async()=>{setBusy(true);setError('');try{const response=await client.get(`/delivery/metrics/${sharedMetricId}`);setConfig({...initialConfig,...response.data.config,dataset_id:id});setNotice('Shared metric settings loaded. Saving a report freezes a copy of this definition.')}catch(failure){setError(errorText(failure))}finally{setBusy(false)}}}>Use shared metric settings</button></div>
    <form onSubmit={submit}>
      <div className="tool-form">
        {field('Date', 'date_column', true)}{field('Value', 'value_column', config.aggregation !== 'count')}{field('Customer / entity', 'entity_column')}{field('Segment', 'segment_column')}{field('Status', 'status_column')}
        <label>Included statuses<input value={config.allowed_statuses.join(',')} placeholder="Completed,Paid" onChange={event => setConfig(current => ({ ...current, allowed_statuses: event.target.value ? event.target.value.split(',').map(value => value.trim()) : [] }))} /></label>
        <label>Aggregation<select aria-label="Aggregation" value={config.aggregation} onChange={event => setConfig(current => ({ ...current, aggregation: event.target.value as MetricConfig['aggregation'] }))}><option value="sum">Sum</option><option value="count">Record count</option><option value="mean">Mean</option></select></label>
        <label>Period start<input type="date" value={config.period_start} onChange={event => setConfig(current => ({ ...current, period_start: event.target.value }))} required /></label>
        <label>Period end (exclusive)<input type="date" value={config.period_end} onChange={event => setConfig(current => ({ ...current, period_end: event.target.value }))} required /></label>
        <label>Comparison mode<select aria-label="Comparison mode" value={config.comparison_mode} onChange={event => setConfig(current => ({ ...current, comparison_mode: event.target.value as MetricConfig['comparison_mode'] }))}><option value="previous_period">Previous equal-length period</option><option value="previous_month">Previous calendar month</option><option value="previous_quarter">Previous calendar quarter</option><option value="previous_year">Previous calendar year</option><option value="year_over_year">Same period last year</option></select></label>
        <label>Currency<input value={config.currency} maxLength={3} onChange={event => setConfig(current => ({ ...current, currency: event.target.value.toUpperCase() }))} required /></label>
        {field('Currency column', 'currency_column')}
        <label>Timezone<input value={config.timezone} placeholder="Asia/Kolkata" onChange={event => setConfig(current => ({ ...current, timezone: event.target.value }))} required /></label>
      </div>
      <div className="tool-form"><button className="primary" disabled={busy}><Play size={15} />Calculate comparison</button>
        <button type="button" disabled={busy || !config.entity_column || !config.date_column} onClick={() => void execute('/business/cohorts', payload())}>Calculate cohort retention</button>
        <label>Report name<input value={name} onChange={event => setName(event.target.value)} maxLength={100} required /></label>
        <button type="button" disabled={busy || ((includeMetrics || includeCohorts) && (!config.date_column || !config.period_start || !config.period_end))} onClick={() => void save()}><Save size={15} />{editing.id ? 'Save new report revision' : 'Save reusable report'}</button>
      </div>
    </form>
    <fieldset className="report-options"><legend>Include in the saved report</legend><label className="check-label"><input type="checkbox" checked={includeMetrics} onChange={event => setIncludeMetrics(event.target.checked)} />Business metrics</label><label className="check-label"><input type="checkbox" checked={includeCohorts} onChange={event => setIncludeCohorts(event.target.checked)} />Cohort retention</label><label className="check-label"><input type="checkbox" checked={gateOnQuality} onChange={event => setDraft(current => ({ ...current, gateOnQuality: event.target.checked }))} />Block PDF publication if quality checks fail</label><span className="field-hint">{qualityRules.length} quality rule{qualityRules.length === 1 ? '' : 's'} added below</span></fieldset>
    <details><summary>Business question and interpretation</summary><p className="muted">Add your own interpretation after reviewing the calculations. Saved workflow runs retain these notes alongside their source versions.</p>
      <div className="tool-form"><label>Business question<textarea value={question} onChange={event => setQuestion(event.target.value)} maxLength={1000} rows={3} /></label>
        <label>Findings, one per line<textarea value={findings} onChange={event => setFindings(event.target.value)} rows={3} /></label>
        <label>Recommendations, one per line<textarea value={recommendations} onChange={event => setRecommendations(event.target.value)} rows={3} /></label>
        <label>Limitations<textarea value={limitations} onChange={event => setLimitations(event.target.value)} maxLength={3000} rows={3} /></label>
      </div>
    </details>
    <details><summary>Data-quality rules</summary>
      <form className="tool-form" onSubmit={checkRule}>
        <label>Rule<select aria-label="Rule" value={ruleKind} onChange={event => setRuleKind(event.target.value)}><option value="required">Required values</option><option value="unique">Unique values</option><option value="date">Valid dates</option><option value="range">Numeric range</option><option value="allowed">Allowed values</option><option value="foreign_key">Reference relationship</option></select></label>
        <label>Column<select aria-label="Column" required value={ruleColumn} onChange={event => setRuleColumn(event.target.value)}><option value="">Choose column</option>{columns.map(column => <option key={column} value={column}>{column}</option>)}</select></label>
        {(ruleKind === 'range' || ruleKind === 'allowed') && <label>{ruleKind === 'range' ? 'Minimum (optional)' : 'Allowed values, comma separated'}<input required={ruleKind === 'allowed'} type={ruleKind === 'range' ? 'number' : 'text'} step="any" value={ruleValue} onChange={event => setRuleValue(event.target.value)} /></label>}
        {ruleKind === 'range' && <label>Maximum (optional)<input type="number" step="any" value={ruleMaximum} onChange={event => setRuleMaximum(event.target.value)} /></label>}
        {ruleKind === 'foreign_key' && <><label>Reference dataset<select aria-label="Reference dataset" value={referenceId} required onChange={event => { setReferenceId(event.target.value); setReferenceColumn('') }}><option value="">Choose dataset</option>{datasets.map(item => <option key={item.id} value={item.id}>{item.filename}</option>)}</select></label><label>Reference column<select aria-label="Reference column" value={referenceColumn} required onChange={event => setReferenceColumn(event.target.value)}><option value="">Choose column</option>{referenceColumns.map(column => <option key={column} value={column}>{column}</option>)}</select></label></>}
        <button disabled={busy}>Check records</button>
        <button type="button" disabled={busy || qualityRules.length >= 50} onClick={event => {
          if (!event.currentTarget.form?.reportValidity()) return
          const rule = currentRule(); if (!rule) return
          if (qualityRules.some(entry => JSON.stringify(entry) === JSON.stringify(rule))) { setNotice('This rule is already included.'); return }
          setQualityRules(current => [...current, rule]); setNotice('Quality rule added to the report.'); setError('')
        }}>Add rule to report</button>
      </form>
      {!!qualityRules.length && <><div className="workflow-list">{qualityRules.map((rule, index) => <div key={index}><span>{title(String(rule.kind))} · {String(rule.column)}</span><button onClick={() => setQualityRules(current => current.filter((_, item) => item !== index))}>Remove rule {index + 1}</button></div>)}</div><button disabled={busy} onClick={() => void execute('/business/quality', { dataset_id: id, rules: qualityRules })}>Check all report rules</button></>}
    </details>
    {!!workflows.length && <details><summary>Saved workflows</summary><p className="muted">Rerun on the active dataset using saved definitions and saved periods. Map renamed columns before running. Opt in below to use the period from the form. Review saved findings when the source data changes.</p><label className="check-label"><input type="checkbox" checked={overridePeriod} onChange={event => setOverridePeriod(event.target.checked)} />Override saved reporting period</label><div className="workflow-list">{workflows.map(workflow => <div key={workflow.id}><span>{workflow.name}</span><details><summary>Map saved columns</summary><div className="tool-form">{mappedColumns(workflow).map(column => <label key={column}>{column}<select value={mappings[workflow.id]?.[column] ?? column} onChange={event => setMappings(current => ({ ...current, [workflow.id]: { ...current[workflow.id], [column]: event.target.value } }))}><option value={column}>{column}</option>{columns.filter(item => item !== column).map(item => <option key={item} value={item}>{item}</option>)}</select></label>)}</div></details>
      <button disabled={busy} onClick={() => runSaved(workflow, false)}>Run on active dataset</button>
      <button disabled={busy} onClick={() => runSaved(workflow, true)}>Run in background</button>
      <button disabled={busy} onClick={() => void editWorkflow(workflow.id)}>Load report for editing</button>
      <button disabled={busy} onClick={async () => { setBusy(true); setError(''); try { setVersions((await client.get(`/business/workflows/${workflow.id}/versions`)).data) } catch (failure) { setError(errorText(failure)) } finally { setBusy(false) } }}>View definition versions</button>
      <details><summary>Manage report</summary><div className="tool-form"><label>New report name<input aria-label={`Rename ${workflow.name}`} maxLength={150} value={renames[workflow.id] ?? workflow.name} onChange={event => setRenames(current => ({ ...current, [workflow.id]: event.target.value }))} /></label><button disabled={busy || !(renames[workflow.id] ?? workflow.name).trim()} onClick={async () => {
        setBusy(true); setError('')
        try { await client.patch(`/business/workflows/${workflow.id}`, { name: (renames[workflow.id] ?? workflow.name).trim() }); await refresh(); setNotice('Report renamed.') }
        catch (failure) { setError(errorText(failure)) } finally { setBusy(false) }
      }}>Rename report</button><button className="danger-text" disabled={busy} onClick={() => setDeleteWorkflow(workflow)}>Delete saved report</button></div></details>
    </div>)}</div></details>}
    {versions !== undefined && <section className="analysis-result" aria-label="Report definition versions"><h3>Report definition versions</h3><ResultView value={versions} /></section>}
    <div className="inline-actions"><button disabled={busy} onClick={async () => {
      setBusy(true); setError('')
      try { setRuns((await client.get<ObjectValue[]>('/business/runs', { params: { dataset_id: id } })).data) }
      catch (failure) { setError(errorText(failure)) } finally { setBusy(false) }
    }}>View report run history</button></div>
    {runs !== undefined && <section className="report-runs" aria-label="Report run history"><h3>Report run history</h3>{runs.length > 1 && <><div className="tool-form"><label>Baseline run<select aria-label="Baseline run" value={compareLeft} onChange={event => setCompareLeft(event.target.value)}><option value="">Choose baseline</option>{runs.map(run => <option key={String(run.id)} value={String(run.id)}>{String(run.workflow_name)} · {new Date(String(run.created_at)).toLocaleString()} · {String(run.id).slice(0, 6)}</option>)}</select></label><label>Comparison run<select aria-label="Comparison run" value={compareRight} onChange={event => setCompareRight(event.target.value)}><option value="">Choose comparison</option>{runs.map(run => <option key={String(run.id)} value={String(run.id)}>{String(run.workflow_name)} · {new Date(String(run.created_at)).toLocaleString()} · {String(run.id).slice(0, 6)}</option>)}</select></label><button disabled={busy || !compareLeft || !compareRight || compareLeft === compareRight} onClick={async () => { setBusy(true); setError(''); try { setComparison((await client.get('/business/runs/compare', { params: { left_id: compareLeft, right_id: compareRight } })).data) } catch (failure) { setError(errorText(failure)) } finally { setBusy(false) } }}>Compare selected runs</button></div>{comparison !== undefined && <div className="analysis-result" aria-label="Run comparison"><h3>Run comparison</h3><p className="field-hint">Changes are comparison minus baseline. Configuration, source, quality and narrative changes are listed separately.</p><ResultView value={comparison} /></div>}</>}{runs.length ? runs.map(run => {
      const gate = run.quality_gate as { enabled?: boolean; blocked?: boolean } | undefined
      return <article key={String(run.id)}><h3>{String(run.workflow_name)}</h3><p className="muted">{new Date(String(run.created_at)).toLocaleString()} · definition revision {String(run.definition_revision ?? 1)} · saved source and calculation snapshot</p>{gate?.enabled && <p className={`notice ${gate.blocked ? 'error' : 'success'}`}>{gate.blocked ? 'Quality gate blocked: inspect failed records, fix the data, and rerun before publishing PDF.' : 'Quality gate passed.'}</p>}<div className="inline-actions"><button disabled={busy || Boolean(gate?.blocked)} onClick={async () => { setBusy(true); setError(''); try { await downloadFile(`/business/runs/${run.id}/pdf`, 'business-report.pdf') } catch (failure) { setError(errorText(failure)) } finally { setBusy(false) } }}>Download business PDF</button>{Boolean((run.config as ObjectValue | undefined)?.quality) && <button disabled={busy} onClick={async () => { setBusy(true); setError(''); try { await downloadFile(`/business/runs/${run.id}/exceptions`, 'quality-exceptions.csv') } catch (failure) { setError(errorText(failure)) } finally { setBusy(false) } }}>Download affected records</button>}</div><details><summary>Inspect saved run</summary><ResultView value={run} /></details></article>
    }) : <p className="muted">No saved runs for this dataset yet. Run a saved workflow to create a versioned record.</p>}</section>}
    {result !== undefined && <section className="analysis-result"><div className="section-head"><h3>Analysis results</h3><button onClick={() => {
      const url = URL.createObjectURL(new Blob([JSON.stringify(result, null, 2)], { type: 'application/json' }))
      const link = document.createElement('a'); link.href = url; link.download = 'analysis-record.json'; link.click()
      window.setTimeout(() => URL.revokeObjectURL(url), 3000)
    }}>Download analysis record</button></div><MetricSummary value={result} /><ResultView value={result} /></section>}
    </fieldset>
    {deleteWorkflow && <Dialog title="Delete saved report?" onClose={() => { if (!busy) setDeleteWorkflow(undefined) }}><p>Delete <strong>{deleteWorkflow.name}</strong> from saved workflows? Existing run snapshots and source datasets are preserved.</p><div className="dialog-actions"><button disabled={busy} onClick={() => setDeleteWorkflow(undefined)}>Cancel</button><button className="danger" disabled={busy} onClick={async () => {
      setBusy(true); setError('')
      try { await client.delete(`/business/workflows/${deleteWorkflow.id}`); await refresh(); setDeleteWorkflow(undefined); setNotice('Saved report deleted. Existing run snapshots are preserved.') }
      catch (failure) { setError(errorText(failure)) } finally { setBusy(false) }
    }}>Confirm delete report</button></div></Dialog>}
  </section>
}

export function MetricSummary({ value }: { value: unknown }) {
  if (!value || typeof value !== 'object' || !('current' in value) || !('previous' in value)) return null
  const metric = value as { current: { value: number | null; rows: number }; previous: { value: number | null; rows: number }; percent_change: number | null; currency: string; aggregation: string; period?: { comparison_label?: string; comparison_mode?: string } }
  const display = (amount: number | null) => {
    if (amount === null) return 'Unavailable'
    if (amount !== 0 && (Math.abs(amount) < 0.01 || Math.abs(amount) >= 1e12)) return `${formatNumber(amount)}${metric.aggregation === 'count' ? '' : ' ' + metric.currency}`
    try { return new Intl.NumberFormat(undefined, metric.aggregation === 'count' ? { maximumFractionDigits: 0 } : { style: 'currency', currency: metric.currency, maximumFractionDigits: 4 }).format(amount) }
    catch { return `${amount.toLocaleString(undefined, { maximumFractionDigits: 4 })} ${metric.currency}` }
  }
  return <div className="metric-result-strip" aria-label="Metric comparison"><div><small>Selected period</small><strong>{display(metric.current.value)}</strong><p>{metric.current.rows.toLocaleString()} eligible records</p></div><div><small>{metric.period?.comparison_label ?? 'Previous equal-length period'}</small><strong>{display(metric.previous.value)}</strong><p>{metric.previous.rows.toLocaleString()} eligible records</p></div><div><small>Change from comparison period</small><strong>{metric.percent_change === null ? 'No percentage baseline' : `${metric.percent_change.toLocaleString(undefined, { maximumFractionDigits: 2 })}%`}</strong><p>{!metric.period?.comparison_mode || metric.period.comparison_mode === 'previous_period' ? 'Equal duration; may differ from the previous calendar month.' : 'Calendar comparison uses the source timezone and recorded period bounds.'}</p></div></div>
}
