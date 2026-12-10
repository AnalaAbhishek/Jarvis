/// <reference lib="webworker" />
import { Reactor, type PerfStats, type ReactorInputs } from './reactor'

export type ToWorker =
  | { type: 'init'; canvas: OffscreenCanvas }
  | { type: 'layout'; w: number; h: number; dpr: number; radius: number; full: boolean }
  | { type: 'inputs'; inputs: Partial<ReactorInputs> }
  | { type: 'ping' }
  | { type: 'start' }
  | { type: 'stop' }

export type FromWorker = { type: 'perf'; perf: PerfStats } | { type: 'error'; message: string }

let reactor: Reactor | null = null
const scope = self as unknown as DedicatedWorkerGlobalScope

scope.onmessage = (e: MessageEvent<ToWorker>): void => {
  const m = e.data
  try {
    switch (m.type) {
      case 'init':
        reactor = new Reactor(m.canvas)
        reactor.onPerf = (p) => scope.postMessage({ type: 'perf', perf: { fps: p.fps, ms: p.ms, worst: p.worst } } satisfies FromWorker)
        break
      case 'layout':
        reactor?.setLayout(m.w, m.h, m.dpr, m.radius, m.full)
        break
      case 'inputs':
        reactor?.setInputs(m.inputs)
        break
      case 'ping':
        reactor?.ping()
        break
      case 'start':
        reactor?.start()
        break
      case 'stop':
        reactor?.stop()
        break
    }
  } catch (err) {
    scope.postMessage({ type: 'error', message: (err as Error).message } satisfies FromWorker)
  }
}
