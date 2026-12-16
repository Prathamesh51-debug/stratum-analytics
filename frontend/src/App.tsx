import { useEffect, useRef, useState } from 'react'
import type { DragEvent, FormEvent } from 'react'
import { ArrowRight, BarChart3, Download, FileSpreadsheet, FlaskConical, Trash2, UploadCloud, ShieldCheck, MessageSquare } from 'lucide-react'
import { motion } from 'framer-motion'
import { Dashboard, PreviewTable } from './components/Dashboard'
import { AppShell, destinations, readView } from './components/AppShell'
import type { View } from './components/AppShell'
import { Dialog, Workspace, clearWorkspace } from './components/Workspace'
import { format } from './components/Charts'
import { cleanDataset, client, datasetUrl, downloadReport, downloadFile, errorText, fetchDatasets, fetchEda, fetchHealth, fetchHistory, undoCleaning, uploadDataset } from './services/api'
import type { Cleaning, CleaningEntry, CleaningOperation, Eda, Health, Metadata } from './types'
import { Accounts, LoginScreen } from './components/Accounts'
import type { Session } from './components/Accounts'
import { SqlWorkspace } from './components/SqlWorkspace'
import { BusinessWorkspace, JoinWorkspace } from './components/BusinessWorkspace'
import { Operations } from './components/Operations'
import { ImportWizard } from './components/ImportWizard'
import { CleaningRecipes } from './components/CleaningRecipes'
import { MetricLibrary, DecisionWorkspace, SharedMetricOverview } from './components/AnalystDelivery'
import { DeploymentWorkspace } from './components/DeploymentWorkspace'
import { removeDraft, clearDrafts } from './services/drafts'
import { listenForSessionChanges } from './services/session'
import { Landing } from './components/Landing'

const activeKey = 'eda-active-dataset'
const operations: Record<CleaningOperation, string> = {
  duplicates: 'Remove duplicate rows', drop_missing: 'Drop rows with missing values',
  mean: 'Fill missing values with the mean', median: 'Fill missing values with the median',
  mode: 'Fill missing values with the most common value', cap_outliers: 'Cap outliers',
  drop_outliers: 'Remove outlier rows', convert: 'Convert a column type',
}

export default function App() {
  const [publicRoute,setPublicRoute]=useState(()=>window.location.hash.slice(1))
  const intendedView=useRef('overview')
  useEffect(()=>{const changed=()=>setPublicRoute(window.location.hash.slice(1));window.addEventListener('hashchange',changed);return()=>window.removeEventListener('hashchange',changed)},[])
  const [session, setSession] = useState<Session>()
  const [sessionError, setSessionError] = useState('')
  function refreshSession() {
    setSessionError('')
    client.get<Session>('/auth/session').then(response => setSession(response.data)).catch(failure => setSessionError(errorText(failure)))
  }
  useEffect(refreshSession, [])
  useEffect(() => listenForSessionChanges(userId => {
    if (session?.user?.id !== userId) return
    clearDrafts(userId)
    for (const key of Object.keys(sessionStorage)) if (key.startsWith('eda-workspace:')) sessionStorage.removeItem(key)
    setSession(current=>({ user: null, authentication_enabled: true, registration_enabled: current?.registration_enabled }))
  }), [session?.user?.id])
  useEffect(() => {
    const expired = () => { setSessionError(''); setSession(current=>({ user: null, authentication_enabled: true, registration_enabled: current?.registration_enabled })) }
    window.addEventListener('eda-auth-expired', expired)
    return () => window.removeEventListener('eda-auth-expired', expired)
  }, [])
  const go=(route:string)=>{window.location.hash=route;window.scrollTo({top:0,behavior:'instant'})}
  if (publicRoute==='home'||(!session?.user&&publicRoute==='')) return <Landing signedIn={!!session?.user} onSignIn={()=>{intendedView.current='overview';go(session?.user?'overview':'signin')}} onSignUp={()=>{intendedView.current='overview';go(session?.user?'overview':'signup')}} onWorkspace={()=>go('overview')} onDatabase={()=>{intendedView.current='sql';go(session?.user?'sql':'signin')}}/>
  if (sessionError) return <main><p className="notice error" role="alert">{sessionError}</p><button onClick={refreshSession}>Retry connection</button><button onClick={()=>go('home')}>Back to home</button></main>
  if (!session) return <main><p role="status">Opening your workspace…</p></main>
  if (!session.user) return <LoginScreen onLogin={()=>{go(intendedView.current);refreshSession()}} mode={publicRoute==='signup'?'signup':'signin'} registrationEnabled={!!session.registration_enabled} onMode={mode=>go(mode)} onHome={()=>go('home')} />
  return <WorkspaceApp key={session.user.id} session={session} onSessionChange={refreshSession} />
}

function WorkspaceApp({ session, onSessionChange }: { session: Session; onSessionChange: () => void }) {
  const [datasets, setDatasets] = useState<Metadata[]>([])
  const [selected, setSelected] = useState('')
  const [health, setHealth] = useState<Health>()
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [uploading, setUploading] = useState<number | null>(null)
  const [dragging, setDragging] = useState(false)
  const [deletion, setDeletion] = useState<Metadata>()
  const [deleting, setDeleting] = useState(false)
  const [importFile, setImportFile] = useState<File>()
  const importMode = useRef(false)
  const fileInput = useRef<HTMLInputElement>(null)
  const active = datasets.find(item => item.id === selected)
  const readOnly = session.user?.role === 'viewer'
  const [view, setView] = useState<View>(() => readView(readOnly))
  const [menuOpen, setMenuOpen] = useState(false)
  const [dataRevision, setDataRevision] = useState(0)
  function navigate(next: View) {
    if (readOnly && !['overview', 'data', 'accounts'].includes(next)) next = 'overview'
    if (window.location.hash !== `#${next}`) window.location.hash = next
    setView(next)
    setMenuOpen(false)
    window.scrollTo({ top: 0, behavior: 'instant' })
    window.requestAnimationFrame(() => document.getElementById('main-content')?.focus({ preventScroll: true }))
  }
  useEffect(() => {
    const sync = () => { setView(readView(readOnly)); setMenuOpen(false) }
    window.addEventListener('hashchange', sync)
    return () => window.removeEventListener('hashchange', sync)
  }, [readOnly])
  useEffect(() => {
    document.title = `${view === 'accounts' ? 'Accounts and access' : destinations.find(item => item.id === view)?.label} · Stratum Analytics`
  }, [view])
  function selectDerived(dataset: Metadata) {
    localStorage.setItem(activeKey, dataset.id)
    setDatasets(items => [dataset, ...items.filter(item => item.id !== dataset.id)])
    setSelected(dataset.id)
    navigate('overview')
  }
  const reload = () => {
    setLoading(true)
    setError('')
    Promise.all([fetchDatasets(), fetchHealth()]).then(([items, status]) => {
      const previous = localStorage.getItem(activeKey)
      setDatasets(items)
      setSelected(items.find(item => item.id === previous)?.id ?? items[0]?.id ?? '')
      setHealth(status)
    }).catch(failure => setError(errorText(failure))).finally(() => setLoading(false))
  }
  useEffect(reload, [])
  useEffect(() => {
    if (!loading) {
      if (selected) localStorage.setItem(activeKey, selected)
      else localStorage.removeItem(activeKey)
    }
  }, [selected, loading])

  async function upload(file: File) {
    if (readOnly || uploading !== null || deleting) return
    setError('')
    if (!file.name.toLowerCase().endsWith('.csv') || file.size > 25 * 1024 * 1024) {
      setError('Choose a CSV file up to 25 MB.')
      return
    }
    setUploading(0)
    try {
      const dataset = await uploadDataset(file, setUploading)
      localStorage.setItem(activeKey, dataset.id)
      setDatasets(items => [dataset, ...items])
      setSelected(dataset.id)
      navigate('overview')
    } catch (failure) { setError(errorText(failure)) }
    finally { setUploading(null) }
  }

  async function loadSample() {
    try {
      const response = await client.get<Blob>('/sample', { responseType: 'blob' })
      await upload(new File([response.data], 'sales_dataset.csv', { type: 'text/csv' }))
    } catch (failure) { setError(errorText(failure)) }
  }

  function drop(event: DragEvent) {
    event.preventDefault()
    setDragging(false)
    const file = event.dataTransfer.files[0]
    if (file) void upload(file)
  }

  async function deleteDataset() {
    if (!deletion) return
    setDeleting(true)
    setError('')
    try {
      await client.delete(datasetUrl(deletion.id))
      clearWorkspace(deletion.id)
      removeDraft(`${session.user!.id}:report:${deletion.id}`)
      setDatasets(current => current.filter(item => item.id !== deletion.id))
      setSelected(current => current === deletion.id ? datasets.find(item => item.id !== deletion.id)?.id ?? '' : current)
      setDeletion(undefined)
    } catch (failure) { setError(errorText(failure)); setDeletion(undefined) }
    finally { setDeleting(false) }
  }

  const destination = destinations.find(item => item.id === view)
  const needsDataset = ['overview', 'data', 'cleaning', 'analysis', 'reports', 'metrics', 'decisions'].includes(view)
  return <AppShell view={view} onNavigate={navigate} menuOpen={menuOpen} onMenu={setMenuOpen} session={session} health={health} datasetCount={datasets.length}>
      <input ref={fileInput} type="file" accept=".csv,text/csv" aria-label="Upload CSV file" className="file-input" onChange={event => {
        const file = event.target.files?.[0]
        if (file) {
          if (importMode.current) {
            if (file.size > 25 * 1024 * 1024) setError('Choose a CSV file up to 25 MB.')
            else setImportFile(file)
          } else void upload(file)
        }
        importMode.current = false
        event.target.value = ''
      }} />
      <div className="page-heading"><div><h1>{view === 'accounts' ? 'Accounts and access' : destination?.title}</h1><p>{view === 'accounts' ? 'Manage your account, workspace members, and dataset sharing.' : destination?.description}</p></div>
        {active && view === 'overview' && !readOnly && <a href="#analysis" className="button primary" onClick={() => navigate('analysis')}>Ask the analyst <ArrowRight size={16} /></a>}
      </div>
      {error && <p className="notice error" role="alert">{error} {!health && <button onClick={reload}>Retry</button>}</p>}
      {loading ? <p className="panel muted" role="status">Loading your workspace…</p> : active ? <>
        <section className={`dataset-bar ${dragging ? 'dragging' : ''}`} onDragOver={event => { event.preventDefault(); setDragging(true) }} onDragLeave={() => setDragging(false)} onDrop={drop}>
          <div className="dataset-identity"><span className="dataset-icon"><FileSpreadsheet size={23} /></span>
            <div><label htmlFor="active-dataset">Active dataset</label>
              <select id="active-dataset" value={selected} onChange={event => { localStorage.setItem(activeKey, event.target.value); setSelected(event.target.value) }} disabled={deleting}>
                {datasets.map(item => <option key={item.id} value={item.id}>{item.filename}</option>)}
              </select>
              <small>{format(active.size / 1024)} KB · saved locally</small>
            </div>
          </div>
          <div className="dataset-actions">
            <button onClick={() => { importMode.current = false; fileInput.current?.click() }} disabled={readOnly || uploading !== null || deleting}><UploadCloud size={17} /> Upload CSV</button>
            <button onClick={() => { importMode.current = true; fileInput.current?.click() }} disabled={readOnly || uploading !== null || deleting}>Import with preview</button>
            <button className="danger-text" onClick={() => setDeletion(active)} disabled={readOnly || uploading !== null || deleting}><Trash2 size={16} /> Delete dataset</button>
          </div>
        </section>
        {active.provenance?.truncated && <p className="truncation-warning" role="status">This dataset contains a truncated SQL result: only the first {active.provenance.row_limit?.toLocaleString() ?? '1,000'} rows were saved. Use an aggregate or a narrower source query for complete analysis.</p>}
        {active.provenance && <details className="dataset-provenance"><summary>Dataset source and provenance</summary><pre>{JSON.stringify(active.provenance, null, 2)}</pre></details>}
        <DatasetWorkspace key={active.id} id={active.id} health={health} readOnly={readOnly} view={view} onVersionChange={() => setDataRevision(current => current + 1)} />
      </> : needsDataset && <motion.section initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ duration: .25 }}
        className={`upload-hero ${dragging ? 'dragging' : ''}`} onDragOver={event => { event.preventDefault(); setDragging(true) }} onDragLeave={() => setDragging(false)} onDrop={drop}>
        <div className="upload-copy"><span className="upload-emblem"><UploadCloud size={27} strokeWidth={1.6} /></span>
          <h2>A clearer picture of your data.</h2>
          <p>Drop a CSV to explore its patterns, spot quality issues, and turn questions into charts.</p>
          <div className="upload-actions">
            <button className="primary" disabled={readOnly || uploading !== null} onClick={() => { importMode.current = false; fileInput.current?.click() }}><UploadCloud size={17} /> Choose CSV</button>
            <button disabled={readOnly || uploading !== null} onClick={() => { importMode.current = true; fileInput.current?.click() }}>Import with preview</button>
            <button disabled={readOnly || uploading !== null || !health} onClick={() => void loadSample()}><FlaskConical size={17} /> Try sample data</button>
          </div>
          <small>CSV files up to 25 MB. Blank column headers are handled automatically.</small>
        </div>
        <div className="upload-guide">
          <div><span><BarChart3 size={23} /></span><section><h3>See the whole dataset</h3><p>Distributions, missing values, and statistics calculated from your file.</p></section></div>
          <div><span><MessageSquare size={23} /></span><section><h3>Ask. Explore. Understand.</h3><p>Keep insights, charts, and comparisons together on your analysis canvas.</p></section></div>
          <div><span><ShieldCheck size={23} /></span><section><h3>Work with a safety net</h3><p>Your original CSV is preserved. Review cleaning changes and undo them.</p></section></div>
        </div>
      </motion.section>}
      {readOnly && <p className="notice">Viewer access. An administrator can share a working-copy dataset with your account.</p>}
      {!readOnly && <>
      <div className="view-panel" hidden={view !== 'sql'}>
        <SqlWorkspace datasets={datasets} activeId={selected} onDataset={selectDerived} allowPostgres allowServerPostgres={session.user?.role === 'admin'} revision={dataRevision} draftKey={`${session.user!.id}:sql`} />
      </div><div className="view-panel" hidden={view !== 'joins'}>
        <JoinWorkspace datasets={datasets} activeId={selected} onDataset={selectDerived} revision={dataRevision} />
      </div><div className="view-panel" hidden={view !== 'reports'}>
        {active && view === 'reports' && <BusinessWorkspace key={`business:${active.id}`} id={active.id} datasets={datasets} revision={dataRevision} draftKey={`${session.user!.id}:report:${active.id}`} />}
      </div><div className="view-panel" hidden={view !== 'metrics'}>{active && view === 'metrics' && <MetricLibrary key={`metric:${active.id}`} datasetId={active.id} revision={dataRevision} />}</div><div className="view-panel" hidden={view !== 'decisions'}>{active && view === 'decisions' && <DecisionWorkspace key={`decision:${active.id}`} datasetId={active.id} revision={dataRevision} />}</div><div className="view-panel" hidden={view !== 'deployment'}>{session.user?.role === 'admin' && view === 'deployment' ? session.user.id === 'local' ? <section className="panel"><div className="account-body"><h2>Enable administrator access</h2><p>Create your administrator account to use protected backups, recovery, and customer connections. Your existing datasets stay in this workspace.</p><button className="primary" onClick={()=>navigate('accounts')}>Set up administrator account</button></div></section> : <DeploymentWorkspace onDataset={selectDerived} /> : <p className="notice">Administrator access is required for deployment controls.</p>}</div><div className="view-panel" hidden={view !== 'activity'}><Operations key={session.user?.id} datasetId={selected} active={view === 'activity'} /></div></>}
      <div className="view-panel" hidden={view !== 'accounts'}><Accounts session={session} onChange={onSessionChange} datasetId={selected} /></div>
      {importFile && <ImportWizard file={importFile} onDataset={selectDerived} onClose={() => setImportFile(undefined)} />}
      {uploading !== null && <div className="upload-progress" role="status"><progress value={uploading} max={100} />{uploading === 100 ? 'Validating and saving CSV…' : `Uploading CSV… ${uploading}%`}</div>}
      {deletion && <Dialog title="Delete this dataset?" onClose={() => { if (!deleting) setDeletion(undefined) }}>
        <p><strong>{deletion.filename}</strong>, its original and working CSVs, cleaning history, charts, and generated PDF files will be permanently deleted.</p><p>Reusable report definitions, historical run snapshots, saved SQL, and job records remain. References to this dataset will need a replacement source. Independently shared copies are unaffected.</p>
        <div className="dialog-actions"><button disabled={deleting} onClick={() => setDeletion(undefined)}>Cancel</button>
          <button className="danger" disabled={deleting} onClick={() => void deleteDataset()}>{deleting ? 'Deleting…' : 'Delete dataset'}</button></div>
      </Dialog>}
  </AppShell>
}

function DatasetWorkspace({ id, health, readOnly, view, onVersionChange }: { id: string; health?: Health; readOnly: boolean; view: View; onVersionChange: () => void }) {
  const [eda, setEda] = useState<Eda>()
  const [history, setHistory] = useState<CleaningEntry[]>([])
  const [revision, setRevision] = useState(0)
  const [error, setError] = useState('')
  const [choice, setChoice] = useState<Cleaning>({ operation: 'duplicates' })
  const [confirm, setConfirm] = useState<Cleaning | 'undo'>()
  const [busy, setBusy] = useState(false)
  const [reporting, setReporting] = useState(false)
  const [lastResult, setLastResult] = useState<CleaningEntry>()
  const base = `/api${datasetUrl(id)}`

  useEffect(() => {
    const controller = new AbortController()
    setEda(undefined); setHistory([]); setError('')
    Promise.all([fetchEda(id, controller.signal), fetchHistory(id, controller.signal)]).then(([result, entries]) => {
      setEda(result); setHistory(entries)
    }).catch(failure => { if (!controller.signal.aborted) setError(errorText(failure)) })
    return () => controller.abort()
  }, [id, revision])

  async function apply() {
    if (!confirm) return
    setError('')
    setBusy(true)
    try {
      const result = confirm === 'undo' ? await undoCleaning(id) : await cleanDataset(id, confirm)
      setLastResult(result)
      setConfirm(undefined)
      setRevision(value => value + 1)
      onVersionChange()
    } catch (failure) { setError(errorText(failure)); setConfirm(undefined) }
    finally { setBusy(false) }
  }

  async function report() {
    if (reporting) return
    setReporting(true)
    setError('')
    try { await downloadReport(id) }
    catch (failure) { setError(errorText(failure)) }
    finally { setReporting(false) }
  }

  function requestClean(event: FormEvent) {
    event.preventDefault()
    setConfirm(choice)
  }

  const needsColumn = choice.operation !== 'duplicates' && choice.operation !== 'drop_missing'
  const columns = eda ? [...eda.types.numeric, ...eda.types.categorical, ...eda.types.dates] : []
  const eligible = choice.operation === 'mean' || choice.operation === 'median' ? eda?.types.numeric ?? [] : columns
  return <div className="dataset-workspace" hidden={!['overview', 'data', 'cleaning', 'analysis'].includes(view)}>
    {error && <p role="alert" className="notice error">{error} <button onClick={() => setRevision(value => value + 1)}>Retry dataset refresh</button></p>}
    <div className="overview-heading"><h2><BarChart3 size={21} /> {view === 'overview' ? 'Dataset overview' : view === 'data' ? 'Working dataset' : view === 'cleaning' ? 'Prepare your data' : 'Explore with your analyst'}</h2><div className="export-actions" aria-label="Dataset exports">
      <a className="button" href={`${base}/export/csv`} download><Download size={15} /> CSV</a>
      <button disabled={reporting} onClick={async () => { setError(''); setReporting(true); try { await downloadFile(`${datasetUrl(id)}/export/excel`, 'cleaned-data.xlsx') } catch (failure) { setError(errorText(failure)) } finally { setReporting(false) } }}><Download size={15} /> Excel</button>
      <button onClick={() => void report()} disabled={reporting || readOnly}><Download size={15} /> {reporting ? 'Generating…' : 'PDF report'}</button>
    </div></div>
    {eda ? <><div className="overview-content" hidden={view !== 'overview'}><Dashboard eda={eda} />{!readOnly && <SharedMetricOverview datasetId={id} version={eda.version} />}</div><div hidden={view !== 'data'}><PreviewTable id={id} revision={revision} /></div></> : !error && <p role="status">Reading the dataset…</p>}
    <section className="panel cleaning-panel" id="cleaning" hidden={view !== 'cleaning'}>
      <div className="section-head"><h2>Clean dataset</h2><span className="muted">{history.length} recorded changes</span></div>
      <p className="muted">Changes affect the working copy. The original CSV stays intact.</p>
      <div className="account-body">
        <form className="clean-form" onSubmit={requestClean}>
          <label>Operation<select value={choice.operation} onChange={event => setChoice({ operation: event.target.value as CleaningOperation })}>
            {Object.entries(operations).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select></label>
          {choice.operation !== 'duplicates' && <label>Column<select required={needsColumn} value={choice.column ?? ''} onChange={event => setChoice(current => ({ ...current, column: event.target.value || undefined }))}>
            <option value="">{needsColumn ? 'Choose a column' : 'All columns'}</option>{eligible.map(column => <option key={column} value={column}>{column}</option>)}
          </select></label>}
          {choice.operation.endsWith('outliers') && <label>Method<select value={choice.method ?? 'iqr'} onChange={event => setChoice(current => ({ ...current, method: event.target.value as Cleaning['method'] }))}><option value="iqr">IQR</option><option value="zscore">Z-score</option></select></label>}
          {choice.operation === 'convert' && <label>New type<select value={choice.dtype ?? 'number'} onChange={event => setChoice(current => ({ ...current, dtype: event.target.value as Cleaning['dtype'] }))}><option value="number">Number</option><option value="date">Date</option><option value="text">Text</option></select></label>}
          <button type="submit" disabled={readOnly || busy || !eda}>Review change</button>
          <button type="button" disabled={readOnly || busy || !history.some(item => !item.undone)} onClick={() => setConfirm('undo')}>Undo last change</button>
        </form>
        {lastResult && <p className="notice success" role="status">{lastResult.undone ? 'Change undone.' : 'Change applied.'} Rows {lastResult.undone ? lastResult.after.rows : lastResult.before.rows} → {lastResult.undone ? lastResult.before.rows : lastResult.after.rows}.</p>}
        {history.length > 0 && <ol className="history">{[...history].reverse().map(item => <li key={item.id}>
          <strong>{item.operation === 'recipe' ? `Apply recipe${item.recipe_name ? `: ${item.recipe_name}` : ''}` : operations[item.operation]}{item.column ? ` · ${item.column}` : ''}</strong>
          <span>{item.undone ? 'Undone' : `Rows ${item.before.rows} → ${item.after.rows} · missing ${item.before.missing} → ${item.after.missing} · duplicates ${item.before.duplicates} → ${item.after.duplicates}`}</span>
        </li>)}</ol>}
        {!readOnly && <CleaningRecipes datasetId={id} history={history} onApplied={() => { setRevision(current => current + 1); onVersionChange() }} />}
      </div>
    </section>
    {eda && !readOnly && <div id="analysis" hidden={view !== 'analysis'}><Workspace key={`${id}:${eda.version}`} id={id} version={eda.version} health={health} revision={revision} onClean={setConfirm} onReport={() => void report()} /></div>}
    {confirm && <Dialog title={confirm === 'undo' ? 'Undo last cleaning change?' : 'Apply this cleaning change?'} onClose={() => { if (!busy) setConfirm(undefined) }}>
      {confirm !== 'undo' && <p><strong>{operations[confirm.operation]}</strong>{confirm.column ? ` in ${confirm.column}.` : '.'}</p>}
      <p>This updates the working dataset. The original upload is preserved, and you can undo the change.</p>
      {confirm !== 'undo' && <p className="confirmation-detail">{confirm.operation === 'convert' ? 'Values that cannot be converted become missing values. Review the missing count after applying.' : confirm.operation === 'drop_missing' || confirm.operation === 'drop_outliers' || confirm.operation === 'duplicates' ? 'Matching rows will be removed from the working copy.' : 'Matching cells will be replaced using the selected method.'}</p>}
      <div className="dialog-actions"><button disabled={busy} onClick={() => setConfirm(undefined)}>Cancel</button><button className="primary" disabled={busy} onClick={() => void apply()}>{busy ? 'Applying…' : confirm === 'undo' ? 'Confirm undo' : 'Apply change'}</button></div>
    </Dialog>}
  </div>
}
