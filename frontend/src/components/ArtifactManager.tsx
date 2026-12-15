import { Download, Maximize2, X } from 'lucide-react'
import type { Artifact, Cleaning, Row } from '../types'
import { Chart, format } from './Charts'

export function DataTable({ rows, columns = Object.keys(rows[0] ?? {}), labels }: { rows: Row[]; columns?: string[]; labels?: Record<string, string> }) {
  if (!rows.length) return <p className="muted">No matching records.</p>
  return <div className="table-wrap"><table><thead><tr>{columns.map(col => <th key={col} scope="col">{labels?.[col] ?? col}</th>)}</tr></thead>
    <tbody>{rows.map((row, index) => <tr key={index}>{columns.map(col => <td key={col}>{row[col] === null || row[col] === undefined ? '—' : String(row[col])}</td>)}</tr>)}</tbody>
  </table></div>
}

export function ArtifactContent({ artifact, onClean, onReport }: { artifact: Artifact; onClean: (change: Cleaning) => void; onReport: () => void }) {
  switch (artifact.type) {
    case 'chart': return <Chart data={artifact.data} title={artifact.title} />
    case 'kpi': return <strong className="artifact-kpi">{typeof artifact.data.value === 'number' ? format(artifact.data.value) : String(artifact.data.value ?? '—')}</strong>
    case 'table': return <DataTable rows={artifact.data.rows.map(row =>
      'label' in row && typeof row.value === 'number'
        ? { Group: row.label, Value: format(row.value), ...('share' in row && typeof row.share === 'number' ? { 'Share of total': `${format(row.share)}%` } : {}) }
        : row
    )} />
    case 'statistics': return <DataTable rows={artifact.data.rows} />
    case 'data_quality': return <dl className="compact-metrics">
      <div><dt>Missing cells</dt><dd>{format(artifact.data.missing)}</dd></div>
      <div><dt>Duplicates</dt><dd>{format(artifact.data.duplicates)}</dd></div>
      <div><dt>Quality score</dt><dd>{format(artifact.data.score)} / 100</dd></div>
    </dl>
    case 'cleaning_result': {
      const change = artifact.data.operation
      return <><p>{change.operation.replaceAll('_', ' ')}{change.column ? ` · ${change.column}` : ''}</p><button onClick={() => onClean(change)}>Review change</button></>
    }
    case 'insight': return <ul className="insight-list">{artifact.data.findings.map((finding, index) => <li key={index}>{finding}</li>)}</ul>
    default: return artifact.data.report
      ? <button onClick={onReport}><Download size={16} /> Download report</button>
      : <p>{artifact.data.text}</p>
  }
}

export function ArtifactManager({ artifact, onClean, onReport, onExpand, onRemove }: {
  artifact: Artifact; onClean: (change: Cleaning) => void; onReport: () => void
  onExpand: () => void; onRemove: () => void
}) {
  return <article className="widget">
    <header className="widget-handle"><h3>{artifact.title}</h3><div className="icon-actions">
      {artifact.type === 'chart' && artifact.data.image && <a className="icon-button" aria-label="Download chart PNG" href={artifact.data.image} download><Download size={15} /></a>}
      <button className="icon-button" aria-label="Expand widget" onClick={onExpand}><Maximize2 size={15} /></button>
      <button className="icon-button" aria-label="Remove widget" onClick={onRemove}><X size={16} /></button>
    </div></header>
    <div className="widget-content">
      {artifact.description && <p className="muted widget-description">{artifact.description}</p>}
      <ArtifactContent artifact={artifact} onClean={onClean} onReport={onReport} />
    </div>
  </article>
}
