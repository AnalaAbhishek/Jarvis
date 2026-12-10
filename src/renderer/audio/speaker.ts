/**
 * Plays FRIDAY's voice through Web Audio so we know exactly when speech starts and ends, can stop it
 * instantly, and can read the REAL output level for the reactor. Falls back to plain `say` if rendering fails.
 */
export class Speaker {
  private ctx: AudioContext | null = null
  private analyser: AnalyserNode | null = null
  private buf: Float32Array<ArrayBuffer> | null = null
  private src: AudioBufferSourceNode | null = null
  private smoothed = 0
  private token = 0

  get playing(): boolean {
    return this.src !== null
  }

  /** Output level 0..1 while audio is actually playing; null otherwise. */
  level(): number | null {
    if (!this.src || !this.analyser || !this.buf) return null
    this.analyser.getFloatTimeDomainData(this.buf)
    let sq = 0
    for (let i = 0; i < this.buf.length; i++) sq += this.buf[i] * this.buf[i]
    const target = Math.min(1, Math.sqrt(sq / this.buf.length) * 5)
    this.smoothed += (target - this.smoothed) * (target > this.smoothed ? 0.55 : 0.15)
    return this.smoothed
  }

  /** Resolves when playback ends (or is stopped). Rejects if the speech could not be produced. */
  async speak(text: string): Promise<void> {
    this.stop()
    const mine = ++this.token
    const bytes = await window.jarvis.renderSpeech(text)
    if (mine !== this.token) return // superseded or stopped while synthesising
    const ctx = (this.ctx ??= new AudioContext())
    if (ctx.state === 'suspended') await ctx.resume()
    const audio = await ctx.decodeAudioData(bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength) as ArrayBuffer)
    if (mine !== this.token) return
    if (!this.analyser) {
      this.analyser = ctx.createAnalyser()
      this.analyser.fftSize = 1024
      this.buf = new Float32Array(this.analyser.fftSize)
      this.analyser.connect(ctx.destination)
    }
    const src = ctx.createBufferSource()
    src.buffer = audio
    src.connect(this.analyser)
    this.src = src
    await new Promise<void>((resolve) => {
      src.onended = (): void => resolve()
      src.start()
    })
    if (this.src === src) {
      this.src = null
      this.smoothed = 0
    }
  }

  stop(): void {
    this.token++
    const s = this.src
    this.src = null
    this.smoothed = 0
    try {
      s?.stop()
    } catch {
      /* already stopped */
    }
  }

  dispose(): void {
    this.stop()
    void this.ctx?.close()
    this.ctx = null
  }
}
