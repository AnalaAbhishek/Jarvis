import ReactorWorker from './reactor.worker?worker&inline'
import { Reactor, type PerfStats, type ReactorInputs } from './reactor'
import type { FromWorker, ToWorker } from './reactor.worker'

/**
 * Main-thread handle for the reactor. The drawing runs in a worker on an OffscreenCanvas, so React renders,
 * speech decoding and everything else on the main thread can never stall the animation. If a worker cannot be used the
 * same Reactor runs on the main thread instead.
 */
export class ReactorHost {
  readonly perf: PerfStats = { fps: 0, ms: 0, worst: 0 }
  readonly threaded: boolean
  private worker: Worker | null = null
  private local: Reactor | null = null
  private geom = { cx: 160, cy: 160, R: 160 }

  constructor(private readonly canvas: HTMLCanvasElement) {
    let worker: Worker | null = null
    try {
      // `?thread=0` (preview/debug only) keeps the reactor on the main thread.
      const forceMain = new URLSearchParams(location.search).get('thread') === '0'
      if (!forceMain && typeof canvas.transferControlToOffscreen === 'function' && typeof Worker !== 'undefined') worker = new ReactorWorker()
    } catch {
      worker = null
    }
    if (worker) {
      const off = canvas.transferControlToOffscreen()
      worker.onmessage = (e: MessageEvent<FromWorker>): void => {
        if (e.data.type === 'perf') Object.assign(this.perf, e.data.perf)
        else console.error('[reactor worker]', e.data.message)
      }
      worker.onerror = (e): void => console.error('[reactor worker] failed:', e.message)
      worker.postMessage({ type: 'init', canvas: off } satisfies ToWorker, [off])
      this.worker = worker
      this.threaded = true
    } else {
      this.local = new Reactor(canvas)
      this.local.onPerf = (p) => Object.assign(this.perf, p)
      this.threaded = false
    }
  }

  private post(m: ToWorker): void {
    this.worker?.postMessage(m)
  }

  get geometry(): { cx: number; cy: number; R: number } {
    return this.local ? this.local.geometry : this.geom
  }

  setLayout(w: number, h: number, dpr: number, radius: number, full: boolean): void {
    this.geom = { cx: w / 2, cy: full ? h * 0.46 : h / 2, R: radius }
    this.canvas.style.width = `${w}px`
    this.canvas.style.height = `${h}px`
    if (this.local) this.local.setLayout(w, h, dpr, radius, full)
    else this.post({ type: 'layout', w, h, dpr, radius, full })
  }

  setSize(cssSize: number, dpr: number): void {
    this.setLayout(cssSize, cssSize, dpr, cssSize / 2, false)
  }

  setInputs(inputs: Partial<ReactorInputs>): void {
    if (this.local) this.local.setInputs(inputs)
    else this.post({ type: 'inputs', inputs })
  }

  ping(): void {
    if (this.local) this.local.ping()
    else this.post({ type: 'ping' })
  }

  start(): void {
    if (this.local) this.local.start()
    else this.post({ type: 'start' })
  }

  stop(): void {
    if (this.local) this.local.stop()
    else this.post({ type: 'stop' })
  }

  dispose(): void {
    this.stop()
    this.worker?.terminate()
    this.worker = null
  }
}
