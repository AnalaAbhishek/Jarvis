/** One ~10 ms analysis frame from the mic: overall level and level of the high-passed (first-difference) signal. */
export interface AudioFrame {
  /** Milliseconds, monotonic. */
  t: number
  rms: number
  hf: number
}

export type ClapEvent = { type: 'clap'; t: number } | { type: 'double'; t: number }

export interface ClapOptions {
  /** 0..1, higher triggers more easily. */
  sensitivity: number
  minGapMs: number
  maxGapMs: number
  /** Ignore new onsets this soon after one (one clap rings across several frames). */
  refractoryMs: number
  /** After a double clap, ignore everything for this long. */
  cooldownMs: number
}

export const defaultClapOptions: ClapOptions = {
  sensitivity: 0.5,
  minGapMs: 150,
  maxGapMs: 800,
  refractoryMs: 90,
  cooldownMs: 2500
}

const lerp = (a: number, b: number, t: number): number => a + (b - a) * t

/**
 * Detects two sharp, broadband transients 150-800 ms apart.
 * A clap is: a sudden jump in level well above the room's noise floor, rich in high
 * frequencies (unlike speech or thumps), that decays fast (unlike music or sustained noise).
 * Pure logic with no audio APIs, so it is unit-tested on synthetic frames.
 */
export class ClapDetector {
  private floor = 0.004
  private prevRms = 0
  private pending: { t: number; peak: number } | null = null
  private lastOnsetT = -Infinity
  private firstClapT: number | null = null
  private cooldownUntil = -Infinity

  constructor(private opts: ClapOptions = defaultClapOptions) {}

  setSensitivity(s: number): void {
    this.opts = { ...this.opts, sensitivity: Math.min(1, Math.max(0, s)) }
  }

  push(f: AudioFrame): ClapEvent | null {
    const { sensitivity: s } = this.opts
    const minRms = lerp(0.14, 0.03, s)
    const riseRatio = lerp(6, 2.5, s)
    const hfMin = 0.45
    let ev: ClapEvent | null = null

    if (f.t < this.cooldownUntil) {
      this.prevRms = f.rms
      return null
    }

    if (this.pending) {
      this.pending.peak = Math.max(this.pending.peak, f.rms)
      if (f.t - this.pending.t >= 50) {
        const { t, peak } = this.pending
        this.pending = null
        // A real clap has already fallen well below its peak by now; sustained loud sound has not.
        if (f.rms < 0.6 * peak) ev = this.registerClap(t, f.t)
      }
    } else {
      const loud = f.rms > Math.max(minRms, this.floor * riseRatio)
      const sharp = f.rms > this.prevRms * 1.8
      const broadband = f.rms > 0 && f.hf / f.rms >= hfMin
      if (loud && sharp && broadband && f.t - this.lastOnsetT >= this.opts.refractoryMs) {
        this.pending = { t: f.t, peak: f.rms }
        this.lastOnsetT = f.t
      } else if (!loud) {
        this.floor = Math.max(0.002, this.floor * 0.98 + f.rms * 0.02)
      }
    }

    this.prevRms = f.rms
    return ev
  }

  private registerClap(clapT: number, now: number): ClapEvent {
    const first = this.firstClapT
    if (first !== null) {
      const gap = clapT - first
      if (gap >= this.opts.minGapMs && gap <= this.opts.maxGapMs) {
        this.firstClapT = null
        this.cooldownUntil = now + this.opts.cooldownMs
        return { type: 'double', t: clapT }
      }
    }
    this.firstClapT = clapT
    return { type: 'clap', t: clapT }
  }
}
