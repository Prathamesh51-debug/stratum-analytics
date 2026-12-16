import axios from 'axios'
import type { DatasetId } from './identity'
import type { Cleaning, CleaningEntry, Eda, Health, Metadata, Preview, Reply } from '../types'

const client = axios.create({ baseURL: '/api' })
client.interceptors.response.use(response => response, error => {
  if (axios.isAxiosError(error) && error.response?.status === 401 && !['/auth/login', '/auth/setup', '/auth/session'].includes(error.config?.url ?? '')) {
    window.dispatchEvent(new Event('eda-auth-expired'))
  }
  return Promise.reject(error)
})
export { client }
export const datasetUrl = (id: DatasetId) => `/dataset/${id}`
export const fetchDatasets = async () => (await client.get<Metadata[]>('/dataset')).data
export const fetchHealth = async () => (await client.get<Health>('/health')).data
export const fetchEda = async (id: DatasetId, signal?: AbortSignal) =>
  (await client.get<Eda>(`${datasetUrl(id)}/eda`, { signal })).data
export const fetchHistory = async (id: DatasetId, signal?: AbortSignal) =>
  (await client.get<CleaningEntry[]>(`${datasetUrl(id)}/cleaning-history`, { signal })).data
export const fetchPreview = async (id: DatasetId, params: { page: number; size: number; search: string }, signal: AbortSignal) =>
  (await client.get<Preview>(`${datasetUrl(id)}/preview`, { params, signal })).data
export const cleanDataset = async (id: DatasetId, change: Cleaning) =>
  (await client.post<CleaningEntry>(`${datasetUrl(id)}/clean`, { ...change, confirmed: true })).data
export const undoCleaning = async (id: DatasetId) =>
  (await client.post<CleaningEntry>(`${datasetUrl(id)}/undo`, { confirmed: true })).data
export const askAnalyst = async (payload: {
  dataset_id: DatasetId; session_id: string; message: string; history: { role: 'user' | 'assistant'; text: string }[]
}) => (await client.post<Reply>('/agent/chat', payload)).data

export async function uploadDataset(file: File, progress: (value: number) => void) {
  const body = new FormData()
  body.append('file', file)
  return (await client.post<Metadata>('/dataset/upload', body, {
    onUploadProgress: event => progress(event.total ? Math.round(event.loaded / event.total * 100) : 0),
  })).data
}

export async function downloadReport(id: DatasetId) {
  const response = await client.post<Blob>(`${datasetUrl(id)}/report`, {}, { responseType: 'blob' }).catch(async error => {
    if (axios.isAxiosError(error) && error.response?.data instanceof Blob) {
      try { error.response.data = JSON.parse(await error.response.data.text()) } catch {}
    }
    throw error
  })
  const url = URL.createObjectURL(response.data)
  const link = document.createElement('a')
  link.href = url
  link.download = 'eda-report.pdf'
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 3000)
}

export async function downloadFile(path: string, filename: string, body?: unknown) {
  try {
    const response = body === undefined ? await client.get<Blob>(path, { responseType: 'blob' }) : await client.post<Blob>(path, body, { responseType: 'blob' })
    const url = URL.createObjectURL(response.data)
    const anchor = document.createElement('a'); anchor.href = url; anchor.download = filename; anchor.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 3000)
  } catch (failure) {
    if (axios.isAxiosError(failure) && failure.response?.data instanceof Blob) {
      try { failure.response.data = JSON.parse(await failure.response.data.text()) } catch {}
    }
    throw failure
  }
}

export function errorText(error: unknown) {
  if (axios.isAxiosError(error)) {
    if (error.response?.status === 401 && error.config?.url !== '/auth/login') return 'Your session expired. Sign in again to continue.'
    if (error.response?.status === 403) return 'Your account does not have permission for this action.'
    const detail: unknown = error.response?.data?.detail
    if (typeof detail === 'string') return detail
    if (detail && typeof detail === 'object' && 'message' in detail && typeof detail.message === 'string') {
      const columns = 'columns' in detail && Array.isArray(detail.columns) ? ` Missing columns: ${detail.columns.join(', ')}.` : ''
      return detail.message + columns
    }
    if (Array.isArray(detail)) return detail.map(item => item.msg || 'Check the submitted values.').join(' ')
    if (error.response) return 'The request could not be completed. Check your inputs and try again.'
    return 'Could not reach Stratum Analytics. Check that the backend is running.'
  }
  return error instanceof Error ? error.message : 'Something interrupted the request.'
}
