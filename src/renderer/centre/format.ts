import type { TaskRec } from '../core/centreTypes'

export const bytes = (n: number): string => (n >= 1e12 ? `${(n / 1e12).toFixed(1)} TB` : n >= 1e9 ? `${(n / 1e9).toFixed(1)} GB` : n >= 1e6 ? `${(n / 1e6).toFixed(0)} MB` : `${Math.round(n / 1e3)} KB`)
export const bps = (n: number | null | undefined): string => (typeof n !== 'number' ? '—' : n >= 1e6 ? `${(n / 1e6).toFixed(1)} MB/s` : n >= 1e3 ? `${(n / 1e3).toFixed(0)} KB/s` : `${n} B/s`)
export const uptime = (s: number | null | undefined): string => {
  if (typeof s !== 'number') return '—'
  const d = Math.floor(s / 86400)
  const h = Math.floor((s % 86400) / 3600)
  const m = Math.floor((s % 3600) / 60)
  return d > 0 ? `${d}d ${h}h ${m}m` : h > 0 ? `${h}h ${m}m` : `${m}m`
}
export const ago = (t: number, now = Date.now()): string => {
  const s = Math.max(0, Math.round(now / 1000 - t))
  return s < 60 ? `${s}s ago` : s < 3600 ? `${Math.floor(s / 60)}m ago` : s < 86400 ? `${Math.floor(s / 3600)}h ago` : `${Math.floor(s / 86400)}d ago`
}
export const clock = (d: Date): string => d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false })

export type Tone = 'ok' | 'warn' | 'bad' | 'off'
const TASK_TONE: Record<string, Tone> = { COMPLETED: 'ok', FAILED: 'bad', CANCELLED: 'off', NEEDS_USER: 'warn', WAITING_FOR_APPROVAL: 'warn' }
export const taskTone = (t: TaskRec): Tone => TASK_TONE[t.state] ?? 'ok'
export const deviceLabel = (d: string): string => (d === 'hud' ? 'THIS MAC' : d.startsWith('dev_') ? 'PHONE / TELEGRAM' : d.toUpperCase())
