import { describe, expect, it } from 'vitest'
import { validatePatch } from '../src/shared/settingsPatch'

describe('validatePatch', () => {
  it('accepts allowed interface settings and trims the address', () => {
    expect(validatePatch({ hudStyle: 'centre', accent: 'orange', density: 'compact', animation: 'reduced', sleepSize: 'full' })).toEqual({ ok: true, patch: { hudStyle: 'centre', accent: 'orange', density: 'compact', animation: 'reduced', sleepSize: 'full' } })
    expect(validatePatch({ address: '  sir ' })).toEqual({ ok: true, patch: { address: 'sir' } })
    expect(validatePatch({ clapWake: false, clapSensitivity: 0.456 })).toEqual({ ok: true, patch: { clapWake: false, clapSensitivity: 0.46 } })
    expect(validatePatch({ voiceWake: false })).toEqual({ ok: true, patch: { voiceWake: false } })
  })

  it('refuses unknown values, wrong types and out-of-range numbers', () => {
    for (const bad of [{ hudStyle: 'matrix' }, { accent: 'pink' }, { density: 1 }, { clapWake: 'yes' }, { voiceWake: 'yes' }, { clapSensitivity: 2 }, { clapSensitivity: NaN }, { address: '' }, { address: 'x'.repeat(25) }, { address: '<script>' }]) {
      expect(validatePatch(bad).ok).toBe(false)
    }
  })

  it('refuses anything that is not an interface setting, so this path cannot touch geometry, voice output or security', () => {
    for (const bad of [{ size: 'full' }, { corner: 'top-left' }, { voiceOutput: true }, { voice: 'Daniel' }, { killPhrase: 'x y z' }, { provider: 'gemini' }]) {
      const r = validatePatch(bad)
      expect(r.ok).toBe(false)
    }
    expect(validatePatch({ hudStyle: 'glass', size: 'full' }).ok).toBe(false) // one bad key refuses the whole change
  })

  it('refuses empty or non-object input', () => {
    for (const bad of [null, undefined, 5, 'a', [], {}]) expect(validatePatch(bad).ok).toBe(false)
  })
})
