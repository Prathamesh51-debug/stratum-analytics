import { useEffect, useState } from 'react'
import { ChevronLeft, ChevronRight, Database, Gauge, Copy, Search, CircleAlert } from 'lucide-react'
import type { Eda, Preview } from '../types'
import { errorText, fetchPreview } from '../services/api'
import { Chart, format, Heatmap } from './Charts'
import { DataTable } from './ArtifactManager'

export function Dashboard({ eda }: { eda: Eda }) {
  const { quality, types } = eda
  const [distribution, setDistribution] = useState('')
  const numeric = Object.entries(eda.histograms)
  const category = Object.entries(eda.categories)
  const all = [...numeric, ...category]
  const [column, points] = all.find(([name]) => name === distribution) ?? numeric[0] ?? category[0] ?? ['', []]
  const missing = Object.entries(quality.missing_by_column)
    .filter(([, count]) => count > 0).sort((a, b) => b[1] - a[1])
    .slice(0, 15).map(([label, value]) => ({ label, value }))
  return <>
    <section className="metric-grid" aria-label="Dataset metrics">
      <article><span><Database size={17} /> Records</span><strong>{format(eda.rows)}</strong><small>{format(eda.columns)} columns · {format(eda.memory / 1024)} KB in memory</small></article>
      <article><span><Gauge size={17} /> Data quality</span><strong>{format(quality.score)}<em> / 100</em></strong><small>{format(quality.missing)} missing cells · {format(quality.duplicates)} duplicate rows</small></article>
      <article><span><CircleAlert size={17} /> Missing cells</span><strong>{format(quality.missing)}</strong><small>{format(100 * quality.missing / Math.max(eda.rows * eda.columns, 1))}% of all cells</small></article>
      <article><span><Copy size={17} /> Duplicate rows</span><strong>{format(quality.duplicates)}</strong><small>{format(100 * quality.duplicates / Math.max(eda.rows, 1))}% of all records</small></article>
    </section>
    <div className="column-summary"><span>Column types</span><span><i className="numeric-dot" />{types.numeric.length} numeric</span><span><i className="category-dot" />{types.categorical.length} categorical</span><span><i className="date-dot" />{types.dates.length} date</span></div>
    <div className="dashboard-grid">
      <section className="panel">
        <div className="section-head"><h2>Column distribution</h2>
          {all.length > 0 && <select aria-label="Distribution column" value={column} onChange={event => setDistribution(event.target.value)}>{all.map(([name]) => <option key={name} value={name}>{name}</option>)}</select>}
        </div>
        {column ? <Chart title={`Distribution of ${column}`} data={{ kind: types.numeric.includes(column) ? 'histogram' : 'bar', points, y: 'Records' }} /> : <p className="muted">No columns with values to chart.</p>}
      </section>
      <section className="panel"><div className="section-head"><h2>Missing values</h2></div>
        {missing.length ? <Chart title="Missing values by column" data={{ kind: 'bar', points: missing, y: 'Missing cells' }} /> : <p className="empty-panel">Every cell in this dataset has a value.</p>}
      </section>
    </div>
    <details className="panel disclosure"><summary>Descriptive statistics and correlations</summary>
      <div className="disclosure-body"><h3>Numeric summary</h3>
        <DataTable rows={Object.entries(eda.statistics).map(([name, stats]) => ({ column: name, ...Object.fromEntries(Object.entries(stats).map(([key, value]) => [key, value === null ? null : format(value)])) }))} />
        <h3>Correlation heatmap</h3><Heatmap {...eda.correlation} />
      </div>
    </details>
  </>
}

export function PreviewTable({ id, revision }: { id: string; revision: number }) {
  const [preview, setPreview] = useState<Preview>()
  const [search, setSearch] = useState('')
  const [page, setPage] = useState(1)
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      setPreview(undefined)
      fetchPreview(id, { page, size: 8, search }, controller.signal).then(data => {
        const lastPage = Math.max(1, Math.ceil(data.total / data.size))
        if (page > lastPage) setPage(lastPage)
        else setPreview(data)
        setError('')
      }).catch(failure => { if (!controller.signal.aborted) setError(errorText(failure)) })
    }, 160)
    return () => { window.clearTimeout(timer); controller.abort() }
  }, [id, page, search, revision])
  return <section className="panel" id="preview">
    <div className="section-head"><h2>Dataset preview</h2>
      <label className="search"><Search size={16} /><input aria-label="Search dataset" placeholder="Search rows" value={search} onChange={event => { setPage(1); setSearch(event.target.value) }} /></label>
    </div>
    {error ? <p role="alert">{error}</p> : preview ? <><DataTable rows={preview.rows} columns={preview.columns} />
      <div className="pager"><span>{format(preview.total)} matching rows</span><div>
        <button className="icon-button" aria-label="Previous page" disabled={page <= 1} onClick={() => setPage(page - 1)}><ChevronLeft size={17} /></button>
        <span>Page {page} of {Math.max(1, Math.ceil(preview.total / preview.size))}</span>
        <button className="icon-button" aria-label="Next page" disabled={page * preview.size >= preview.total} onClick={() => setPage(page + 1)}><ChevronRight size={17} /></button>
      </div></div></> : <p className="muted">Loading rows…</p>}
  </section>
}
