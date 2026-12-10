/**
 * Audio for a live conversation. The microphone and FRIDAY's voice run in ONE AudioContext in this renderer, with the browser's echo
 * cancellation on: Chromium removes the audio it is playing from what the microphone hears, so FRIDAY never answers its own voice and
 * the user can interrupt it mid-sentence.
 *
 * Mic: 16 kHz mono 16-bit PCM frames of 40 ms, base64, handed to `onFrame` (they go to the brain over its WebSocket).
 * Voice: 24 kHz mono 16-bit PCM chunks from the brain, queued gaplessly; `flush()` cuts it off instantly when the user interrupts.
 */

export const IN_RATE = 16000
export const OUT_RATE = 24000
const FRAME = 640 // 40 ms at 16 kHz

/** The worklet runs on the audio thread: it averages the device rate down to 16 kHz and posts 40 ms Int16 frames. */
const WORKLET = `
class PcmDown extends AudioWorkletProcessor {
  constructor() { super(); this.ratio = sampleRate / ${IN_RATE}; this.acc = 0; this.n = 0; this.pos = 0; this.k = 0; this.out = new Int16Array(${FRAME}); this.lvl = 0 }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0]
    if (!ch) return true
    for (let i = 0; i < ch.length; i++) {
      this.acc += ch[i]; this.n++; this.pos += 1
      if (this.pos >= this.ratio) {
        this.pos -= this.ratio
        const v = Math.max(-1, Math.min(1, this.acc / this.n)); this.acc = 0; this.n = 0
        this.lvl = Math.max(this.lvl * 0.995, Math.abs(v))
        this.out[this.k++] = v * 32767
        if (this.k === ${FRAME}) { this.port.postMessage({ pcm: this.out.slice(0), level: this.lvl }); this.k = 0 }
      }
    }
    return true
  }
}
registerProcessor('pcm-down', PcmDown)
`

export function int16ToBase64(pcm: Int16Array): string {
  const bytes = new Uint8Array(pcm.buffer, pcm.byteOffset, pcm.byteLength)
  let s = ''
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000))
  return btoa(s)
}

export function base64ToFloat32(b64: string): Float32Array<ArrayBuffer> {
  const bin = atob(b64)
  const n = bin.length >> 1
  const out = new Float32Array(n)
  for (let i = 0; i < n; i++) {
    let v = bin.charCodeAt(2 * i) | (bin.charCodeAt(2 * i + 1) << 8)
    if (v >= 0x8000) v -= 0x10000
    out[i] = v / 32768
  }
  return out
}

export class LiveAudio {
  private ctx: AudioContext | null = null
  private stream: MediaStream | null = null
  private node: AudioWorkletNode | null = null
  private analyser: AnalyserNode | null = null
  private buf: Float32Array<ArrayBuffer> | null = null
  private sources = new Set<AudioBufferSourceNode>()
  private nextAt = 0
  private micLevel = 0
  private smoothed = 0

  get running(): boolean {
    return this.ctx !== null
  }

  /** True while FRIDAY's voice is still playing (or queued). */
  get playing(): boolean {
    return this.ctx !== null && this.sources.size > 0 && this.nextAt > this.ctx.currentTime
  }

  async start(onFrame: (b64: string) => void): Promise<void> {
    if (this.ctx) return
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 }
    })
    const ctx = new AudioContext({ latencyHint: 'interactive' })
    this.ctx = ctx
    const url = URL.createObjectURL(new Blob([WORKLET], { type: 'application/javascript' }))
    try {
      await ctx.audioWorklet.addModule(url)
    } finally {
      URL.revokeObjectURL(url)
    }
    const mic = ctx.createMediaStreamSource(this.stream)
    const node = new AudioWorkletNode(ctx, 'pcm-down')
    node.port.onmessage = (e: MessageEvent<{ pcm: Int16Array; level: number }>): void => {
      this.micLevel = e.data.level
      onFrame(int16ToBase64(e.data.pcm))
    }
    mic.connect(node) // not connected to the speakers: the mic is never played back
    this.node = node
    this.analyser = ctx.createAnalyser()
    this.analyser.fftSize = 1024
    this.buf = new Float32Array(this.analyser.fftSize)
    this.analyser.connect(ctx.destination)
    if (ctx.state === 'suspended') await ctx.resume()
  }

  /** Queue one chunk of FRIDAY's voice right after the previous one. */
  play(b64: string): void {
    const ctx = this.ctx
    if (!ctx || !this.analyser) return
    const samples = base64ToFloat32(b64)
    if (!samples.length) return
    const audio = ctx.createBuffer(1, samples.length, OUT_RATE)
    audio.copyToChannel(samples, 0)
    const src = ctx.createBufferSource()
    src.buffer = audio
    src.connect(this.analyser)
    const at = Math.max(ctx.currentTime + 0.03, this.nextAt)
    src.start(at)
    this.nextAt = at + audio.duration
    this.sources.add(src)
    src.onended = (): void => {
      this.sources.delete(src)
    }
  }

  /** The user interrupted: stop FRIDAY's voice now and drop whatever was queued. */
  flush(): void {
    for (const s of this.sources) {
      try {
        s.stop()
      } catch {
        /* already finished */
      }
    }
    this.sources.clear()
    this.nextAt = 0
    this.smoothed = 0
  }

  /** FRIDAY's output level 0..1 for the reactor; null when silent. */
  outLevel(): number | null {
    if (!this.playing || !this.analyser || !this.buf) return null
    this.analyser.getFloatTimeDomainData(this.buf)
    let sq = 0
    for (let i = 0; i < this.buf.length; i++) sq += this.buf[i] * this.buf[i]
    const target = Math.min(1, Math.sqrt(sq / this.buf.length) * 5)
    this.smoothed += (target - this.smoothed) * (target > this.smoothed ? 0.55 : 0.15)
    return this.smoothed
  }

  inLevel(): number | null {
    return this.ctx ? Math.min(1, this.micLevel * 3) : null
  }

  stop(): void {
    this.flush()
    this.node?.disconnect()
    this.node = null
    this.stream?.getTracks().forEach((t) => t.stop())
    this.stream = null
    void this.ctx?.close()
    this.ctx = null
    this.analyser = null
    this.micLevel = 0
  }
}
