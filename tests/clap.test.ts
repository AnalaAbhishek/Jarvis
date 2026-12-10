import { describe, expect, it } from 'vitest'
import { ClapDetector, type AudioFrame, type ClapEvent } from '../src/renderer/audio/clapDetector'
import { greeting, partOfDay } from '../src/renderer/core/greeting'

const FRAME = 10
const CLAP = [0.4, 0.2, 0.08, 0.03]

/** Build a frame stream with quiet noise and claps starting at the given times (ms). */
function run(opts: { claps: number[]; end?: number; sensitivity?: number; clap?: number[]; hfRatio?: number; noise?: number }): ClapEvent[] {
  const det = new ClapDetector()
  if (opts.sensitivity !== undefined) det.setSensitivity(opts.sensitivity)
  const shape = opts.clap ?? CLAP
  const hfRatio = opts.hfRatio ?? 1
  const out: ClapEvent[] = []
  const end = opts.end ?? 3000
  for (let t = 0; t < end; t += FRAME) {
    let rms = opts.noise ?? 0.005
    for (const c of opts.claps) {
      const k = (t - c) / FRAME
      if (k >= 0 && k < shape.length) rms = Math.max(rms, shape[k])
    }
    const f: AudioFrame = { t, rms, hf: rms * hfRatio }
    const ev = det.push(f)
    if (ev) out.push(ev)
  }
  return out
}

describe('ClapDetector', () => {
  it('fires on two claps 400 ms apart', () => {
    const ev = run({ claps: [500, 900] })
    expect(ev.map((e) => e.type)).toEqual(['clap', 'double'])
  })

  it('does not fire on a single clap', () => {
    expect(run({ claps: [500] }).map((e) => e.type)).toEqual(['clap'])
  })

  it('ignores claps too close together (one ringing clap)', () => {
    expect(run({ claps: [500, 580] }).some((e) => e.type === 'double')).toBe(false)
  })

  it('ignores claps too far apart', () => {
    expect(run({ claps: [500, 1500] }).some((e) => e.type === 'double')).toBe(false)
  })

  it('ignores low-frequency thumps (low high-frequency content)', () => {
    expect(run({ claps: [500, 900], hfRatio: 0.1 })).toEqual([])
  })

  it('ignores sustained loud sound (does not decay)', () => {
    const sustained = Array(20).fill(0.4)
    expect(run({ claps: [500], clap: sustained })).toEqual([])
  })

  it('ignores quiet sounds below the threshold', () => {
    expect(run({ claps: [500, 900], clap: [0.02, 0.01, 0.005, 0.005], sensitivity: 0 })).toEqual([])
  })

  it('is quiet in steady noise', () => {
    expect(run({ claps: [], noise: 0.05 })).toEqual([])
  })

  it('applies a cooldown after a double clap', () => {
    const ev = run({ claps: [500, 900, 1300, 1700], end: 4000 })
    expect(ev.filter((e) => e.type === 'double')).toHaveLength(1)
  })
})

describe('greeting', () => {
  const at = (h: number): Date => new Date(2026, 0, 1, h, 0, 0)

  it('picks the part of day', () => {
    expect(partOfDay(at(8))).toBe('morning')
    expect(partOfDay(at(13))).toBe('afternoon')
    expect(partOfDay(at(19))).toBe('evening')
    expect(partOfDay(at(2))).toBe('late')
  })

  it('addresses the user and claims systems only when the brain is online', () => {
    const on = greeting({ now: at(8), address: 'sir', brainOnline: true, pick: 0 })
    expect(on).toContain('Good morning, sir.')
    const off = greeting({ now: at(8), address: 'sir', brainOnline: false, pick: 0 })
    expect(off).toContain('offline')
    expect(off).not.toContain('online.')
  })
})
