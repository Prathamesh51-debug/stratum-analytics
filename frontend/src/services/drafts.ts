import { useEffect, useState, useRef } from 'react'

import { sessionGeneration } from './session'

const prefix = 'eda-draft:v1:'
const maximumBytes = 256 * 1024
type DraftState = { recovered: boolean; error: string; savedAt: string }

function restore<T>(key: string, initial: T, normalize: (value: unknown) => T): { value: T; state: DraftState } {
  try {
    const stored = localStorage.getItem(prefix + key)
    if (stored && stored.length <= maximumBytes) {
      const record = JSON.parse(stored)
      if (record.version === 1 && record.data && typeof record.data === 'object') return { value: normalize(record.data), state: { recovered: true, savedAt: typeof record.savedAt === 'string' ? record.savedAt : '', error: '' } }
    }
  } catch {}
  return { value: initial, state: { recovered: false, savedAt: '', error: '' } }
}

export function useDraft<T>(key: string, initial: T, normalize: (value: unknown) => T) {
  const owner = key.split(':')[0]
  const generation = useRef(sessionGeneration(owner))
  const [restored] = useState(() => restore(key, initial, normalize))
  const [value, setValue] = useState(restored.value)
  const [state, setState] = useState(restored.state)
  useEffect(() => {
    if (generation.current !== sessionGeneration(owner)) return
    try {
      const savedAt = new Date().toISOString()
      const encoded = JSON.stringify({ version: 1, savedAt, data: value })
      if (encoded.length > maximumBytes) throw new Error('This draft is too large to save on this device. Save the report or query before leaving.')
      localStorage.setItem(prefix + key, encoded)
      setState(current => ({ ...current, savedAt, error: '' }))
    } catch (failure) { setState(current => ({ ...current, error: failure instanceof Error ? failure.message : 'Draft storage is unavailable. Save your work before leaving.' })) }
  }, [key, value])
  return [value, setValue, state] as const
}

export function clearDrafts(userId?: string) {
  try {
  for (let index = localStorage.length - 1; index >= 0; index--) {
    const key = localStorage.key(index)
    if (key?.startsWith(prefix + (userId ? `${userId}:` : ''))) localStorage.removeItem(key)
  }
  } catch {}
}

export function removeDraft(key: string) { try { localStorage.removeItem(prefix + key) } catch {} }

export function mergeDraft<T extends Record<string, unknown>>(defaults: T, candidate: unknown): T {
  if (!candidate || typeof candidate !== 'object' || Array.isArray(candidate)) return defaults
  const raw = candidate as Record<string, unknown>
  return Object.fromEntries(Object.entries(defaults).map(([key, fallback]) => {
    const value = raw[key]
    if (Array.isArray(fallback)) return [key, Array.isArray(value) ? value.slice(0, 100) : fallback]
    if (fallback && typeof fallback === 'object') return [key, value && typeof value === 'object' && !Array.isArray(value) ? Object.keys(fallback).length ? mergeDraft(fallback as Record<string, unknown>, value) : value : fallback]
    return [key, typeof value === typeof fallback ? value : fallback]
  })) as T
}
