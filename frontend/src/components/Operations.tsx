import { useEffect, useRef, useState } from 'react'
import { client, errorText } from '../services/api'
import { ResultView } from './BusinessWorkspace'

type Job = { id: string; kind: string; status: string; progress: number; message: string; error: string | null; cancel_requested: boolean; result: { download?: string; workflow_run?: unknown } | null; metadata?: { request?: Record<string, unknown> } }
export function Operations({ datasetId, active = true }: { datasetId?: string; active?: boolean }) {
  const [jobs, setJobs] = useState<Job[]>([])
  const [error, setError] = useState('')
  const [evaluation, setEvaluation] = useState<unknown>()
  const [audit, setAudit] = useState<unknown>()
  const [usage, setUsage] = useState<unknown>()
  const [busy, setBusy] = useState(false)
  const [paidConfirmed, setPaidConfirmed] = useState(false)
  const [pollError, setPollError] = useState('')
  const [pending, setPending] = useState(false)
  const pendingRef = useRef(false)
  const pollRequest = useRef<AbortController>()
  const mounted = useRef(true)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; pollRequest.current?.abort() } }, [])
  async function refresh() {
    pollRequest.current?.abort()
    const controller = new AbortController()
    pollRequest.current = controller
    try {
      const response = await client.get<Job[]>('/jobs', { signal: controller.signal })
      if (!controller.signal.aborted && mounted.current) { setJobs(response.data); setPollError('') }
    }
    catch (failure) { if (!controller.signal.aborted && mounted.current) setPollError(errorText(failure)) }
  }
  useEffect(() => {
    setPaidConfirmed(false)
    if (!active) { pollRequest.current?.abort(); return }
    let stopped = false
    let timer: number | undefined
    const poll = async () => {
      if (stopped) return
      if (!document.hidden) await refresh()
      if (!stopped) timer = window.setTimeout(() => void poll(), 3000)
    }
    const visibility = () => { window.clearTimeout(timer); pollRequest.current?.abort(); void poll() }
    document.addEventListener('visibilitychange', visibility)
    void poll()
    return () => { stopped = true; window.clearTimeout(timer); pollRequest.current?.abort(); document.removeEventListener('visibilitychange', visibility) }
  }, [active])
  async function jobAction(path: string, body?: unknown) {
    if (pendingRef.current) return
    pendingRef.current = true; setPending(true); setError('')
    try { await client.post(path, body); await refresh() }
    catch (failure) { setError(errorText(failure)) }
    finally { pendingRef.current = false; if (mounted.current) setPending(false) }
  }
  async function submitReport() {
    if (datasetId) await jobAction('/jobs', { kind: 'report', dataset_id: datasetId })
  }
  async function evaluate() {
    setBusy(true); setError('')
    try { setEvaluation((await client.post('/evaluation/run')).data) }
    catch (failure) { setError(errorText(failure)) }
    finally { setBusy(false) }
  }
  return <section className="panel operations-panel" aria-label="Jobs, evaluations, and activity"><h2>Jobs, evaluations, and activity</h2><div className="account-body">
    {(error || pollError) && <p className="notice error" role="alert">{error || pollError}{pollError && <button onClick={() => void refresh()}>Retry job refresh</button>}</p>}
    <div className="tool-form"><button disabled={!datasetId || pending} onClick={() => void submitReport()}>Generate report in background</button><button disabled={busy} onClick={() => void evaluate()}>{busy ? 'Evaluating…' : 'Run correctness benchmark'}</button>
      <button onClick={async () => { try { setAudit((await client.get('/audit')).data) } catch (failure) { setError(errorText(failure)) } }}>View activity</button>
      <button onClick={async () => { try { setUsage((await client.get('/usage')).data) } catch (failure) { setError(errorText(failure)) } }}>View analyst usage</button></div>
    <p className="muted">Two concurrent jobs per workspace. Cancellation is cooperative and may finish after an operation has already committed.</p>
    <details><summary>Live OpenAI evaluation</summary><p className="muted">Run three fixed analytical questions against the configured model and verify its tool artifacts. Requires a backend key and incurs API usage. This does not evaluate every sentence in its explanations.</p>
      <label className="check-label"><input type="checkbox" checked={paidConfirmed} onChange={event => setPaidConfirmed(event.target.checked)} />I approve three paid model-analysis requests</label>
      <button disabled={busy || !paidConfirmed} onClick={async () => {
        setBusy(true); setError('')
        try { setEvaluation((await client.post('/evaluation/live', { confirmed: true })).data) }
        catch (failure) { setError(errorText(failure)) }
        finally { setBusy(false); setPaidConfirmed(false) }
      }}>Run live model evaluation</button>
    </details>
    {jobs.length ? <div className="job-list">{jobs.map(job => <article key={job.id}>
      <div className="section-head"><strong>{job.kind} · {job.status}</strong>{['queued', 'running'].includes(job.status) && <button disabled={pending || job.cancel_requested} onClick={() => void jobAction(`/jobs/${job.id}/cancel`)}>{job.cancel_requested ? 'Cancellation requested' : 'Cancel job'}</button>}</div>
      <progress aria-label={`${job.kind} job progress`} value={job.progress} max={1} /><p className="muted">{job.error || job.message}</p>
      {['failed', 'interrupted', 'cancelled'].includes(job.status) && job.metadata?.request && <button disabled={pending} onClick={() => void jobAction('/jobs', job.metadata!.request)}>Retry with current dataset version</button>}
      {job.result?.download && <a className="button" href={job.result.download} download>Download completed report</a>}
      {job.result?.workflow_run !== undefined && <details><summary>Workflow results</summary><ResultView value={job.result.workflow_run} /></details>}
    </article>)}</div> : <p className="muted">No background jobs yet.</p>}
    {evaluation !== undefined && <ResultView value={evaluation} />}
    {usage !== undefined && <ResultView value={usage} />}
    {audit !== undefined && <details open><summary>Recent activity</summary><ResultView value={audit} /></details>}
  </div></section>
}
