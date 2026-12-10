import type { Settings } from './types'

/** The interface settings the Settings page may change. Anything else is refused: the page cannot touch window geometry, voice output
 *  plumbing or anything security related through this path. */
export type SettingsPatch = Partial<Pick<Settings, 'address' | 'hudStyle' | 'clapWake' | 'voiceWake' | 'startAtLogin' | 'talkOnOpen' | 'liveConversation' | 'clapSensitivity' | 'sleepSize' | 'animation' | 'density' | 'accent' | 'setupDone' | 'autoUpdate'>>

const ENUMS: Record<string, readonly string[]> = {
  hudStyle: ['glass', 'centre', 'reactor'],
  sleepSize: ['orb', 'full'],
  animation: ['full', 'reduced'],
  density: ['comfortable', 'compact'],
  accent: ['cyan', 'orange', 'green']
}

export function validatePatch(input: unknown): { ok: true; patch: SettingsPatch } | { ok: false; reason: string } {
  if (typeof input !== 'object' || input === null || Array.isArray(input)) return { ok: false, reason: 'not a settings change' }
  const out: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(input as Record<string, unknown>)) {
    if (k in ENUMS) {
      if (typeof v !== 'string' || !ENUMS[k].includes(v)) return { ok: false, reason: `${k}: not an allowed value` }
      out[k] = v
    } else if (k === 'address') {
      if (typeof v !== 'string' || !/^[\p{L}\p{N} .'-]{1,24}$/u.test(v.trim())) return { ok: false, reason: 'address: 1 to 24 letters, digits or spaces' }
      out[k] = v.trim()
    } else if (k === 'clapWake' || k === 'voiceWake' || k === 'startAtLogin' || k === 'talkOnOpen' || k === 'liveConversation' || k === 'setupDone' || k === 'autoUpdate') {
      if (typeof v !== 'boolean') return { ok: false, reason: `${k}: on or off` }
      out[k] = v
    } else if (k === 'clapSensitivity') {
      if (typeof v !== 'number' || !Number.isFinite(v) || v < 0 || v > 1) return { ok: false, reason: 'clapSensitivity: a number from 0 to 1' }
      out[k] = Math.round(v * 100) / 100
    } else return { ok: false, reason: `${k}: not a setting that can be changed here` }
  }
  return Object.keys(out).length ? { ok: true, patch: out as SettingsPatch } : { ok: false, reason: 'nothing to change' }
}
