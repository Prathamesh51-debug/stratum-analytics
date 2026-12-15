import { useState } from 'react'
import type { Metadata, Row } from '../types'
import { client, errorText } from '../services/api'
import { DataTable } from './ArtifactManager'
import { Dialog } from './Dialog'

type Preview = { columns: string[]; rows: Row[]; inferred_types: Record<string, string>; column_types: Record<string, string>; invalid_counts: Record<string, number>; warnings: string[]; delimiter: string; encoding: string; row_count: number }
type Options = { delimiter: string; encoding: string; timezone: string; date_format: string | null; column_types: Record<string, string>; allow_invalid: boolean }
export function ImportWizard({ file, onDataset, onClose }: { file: File; onDataset: (dataset: Metadata) => void; onClose: () => void }) {
  const [options, setOptions] = useState<Options>({ delimiter: 'auto', encoding: 'utf-8-sig', timezone: 'UTC', date_format: null, column_types: {}, allow_invalid: false })
  const [preview, setPreview] = useState<Preview>()
  const [outdated, setOutdated] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  function change(next: Partial<Options>) { setOptions(current => ({ ...current, ...next })); setOutdated(true); setError('') }
  async function request(commit: boolean) {
    if (busy || (commit && (!preview || outdated))) return
    setBusy(true); setError('')
    const body = new FormData(); body.append('file', file); body.append('options', JSON.stringify(options)); if (commit) body.append('confirmed', 'true')
    try {
      const response = await client.post(commit ? '/import/commit' : '/import/preview', body)
      if (commit) { onDataset(response.data as Metadata); onClose() }
      else { setPreview(response.data as Preview); setOutdated(false) }
    } catch (failure) { setError(errorText(failure)) }
    finally { setBusy(false) }
  }
  return <Dialog title="Import CSV with preview" onClose={() => { if (!busy) onClose() }}><p><strong>{file.name}</strong> · {(file.size / 1024).toLocaleString(undefined, { maximumFractionDigits: 1 })} KB. The original file is preserved; these options apply to the working dataset.</p>
    {error && <p className="notice error" role="alert">{error}</p>}
    <fieldset className="workspace-controls" disabled={busy}><div className="tool-form">
      <label>Delimiter<select aria-label="Delimiter" value={options.delimiter} onChange={event => change({ delimiter: event.target.value })}><option value="auto">Detect automatically</option><option value="comma">Comma</option><option value="semicolon">Semicolon</option><option value="tab">Tab</option><option value="pipe">Pipe</option></select></label>
      <label>Encoding<select aria-label="Encoding" value={options.encoding} onChange={event => change({ encoding: event.target.value })}><option value="utf-8-sig">UTF-8, optional BOM</option><option value="utf-8">UTF-8</option><option value="cp1252">Windows-1252</option><option value="latin1">Latin-1</option></select></label>
      <label>Source timezone<input value={options.timezone} onChange={event => change({ timezone: event.target.value })} placeholder="Asia/Kolkata" maxLength={100} /></label>
      <label>Date format<select aria-label="Date format" value={options.date_format ?? ''} onChange={event => change({ date_format: event.target.value || null })}><option value="">ISO / mixed dates</option><option value="%d/%m/%Y">Day / month / year</option><option value="%m/%d/%Y">Month / day / year</option><option value="%Y-%m-%d %H:%M:%S">Year-month-day with time</option></select></label>
    </div>
    {preview && <><p className="field-hint">{preview.row_count.toLocaleString()} records · detected delimiter: {preview.delimiter === '\t' ? 'Tab' : preview.delimiter}. Choose Text for identifiers; Date removes time, while Date and time preserves it.</p><div className="import-types">{preview.columns.map(column => <label key={column}>{column}<select aria-label={`Import type for ${column}`} value={options.column_types[column] ?? 'auto'} onChange={event => { const type = event.target.value; const column_types = { ...options.column_types }; if (type === 'auto') delete column_types[column]; else column_types[column] = type; change({ column_types }) }}><option value="auto">Automatic ({preview.inferred_types[column] ?? 'text'})</option><option value="text">Text / identifier</option><option value="number">Number</option><option value="date">Date</option><option value="datetime">Date and time</option></select></label>)}</div>
      {!!preview.warnings?.length && <div className="notice" role="status"><ul>{preview.warnings.map((warning, index) => <li key={index}>{warning}</li>)}</ul></div>}
      {!!Object.values(preview.invalid_counts ?? {}).some(count => count > 0) && <p className="notice error">Invalid typed values: {Object.entries(preview.invalid_counts).filter(([, count]) => count).map(([column, count]) => `${column}: ${count}`).join(', ')}.</p>}
      <label className="check-label"><input type="checkbox" checked={options.allow_invalid} onChange={event => change({ allow_invalid: event.target.checked })} />I allow invalid typed values to become missing in the working copy</label>
      {outdated && <p className="field-hint" role="status">Options changed. Refresh the preview before importing.</p>}
      <div className="import-preview"><DataTable rows={preview.rows} columns={preview.columns} /></div></>}
    <div className="dialog-actions"><button onClick={() => void request(false)}>{busy ? 'Processing…' : preview ? 'Refresh import preview' : 'Preview import'}</button><button className="primary" disabled={!preview || outdated} onClick={() => void request(true)}>Confirm import</button></div></fieldset>
  </Dialog>
}
