import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { ArrowUp, ChartNoAxesCombined, LayoutDashboard, MessageSquare, Plus } from 'lucide-react'
import GridLayout, { WidthProvider } from 'react-grid-layout'
import type { Layout } from 'react-grid-layout'
import type { Artifact, Cleaning, Health, Reply } from '../types'
import { askAnalyst, errorText } from '../services/api'
import { ArtifactContent, ArtifactManager } from './ArtifactManager'
import { ResultView } from './BusinessWorkspace'
import { Dialog } from './Dialog'
export { Dialog } from './Dialog'

const CanvasGrid = WidthProvider(GridLayout)
type Message = { question: string; reply?: Reply; error?: string }
type Saved = { version: string; session: string; messages: Message[]; artifacts: Artifact[]; layout: Layout[] }
const storageKey = (id: string) => `eda-workspace:${id}`
export function clearWorkspace(id: string) { sessionStorage.removeItem(storageKey(id)) }

function load(id: string, version: string): Saved {
  try {
    const stored = sessionStorage.getItem(storageKey(id))
    if (stored) {
      const parsed = JSON.parse(stored) as Saved
      if (parsed.version === version && Array.isArray(parsed.messages) && Array.isArray(parsed.artifacts) && Array.isArray(parsed.layout)) return parsed
    }
  } catch {}
  return { version, session: crypto.randomUUID(), messages: [], artifacts: [], layout: [] }
}

export function Workspace({ id, version, health, onClean, onReport, revision }: {
  id: string; version: string; health?: Health; onClean: (change: Cleaning) => void; onReport: () => void; revision: number
}) {
  const [saved, setSaved] = useState(() => load(id, version))
  const [question, setQuestion] = useState('')
  const [busy, setBusy] = useState(false)
  const [expanded, setExpanded] = useState<Artifact>()
  const resultAnchor = useRef<HTMLDivElement>(null)
  const active = useRef(true)
  const previousRevision = useRef(revision)
  useEffect(() => { active.current = true; return () => { active.current = false } }, [])
  useEffect(() => {
    if (revision === previousRevision.current) return
    previousRevision.current = revision
    setSaved(current => ({ ...current, messages: [], artifacts: [], layout: [] }))
  }, [revision])
  useEffect(() => {
    try { sessionStorage.setItem(storageKey(id), JSON.stringify(saved)) } catch {}
  }, [id, saved])
  useEffect(() => {
    if (saved.messages.length) resultAnchor.current?.scrollIntoView({ block: 'nearest', behavior: 'instant' })
  }, [saved.messages])

  function add(current: Saved, artifacts: Artifact[]): Saved {
    const next = artifacts.filter(artifact => !current.artifacts.some(item => item.id === artifact.id))
    const bottom = current.layout.reduce((max, item) => Math.max(max, item.y + item.h), 0)
    return {
      ...current, artifacts: [...current.artifacts, ...next],
      layout: [...current.layout, ...next.map((item, index) => ({
        i: item.id, x: 0, y: bottom + index * 4, w: 2, h: item.type === 'chart' ? 4 : 3, minW: 1, minH: 2,
      }))],
    }
  }

  async function send(text: string) {
    const message = text.trim()
    if (!message || busy) return
    const workingRevision = previousRevision.current
    setQuestion('')
    setBusy(true)
    const history = saved.messages.filter(turn => turn.reply).slice(-4).flatMap(turn => [
      { role: 'user' as const, text: turn.question.slice(0, 1800) },
      { role: 'assistant' as const, text: [turn.reply?.summary, ...turn.reply?.findings ?? []].join('\n').slice(0, 1800) },
    ])
    try {
      const reply = await askAnalyst({ dataset_id: id, session_id: saved.session, message, history })
      if (!active.current || previousRevision.current !== workingRevision) return
      setSaved(current => add({ ...current, messages: [...current.messages, { question: message, reply }] }, reply.artifacts))
    } catch (error) {
      if (active.current && previousRevision.current === workingRevision) {
        setSaved(current => ({ ...current, messages: [...current.messages, { question: message, error: errorText(error) }] }))
      }
    } finally {
      if (active.current) setBusy(false)
    }
  }

  function submit(event: FormEvent) { event.preventDefault(); void send(question) }

  return <section className="analysis-grid" aria-label="Analysis workspace">
    <article className="panel conversation">
      <div className="section-head"><h2><MessageSquare size={19} /> Data analyst</h2>
        <span className="mode">{health?.analyst === 'openai' ? 'OpenAI' : 'Local analysis'}</span>
      </div>
      <div className="messages" aria-live="polite">
        {!saved.messages.length && <div className="prompt-intro">
          <h3>What would you like to understand?</h3>
          <p>{health?.analyst === 'openai' ? 'Ask about trends, comparisons, or data quality.' : 'Try a common analysis while OpenAI is waiting for an API key.'}</p>
          <div className="suggestions">{['Summarize this dataset', 'Show monthly trends', 'Where are the missing values?'].map(text =>
            <button key={text} onClick={() => void send(text)} disabled={busy}>{text}</button>)}</div>
        </div>}
        {saved.messages.map((message, index) => <div className="turn" key={message.reply?.message_id ?? index}>
          <p className="question">{message.question}</p>
          {message.error && <p className="notice error" role="alert">{message.error}</p>}
          {message.reply && <div className="reply">
            <p>{message.reply.summary}</p>
            {!!message.reply.findings.length && <><h3>What I found</h3><ul>{message.reply.findings.map((finding, i) => <li key={i}>{finding}</li>)}</ul></>}
            {message.reply.next_step && <p className="next-step"><strong>Next step</strong> {message.reply.next_step}</p>}
            {!!message.reply.artifacts.length && <button className="text-button" onClick={() => setSaved(current => add(current, message.reply!.artifacts))}><Plus size={15} /> Add results to canvas</button>}
            {!!message.reply.steps.length && <details className="execution"><summary>Analysis steps</summary><ol>{message.reply.steps.map((step, i) => <li key={i}>{step}</li>)}</ol></details>}
            {message.reply.provenance && <details className="execution"><summary>Calculation sources and usage</summary><ResultView value={message.reply.provenance} /></details>}
          </div>}
        </div>)}
        {busy && <p className="working" role="status">Analyzing your dataset…</p>}
        <div ref={resultAnchor} />
      </div>
      <form className="composer" onSubmit={submit}>
        <input aria-label="Ask the analyst" placeholder="Ask a question about your dataset" maxLength={3000} value={question} onChange={event => setQuestion(event.target.value)} />
        <button className="primary icon-button" type="submit" aria-label="Send question" disabled={busy || !question.trim()}><ArrowUp size={20} /></button>
      </form>
    </article>
    <article className="panel canvas-panel">
      <div className="section-head"><h2><LayoutDashboard size={19} /> Analysis canvas</h2><span className="muted">{saved.artifacts.length} widgets</span></div>
      {!!saved.artifacts.length && <p className="canvas-instruction">Drag a title to rearrange. Drag a corner to resize.</p>}
      {saved.artifacts.length ? <CanvasGrid className="canvas-grid" layout={saved.layout} cols={2} rowHeight={76} margin={[12, 12]}
        containerPadding={[0, 0]} draggableHandle=".widget-handle" draggableCancel="button,a"
        onLayoutChange={layout => setSaved(current => {
          if (layout.length !== current.artifacts.length) return current
          const same = layout.every(next => current.layout.some(prior => next.i === prior.i && next.x === prior.x && next.y === prior.y && next.w === prior.w && next.h === prior.h))
          return same ? current : { ...current, layout }
        })}>
          {saved.artifacts.map(artifact => <div key={artifact.id}>
            <ArtifactManager artifact={artifact} onClean={onClean} onReport={onReport} onExpand={() => setExpanded(artifact)}
              onRemove={() => setSaved(current => ({ ...current, artifacts: current.artifacts.filter(item => item.id !== artifact.id), layout: current.layout.filter(item => item.i !== artifact.id) }))} />
          </div>)}
        </CanvasGrid> : <div className="canvas-empty">
          <ChartNoAxesCombined size={36} strokeWidth={1.35} /><h3>Your results will appear here</h3>
          <p>Ask for a chart, comparison, or summary to add your first widget.</p>
        </div>}
    </article>
    {expanded && <Dialog title={expanded.title} onClose={() => setExpanded(undefined)}>
      <div className="expanded-widget"><ArtifactContent artifact={expanded} onClean={change => { setExpanded(undefined); onClean(change) }} onReport={onReport} /></div>
    </Dialog>}
  </section>
}
