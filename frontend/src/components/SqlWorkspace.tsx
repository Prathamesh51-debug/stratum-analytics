import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { Database, Play, Save } from 'lucide-react'
import { client, errorText } from '../services/api'
import type { Metadata, Row } from '../types'
import type { SetStateAction } from 'react'
import { mergeDraft, useDraft } from '../services/drafts'
import { DataTable } from './ArtifactManager'

type SqlResult = {
  columns: string[]; rows: Row[]; row_count: number; truncated: boolean; elapsed_ms: number
  sources: { id: string; version: string; table: string }[]; dataset?: Metadata
}
type SavedQuery = { id: string; name: string; query: string; source: 'uploads' | 'postgres'; dataset_ids: string[] }
type SqlDraft = { source: 'uploads' | 'postgres'; selected: string[]; query: string; name: string; materialize: boolean; loadedId: string; edited: boolean }

export function SqlWorkspace({ datasets, activeId, onDataset, allowPostgres = false, allowServerPostgres=false, revision = 0, draftKey = 'local:sql' }: { datasets: Metadata[]; activeId?: string; onDataset: (dataset: Metadata) => void; allowPostgres?: boolean;allowServerPostgres?:boolean; revision?: number; draftKey?: string }) {
  const [dsn,setDsn]=useState('')
  const [useServer,setUseServer]=useState(false)
  const postgresCredentials=dsn?{dsn}:{}
  const defaults: SqlDraft = { source: 'uploads', selected: activeId ? [activeId] : [], query: 'SELECT * FROM dataset_1 LIMIT 100', name: 'Saved analysis', materialize: false, loadedId: '', edited: false }
  const [draft, setDraft, draftState] = useDraft<SqlDraft>(draftKey, defaults, value => {
    const recovered = mergeDraft(defaults, value)
    return { ...recovered, edited: recovered.edited || (typeof value === 'object' && value !== null && !('edited' in value) && (recovered.query !== defaults.query || recovered.name !== defaults.name || recovered.materialize || !!recovered.loadedId || recovered.source === 'postgres')), source: allowPostgres && recovered.source === 'postgres' ? 'postgres' : 'uploads', selected: recovered.selected.filter(id => typeof id === 'string').slice(0, 10) }
  })
  const { source, selected, query, name, materialize, loadedId } = draft
  const field = <K extends keyof SqlDraft>(key: K) => (next: SetStateAction<SqlDraft[K]>) => setDraft(current => ({ ...current, [key]: typeof next === 'function' ? (next as (value: SqlDraft[K]) => SqlDraft[K])(current[key]) : next }))
  const setSource = field('source'), setSelected = field('selected'), setQuery = field('query'), setName = field('name'), setMaterialize = field('materialize'), setLoadedId = field('loadedId')
  const [result, setResult] = useState<SqlResult>()
  const [saved, setSaved] = useState<SavedQuery[]>([])
  const [schema, setSchema] = useState<Record<string, unknown>>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const [sourceRepairs, setSourceRepairs] = useState<Record<number, string>>({})
  const draftDirty = useRef(draft.edited)
  function markDirty() { draftDirty.current = true; setDraft(current => ({ ...current, edited: true })) }
  const requestEpoch = useRef(0)
  const missing = source === 'uploads' ? selected.filter(id => !datasets.some(dataset => dataset.id === id)) : []
  useEffect(() => {
    if (activeId && !draftDirty.current) setSelected([activeId])
  }, [activeId])
  useEffect(() => { requestEpoch.current += 1; setResult(undefined);setSchema(undefined) }, [source, selected, query, revision,dsn,useServer])
  useEffect(() => () => { requestEpoch.current += 1 }, [])
  useEffect(() => { setSchema(undefined) }, [source, selected, revision])
  async function refreshSaved() {
    try { setSaved((await client.get<SavedQuery[]>('/sql/saved')).data) }
    catch (failure) { setError(errorText(failure)) }
  }
  useEffect(() => { void refreshSaved() }, [])
  async function inspect() {
    if (missing.length || busy) return
    markDirty()
    const epoch = requestEpoch.current
    setError(''); setBusy(true)
    try {
      if(source==='postgres'&&!dsn&&!useServer)throw new Error('Enter your database connection string first.')
      const response = await client.post('/sql/schema', { source, dataset_ids:selected, ...(source==='postgres'?postgresCredentials:{}) })
      if (epoch === requestEpoch.current) setSchema(response.data)
    } catch (failure) { setError(errorText(failure)) }
    finally { setBusy(false) }
  }
  async function run(event: FormEvent) {
    event.preventDefault(); if (busy || missing.length) return; setBusy(true); setError(''); setNotice(''); setResult(undefined)
    markDirty()
    const epoch = requestEpoch.current
    try {
      if(source==='postgres'&&!dsn&&!useServer)throw new Error('Enter your database connection string first.')
      const response = await client.post<SqlResult>('/sql/query', { query, source, dataset_ids: selected, materialize, name, ...(source==='postgres'?postgresCredentials:{}) })
      if (epoch === requestEpoch.current) {
        setResult(response.data)
        if (response.data.dataset) onDataset(response.data.dataset)
      } else setNotice('The source changed during the request. Run the query again against the current data.')
    } catch (failure) { setError(errorText(failure)) }
    finally { setBusy(false) }
  }
  async function save() {
    if (busy || missing.length || !query.trim() || !name.trim()) return
    setError(''); setBusy(true); setNotice('')
    try {
      await client.post('/sql/saved', { name, query, source, dataset_ids: selected })
      setNotice('Query saved.'); await refreshSaved()
    } catch (failure) { setError(errorText(failure)) }
    finally { setBusy(false) }
  }
  const tables = schema?.tables
  return <section className="tool-workspace" aria-label="SQL workspace">
    <div className="section-head"><h3><Database size={17} /> SQL workspace</h3><div className="inline-actions"><select aria-label="Load saved query" value={loadedId} disabled={busy} onChange={event => {
      setLoadedId(event.target.value)
      const entry = saved.find(item => item.id === event.target.value)
      if (entry) {
        markDirty()
        setSourceRepairs({})
        setQuery(entry.query); setSource(entry.source); setSelected(entry.dataset_ids); setName(entry.name); setError('')
        setNotice(entry.source === 'uploads' && entry.dataset_ids.some(id => !datasets.some(dataset => dataset.id === id)) ? 'Some saved source datasets were deleted. Replace each missing alias below before running; surviving aliases keep their original positions.' : 'Saved query loaded.')
      }
    }}><option value="">Load a saved query</option>{saved.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select>{loadedId && <button disabled={busy} onClick={async () => {
      setBusy(true); setError('')
      try { await client.delete(`/sql/saved/${loadedId}`); setLoadedId(''); await refreshSaved(); setNotice('Saved query deleted. Source datasets are preserved.') }
      catch (failure) { setError(errorText(failure)) } finally { setBusy(false) }
    }}>Delete saved query</button>}</div></div>
    <p className="muted">Query uploaded tables or connect your own PostgreSQL database with a read-only account. Results are limited to 1,000 rows.</p>
    <p className="draft-note">{draftState.recovered ? 'Recovered draft. ' : ''}SQL drafts are saved on this device for your account and cleared on sign out. <button className="text-button" disabled={busy} onClick={() => { setDraft(defaults); draftDirty.current = false; setSourceRepairs({}); setResult(undefined); setNotice('Started a new SQL draft.') }}>New SQL draft</button></p>
    {draftState.error && <p className="notice error" role="alert">{draftState.error}</p>}
    {error && <p className="notice error" role="alert">{error}</p>}
    {notice && <p className="notice success" role="status">{notice}</p>}
    <div className="tool-form">
      <label>Source<select aria-label="Source" disabled={busy} value={source} onChange={event => { markDirty(); setSource(event.target.value as typeof source); setSchema(undefined) }}><option value="uploads">Uploaded datasets</option>{allowPostgres && <option value="postgres">PostgreSQL</option>}</select></label>
      <button type="button" disabled={busy || !!missing.length} onClick={() => void inspect()}>Inspect schema</button>
      {source === 'postgres' && <button type="button" disabled={busy} onClick={async () => {
        setBusy(true); setError('')
        try { if(!dsn&&!useServer)throw new Error('Enter your database connection string first.');const response = await client.post<{ connected: boolean; read_only: boolean }>('/sql/connection/test', postgresCredentials); setNotice(response.data.read_only ? 'Connected with a read-only transaction.' : 'The source did not confirm read-only access.') }
        catch (failure) { setError(errorText(failure)) }
        finally { setBusy(false) }
      }}>Test connection</button>}
    </div>
    {source==='postgres'&&<section className="database-session" aria-label="Database connection"><label>PostgreSQL connection string<input type="password" autoComplete="off" spellCheck={false} disabled={busy||useServer} maxLength={4096} placeholder="postgresql://readonly_user:password@public-host:5432/database" value={dsn} onChange={event=>setDsn(event.target.value)}/></label><p>Use a read-only database user and a publicly reachable host with a trusted TLS certificate. Credentials stay in this page's memory and are sent securely to the backend; they are not saved in drafts, reports, or browser storage. Refreshing the page clears them.</p>{allowServerPostgres&&<label className="check-label"><input type="checkbox" checked={useServer} onChange={event=>{setUseServer(event.target.checked);setDsn('')}}/>Use the administrator-configured reporting source</label>}<button disabled={busy||!dsn} onClick={()=>{setDsn('');setNotice('Connection credentials cleared.')}}>Clear credentials</button><p>Queries are read-only, limited to 5 seconds and 1,000 result rows. Select “Open result as a new dataset” to analyze a query result with Luna. Queries are not automatically sent to the AI provider.</p></section>}
    {source === 'uploads' && <fieldset className="dataset-checklist"><legend>Select tables in alias order</legend>{datasets.map(item => {
      const index = selected.indexOf(item.id)
      return <label key={item.id}><input type="checkbox" disabled={busy || !!missing.length || (index < 0 && selected.length >= 10)} checked={index >= 0} onChange={event => { markDirty(); setSelected(current => event.target.checked ? [...current, item.id] : current.filter(id => id !== item.id)) }} />{item.filename}{index >= 0 && <code>dataset_{index + 1}</code>}</label>
    })}</fieldset>}
    {!!missing.length && <div className="notice error" role="alert"><p>Resolve missing source tables before running or saving this query. Table aliases have not been reordered.</p><div className="tool-form">{selected.map((id, index) => !datasets.some(dataset => dataset.id === id) && <label key={`${index}:${id}`}>Replace source for dataset_{index + 1}<select aria-label={`Replace source for dataset_${index + 1}`} value={sourceRepairs[index] ?? ''} disabled={busy} onChange={event => { const replacement = event.target.value; setSourceRepairs(current => ({ ...current, [index]: replacement })) }}><option value="">Choose replacement dataset</option>{datasets.filter(dataset => !selected.includes(dataset.id) && !Object.entries(sourceRepairs).some(([position, replacement]) => Number(position) !== index && replacement === dataset.id)).map(dataset => <option key={dataset.id} value={dataset.id}>{dataset.filename}</option>)}</select></label>)}<button disabled={busy || selected.some((id, index) => !datasets.some(dataset => dataset.id === id) && !sourceRepairs[index])} onClick={() => {
      markDirty()
      const repaired = selected.map((id, index) => datasets.some(dataset => dataset.id === id) ? id : sourceRepairs[index])
      if (repaired.some(id => !datasets.some(dataset => dataset.id === id)) || new Set(repaired).size !== repaired.length) { setError('Choose a different available source for each missing alias.'); return }
      setSelected(repaired); setSourceRepairs({}); setNotice('Source replacements applied. Existing aliases retained their original positions.')
    }}>Apply source replacements</button></div></div>}
    {Array.isArray(tables) && <div className="schema-list">{tables.map((entry, index) => {
      const table = entry as { name?: string; table?: string; columns?: (string | { name: string; type?: string })[] }
      return <div key={index}><strong>{table.name ?? table.table}</strong><p>{table.columns?.map(column => typeof column === 'string' ? column : column.name).join(', ')}</p></div>
    })}</div>}
    <form onSubmit={run}>
      <label className="block-label">SQL query<textarea aria-label="SQL query" disabled={busy} className="sql-editor" value={query} onChange={event => { markDirty(); setQuery(event.target.value) }} rows={7} required spellCheck={false} /></label>
      <p className="field-hint">SQLite syntax for uploaded CSVs. Select up to 10 tables in the order used by dataset_1, dataset_2, and so on. PostgreSQL uses its own SQL syntax.</p>
      <div className="tool-form">
        <label>Analysis name<input value={name} disabled={busy} onChange={event => { markDirty(); setName(event.target.value) }} maxLength={100} required /></label>
        <label className="check-label"><input type="checkbox" disabled={busy} checked={materialize} onChange={event => { markDirty(); setMaterialize(event.target.checked) }} />Open result as a new dataset</label>
        <button className="primary" disabled={busy || !query.trim() || !!missing.length}><Play size={15} />{busy ? 'Running…' : 'Run query'}</button>
        <button type="button" disabled={busy || !!missing.length || !query.trim() || !name.trim()} onClick={() => void save()}><Save size={15} />Save query</button>
      </div>
    </form>
    {result && <section className="analysis-result"><p>{result.row_count.toLocaleString()} result rows · {result.elapsed_ms.toFixed(0)} ms{result.truncated ? ' · result limit reached' : ''}</p>
      {result.truncated && <div className="truncation-warning" role="status">Only the first 1,000 rows are shown. A materialized dataset also contains only those rows. Aggregate in SQL or narrow your query before treating this as a complete result.</div>}
      <DataTable rows={result.rows} columns={result.columns} />
      <details><summary>Calculation sources</summary><ul>{result.sources.map(item => <li key={item.table}>{item.table} · version {item.version}</li>)}</ul></details>
    </section>}
  </section>
}
