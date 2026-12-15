export type Value = string | number | boolean | null
export type Row = Record<string, Value>
export type Point = { label: string; value: number; x?: number; share?: number }
export type Heatmap = { columns: string[]; values: (number | null)[][] }
export type Quality = { rows: number; missing: number; duplicates: number; score: number; missing_by_column: Record<string, number> }
export type Metadata = { id: string; filename: string; uploaded_at: string; size: number; provenance?: { type?: string; truncated?: boolean; row_limit?: number; [key: string]: unknown } }
export type Eda = {
  version: string
  rows: number
  columns: number
  memory: number
  types: { numeric: string[]; categorical: string[]; dates: string[] }
  quality: Quality
  statistics: Record<string, Record<string, number | null>>
  correlation: Heatmap
  histograms: Record<string, Point[]>
  categories: Record<string, Point[]>
}
export type Preview = { total: number; rows: Row[]; columns: string[]; page: number; size: number }
export type CleaningOperation = 'duplicates' | 'drop_missing' | 'mean' | 'median' | 'mode' | 'cap_outliers' | 'drop_outliers' | 'convert'
export type Cleaning = { operation: CleaningOperation; column?: string | null; method?: 'iqr' | 'zscore'; dtype?: 'number' | 'date' | 'text'; confirmed?: boolean }
export type CleaningEntry = { id: string; operation: CleaningOperation | 'recipe'; column: string | null; before: Pick<Quality, 'rows' | 'missing' | 'duplicates'>; after: Pick<Quality, 'rows' | 'missing' | 'duplicates'>; undone: boolean; method?: 'iqr' | 'zscore'; dtype?: 'number' | 'date' | 'text'; recipe_name?: string }
export type ChartData = {
  kind: 'bar' | 'line' | 'pie' | 'area' | 'scatter' | 'histogram' | 'box' | 'heatmap'
  points?: Point[]
  columns?: string[]
  values?: (number | null)[][] | number[]
  x?: string
  y?: string
  image?: string
}
type ArtifactBase = { id: string; title: string; description: string }
export type Artifact = ArtifactBase & (
  | { type: 'chart'; data: ChartData }
  | { type: 'table' | 'statistics'; data: { rows: Row[] } }
  | { type: 'kpi'; data: { value: Value } }
  | { type: 'data_quality'; data: Quality }
  | { type: 'cleaning_result'; data: { operation: Cleaning } }
  | { type: 'insight'; data: { findings: string[] } }
  | { type: 'text'; data: { text?: string; report?: boolean } }
)
export type Reply = {
  message_id: string
  session_id: string
  mode: 'openai' | 'local'
  model: string | null
  summary: string
  findings: string[]
  next_step: string
  artifacts: Artifact[]
  steps: string[]
  usage: Record<string, number>
  provenance?: Record<string, unknown>
}
export type Health = { analyst: 'openai' | 'local'; status: string; model: string | null }
