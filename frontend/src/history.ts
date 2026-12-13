import { useSyncExternalStore } from 'react'
import type { MarketReport, Run } from './api/client'

const key = 'scout.research.v1'
const event = 'scout-history'
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
export const isRunId = (value: string) => uuid.test(value)

interface SavedRun {
  id: string
  role: string
  location?: string | null
  date: string
  status: string
  version?: number
}

function snapshot() {
  try { return localStorage.getItem(key) ?? '[]' } catch { return '[]' }
}

function subscribe(callback: () => void) {
  window.addEventListener('storage', callback)
  window.addEventListener(event, callback)
  return () => {
    window.removeEventListener('storage', callback)
    window.removeEventListener(event, callback)
  }
}

function parse(raw: string): SavedRun[] {
  try {
    const saved: unknown = JSON.parse(raw)
    if (!Array.isArray(saved)) return []
    return saved.filter((entry): entry is SavedRun =>
      typeof entry?.id === 'string' && isRunId(entry.id)
      && typeof entry.role === 'string' && typeof entry.date === 'string' && typeof entry.status === 'string')
  } catch { return [] }
}

export function useHistory() {
  return parse(useSyncExternalStore(subscribe, snapshot))
}

function save(entry: SavedRun) {
  const current = parse(snapshot())
  const previous = current.find(({ id }) => id === entry.id)
  const version = Math.max(previous?.version ?? 0, entry.version ?? 0) || undefined
  const next = { ...entry, version }
  if (JSON.stringify(previous) === JSON.stringify(next)) return
  try {
    localStorage.setItem(key, JSON.stringify([next, ...current.filter(({ id }) => id !== entry.id)].slice(0, 100)))
    window.dispatchEvent(new Event(event))
  } catch { /* A disabled storage area does not affect research. */ }
}

export function rememberRun(run: Run) {
  const request = run.resolved_request ?? run.request
  save({ id: run.thread_id, role: request.role, location: request.location, date: run.run.started_at, status: run.run.status })
}

export function rememberReport(report: MarketReport) {
  const request = report.run_notes.resolved_request ?? report.run_notes.original_request
  save({ id: report.run_id, role: request.role, location: request.location, date: report.generated_at, status: report.run_notes.collection_status, version: report.version })
}
