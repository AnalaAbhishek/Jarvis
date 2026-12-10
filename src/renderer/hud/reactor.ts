import type { JarvisState } from '@shared/types'

/** What the reactor needs to know. All values are real; nothing here is simulated. */
export interface ReactorInputs {
  state: JarvisState
  /** Real microphone level 0..1, or null when the mic is off. */
  micLevel: number | null
  /** Real speaker/output level 0..1, or null when unknown. */
  outputLevel: number | null
  /** Short secondary line under the state, e.g. a gesture mode. */
  sublabel: string
  telemetry: { brain: 'ONLINE' | 'OFFLINE'; mic: 'CLAP' | 'LIVE' | 'OFF'; hands: 'ON' | 'OFF' | 'N/A' }
  /** Rim indicator kept for the reactor's layout: always unarmed in this build. */
  hands: { armed: boolean; hold: number }
  /** Interface mode: reshapes the reactor's motion (scan, grid, task nodes). */
  mode: string
  /** Real tool steps for the automation view. */
  steps: Array<{ id: number; name: string; status: 'running' | 'done' | 'failed' }>
  reducedMotion: boolean
}

export interface PerfStats {
  fps: number
  ms: number
  worst: number
}

/** Rolling frames-per-second and CPU time spent inside the draw call. */
export class PerfMeter implements PerfStats {
  fps = 0
  ms = 0
  worst = 0
  private frames = 0
  private total = 0
  private peak = 0
  private t0 = 0
  add(cost: number, now: number): boolean {
    if (!this.t0) this.t0 = now
    this.frames++
    this.total += cost
    this.peak = Math.max(this.peak, cost)
    if (now - this.t0 < 2000) return false
    this.fps = (this.frames * 1000) / (now - this.t0)
    this.ms = this.total / this.frames
    this.worst = this.peak
    this.frames = this.total = this.peak = 0
    this.t0 = now
    return true
  }
}

type G = CanvasRenderingContext2D | OffscreenCanvasRenderingContext2D
type Surface = HTMLCanvasElement | OffscreenCanvas
type Sprite = HTMLCanvasElement | OffscreenCanvas
type RGB = [number, number, number]

const CYAN: RGB = [0, 217, 255]
const BLUE: RGB = [24, 108, 255]
const ICE: RGB = [120, 226, 255]
const TURQ: RGB = [0, 240, 208]
const AMBER: RGB = [255, 181, 71]
const RED: RGB = [255, 70, 90]
const WHITE: RGB = [235, 248, 255]
const BG_DARK: RGB = [2, 8, 14]
const TAU = Math.PI * 2

const rgba = (c: RGB, a: number): string => `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${Math.max(0, Math.min(1, a)).toFixed(3)})`
const mix = (a: RGB, b: RGB, t: number): RGB => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t]
const deg = (d: number): number => (d * Math.PI) / 180

function mulberry32(seed: number): () => number {
  let a = seed
  return () => {
    a |= 0
    a = (a + 0x6d2b79f5) | 0
    let t = Math.imul(a ^ (a >>> 15), 1 | a)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

function makeSprite(w: number, h: number): Sprite {
  if (typeof OffscreenCanvas !== 'undefined') return new OffscreenCanvas(w, h)
  const c = document.createElement('canvas')
  c.width = w
  c.height = h
  return c
}

interface Profile {
  speed: number
  inner: number
  glow: number
  core: number
  particles: number
  sweep: number
  warn: number
  breath: number
}

const PROFILES: Record<JarvisState, Profile> = {
  STANDBY: { speed: 0.4, inner: 1, glow: 0.62, core: 0.55, particles: 0.3, sweep: 0, warn: 0, breath: 0.4 },
  LISTENING: { speed: 0.85, inner: 1.3, glow: 0.92, core: 0.9, particles: 0.65, sweep: 0, warn: 0, breath: 0.9 },
  PROCESSING: { speed: 1.3, inner: 2.2, glow: 1, core: 0.8, particles: 1, sweep: 1, warn: 0, breath: 1.3 },
  SPEAKING: { speed: 0.95, inner: 1.5, glow: 0.96, core: 1, particles: 0.75, sweep: 0, warn: 0, breath: 1.1 },
  ERROR: { speed: 0.22, inner: 0.6, glow: 0.5, core: 0.5, particles: 0.1, sweep: 0, warn: 1, breath: 0.5 }
}

/** Ring rotation: direction, base rate (turns per second at speed 1), and whether the inner-ring boost applies. */
const RING: Record<string, { dir: 1 | -1; rate: number; inner?: boolean }> = {
  h1: { dir: 1, rate: 0.008 },
  h3: { dir: -1, rate: 0.012 },
  frame: { dir: 1, rate: 0.018 },
  ticks: { dir: -1, rate: 0.03 },
  dots: { dir: 1, rate: 0.05 },
  bars: { dir: -1, rate: 0.07 },
  bars2: { dir: 1, rate: 0.09, inner: true },
  blocksA: { dir: -1, rate: 0.12, inner: true },
  blocksB: { dir: 1, rate: 0.16, inner: true },
  e1: { dir: 1, rate: 0.16, inner: true },
  e2: { dir: -1, rate: 0.22, inner: true },
  e3: { dir: 1, rate: 0.3, inner: true },
  e4: { dir: -1, rate: 0.45, inner: true }
}

interface Layer {
  sprite: Sprite
  /** Half the sprite size in CSS pixels. */
  half: number
  /** Rotation accumulator (a RING key) or null for a layer that never rotates. */
  spin: string | null
}

interface Particle {
  r: number
  a: number
  w: number
  size: number
  phase: number
  rank: number
}

/**
 * The FRIDAY reactor. Every ring is drawn once into a cached sprite (with its glow baked in) and each frame only rotates
 * and composites those sprites, so the per-frame cost is a couple of dozen image draws instead of thousands of path
 * operations. It is environment-agnostic: it runs on a worker's OffscreenCanvas so nothing on the main thread can stall it.
 */
export class Reactor {
  private ctx: G
  private cw = 320
  private ch = 320
  private cx = 160
  private cy = 160
  private dpr = 1
  private R = 160
  private full = false
  private layers = new Map<string, Layer>()
  private sweepSprite: Sprite | null = null
  private gridSprite: Sprite | null = null
  private coreBody: Sprite | null = null
  private coreText: { key: string; sprite: Sprite } | null = null
  private raf = 0
  private last = 0
  private t = 0
  private accum: Record<string, number> = {}
  private cur: Profile = { ...PROFILES.STANDBY }
  private micSmooth = 0
  private outSmooth = 0
  private streak = 0
  private pingT = -10
  private act = 0
  private lastFrame = 0
  private minFrameMs = 0
  private slow = 0
  /** Time of the last layout change or wake, used to ignore start-up hitches in the governor. */
  private settledAt = 0
  private particles: Particle[] = []
  /** Real frame timing, reported to the app so lag can be measured on the user's own display. */
  readonly perf = new PerfMeter()
  onPerf: (p: PerfStats) => void = () => {}
  private inputs: ReactorInputs = {
    state: 'STANDBY',
    micLevel: null,
    outputLevel: null,
    sublabel: '',
    telemetry: { brain: 'OFFLINE', mic: 'OFF', hands: 'N/A' },
    hands: { armed: false, hold: 0 },
    mode: 'assistant',
    steps: [],
    reducedMotion: false
  }

  constructor(private readonly canvas: Surface) {
    const ctx = (canvas as HTMLCanvasElement).getContext('2d', { alpha: true }) as G | null
    if (!ctx) throw new Error('Canvas 2D unavailable')
    this.ctx = ctx
    for (const k of Object.keys(RING)) this.accum[k] = 0
    const rnd = mulberry32(7)
    this.particles = Array.from({ length: 64 }, (_, i) => ({
      r: 0.28 + rnd() * 0.7,
      a: rnd() * TAU,
      w: (rnd() < 0.5 ? -1 : 1) * (0.02 + rnd() * 0.07),
      size: 0.6 + rnd() * 1.1,
      phase: rnd() * TAU,
      rank: i / 64
    }))
    this.setLayout(320, 320, 1, 160, false)
  }

  setInputs(p: Partial<ReactorInputs>): void {
    this.inputs = { ...this.inputs, ...p }
  }

  /** Activation sequence on wake: inward pulse, sequential arcs, inner rings accelerate, then settle. */
  ping(): void {
    this.pingT = this.t
    this.settledAt = performance.now()
  }

  get geometry(): { cx: number; cy: number; R: number } {
    return { cx: this.cx, cy: this.cy, R: this.R }
  }

  /** Lay the reactor out on a canvas of `w` x `h` CSS pixels. `radius` is the frame ring's radius. */
  setLayout(w: number, h: number, dpr: number, radius: number, full: boolean): void {
    this.cw = w
    this.ch = h
    this.dpr = Math.min(2, dpr)
    this.R = radius
    this.full = full
    this.cx = w / 2
    this.cy = full ? h * 0.46 : h / 2
    this.canvas.width = Math.round(w * this.dpr)
    this.canvas.height = Math.round(h * this.dpr)
    if ('style' in this.canvas) {
      this.canvas.style.width = `${w}px`
      this.canvas.style.height = `${h}px`
    }
    this.bakeAll()
    this.settledAt = performance.now()
  }

  setSize(cssSize: number, dpr: number): void {
    this.setLayout(cssSize, cssSize, dpr, cssSize / 2, false)
  }

  start(): void {
    if (this.raf) return
    this.last = performance.now()
    const loop = (now: number): void => {
      this.raf = requestAnimationFrame(loop)
      // STANDBY in the orb is nearly static: 30 FPS is plenty. A struggling machine is also stepped down to 30 FPS.
      const idleOrb = this.inputs.state === 'STANDBY' && !this.full
      const minMs = Math.max(this.minFrameMs, idleOrb ? 33 : 0)
      if (minMs && now - this.lastFrame < minMs - 2) return
      this.lastFrame = now
      const dt = Math.min(0.05, (now - this.last) / 1000)
      this.last = now
      const t0 = performance.now()
      this.frame(dt)
      if (this.perf.add(performance.now() - t0, now)) {
        this.onPerf(this.perf)
        // Governor: only after several consecutive slow 2-second windows (never during start-up or a wake sequence)
        // fall back to 30 FPS, so a struggling GPU gets steady motion instead of stutter.
        if (!this.minFrameMs && now - this.settledAt > 4000 && this.perf.fps < 42 && !(this.inputs.state === 'STANDBY' && !this.full)) this.slow++
        else this.slow = 0
        if (this.slow >= 3) this.minFrameMs = 33
      }
    }
    this.raf = requestAnimationFrame(loop)
  }

  stop(): void {
    cancelAnimationFrame(this.raf)
    this.raf = 0
  }

  // ---------------------------------------------------------------- baking

  private lw(x: number): number {
    return Math.max(0.5, (x * this.R) / 160)
  }

  /** Draw once into a sprite centred on its own middle. `reach` is the outer radius in R units. */
  private bake(key: string, reach: number, draw: (g: G) => void, spin: string | null, scale = this.dpr): void {
    const sc = Math.min(scale, this.dpr)
    const px = Math.max(8, Math.ceil(2 * reach * this.R * sc))
    const s = makeSprite(px, px)
    const g = s.getContext('2d') as G
    g.translate(px / 2, px / 2)
    g.scale(sc, sc)
    g.lineCap = 'butt'
    draw(g)
    this.layers.set(key, { sprite: s, half: px / (2 * sc), spin })
  }

  /** Strokes the path crisply and adds a soft bloom underneath, baked once. */
  private glow(g: G, color: RGB, width: number, alpha: number, build: () => void, bloom = 1): void {
    const w = this.lw(width)
    g.save()
    g.globalCompositeOperation = 'lighter'
    for (const [mul, a] of [[11, 0.06], [5, 0.15], [2.3, 0.3]] as const) {
      g.strokeStyle = rgba(color, alpha * a * bloom)
      g.lineWidth = w * mul
      g.beginPath()
      build()
      g.stroke()
    }
    g.restore()
    g.strokeStyle = rgba(color, alpha)
    g.lineWidth = w
    g.beginPath()
    build()
    g.stroke()
  }

  private arcPath(g: G, r: number, list: Array<[number, number]>): void {
    for (const [a0, a1] of list) {
      g.moveTo(Math.cos(deg(a0)) * r, Math.sin(deg(a0)) * r)
      g.arc(0, 0, r, deg(a0), deg(a1))
    }
  }

  private ticksPath(g: G, r: number, n: number, len: (i: number) => number, pick: (i: number) => boolean): void {
    for (let i = 0; i < n; i++) {
      if (!pick(i)) continue
      const a = (i / n) * TAU
      g.moveTo(Math.cos(a) * r, Math.sin(a) * r)
      g.lineTo(Math.cos(a) * (r + len(i)), Math.sin(a) * (r + len(i)))
    }
  }

  private bakeAll(): void {
    this.layers.clear()
    this.sweepSprite = this.gridSprite = this.coreBody = null
    this.coreText = null
    const R = this.R
    const orb = !this.full && R < 80
    const rnd = mulberry32(21)
    const vals = Array.from({ length: 400 }, () => rnd())

    // ---- energy rings (the bright cluster), baked with glow
    this.bake('e1', 0.62, (g) => this.glow(g, CYAN, orb ? 4 : 2.8, 0.95, () => this.arcPath(g, 0.5 * R, [[0, 50], [70, 140], [155, 185], [205, 290], [310, 340]])), 'e1')
    this.bake('e2', 0.58, (g) => {
      this.glow(g, BLUE, orb ? 5 : 4.6, 1, () => this.arcPath(g, 0.46 * R, [[10, 120], [140, 200], [220, 330]]))
      this.glow(g, AMBER, 2.8, 0.9, () => this.arcPath(g, 0.46 * R, [[124, 132], [336, 344]]), 0.8)
    }, 'e2')
    this.bake('e3', 0.5, (g) => this.glow(g, ICE, orb ? 2.6 : 1.9, 0.95, () => this.arcPath(g, 0.415 * R, [[0, 40], [60, 100], [120, 210], [230, 250], [270, 350]])), 'e3')
    this.bake('e4', 0.46, (g) => this.glow(g, TURQ, 2.2, 0.95, () => this.arcPath(g, 0.375 * R, [[20, 90], [110, 170], [200, 260], [290, 350]])), 'e4')
    this.bake('eCore', 0.7, (g) => {
      this.glow(g, mix(CYAN, ICE, 0.5), orb ? 4 : 5.2, 0.9, () => g.arc(0, 0, 0.325 * R, 0, TAU), 2.4)
      this.glow(g, WHITE, 1.8, 1, () => g.arc(0, 0, 0.325 * R, 0, TAU), 1)
    }, null)
    this.bake('e5', 0.5, (g) => this.glow(g, WHITE, 2.2, 0.95, () => this.arcPath(g, 0.352 * R, [[-30, 20], [95, 128], [200, 232]]), 1.4), 'e3')
    this.bake('eCoreAmber', 0.7, (g) => this.glow(g, AMBER, 4, 0.95, () => g.arc(0, 0, 0.325 * R, 0, TAU), 2), null)

    // ---- core chamber body: dark, legible centre with turquoise light gathered at the rim
    const cr = (orb ? 0.34 : 0.285) * R
    {
      const px = Math.ceil(2 * cr * 1.5 * this.dpr)
      const s = makeSprite(px, px)
      const g = s.getContext('2d') as G
      g.translate(px / 2, px / 2)
      g.scale(this.dpr, this.dpr)
      const halo = g.createRadialGradient(0, 0, cr * 0.7, 0, 0, cr * 1.5)
      halo.addColorStop(0, rgba(CYAN, 0.32))
      halo.addColorStop(1, rgba(CYAN, 0))
      g.fillStyle = halo
      g.beginPath()
      g.arc(0, 0, cr * 1.5, 0, TAU)
      g.fill()
      const body = g.createRadialGradient(0, 0, cr * 0.05, 0, 0, cr)
      body.addColorStop(0, 'rgba(2,9,16,0.97)')
      body.addColorStop(0.62, 'rgba(3,22,34,0.93)')
      body.addColorStop(0.9, rgba(mix(TURQ, CYAN, 0.4), 0.32))
      body.addColorStop(1, rgba(mix(TURQ, CYAN, 0.3), 0.7))
      g.fillStyle = body
      g.beginPath()
      g.arc(0, 0, cr, 0, TAU)
      g.fill()
      if (!orb) {
        g.strokeStyle = rgba(CYAN, 0.4)
        g.lineWidth = this.lw(0.8)
        g.beginPath()
        g.arc(0, 0, cr * 0.88, 0, TAU)
        g.stroke()
        g.setLineDash([this.lw(2), this.lw(3)])
        g.strokeStyle = rgba(WHITE, 0.22)
        g.beginPath()
        g.arc(0, 0, cr * 0.76, 0, TAU)
        g.stroke()
        g.setLineDash([])
        g.save()
        g.beginPath()
        g.arc(0, 0, cr * 0.98, 0, TAU)
        g.clip()
        g.strokeStyle = rgba(WHITE, 0.045)
        g.lineWidth = 1
        g.beginPath()
        for (let y = -cr; y < cr; y += Math.max(3, this.lw(3.2))) {
          g.moveTo(-cr, y)
          g.lineTo(cr, y)
        }
        g.stroke()
        g.restore()
      }
      g.strokeStyle = rgba(mix(ICE, CYAN, 0.2), 0.95)
      g.lineWidth = this.lw(1.6)
      g.beginPath()
      g.arc(0, 0, cr, 0, TAU)
      g.stroke()
      this.coreBody = s
    }
    if (orb) return

    // ---- instrument rings: the dense data bands from the reference
    this.bake('bars', 0.82, (g) => {
      const tiers: Array<[RGB, number, number]> = [[CYAN, 0.22, 1], [CYAN, 0.45, 1.1], [ICE, 0.85, 1.6]]
      tiers.forEach(([c, a, w], t) => {
        g.strokeStyle = rgba(c, a)
        g.lineWidth = this.lw(w)
        g.beginPath()
        this.ticksPath(g, 0.74 * R, 200, (i) => R * (0.012 + vals[i] * 0.05), (i) => (vals[i] < 0.5 ? 0 : vals[i] < 0.86 ? 1 : 2) === t)
        g.stroke()
      })
      g.strokeStyle = rgba(AMBER, 0.85)
      g.lineWidth = this.lw(1.6)
      g.beginPath()
      this.ticksPath(g, 0.74 * R, 200, () => R * 0.055, (i) => i % 67 === 9)
      g.stroke()
    }, 'bars')
    this.bake('bars2', 0.74, (g) => {
      g.strokeStyle = rgba(CYAN, 0.42)
      g.lineWidth = this.lw(1)
      g.beginPath()
      this.ticksPath(g, 0.695 * R, 140, (i) => R * (0.008 + vals[(i * 2) % 400] * 0.026), (i) => vals[i + 200] > 0.15)
      g.stroke()
      g.strokeStyle = rgba(CYAN, 0.12)
      g.beginPath()
      g.arc(0, 0, 0.72 * R, 0, TAU)
      g.stroke()
    }, 'bars2')
    this.bake('blocksA', 0.7, (g) => {
      for (const [r, n, c, a] of [[0.665, 90, BLUE, 0.62], [0.642, 110, CYAN, 0.5], [0.619, 130, BLUE, 0.7]] as Array<[number, number, RGB, number]>) {
        for (let i = 0; i < n; i++) {
          const v = vals[(i * 3 + Math.round(r * 100)) % 400]
          if (v < 0.22) continue
          const a0 = (i / n) * 360 + v * 2
          g.strokeStyle = rgba(v > 0.9 ? WHITE : v > 0.7 ? ICE : c, v > 0.9 ? 0.95 : a * (0.55 + v * 0.5))
          g.lineWidth = this.lw(2.5 + v * 1.2)
          g.beginPath()
          g.arc(0, 0, r * R, deg(a0), deg(a0 + 1.6 + v * 5))
          g.stroke()
        }
      }
    }, 'blocksA')
    this.bake('blocksB', 0.62, (g) => {
      for (const [r, n] of [[0.585, 220], [0.563, 180]] as Array<[number, number]>) {
        for (let i = 0; i < n; i++) {
          const v = vals[(i * 7 + Math.round(r * 100)) % 400]
          if (v < 0.25) continue
          g.strokeStyle = rgba(v > 0.88 ? WHITE : v > 0.6 ? ICE : BLUE, 0.3 + v * 0.6)
          g.lineWidth = this.lw(1.1)
          g.beginPath()
          const a = (i / n) * TAU
          g.moveTo(Math.cos(a) * r * R, Math.sin(a) * r * R)
          g.lineTo(Math.cos(a) * (r + 0.01 + v * 0.026) * R, Math.sin(a) * (r + 0.01 + v * 0.026) * R)
          g.stroke()
        }
      }
    }, 'blocksB')

    // ---- outer architecture
    this.bake('dots', 0.9, (g) => {
      g.strokeStyle = rgba(CYAN, 0.1)
      g.lineWidth = this.lw(0.8)
      g.beginPath()
      g.arc(0, 0, 0.865 * R, 0, TAU)
      g.stroke()
      g.fillStyle = rgba(CYAN, 0.4)
      for (let i = 0; i < 90; i++) {
        const a = (i / 90) * TAU
        g.beginPath()
        g.arc(Math.cos(a) * 0.865 * R, Math.sin(a) * 0.865 * R, this.lw(0.8), 0, TAU)
        g.fill()
      }
      g.fillStyle = rgba(ICE, 0.5)
      for (let i = 0; i < 260; i++) {
        const a = (i / 260) * TAU
        g.fillRect(Math.cos(a) * 0.545 * R, Math.sin(a) * 0.545 * R, this.lw(0.9), this.lw(0.9))
      }
    }, 'dots')
    this.bake('ticks', 0.96, (g) => {
      g.strokeStyle = rgba(WHITE, 0.2)
      g.lineWidth = this.lw(0.8)
      g.beginPath()
      this.ticksPath(g, 0.925 * R, 180, () => R * 0.012, (i) => i % 5 !== 0)
      g.stroke()
      g.strokeStyle = rgba(WHITE, 0.5)
      g.lineWidth = this.lw(1)
      g.beginPath()
      this.ticksPath(g, 0.915 * R, 180, (i) => R * (i % 15 === 0 ? 0.04 : 0.024), (i) => i % 5 === 0)
      g.stroke()
    }, 'ticks')
    this.bake('frame', 1.02, (g) => {
      g.strokeStyle = rgba(CYAN, 0.32)
      g.lineWidth = this.lw(1)
      g.beginPath()
      this.arcPath(g, 0.975 * R, [[5, 75], [95, 150], [170, 255], [270, 330], [345, 355]])
      g.stroke()
      this.glow(g, BLUE, 3, 0.9, () => this.arcPath(g, 0.975 * R, [[-72, -36]]))
      this.glow(g, CYAN, 2.2, 0.8, () => this.arcPath(g, 0.975 * R, [[198, 232]]))
    }, 'frame')

    // ---- processing sweep wedge and the coding-mode grid
    {
      const px = Math.ceil(2 * 0.66 * R * this.dpr)
      const s = makeSprite(px, px)
      const g = s.getContext('2d') as G
      g.translate(px / 2, px / 2)
      g.scale(this.dpr, this.dpr)
      const grad = g.createConicGradient(0, 0, 0)
      grad.addColorStop(0, rgba(CYAN, 0))
      grad.addColorStop(0.72, rgba(CYAN, 0))
      grad.addColorStop(0.985, rgba(CYAN, 0.3))
      grad.addColorStop(1, rgba(ICE, 0.75))
      g.fillStyle = grad
      g.beginPath()
      g.arc(0, 0, 0.64 * R, 0, TAU)
      g.arc(0, 0, 0.34 * R, 0, TAU, true)
      g.fill('evenodd')
      this.sweepSprite = s
      const gs = makeSprite(px, px)
      const gg = gs.getContext('2d') as G
      gg.translate(px / 2, px / 2)
      gg.scale(this.dpr, this.dpr)
      gg.beginPath()
      gg.arc(0, 0, 0.68 * R, 0, TAU)
      gg.clip()
      gg.strokeStyle = rgba(CYAN, 0.1)
      gg.lineWidth = this.lw(0.7)
      gg.beginPath()
      for (let v = -0.68 * R; v <= 0.68 * R; v += R / 8) {
        gg.moveTo(v, -0.68 * R)
        gg.lineTo(v, 0.68 * R)
        gg.moveTo(-0.68 * R, v)
        gg.lineTo(0.68 * R, v)
      }
      gg.stroke()
      this.gridSprite = gs
    }

    if (!this.full) return
    const lo = Math.min(this.dpr, 1.5)
    this.bake('h1', 1.36, (g) => {
      g.strokeStyle = rgba(CYAN, 0.2)
      g.lineWidth = this.lw(0.9)
      g.beginPath()
      this.arcPath(g, 1.075 * R, [[10, 95], [120, 200], [225, 310], [330, 352]])
      g.stroke()
      g.strokeStyle = rgba(WHITE, 0.13)
      g.beginPath()
      this.arcPath(g, 1.22 * R, [[0, 60], [80, 170], [190, 235], [260, 350]])
      g.stroke()
      this.glow(g, BLUE, 2.4, 0.9, () => this.arcPath(g, 1.075 * R, [[38, 78], [250, 290]]))
      this.glow(g, ICE, 1.8, 0.75, () => this.arcPath(g, 1.22 * R, [[298, 338], [100, 118]]))
      g.fillStyle = rgba(WHITE, 0.8)
      for (const a of [38, 78, 250, 290]) g.fillRect(Math.cos(deg(a)) * 1.075 * R - this.lw(1.4), Math.sin(deg(a)) * 1.075 * R - this.lw(1.4), this.lw(2.8), this.lw(2.8))
    }, 'h1', lo)
    this.bake('h3', 1.4, (g) => {
      g.strokeStyle = rgba(WHITE, 0.14)
      g.lineWidth = this.lw(0.7)
      g.beginPath()
      this.ticksPath(g, 1.135 * R, 240, (i) => R * (i % 10 === 0 ? 0.03 : 0.014), (i) => i % 2 === 0)
      g.stroke()
      g.strokeStyle = rgba(CYAN, 0.08)
      g.beginPath()
      g.arc(0, 0, 1.32 * R, 0, TAU)
      g.stroke()
      g.fillStyle = rgba(ICE, 0.4)
      for (let i = 0; i < 48; i++) {
        const a = (i / 48) * TAU
        g.fillRect(Math.cos(a) * 1.32 * R, Math.sin(a) * 1.32 * R, this.lw(1.2), this.lw(1.2))
      }
    }, 'h3', lo)
    this.bake('haloStatic', 1.52, (g) => {
      g.strokeStyle = rgba(WHITE, 0.2)
      g.lineWidth = this.lw(0.8)
      g.beginPath()
      for (const a of [45, 135, 225, 315]) {
        g.moveTo(Math.cos(deg(a)) * 1.24 * R, Math.sin(deg(a)) * 1.24 * R)
        g.lineTo(Math.cos(deg(a)) * 1.47 * R, Math.sin(deg(a)) * 1.47 * R)
      }
      for (let i = 0; i < 4; i++) {
        const a = (i / 4) * TAU
        g.moveTo(Math.cos(a) * 0.945 * R, Math.sin(a) * 0.945 * R)
        g.lineTo(Math.cos(a) * 1.0 * R, Math.sin(a) * 1.0 * R)
      }
      g.stroke()
      g.fillStyle = rgba(CYAN, 0.55)
      for (const a of [45, 135, 225, 315]) g.fillRect(Math.cos(deg(a)) * 1.47 * R - this.lw(1.6), Math.sin(deg(a)) * 1.47 * R - this.lw(1.6), this.lw(3.2), this.lw(3.2))
      g.font = `400 ${Math.round((6.4 * R) / 160)}px ui-monospace, "SF Mono", Menlo, monospace`
      g.letterSpacing = `${((1.2 * R) / 160).toFixed(1)}px`
      g.fillStyle = rgba(ICE, 0.5)
      g.textBaseline = 'middle'
      g.textAlign = 'center'
      g.fillText('000', 0, -R * 0.885)
      g.fillText('180', 0, R * 0.885)
      g.textAlign = 'right'
      g.fillText('090', R * 0.9, 0)
      g.textAlign = 'left'
      g.fillText('270', -R * 0.9, 0)
    }, null, lo)
    // Globe mode: a bright frame ring and arcs around the 3D planet.
    this.bake('globeRing', 0.8, (g) => this.glow(g, mix(CYAN, ICE, 0.4), 1.1, 0.6, () => g.arc(0, 0, 0.7 * R, 0, TAU), 1.2), null)
    this.bake('globeArcs', 0.8, (g) => this.glow(g, CYAN, 1.5, 0.7, () => this.arcPath(g, 0.745 * R, [[10, 70], [100, 160], [190, 250], [280, 340]])), 'e1')
  }

  // ---------------------------------------------------------------- frame

  private approach(dt: number): void {
    const target = { ...PROFILES[this.inputs.state] }
    switch (this.inputs.mode) {
      case 'research':
        target.sweep = Math.max(target.sweep, 0.75)
        target.inner *= 1.3
        break
      case 'coding':
        target.speed *= 0.6
        break
      case 'voice':
        target.glow += 0.15
        target.core += 0.1
        break
      case 'automation':
        target.inner *= 1.2
        break
    }
    const k = 1 - Math.exp(-dt * 3.2)
    for (const key of Object.keys(target) as Array<keyof Profile>) this.cur[key] += (target[key] - this.cur[key]) * k
    this.micSmooth += ((this.inputs.micLevel ?? 0) - this.micSmooth) * (1 - Math.exp(-dt * 14))
    this.outSmooth += ((this.inputs.outputLevel ?? 0) - this.outSmooth) * (1 - Math.exp(-dt * 14))
  }

  private put(key: string, alpha = 1, scale = 1): void {
    const L = this.layers.get(key)
    if (!L || alpha <= 0.003) return
    const { ctx } = this
    ctx.globalAlpha = alpha
    if (L.spin || scale !== 1) {
      ctx.save()
      if (L.spin) ctx.rotate(this.accum[L.spin])
      if (scale !== 1) ctx.scale(scale, scale)
      ctx.drawImage(L.sprite as CanvasImageSource, -L.half, -L.half, L.half * 2, L.half * 2)
      ctx.restore()
    } else {
      ctx.drawImage(L.sprite as CanvasImageSource, -L.half, -L.half, L.half * 2, L.half * 2)
    }
    ctx.globalAlpha = 1
  }

  private frame(dt: number): void {
    const reduce = this.inputs.reducedMotion
    this.approach(dt)
    const mdt = reduce ? dt * 0.15 : dt
    this.t += mdt
    const age = this.t - this.pingT
    const act = age >= 0 && age < 2 ? Math.sin(Math.min(1, age / 2) * Math.PI) ** 0.7 : 0
    this.act = reduce ? act * 0.3 : act
    for (const [k, def] of Object.entries(RING)) {
      const speed = this.cur.speed * (def.inner ? this.cur.inner * (1 + this.act * 1.6) : 1)
      this.accum[k] += def.dir * def.rate * speed * mdt * TAU
    }
    this.streak += mdt * 1.6

    const { ctx, dpr, R } = this
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
    ctx.clearRect(0, 0, this.cw, this.ch)
    ctx.translate(this.cx, this.cy)

    const g = Math.min(1.25, this.cur.glow + this.act * 0.4)
    const warn = this.cur.warn
    const mode = this.inputs.mode
    const orb = !this.full && R < 80

    if (this.full && mode === 'globe') {
      this.put('h1')
      this.put('h3')
      this.put('haloStatic')
      this.put('frame')
      this.put('ticks')
      this.put('globeRing', 0.6 + 0.4 * g)
      this.put('globeArcs', 0.6 + 0.4 * g)
      this.drawPulses()
      ctx.setTransform(1, 0, 0, 1, 0, 0)
      return
    }

    const dim = 1 - warn * 0.5
    if (!orb) {
      if (this.full) {
        this.put('h1', 0.9 * dim)
        this.put('h3', dim)
        this.put('haloStatic', dim)
      }
      this.put('frame', dim)
      this.put('ticks', dim)
      this.put('dots', dim)
      this.drawOrbiters(g)
      this.put('bars', (0.7 + 0.3 * g) * dim)
      this.put('bars2', dim)
      this.put('blocksA', (0.65 + 0.35 * g) * dim)
      this.put('blocksB', (0.6 + 0.4 * g) * dim)
      if (mode === 'coding' && this.gridSprite) {
        const gs = this.gridSprite
        ctx.globalAlpha = 0.9
        ctx.drawImage(gs as CanvasImageSource, -gs.width / (2 * dpr), -gs.height / (2 * dpr), gs.width / dpr, gs.height / dpr)
        ctx.globalAlpha = 1
        ctx.fillStyle = rgba(ICE, 0.3)
        ctx.fillRect(-0.62 * R, (((this.t * 0.18) % 1) * 2 - 1) * 0.68 * R, 1.24 * R, this.lw(1.2))
      }
      this.drawSweep()
    }

    // Energy rings: brightness follows the state; the real mic / speech level ripples the bright ring.
    const eg = (0.55 + 0.45 * Math.min(1, g)) * dim
    const mic = this.inputs.state === 'LISTENING' ? this.micSmooth : 0
    const out = this.inputs.state === 'SPEAKING' ? this.outSmooth : 0
    const breathe = reduce ? 0 : Math.sin(this.t * (1.1 + this.cur.breath * 0.6))
    const pulse = 1 + breathe * 0.012 * this.cur.breath + mic * 0.05 + out * 0.04
    this.put('e4', eg)
    this.put('e3', eg)
    this.put('e2', eg, pulse)
    this.put('e1', eg)
    this.put('e5', eg)
    if (warn < 0.9) this.put('eCore', (0.8 + 0.2 * g) * (1 - warn), pulse)
    if (warn > 0.1) this.put('eCoreAmber', warn)
    // Bloom: the bright ring is composited a second time, additively, when the system is energised.
    const bloom = Math.max(0, g - 0.45) * 0.8 + mic * 0.7 + out * 0.6 + this.act * 0.6
    if (bloom > 0.02) {
      ctx.globalCompositeOperation = 'lighter'
      this.put('eCore', Math.min(0.7, bloom), pulse * (1 + bloom * 0.03))
      ctx.globalCompositeOperation = 'source-over'
    }
    if (!orb) {
      this.drawStreaks(g)
      this.drawProcessing()
      this.drawParticles()
    }
    this.drawPulses()
    this.drawCore(orb)
    if (!orb) {
      this.drawHold()
      this.drawSteps()
      this.drawRim()
    }
    ctx.setTransform(1, 0, 0, 1, 0, 0)
  }

  private drawOrbiters(g: number): void {
    const { ctx, R } = this
    const sets: Array<{ r: number; s: number; c: RGB }> = [{ r: 0.865, s: 0.31, c: ICE }, { r: 0.865, s: -0.23, c: CYAN }, { r: 0.955, s: 0.17, c: WHITE }]
    if (this.full) sets.push({ r: 1.16, s: 0.07, c: ICE }, { r: 1.3, s: -0.045, c: CYAN })
    for (const o of sets) {
      const a = this.t * o.s * (o.r > 1 ? 1 : 0.6 + this.cur.speed)
      const n = o.r > 1 ? 8 : 7
      for (let k = 0; k < n; k++) {
        const aa = a - Math.sign(o.s) * k * (o.r > 1 ? 0.025 : 0.035)
        ctx.fillStyle = rgba(o.c, (1 - k / n) * (o.r > 1 ? 0.7 : 0.6 + 0.3 * g))
        ctx.beginPath()
        ctx.arc(Math.cos(aa) * o.r * R, Math.sin(aa) * o.r * R, this.lw(k === 0 ? 2 : 1.2), 0, TAU)
        ctx.fill()
      }
    }
  }

  private drawSweep(): void {
    const sp = this.sweepSprite
    if (!sp) return
    const proc = this.cur.sweep
    const cycle = (this.t % 11) / 11
    const occasional = cycle < 0.16 ? Math.sin((cycle / 0.16) * Math.PI) * 0.5 : 0
    const strength = Math.max(proc, occasional)
    if (strength < 0.03) return
    const { ctx, dpr } = this
    ctx.save()
    ctx.rotate(proc > 0.3 ? this.t * 2.6 : cycle * (TAU / 0.16) * 0.5)
    ctx.globalAlpha = strength
    ctx.drawImage(sp as CanvasImageSource, -sp.width / (2 * dpr), -sp.height / (2 * dpr), sp.width / dpr, sp.height / dpr)
    ctx.restore()
    ctx.globalAlpha = 1
  }

  private drawStreaks(g: number): void {
    const { ctx, R } = this
    ctx.globalCompositeOperation = 'lighter'
    for (let k = 0; k < 10; k++) {
      ctx.strokeStyle = rgba(WHITE, (1 - k / 10) * 0.8 * Math.min(1, g))
      ctx.lineWidth = this.lw(2.4 - k * 0.15)
      ctx.beginPath()
      ctx.arc(0, 0, 0.415 * R, this.streak - k * 0.03, this.streak - k * 0.03 + 0.03)
      ctx.stroke()
    }
    for (let k = 0; k < 8; k++) {
      ctx.strokeStyle = rgba(ICE, (1 - k / 8) * 0.55)
      ctx.lineWidth = this.lw(2 - k * 0.15)
      ctx.beginPath()
      ctx.arc(0, 0, 0.5 * R, -this.streak * 0.55 + k * 0.025, -this.streak * 0.55 + k * 0.025 + 0.025)
      ctx.stroke()
    }
    ctx.globalCompositeOperation = 'source-over'
  }

  private drawProcessing(): void {
    if (this.inputs.state !== 'PROCESSING') return
    const { ctx, R } = this
    const a = this.t * 3.4
    ctx.strokeStyle = rgba(WHITE, 0.9)
    ctx.lineWidth = this.lw(2.2)
    ctx.beginPath()
    ctx.arc(0, 0, 0.365 * R, a, a + deg(70))
    ctx.stroke()
    ctx.strokeStyle = rgba(CYAN, 0.45)
    ctx.beginPath()
    ctx.arc(0, 0, 0.365 * R, a + deg(180), a + deg(215))
    ctx.stroke()
  }

  private drawParticles(): void {
    const { ctx, R } = this
    const active = this.cur.particles
    for (const p of this.particles) {
      if (p.rank > active) continue
      const a = p.a + this.t * p.w * (0.5 + this.cur.speed)
      const tw = 0.5 + 0.5 * Math.sin(this.t * 0.9 + p.phase)
      ctx.fillStyle = rgba(p.rank < 0.3 ? ICE : CYAN, 0.12 + 0.4 * tw)
      ctx.fillRect(Math.cos(a) * p.r * R, Math.sin(a) * p.r * R, this.lw(p.size), this.lw(p.size))
    }
  }

  /** Occasional flash, plus the wake sequence: an inward pulse and arcs that light in sequence. */
  private drawPulses(): void {
    const { ctx, R } = this
    const idle = (this.t % 13) / 13
    if (idle < 0.06) {
      const f = idle / 0.06
      ctx.strokeStyle = rgba(CYAN, (1 - f) * 0.3)
      ctx.lineWidth = this.lw(1)
      ctx.beginPath()
      ctx.arc(0, 0, (0.3 + f * 0.7) * R, 0, TAU)
      ctx.stroke()
    }
    const age = this.t - this.pingT
    if (age < 0 || age > 2) return
    const reduce = this.inputs.reducedMotion
    const e = Math.min(1, age / 1.15)
    const ease = 1 - (1 - e) ** 3
    if (e < 1 && !reduce) {
      ctx.globalCompositeOperation = 'lighter'
      ctx.strokeStyle = rgba(ICE, (1 - e) * 0.85)
      ctx.lineWidth = this.lw(2)
      ctx.beginPath()
      ctx.arc(0, 0, (1.4 - 1.08 * ease) * R, 0, TAU)
      ctx.stroke()
      ctx.strokeStyle = rgba(CYAN, (1 - e) * 0.25)
      ctx.lineWidth = this.lw(8)
      ctx.stroke()
      ctx.globalCompositeOperation = 'source-over'
    }
    if (!reduce) {
      ;[1.22, 1.075, 0.975, 0.865].forEach((rr, k) => {
        const local = (age - 0.12 - k * 0.2) / 0.7
        if (local <= 0 || local >= 1) return
        ctx.strokeStyle = rgba(ICE, Math.sin(local * Math.PI) * 0.8)
        ctx.lineWidth = this.lw(1.6)
        ctx.beginPath()
        const a0 = k * 1.3 + local * 2.2
        ctx.arc(0, 0, rr * R, a0, a0 + deg(95))
        ctx.stroke()
      })
    }
  }

  /** Name / state / sublabel, rendered to a sprite only when they change (never per frame). */
  private coreTextSprite(): Sprite {
    const { state, sublabel } = this.inputs
    const key = `${state}|${sublabel}|${this.R}|${this.dpr}`
    if (this.coreText?.key === key) return this.coreText.sprite
    const cr = 0.285 * this.R
    const px = Math.ceil(2 * cr * this.dpr)
    const s = makeSprite(px, px)
    const g = s.getContext('2d') as G
    g.translate(px / 2, px / 2)
    g.scale(this.dpr, this.dpr)
    const base = this.R / 160
    const maxW = cr * 1.62
    const mono = 'ui-monospace, "SF Mono", Menlo, monospace'
    g.textAlign = 'center'
    g.textBaseline = 'middle'
    const fit = (txt: string, y: number, size: number, weight: number, spacing: number, color: string): void => {
      let sz = size
      for (let i = 0; i < 6; i++) {
        g.font = `${weight} ${sz.toFixed(1)}px ${mono}`
        g.letterSpacing = `${(spacing * (sz / size)).toFixed(2)}px`
        if (g.measureText(txt).width <= maxW) break
        sz *= 0.9
      }
      g.fillStyle = color
      g.fillText(txt, 0, y)
    }
    g.shadowColor = rgba(CYAN, 0.9)
    g.shadowBlur = 8 * base
    fit('FRIDAY', -cr * 0.16, 14 * base, 600, 1.6 * base, rgba(WHITE, 0.97))
    g.shadowBlur = 0
    fit(state, cr * 0.2, 8.5 * base, 500, 1.8 * base, state === 'ERROR' ? rgba(AMBER, 0.95) : rgba(ICE, 0.95))
    if (sublabel) fit(sublabel, cr * 0.74, 6.2 * base, 400, 1.2 * base, rgba(ICE, 0.65))
    this.coreText = { key, sprite: s }
    return s
  }

  private drawCore(orb: boolean): void {
    const body = this.coreBody
    if (!body) return
    const { ctx, dpr, R } = this
    const c = this.cur.core
    const breath = this.inputs.reducedMotion ? 0 : Math.sin(this.t * (1.3 + this.cur.breath * 0.5))
    const out = this.inputs.state === 'SPEAKING' ? this.outSmooth : 0
    const mic = this.inputs.state === 'LISTENING' ? this.micSmooth : 0
    const sc = 1 + breath * 0.018 * this.cur.breath + out * 0.05 + mic * 0.05
    ctx.save()
    ctx.scale(sc, sc)
    ctx.globalAlpha = 0.55 + 0.45 * c
    ctx.drawImage(body as CanvasImageSource, -body.width / (2 * dpr), -body.height / (2 * dpr), body.width / dpr, body.height / dpr)
    ctx.restore()
    ctx.globalAlpha = 1
    if (orb) return
    const cr = 0.285 * R
    const sy = (((this.t * 0.25) % 1) * 2 - 1) * cr * 0.95
    const half = Math.sqrt(Math.max(0, cr * cr - sy * sy))
    ctx.fillStyle = rgba(WHITE, 0.05 + 0.05 * c)
    ctx.fillRect(-half * 0.96, sy - this.lw(1.2), half * 1.92, this.lw(2.4))
    const t = this.coreTextSprite()
    ctx.drawImage(t as CanvasImageSource, -t.width / (2 * dpr), -t.height / (2 * dpr), t.width / dpr, t.height / dpr)
    // Level bars, driven only by the real mic (LISTENING) or real output (SPEAKING) level.
    const state = this.inputs.state
    const live = (state === 'LISTENING' && this.inputs.micLevel !== null) || (state === 'SPEAKING' && this.inputs.outputLevel !== null)
    if (state !== 'PROCESSING' && state !== 'ERROR') {
      const real = state === 'LISTENING' ? this.micSmooth : this.outSmooth
      const n = 9
      for (let i = 0; i < n; i++) {
        const env = 1 - Math.abs(i - (n - 1) / 2) / (n / 2)
        const h = this.lw(1.2) + (live ? real * env * cr * 0.26 : 0)
        ctx.fillStyle = rgba(ICE, live ? 0.55 + real * 0.4 : 0.25)
        ctx.fillRect((i - (n - 1) / 2) * this.lw(4.2) - this.lw(0.7), cr * 0.47 - h / 2, this.lw(1.4), h)
      }
    }
  }

  private drawHold(): void {
    const h = this.inputs.hands.hold
    if (h <= 0.01) return
    const { ctx, R } = this
    ctx.strokeStyle = rgba(WHITE, 0.95)
    ctx.lineWidth = this.lw(2.4)
    ctx.beginPath()
    ctx.arc(0, 0, 0.3 * R, -Math.PI / 2, -Math.PI / 2 + h * TAU)
    ctx.stroke()
    ctx.globalCompositeOperation = 'lighter'
    ctx.strokeStyle = rgba(CYAN, 0.25)
    ctx.lineWidth = this.lw(7)
    ctx.stroke()
    ctx.globalCompositeOperation = 'source-over'
  }

  /** Automation mode: each REAL tool step is a node on the outer ring. */
  private drawSteps(): void {
    const steps = this.inputs.steps
    if (!this.full || this.inputs.mode !== 'automation' || steps.length === 0) return
    const { ctx, R } = this
    const n = Math.max(steps.length, 6)
    const r = 1.15 * R
    ctx.strokeStyle = rgba(CYAN, 0.35)
    ctx.lineWidth = this.lw(1)
    ctx.beginPath()
    ctx.arc(0, 0, r, 0, TAU)
    ctx.stroke()
    ctx.font = `400 ${Math.round((6.4 * R) / 160)}px ui-monospace, "SF Mono", Menlo, monospace`
    ctx.textBaseline = 'middle'
    steps.forEach((s, i) => {
      const a = -Math.PI / 2 + (i / n) * TAU
      const x = Math.cos(a) * r
      const y = Math.sin(a) * r
      const pulse = s.status === 'running' ? 1 + 0.35 * Math.sin(this.t * 6) : 1
      const col = s.status === 'failed' ? AMBER : s.status === 'done' ? TURQ : ICE
      ctx.fillStyle = rgba(col, 0.9)
      ctx.beginPath()
      ctx.arc(x, y, this.lw(4) * pulse, 0, TAU)
      ctx.fill()
      if (s.status === 'running') {
        ctx.globalCompositeOperation = 'lighter'
        ctx.strokeStyle = rgba(ICE, 0.4)
        ctx.lineWidth = this.lw(1.2)
        ctx.beginPath()
        ctx.arc(x, y, this.lw(8) * pulse, 0, TAU)
        ctx.stroke()
        ctx.globalCompositeOperation = 'source-over'
      } else {
        ctx.fillStyle = rgba(BG_DARK, 0.9)
        ctx.beginPath()
        ctx.arc(x, y, this.lw(1.8), 0, TAU)
        ctx.fill()
      }
      const right = Math.cos(a) >= 0
      ctx.textAlign = right ? 'left' : 'right'
      ctx.fillStyle = rgba(ICE, 0.75)
      ctx.fillText(s.name.length > 30 ? `${s.name.slice(0, 29)}…` : s.name, x + (right ? 1 : -1) * this.lw(11), y)
    })
  }

  /** Rim indicators: mic (amber when the clap listener is open, red when live; real) and an unused second indicator. */
  private drawRim(): void {
    const { ctx, R } = this
    const m = this.inputs.telemetry.mic
    ctx.fillStyle = m === 'OFF' ? rgba(WHITE, 0.25) : m === 'LIVE' ? rgba(RED, 0.95) : rgba(AMBER, 0.9)
    ctx.beginPath()
    ctx.arc(Math.cos(deg(-128)) * 0.975 * R, Math.sin(deg(-128)) * 0.975 * R, this.lw(2.4), 0, TAU)
    ctx.fill()
    ctx.fillStyle = this.inputs.hands.armed ? rgba(ICE, 0.95) : rgba(WHITE, 0.2)
    ctx.beginPath()
    ctx.arc(Math.cos(deg(-52)) * 0.975 * R, Math.sin(deg(-52)) * 0.975 * R, this.lw(2.4), 0, TAU)
    ctx.fill()
  }
}
