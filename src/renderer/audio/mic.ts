import type { AudioFrame } from './clapDetector'

/** AudioWorklet source, loaded from a Blob so it works from file:// and the dev server alike. */
const WORKLET = `
class Probe extends AudioWorkletProcessor {
  constructor() {
    super()
    this.n = 0
    this.need = Math.round(sampleRate * 0.01)
    this.sq = 0
    this.dsq = 0
    this.prev = 0
  }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0]
    if (!ch) return true
    for (let i = 0; i < ch.length; i++) {
      const x = ch[i]
      const d = x - this.prev
      this.prev = x
      this.sq += x * x
      this.dsq += d * d
      if (++this.n >= this.need) {
        this.port.postMessage({ t: currentTime * 1000, rms: Math.sqrt(this.sq / this.n), hf: Math.sqrt(this.dsq / this.n) })
        this.n = 0
        this.sq = 0
        this.dsq = 0
      }
    }
    return true
  }
}
registerProcessor('jarvis-probe', Probe)
`

/**
 * Owns the microphone stream. Emits raw analysis frames (for the clap detector) and exposes a
 * real input level. Echo cancellation / noise suppression / AGC are OFF so claps are not squashed.
 */
export class Mic {
  private ctx: AudioContext | null = null
  private stream: MediaStream | null = null
  private analyser: AnalyserNode | null = null
  private buf: Float32Array<ArrayBuffer> | null = null
  private smoothed = 0

  constructor(private readonly onFrame: (f: AudioFrame) => void) {}

  get live(): boolean {
    return this.ctx !== null
  }

  async start(): Promise<boolean> {
    if (this.ctx) return true
    try {
      this.stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false }
      })
      const ctx = new AudioContext({ latencyHint: 'interactive' })
      const url = URL.createObjectURL(new Blob([WORKLET], { type: 'application/javascript' }))
      await ctx.audioWorklet.addModule(url)
      URL.revokeObjectURL(url)
      const src = ctx.createMediaStreamSource(this.stream)
      const probe = new AudioWorkletNode(ctx, 'jarvis-probe')
      probe.port.onmessage = (e: MessageEvent<AudioFrame>) => this.onFrame(e.data)
      const mute = ctx.createGain()
      mute.gain.value = 0
      src.connect(probe).connect(mute).connect(ctx.destination)
      this.analyser = ctx.createAnalyser()
      this.analyser.fftSize = 1024
      this.buf = new Float32Array(this.analyser.fftSize)
      src.connect(this.analyser)
      this.ctx = ctx
      return true
    } catch (e) {
      console.error('[mic] start failed:', (e as Error).message)
      this.stop()
      return false
    }
  }

  stop(): void {
    this.stream?.getTracks().forEach((t) => t.stop())
    void this.ctx?.close()
    this.stream = null
    this.ctx = null
    this.analyser = null
    this.buf = null
    this.smoothed = 0
  }

  /** Real microphone level 0..1 (smoothed RMS, lightly scaled). Null when the mic is off. */
  level(): number | null {
    if (!this.analyser || !this.buf) return null
    this.analyser.getFloatTimeDomainData(this.buf)
    let sq = 0
    for (let i = 0; i < this.buf.length; i++) sq += this.buf[i] * this.buf[i]
    const rms = Math.sqrt(sq / this.buf.length)
    const target = Math.min(1, rms * 6)
    this.smoothed += (target - this.smoothed) * (target > this.smoothed ? 0.5 : 0.12)
    return this.smoothed
  }
}
